from __future__ import annotations

import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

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


LLAMA_BASE_URL = _env_text("LLAMA_BASE_URL", "http://localhost:9931/v1").rstrip("/")
LLAMA_MODEL_ID = _env_text("LLAMA_MODEL_ID", "").strip()
SIMILARITY_THRESHOLD = _env_float("SIMILARITY_THRESHOLD", 0.35)
REQUEST_TIMEOUT = _env_float("LLAMA_TIMEOUT_SECONDS", 120.0)

_observer: Observer | None = None
_reindex_lock = threading.Lock()


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


def _model_id() -> str:
    if LLAMA_MODEL_ID:
        return LLAMA_MODEL_ID
    response = requests.get(f"{LLAMA_BASE_URL}/models", timeout=5)
    response.raise_for_status()
    models = response.json().get("data") or []
    if not models or not isinstance(models[0], dict):
        raise RuntimeError("No model is loaded at the local llama server.")
    model_id = models[0].get("id") or models[0].get("model")
    if not model_id:
        raise RuntimeError("Loaded model has no id.")
    return str(model_id)


def _llama_health() -> dict[str, Any]:
    try:
        response = requests.get(f"{LLAMA_BASE_URL}/models", timeout=3)
        response.raise_for_status()
        data = response.json().get("data") or []
        first_id = data[0].get("id") if data and isinstance(data[0], dict) else None
        return {
            "ok": True,
            "url": LLAMA_BASE_URL,
            "model": LLAMA_MODEL_ID or first_id,
        }
    except Exception as exc:
        return {"ok": False, "url": LLAMA_BASE_URL, "error": str(exc)}


def _watchdog_start() -> None:
    global _observer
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    _watchdog_start()
    threading.Thread(target=ingest.reindex_all, kwargs={"force": False}, daemon=True).start()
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
    }


@app.get("/api/files")
def files() -> dict[str, Any]:
    return {"files": ingest.list_files()}


@app.get("/api/logs")
def logs(limit: int = 100) -> dict[str, Any]:
    return {"logs": ingest.get_logs(max(1, min(limit, 500)))}


@app.post("/api/reindex")
def reindex() -> dict[str, Any]:
    if not _reindex_lock.acquire(blocking=False):
        return {"started": False, "message": "Re-index already running."}

    def work() -> None:
        try:
            ingest.reindex_all(force=False)
        finally:
            _reindex_lock.release()

    threading.Thread(target=work, daemon=True).start()
    return {"started": True, "message": "Re-index started."}


@app.post("/api/clear")
def clear() -> dict[str, Any]:
    ingest.clear_cache()
    threading.Thread(target=ingest.reindex_all, kwargs={"force": True}, daemon=True).start()
    return {"cleared": True, "reindexing": True}


@app.post("/api/ask")
def ask(payload: AskRequest) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        result = ingest.query(payload.question)
    except Exception as exc:
        ingest.log("error", "Search failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Local index is unavailable. Check the ingestion logs.",
        ) from exc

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
        "You are Librarian, a strictly grounded local document assistant. Answer only from CONTEXT. "
        "If the answer is not directly supported, say exactly: Not found in your local vault. "
        "Every factual claim must include an inline citation in the exact format [filename • p.N]. "
        "Do not invent sources, page numbers, or facts. Keep the answer concise."
    )
    body = {
        "model": _model_id(),
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"CONTEXT:\n{context}\n\nQUESTION:\n{payload.question}"},
        ],
    }
    try:
        response = requests.post(
            f"{LLAMA_BASE_URL}/chat/completions",
            json=body,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"].strip()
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
    final_latency = round((time.perf_counter() - started) * 1000, 1)
    return {
        "answer": answer,
        "refused": refused,
        "best_score": round(best_score, 4),
        "latency_ms": final_latency,
        "sources": sources,
    }