from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
from collections import deque
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import chromadb
from docx import Document
from pypdf import PdfReader

BASE_DIR = Path(__file__).resolve().parent


def _env_text(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None or not value.strip() else value


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env_text(name, str(default)))
    except ValueError:
        return default


VAULT_DIR = Path(_env_text("VAULT_DIR", str(BASE_DIR / "vault_docs"))).resolve()
CHROMA_DIR = Path(_env_text("CHROMA_DIR", str(BASE_DIR / "chroma_db"))).resolve()
COLLECTION_NAME = "vault_docs"
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv"}
MANIFEST_PATH = CHROMA_DIR / "manifest.json"
CHUNK_SIZE = _env_int("CHUNK_SIZE", 900)
CHUNK_OVERLAP = _env_int("CHUNK_OVERLAP", 120)

_log_buffer: deque[dict[str, str]] = deque(maxlen=500)
_log_lock = threading.Lock()
_state_lock = threading.RLock()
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
            _client = chromadb.PersistentClient(path=str(CHROMA_DIR))
            _collection = _client.get_or_create_collection(
                name=COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        return _collection


def _fallback_embedding(text: str, dimensions: int = 384) -> list[float]:
    """Offline-safe emergency vector; fastembed remains the primary path."""
    digest = hashlib.sha256(text.encode("utf-8", errors="ignore")).digest()
    return [(digest[i % len(digest)] / 255.0) * 2.0 - 1.0 for i in range(dimensions)]


def _embed(texts: list[str]) -> list[list[float]]:
    global _embedding_model, _embedding_error
    with _state_lock:
        if _embedding_model is None and _embedding_error is None:
            try:
                from fastembed import TextEmbedding

                model_name = _env_text("FASTEMBED_MODEL", "BAAI/bge-small-en-v1.5")
                log("info", "Loading local embedding model: %s", model_name)
                _embedding_model = TextEmbedding(model_name=model_name)
                log("info", "Local embedding model ready (cached/offline use supported).")
            except Exception as exc:
                _embedding_error = str(exc)
                log("error", "Fastembed unavailable/offline cache missing: %s", exc)
                log("warning", "Using deterministic emergency vectors; cache fastembed online first.")
        model = _embedding_model
    if model is not None:
        try:
            return [[float(value) for value in vector] for vector in model.embed(texts)]
        except Exception as exc:
            log("error", "Embedding failed: %s", exc)
    return [_fallback_embedding(text) for text in texts]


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
        return _split_text("\n".join(p.text for p in document.paragraphs), 1)
    return _split_text(path.read_text(encoding="utf-8", errors="replace"), 1)


def _relative(path: Path) -> str:
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(VAULT_DIR)).replace(os.sep, "/")
    except ValueError:
        return resolved.name


def index_file(path: Path, force: bool = False) -> dict[str, Any]:
    path = Path(path).resolve()
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS or not path.is_file():
        return {"status": "ignored", "file": path.name, "chunks": 0}
    rel = _relative(path)
    with _state_lock:
        manifest = _load_manifest()
        try:
            digest = _sha256(path)
            previous = manifest.get(rel, {})
            if not force and previous.get("sha256") == digest:
                return {"status": "skipped", "file": rel, "chunks": previous.get("chunks", 0)}
            chunks = _extract(path)
            collection = _get_collection()
            collection.delete(where={"filename": rel})
            if chunks:
                ids = [f"{digest[:16]}-{i}" for i in range(len(chunks))]
                documents = [item["text"] for item in chunks]
                embeddings = _embed(documents)
                metadata = [
                    {"filename": rel, "page": int(item["page"]), "sha256": digest}
                    for item in chunks
                ]
                collection.upsert(
                    ids=ids,
                    documents=documents,
                    embeddings=embeddings,
                    metadatas=metadata,
                )
            manifest[rel] = {
                "sha256": digest,
                "chunks": len(chunks),
                "updated": datetime.now(timezone.utc).isoformat(),
            }
            _save_manifest(manifest)
            log("info", "%s indexed: %d chunk(s).", rel, len(chunks))
            return {"status": "indexed", "file": rel, "chunks": len(chunks)}
        except Exception as exc:
            log("error", "%s failed: %s", rel, exc)
            return {"status": "error", "file": rel, "chunks": 0, "error": str(exc)}


def remove_missing_files() -> None:
    with _state_lock:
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
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    yield from (
        p for p in VAULT_DIR.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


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


def query(query_text: str, limit: int = 6) -> dict[str, Any]:
    collection = _get_collection()
    if collection.count() == 0:
        return {"documents": [[]], "metadatas": [[]], "distances": [[]]}
    embedding = _embed([query_text])[0]
    return collection.query(
        query_embeddings=[embedding],
        n_results=limit,
        include=["documents", "metadatas", "distances"],
    )


def clear_cache() -> None:
    global _client, _collection, _embedding_model, _embedding_error
    with _state_lock:
        try:
            if _client is not None:
                _client.delete_collection(COLLECTION_NAME)
        except Exception as exc:
            log("warning", "Collection reset note: %s", exc)
        _client = None
        _collection = None
        _embedding_model = None
        _embedding_error = None
        if CHROMA_DIR.exists():
            for child in CHROMA_DIR.iterdir():
                try:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                except Exception as exc:
                    log("warning", "Could not remove %s: %s", child.name, exc)
        log("info", "Vector cache and manifest cleared.")


def embedding_status() -> str:
    if _embedding_model is not None:
        return "ready"
    if _embedding_error:
        return "fallback"
    return "not_loaded"