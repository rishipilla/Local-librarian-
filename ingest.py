from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import stat
import threading
import time
import zipfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree

import chromadb
from chromadb.config import Settings
from docx import Document
from pypdf import PdfReader

VAULT_DIR = Path(
    os.getenv("LIBRARIAN_SCAN_ROOT")
    or os.getenv("VAULT_DIR")
    or str(Path.home())
).expanduser().resolve()
CHROMA_DIR = Path(os.getenv("CHROMA_DIR", "./chroma_db"))
COLLECTION_NAME = "vault_docs"
INDEX_VERSION = 2
SUPPORTED_EXTENSIONS = {
    ".c", ".cfg", ".cpp", ".cs", ".css", ".csv", ".docx", ".go", ".h", ".htm",
    ".html", ".ini", ".java", ".js", ".json", ".jsx", ".log", ".md", ".pdf",
    ".pptx", ".ps1", ".py", ".rs", ".rtf", ".rst", ".sh", ".sql", ".toml",
    ".ts", ".tsx", ".txt", ".xml", ".yaml", ".yml", ".xlsx",
}
IGNORED_DIRECTORY_NAMES = {
    "$recycle.bin", "appdata", "application data", "cache", "caches", "cookies",
    "local settings", "nethood", "node_modules", "printhood", "recent",
    "sendto", "site-packages", "start menu", "system volume information",
    "templates", "venv", "windows", "winnt", "chroma_db", "__pycache__",
    ".cache", ".npm", ".nuget", ".gradle", ".m2",
}
MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024
MANIFEST_PATH = CHROMA_DIR / "manifest.json"
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "900"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "120"))

_log_buffer: deque[dict[str, str]] = deque(maxlen=500)
_log_lock = threading.Lock()
_state_lock = threading.RLock()
_embedding_condition = threading.Condition()
_embedding_model_lock = threading.Lock()
_query_embedding_waiters = 0
_query_generation_active = False
_embedding_model: Any = None
_embedding_error: str | None = None
_client: Any = None
_collection: Any = None


class RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        item = {
            "time": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "level": record.levelname,
            "message": self.format(record),
        }
        with _log_lock:
            _log_buffer.appendleft(item)


logger = logging.getLogger("librarian")
logger.setLevel(logging.INFO)
logging.getLogger("chromadb.telemetry.product.posthog").setLevel(logging.CRITICAL)
if not logger.handlers:
    handler = RingHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.addHandler(logging.StreamHandler())


def log(level: str, message: str, *args: Any) -> None:
    getattr(logger, level.lower(), logger.info)(message, *args)


def get_logs(limit: int = 100) -> list[dict[str, str]]:
    with _log_lock:
        return list(_log_buffer)[:limit]


def _load_manifest() -> dict[str, dict[str, Any]]:
    try:
        if MANIFEST_PATH.exists():
            return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        log("warning", "Manifest could not be read: %s", exc)
    return {}


def _save_manifest(manifest: dict[str, dict[str, Any]]) -> None:
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    temp = MANIFEST_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    temp.replace(MANIFEST_PATH)


