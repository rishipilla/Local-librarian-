from __future__ import annotations

import ipaddress
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

import ingest

BASE_DIR = Path(__file__).resolve().parent


def _env_text(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None or not value.strip() else value


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env_text(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env_text(name, str(default)))
    except ValueError:
        return default


LLAMA_BASE_URL = _env_text("LLAMA_BASE_URL", "http://localhost:9931/v1").rstrip("/")
LLAMA_MODEL_ID = _env_text("LLAMA_MODEL_ID", "").strip()
SIMILARITY_THRESHOLD = _env_float("SIMILARITY_THRESHOLD", 0.35)
REQUEST_TIMEOUT = _env_float("LLAMA_TIMEOUT_SECONDS", 120.0)
RETRIEVAL_LIMIT = max(1, min(10, _env_int("RAG_TOP_K", 3)))
MAX_ANSWER_TOKENS = max(32, min(2048, _env_int("LLAMA_MAX_TOKENS", 80)))

_observer: Observer | None = None
_reindex_lock = threading.Lock()
_scan_finished = threading.Event()
_model_lock = threading.Lock()
_cached_model_id: str | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    filename: str | None = Field(default=None, min_length=1, max_length=1024)


def _require_local_llama_url() -> None:
    parsed = urlsplit(LLAMA_BASE_URL)
    host = parsed.hostname
    try:
        is_loopback = host == "localhost" or (
            host is not None and ipaddress.ip_address(host).is_loopback
        )
    except ValueError:
        is_loopback = False
    if parsed.scheme not in {"http", "https"} or not is_loopback:
        raise RuntimeError(
            "LLAMA_BASE_URL must use localhost or a loopback IP so scanned documents stay on this computer."
        )


def _model_id() -> str:
    global _cached_model_id
    _require_local_llama_url()
    if LLAMA_MODEL_ID:
        return LLAMA_MODEL_ID
    if _cached_model_id:
        return _cached_model_id
    with _model_lock:
        if _cached_model_id:
            return _cached_model_id
        response = requests.get(f"{LLAMA_BASE_URL}/models", timeout=5)
        response.raise_for_status()
        models = response.json().get("data") or []
        if not models or not isinstance(models[0], dict):
            raise RuntimeError("No model is loaded at the local llama server.")
        model_id = models[0].get("id") or models[0].get("model")
        if not model_id:
            raise RuntimeError("Loaded model has no id.")
        _cached_model_id = str(model_id)
        return _cached_model_id


def _llama_health() -> dict[str, Any]:
    global _cached_model_id
    try:
        _require_local_llama_url()
        response = requests.get(f"{LLAMA_BASE_URL}/models", timeout=3)
        response.raise_for_status()
        data = response.json().get("data") or []
        first_id = data[0].get("id") if data and isinstance(data[0], dict) else None
        if first_id and not LLAMA_MODEL_ID:
            with _model_lock:
                _cached_model_id = str(first_id)
        return {
            "ok": True,
            "url": LLAMA_BASE_URL,
            "model": LLAMA_MODEL_ID or first_id,
        }
    except Exception as exc:
        return {"ok": False, "url": LLAMA_BASE_URL, "error": str(exc)}


def _watchdog_start() -> None:
    global _observer
    if ingest.VAULT_DIR == Path.home().resolve():
        ingest.log("info", "Scanning the user folder at startup; use Refresh vault index to find later changes.")
        return
    ingest.VAULT_DIR.mkdir(parents=True, exist_ok=True)

    class Handler(FileSystemEventHandler):
        def _queue_index(self, raw_path: str) -> None:
            path = Path(raw_path)
            if path.suffix.lower() in ingest.SUPPORTED_EXTENSIONS:
                threading.Thread(target=ingest.index_file, args=(path,), daemon=True).start()

        def on_created(self, event: Any) -> None:
            if not event.is_directory:
                self._queue_index(event.src_path)

        def on_modified(self, event: Any) -> None:
            if not event.is_directory:
                self._queue_index(event.src_path)

        def on_moved(self, event: Any) -> None:
            if not event.is_directory:
                self._queue_index(event.dest_path)

    _observer = Observer()
    _observer.schedule(Handler(), str(ingest.VAULT_DIR), recursive=True)
    _observer.start()
    ingest.log("info", "Watchdog active on %s", ingest.VAULT_DIR)


def _watchdog_stop() -> None:
    if _observer:
        _observer.stop()
        _observer.join(timeout=5)


def _run_scan() -> None:
    try:
        ingest.reindex_all(force=False)
    finally:
        _scan_finished.set()
        _reindex_lock.release()


def _start_scan() -> bool:
    if not _reindex_lock.acquire(blocking=False):
        return False
    _scan_finished.clear()
    threading.Thread(target=_run_scan, daemon=True).start()
    return True


@asynccontextmanager
async def lifespan(_: FastAPI):
    _watchdog_start()
    threading.Thread(target=ingest.warmup_embeddings, daemon=True).start()
    _start_scan()
    yield
    _watchdog_stop()


app = FastAPI(title="Librarian — Offline Vault Assistant", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.get("/")
def root() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    llama = _llama_health()
    try:
        count = ingest._get_collection().count()
    except Exception as exc:
        count = 0
        ingest.log("error", "Chroma health check failed: %s", exc)
    return {
        "ok": llama["ok"],
        "offline": True,
        "llama": llama,
        "embedding": ingest.embedding_status(),
        "vector_chunks": count,
        "threshold": SIMILARITY_THRESHOLD,
        "scan_root": str(ingest.VAULT_DIR),
        "supported_extensions": sorted(ingest.SUPPORTED_EXTENSIONS),
        "scan_complete": _scan_finished.is_set(),
        "indexed_documents": len(ingest.list_files()),
    }


@app.get("/api/files")
def files() -> dict[str, Any]:
    return {
        "files": ingest.list_files(),
        "scan_complete": _scan_finished.is_set(),
        "scan_root": str(ingest.VAULT_DIR),
    }


@app.get("/api/logs")
def logs(limit: int = 100) -> dict[str, Any]:
    return {"logs": ingest.get_logs(max(1, min(limit, 500)))}


@app.post("/api/reindex")
def reindex() -> dict[str, Any]:
    if not _start_scan():
        return {"started": False, "message": "Re-index already running."}
    return {"started": True, "message": f"Scanning {ingest.VAULT_DIR} for supported documents."}


@app.post("/api/clear")
def clear() -> dict[str, Any]:
    ingest.clear_cache()
    return {"cleared": True, "reindexing": False, "scan_root": str(ingest.VAULT_DIR)}


@app.post("/api/ask")
def ask(payload: AskRequest) -> dict[str, Any]:
    started = time.perf_counter()
    if payload.filename and payload.filename not in {file["filename"] for file in ingest.list_files()}:
        raise HTTPException(
            status_code=404,
            detail="Selected document is not in the current index. Refresh the vault and try again.",
        )
    ingest.set_query_generation_active(True)
    try:
        try:
            result = ingest.query(
                payload.question,
                limit=RETRIEVAL_LIMIT,
                filename=payload.filename,
            )
        except Exception as exc:
            ingest.log("error", "Search failed (%s): %s", type(exc).__name__, exc)
            raise HTTPException(
                status_code=503,
                detail=f"Local index query failed ({type(exc).__name__}): {exc}",
            ) from exc
    finally:
        ingest.set_query_generation_active(False)

    distances = (result.get("distances") or [[]])[0]
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    scores = [max(0.0, min(1.0, 1.0 - float(distance))) for distance in distances]
    best_score = max(scores, default=0.0)
    sources = [
        {
            "filename": meta.get("filename", "unknown"),
            "page": meta.get("page", 1),
            "score": round(score, 4),
            "text": doc,
        }
        for score, meta, doc in zip(scores, metadatas, documents)
    ]
    latency = round((time.perf_counter() - started) * 1000, 1)

    if best_score < SIMILARITY_THRESHOLD or not sources:
        return {
            "answer": "Not found in your local vault.",
            "refused": True,
            "best_score": round(best_score, 4),
            "latency_ms": latency,
            "sources": sources,
        }

    context = "\n\n".join(f"[{s['filename']} • p.{s['page']}]\n{s['text']}" for s in sources)
    system = (
        "You are Librarian, a helpful document assistant. Use only CONTEXT; never guess. "
        "If it does not support an answer, say exactly: Not found in your local vault. "
        "Answer directly in plain, easy-to-understand language in 1–2 short sentences, about 35 words. "
        "Use bullets only for multiple items, and briefly explain necessary technical terms. "
        "Cite every factual claim with the exact source label [filename • p.N]. "
        "Do not invent sources or page numbers."
    )
    body = {
        "model": "",
        "temperature": 0.1,
        "max_tokens": MAX_ANSWER_TOKENS,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"CONTEXT:\n{context}\n\nQUESTION:\n{payload.question}"},
        ],
    }
    try:
        body["model"] = _model_id()
        ingest.set_query_generation_active(True)
        try:
            response = requests.post(
                f"{LLAMA_BASE_URL}/chat/completions",
                json=body,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            answer = response.json()["choices"][0]["message"]["content"].strip()
        finally:
            ingest.set_query_generation_active(False)
    except Exception as exc:
        ingest.log("error", "Local SLM request failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Local SLM is unavailable. Start llama.cpp/llama.app at port 9931.",
        ) from exc

    normalized_answer = " ".join(answer.lower().replace(".", " ").split())
    refused = (
        "not found in your local vault" in normalized_answer
        or "not found in the local vault" in normalized_answer
    )
    if not refused and not any(
        f"[{source['filename']} • p.{source['page']}]" in answer for source in sources
    ):
        source = sources[0]
        answer = f"{answer.rstrip()} [{source['filename']} • p.{source['page']}]"
    final_latency = round((time.perf_counter() - started) * 1000, 1)
    return {
        "answer": answer,
        "refused": refused,
        "best_score": round(best_score, 4),
        "latency_ms": final_latency,
        "sources": sources,
    }
