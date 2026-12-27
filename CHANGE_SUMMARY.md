# Librarian project change summary

## Goal

These changes turn Librarian into a more complete local document assistant: it can build a searchable index from readable files in a user's home folder, answer questions about the whole library or one selected document, and make the local-first workflow easier to operate. The interface and setup instructions were updated alongside the indexing and query behavior so the features work as one flow.

## What changed and why

### Local document discovery and indexing

- The default scan root is the current user's home directory. `LIBRARIAN_SCAN_ROOT` can select a different root; the older `VAULT_DIR` setting remains a fallback. This makes the starting library useful without requiring users to copy documents into a special folder.
- Scanning is limited to supported, readable text/document formats, including PDF, DOCX, PPTX, XLSX, TXT, Markdown, CSV, HTML, JSON, YAML, XML, RTF, and common source/config files. Arbitrary binary files, legacy Office formats, and image-only PDFs are not text-extracted; OCR is not included.
- Hidden/system/cache/dependency directories, reparse points (including symlinks and junctions), files over 25 MB, and Office archives over the extraction limit are skipped. These safeguards avoid indexing private system areas, following links outside the chosen root, or expanding unexpectedly large files.
- Extraction was added for PowerPoint, Excel, HTML, and RTF documents in addition to the existing PDF, Word, and plain-text paths. Empty or unreadable files are logged rather than silently treated as searchable text.
- The persistent Chroma index uses a manifest and file hashes to skip unchanged documents, re-index changed documents, remove stale chunks, and report index status. Vector IDs include a path-derived key and content hash to avoid collisions between same-named files or different file revisions.
- The full home-folder scan starts in the background. **Refresh vault index** picks up later additions and changes; the app does not continuously watch the entire home folder.

### Search and selected-document questions

- The file list exposes indexed documents and their chunk counts. Selecting a file scopes retrieval to that document; clearing the selection returns to library-wide retrieval.
- Chroma applies the filename filter to the vector query. Its `count()` call remains unfiltered because the installed ChromaDB API does not support a `where` argument for `count()`; this fixes the selected-file query error that previously surfaced as “Local index is unavailable.”
- The API validates that a requested filename is currently indexed and returns a clear error if it is not.
- The answer endpoint returns retrieved source text, filenames, page numbers, similarity scores, refusal status, and elapsed time. The UI presents source citations that can be opened to inspect the supporting passage.
- If the model omits a valid source label in its answer, Librarian appends the top retrieved source citation. The model is still instructed to answer only from retrieved context and to refuse unsupported questions.

### Faster and clearer local answers

- The local embedding model is warmed in the background at startup, and the discovered llama.cpp model ID is cached to avoid repeated model-list requests.
- Indexing embeddings use batches of 16 instead of allowing a large batch to occupy the embedding path for a long time. A separate lock serializes embedding-model calls while leaving the coordination condition available, so interactive queries can register priority during an in-progress batch.
- Background indexing yields to query embedding and pauses while an answer is being generated. It resumes after the interactive operation finishes.
- Default retrieval is limited to 3 evidence chunks, and answer generation is capped at 80 tokens by default. These defaults reduce work for the local CPU model while preserving per-request overrides through `RAG_TOP_K` and `LLAMA_MAX_TOKENS`.
- The answer prompt asks for 1–2 short, plain-language sentences, briefly explains essential technical terms, and avoids unnecessary repetition. Retrieved citations remain available in the answer and source panel.
- Query logs include separate timings for vector count, query embedding, and vector search to help identify future retrieval bottlenecks.
- The Windows llama.cpp launcher uses one server slot and a 4096-token context for the single-user local app. This avoids reserving multiple concurrent slots and reduces unnecessary context allocation.

### Interface

- The previous page was replaced with a floating, animated file workspace and grounded chat layout.
- The workspace includes file filtering, list/grid layouts, per-document selection, scan/index status, model health, source citations, and visible retrieval/answer feedback.
- Layout adapts to narrower screens and respects the operating system's reduced-motion preference.
- The file browser intentionally shows indexed readable documents, not every item in File Explorer.

### Windows setup and local model operation

- The Windows installer can create the virtual environment, install pinned application dependencies, download an LFM3-Omni GGUF, and fetch a checksum-verified llama.cpp CPU build.
- The selected model filename is recorded locally so `start_llama_windows.bat` starts the matching model. The intended order is to start llama.cpp first, then Librarian.
- The model and llama.cpp binaries are setup-time downloads stored under the ignored `models/` directory. They are not source changes and should not be committed or included in the pull request.
- The app requires the model API to use localhost/loopback so scanned document context is not sent to a remote model endpoint. Once required models and dependencies are cached, inference and document search run locally.

### Diagnostics and tests

- Health, file-list, scan/re-index, and ingestion-log APIs were updated to report local model status, embedding state, indexed chunk/document counts, supported extensions, and scan progress.
- API regression tests cover selected-file validation/filtering, local model discovery and loopback enforcement, query/generation errors, citation fallback, embedding-priority behavior, scan exclusions, and document extraction.
- The ingestion smoke test exercises representative document types, indexing, unchanged-file skipping, re-indexing, similarity retrieval, and malformed/empty PDF handling using temporary directories.
- The README and llama.cpp setup guide document scanning behavior, installation, offline operation, API use, and current limitations.

## Main files touched

| File | Purpose |
|---|---|
| `main.py` | FastAPI endpoints, local model discovery/health, question validation, retrieval, generation settings, citations, and query priority |
| `ingest.py` | File scanning/extraction, Chroma indexing/querying, manifests, embedding batching/priority, and retrieval timing |
| `static/index.html` | File workspace, selected-file controls, layouts, chat, source display, and status feedback |
| `install_windows.ps1` | Windows environment setup and optional local model/server downloads |
| `start_llama_windows.bat` | Starts the installed local llama.cpp server |
| `test_app.py` | API, indexing, extraction, and embedding-priority regression tests |
| `test_pipeline.py` | Isolated end-to-end ingestion and similarity smoke test |
| `README.md` | User-facing behavior, setup, scan scope, API, tests, and offline instructions |
| `LLAMA_CPP_SETUP.md` | Manual and automated local llama.cpp setup and troubleshooting |

## Limitations to keep in mind

- The scanner indexes supported readable document formats only. It does not index every file type, extract text from legacy `.doc`/`.xls`/`.ppt`, or OCR scanned/image-only PDFs.
- A first scan of a large home folder can take time and may continue in the background while the app is usable.
- Generation speed depends on local hardware and model settings. Shorter defaults and query priority reduce unnecessary work and indexing contention, but do not guarantee a fixed response time.
- Model and embedding downloads may require internet during setup/first use. Do not expect a first-time install to work fully offline before the required files are cached.