def _get_collection() -> Any:
    global _client, _collection
    with _state_lock:
        if _collection is None:
            CHROMA_DIR.mkdir(parents=True, exist_ok=True)
            _client = chromadb.PersistentClient(
                path=str(CHROMA_DIR),
                settings=Settings(anonymized_telemetry=False),
            )
            _collection = _client.get_or_create_collection(
                name=COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        return _collection


def _fallback_embedding(text: str, dimensions: int = 384) -> list[float]:
    """Offline-safe emergency vector; fastembed remains the primary path."""
    digest = hashlib.sha256(text.encode("utf-8", errors="ignore")).digest()
    values = []
    for i in range(dimensions):
        values.append((digest[i % len(digest)] / 255.0) * 2.0 - 1.0)
    return values


def _embed(texts: list[str], *, prioritize: bool = False) -> list[list[float]]:
    global _embedding_model, _embedding_error
    vectors: list[list[float]] = []
    for offset in range(0, len(texts), 16):
        batch = texts[offset : offset + 16]
        while True:
            with _embedding_condition:
                while not prioritize and (_query_embedding_waiters or _query_generation_active):
                    _embedding_condition.wait()
                if _embedding_model is None and _embedding_error is None:
                    try:
                        from fastembed import TextEmbedding

                        model_name = os.getenv("FASTEMBED_MODEL", "BAAI/bge-small-en-v1.5")
                        log("info", "Loading local embedding model: %s", model_name)
                        _embedding_model = TextEmbedding(model_name=model_name)
                        log("info", "Local embedding model ready (cached/offline use supported).")
                    except Exception as exc:
                        _embedding_error = str(exc)
                        log("error", "Fastembed unavailable/offline cache missing: %s", exc)
                        log("warning", "Using deterministic emergency vectors; install/cache fastembed for semantic search.")
                model = _embedding_model
            if model is None:
                vectors.extend(_fallback_embedding(text) for text in batch)
                break
            with _embedding_model_lock:
                with _embedding_condition:
                    if not prioritize and (_query_embedding_waiters or _query_generation_active):
                        continue
                try:
                    vectors.extend(
                        [[float(value) for value in vector] for vector in model.embed(batch)]
                    )
                except Exception as exc:
                    log("error", "Embedding failed: %s", exc)
                    vectors.extend(_fallback_embedding(text) for text in batch)
                break
    return vectors


def set_query_generation_active(active: bool) -> None:
    global _query_generation_active
    with _embedding_condition:
        _query_generation_active = active
        _embedding_condition.notify_all()


def warmup_embeddings() -> None:
    _embed(["Librarian local embedding warmup."])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _split_text(text: str, page: int) -> list[dict[str, Any]]:
    text = " ".join(text.replace("\x00", " ").split())
    if not text:
        return []
    chunks: list[dict[str, Any]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_SIZE)
        if end < len(text):
            boundary = text.rfind(" ", start + CHUNK_SIZE // 2, end)
            if boundary > start:
                end = boundary
        piece = text[start:end].strip()
        if piece:
            chunks.append({"text": piece, "page": page})
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return chunks


def _extract(path: Path) -> list[dict[str, Any]]:
    ext = path.suffix.lower()
    if ext in {".docx", ".pptx", ".xlsx"}:
        _check_archive_size(path)
    if ext == ".pdf":
        reader = PdfReader(str(path))
        pages: list[dict[str, Any]] = []
        for number, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
                pages.extend(_split_text(text, number))
            except Exception as exc:
                log("warning", "%s page %d could not be extracted: %s", path.name, number, exc)
        if not pages:
            log("warning", "%s has no extractable text (scanned/empty PDF?).", path.name)
        return pages
    if ext == ".docx":
        document = Document(str(path))
        paragraphs = [paragraph.text for paragraph in document.paragraphs]
        paragraphs.extend(
            cell.text
            for table in document.tables
            for row in table.rows
            for cell in row.cells
        )
        return _split_text("\n".join(paragraphs), 1)
    if ext in {".pptx", ".xlsx"}:
        return _split_text(_extract_office_xml(path), 1)
    if ext in {".htm", ".html"}:
        from html.parser import HTMLParser

        class TextExtractor(HTMLParser):
            def __init__(self) -> None:
                super().__init__(convert_charrefs=True)
                self.parts: list[str] = []
                self.skip_depth = 0

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                if tag in {"script", "style"}:
                    self.skip_depth += 1

            def handle_endtag(self, tag: str) -> None:
                if tag in {"script", "style"} and self.skip_depth:
                    self.skip_depth -= 1

            def handle_data(self, data: str) -> None:
                if not self.skip_depth:
                    self.parts.append(data)

        parser = TextExtractor()
        parser.feed(path.read_text(encoding="utf-8", errors="replace"))
        return _split_text(" ".join(parser.parts), 1)
    if ext == ".rtf":
        raw = path.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"\\'[0-9a-fA-F]{2}", " ", raw)
        text = re.sub(r"\\[a-zA-Z]+-?\d* ?", " ", text)
        text = re.sub(r"[{}]", " ", text)
        return _split_text(html.unescape(text), 1)
    return _split_text(path.read_text(encoding="utf-8", errors="replace"), 1)


def _check_archive_size(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        expanded_size = sum(info.file_size for info in archive.infolist())
    if expanded_size > 100 * 1024 * 1024:
        raise ValueError("Office document expands beyond the 100 MB extraction limit.")


def _extract_office_xml(path: Path) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(path) as archive:
        if path.suffix.lower() == ".pptx":
            names = sorted(
                (name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
                key=lambda name: int(re.search(r"slide(\d+)\.xml$", name).group(1)),
            )
            for name in names:
                root = ElementTree.fromstring(archive.read(name))
                parts.extend(element.text or "" for element in root.iter() if element.tag.endswith("}t"))
        else:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in archive.namelist():
                root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
                shared_strings = [
                    "".join(element.text or "" for element in item.iter() if element.tag.endswith("}t"))
                    for item in root
                ]
            sheet_names = sorted(
                (name for name in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)),
                key=lambda name: int(re.search(r"sheet(\d+)\.xml$", name).group(1)),
            )
            for name in sheet_names:
                root = ElementTree.fromstring(archive.read(name))
                for cell in root.iter():
                    if not cell.tag.endswith("}c"):
                        continue
                    if cell.attrib.get("t") == "inlineStr":
                        parts.extend(
                            element.text or ""
                            for element in cell.iter()
                            if element.tag.endswith("}t")
                        )
                        continue
                    value = next((child for child in cell if child.tag.endswith("}v")), None)
                    if value is None or value.text is None:
                        continue
                    if cell.attrib.get("t") == "s":
                        try:
                            parts.append(shared_strings[int(value.text)])
                        except (ValueError, IndexError):
                            continue
                    else:
                        parts.append(value.text)
    return "\n".join(parts)


def _relative(path: Path) -> str:
    try:
        return str(path.relative_to(VAULT_DIR)).replace(os.sep, "/")
    except ValueError:
        return path.name


def index_file(path: Path, force: bool = False) -> dict[str, Any]:
    path = Path(path)
    if _is_reparse_point(path):
        return {"status": "ignored", "file": path.name, "chunks": 0}
    path = path.resolve()
    try:
        relative = path.relative_to(VAULT_DIR)
    except ValueError:
        return {"status": "ignored", "file": path.name, "chunks": 0}
    if (
        path.suffix.lower() not in SUPPORTED_EXTENSIONS
        or path.name.startswith(".")
        or any(
            part.startswith(".") or part.casefold() in IGNORED_DIRECTORY_NAMES
            for part in relative.parts[:-1]
        )
        or not path.is_file()
    ):
        return {"status": "ignored", "file": path.name, "chunks": 0}
    rel = _relative(path)
    manifest = _load_manifest()
    try:
        if path.stat().st_size > MAX_FILE_SIZE_BYTES:
            _get_collection().delete(where={"filename": rel})
            manifest.pop(rel, None)
            _save_manifest(manifest)
            log("warning", "Skipped file larger than %d MB: %s", MAX_FILE_SIZE_BYTES // (1024 * 1024), rel)
            return {"status": "skipped", "file": rel, "chunks": 0, "reason": "File exceeds the 25 MB limit."}
        digest = _sha256(path)
        previous = manifest.get(rel, {})
        if (
            not force
            and previous.get("sha256") == digest
            and previous.get("index_version") == INDEX_VERSION
        ):
            return {"status": "skipped", "file": rel, "chunks": previous.get("chunks", 0)}
        chunks = _extract(path)
        collection = _get_collection()
        collection.delete(where={"filename": rel})
        if chunks:
            file_key = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:16]
            ids = [f"{file_key}-{digest[:16]}-{i}" for i in range(len(chunks))]
            documents = [item["text"] for item in chunks]
            embeddings = _embed(documents)
            metadata = [{"filename": rel, "page": int(item["page"]), "sha256": digest} for item in chunks]
            collection.upsert(ids=ids, documents=documents, embeddings=embeddings, metadatas=metadata)
        manifest[rel] = {
            "sha256": digest,
            "chunks": len(chunks),
            "index_version": INDEX_VERSION,
            "updated": datetime.now(timezone.utc).isoformat(),
        }
        _save_manifest(manifest)
        log("info", "%s indexed: %d chunk(s).", rel, len(chunks))
        return {"status": "indexed", "file": rel, "chunks": len(chunks)}
    except Exception as exc:
        log("error", "%s failed: %s", rel, exc)
        return {"status": "error", "file": rel, "chunks": 0, "error": str(exc)}


def remove_missing_files() -> None:
    manifest = _load_manifest()
    existing = {_relative(path) for path in iter_supported_files()}
    collection = _get_collection()
    for rel in set(manifest) - existing:
        try:
            collection.delete(where={"filename": rel})
            manifest.pop(rel, None)
            log("info", "Removed deleted file from index: %s", rel)
        except Exception as exc:
            log("error", "Could not remove %s: %s", rel, exc)
    _save_manifest(manifest)


def iter_supported_files() -> Iterable[Path]:
    if not VAULT_DIR.is_dir():
        log("error", "Scan root is not an accessible directory: %s", VAULT_DIR)
        return

    def report_walk_error(error: OSError) -> None:
        log("warning", "Could not scan %s: %s", error.filename or VAULT_DIR, error)

    for current_root, directory_names, filenames in os.walk(
        VAULT_DIR,
        topdown=True,
        followlinks=False,
        onerror=report_walk_error,
    ):
        directory_names[:] = [
            name for name in directory_names
            if (
                name.casefold() not in IGNORED_DIRECTORY_NAMES
                and not name.startswith(".")
                and not _is_reparse_point(Path(current_root) / name)
            )
        ]
        for filename in filenames:
            path = Path(current_root) / filename
            if _is_reparse_point(path) or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            try:
                if path.stat().st_size > MAX_FILE_SIZE_BYTES:
                    log("warning", "Skipped file larger than %d MB: %s", MAX_FILE_SIZE_BYTES // (1024 * 1024), path)
                    continue
            except OSError as exc:
                report_walk_error(exc)
                continue
            yield path


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError as exc:
        log("warning", "Could not inspect %s: %s", path, exc)
        return True


def reindex_all(force: bool = False) -> dict[str, Any]:
    results = [index_file(path, force=force) for path in iter_supported_files()]
    remove_missing_files()
    return {"files": len(results), "results": results}


def list_files() -> list[dict[str, Any]]:
    manifest = _load_manifest()
    return [
        {"filename": rel, "chunks": info.get("chunks", 0), "sha256": info.get("sha256", "")}
        for rel, info in sorted(manifest.items())
    ]


def query(query_text: str, limit: int = 6, filename: str | None = None) -> dict[str, Any]:
    collection = _get_collection()
    count_started = time.perf_counter()
    count = collection.count()
    count_ms = (time.perf_counter() - count_started) * 1000
    if count == 0:
        return {"documents": [[]], "metadatas": [[]], "distances": [[]]}
    global _query_embedding_waiters
    with _embedding_condition:
        _query_embedding_waiters += 1
        _embedding_condition.notify_all()
    embedding_started = time.perf_counter()
    try:
        embedding = _embed([query_text], prioritize=True)[0]
    finally:
        with _embedding_condition:
            _query_embedding_waiters -= 1
            _embedding_condition.notify_all()
    embedding_ms = (time.perf_counter() - embedding_started) * 1000
    query_options: dict[str, Any] = {
        "query_embeddings": [embedding],
        "n_results": min(limit, count),
        "include": ["documents", "metadatas", "distances"],
    }
    if filename:
        query_options["where"] = {"filename": filename}
    vector_started = time.perf_counter()
    result = collection.query(**query_options)
    vector_ms = (time.perf_counter() - vector_started) * 1000
    log(
        "info",
        "Query retrieval timing: count %.0f ms, embedding %.0f ms, vector search %.0f ms.",
        count_ms,
        embedding_ms,
        vector_ms,
    )
    return result


def clear_cache() -> None:
    global _client, _collection, _embedding_model, _embedding_error
    with _embedding_condition, _state_lock:
        try:
            if _client is not None:
                _client.delete_collection(COLLECTION_NAME)
        except Exception as exc:
            log("warning", "Collection reset note: %s", exc)
        _client = None
        _collection = None
        _embedding_model = None
        _embedding_error = None
        if MANIFEST_PATH.exists():
            MANIFEST_PATH.unlink()
        log("info", "Vector cache and manifest cleared.")


def embedding_status() -> str:
    if _embedding_model is not None:
        return "ready"
    if _embedding_error:
        return "fallback"
    return "not_loaded"
