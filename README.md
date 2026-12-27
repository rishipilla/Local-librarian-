# Librarian

Librarian is a local RAG document assistant. By default it scans readable document files in your Windows user folder, stores local vectors in `./chroma_db`, uses FastEmbed locally, and calls an OpenAI-compatible llama.cpp/llama.app server at `http://localhost:9931/v1`. Your source files are not changed or uploaded by Librarian; non-loopback model-server URLs are rejected so document context cannot be sent to a remote host.

See [CHANGE_SUMMARY.md](CHANGE_SUMMARY.md) for a detailed overview of the project changes and the purpose of each major feature.

The scanner supports text-based PDF, DOCX, PPTX, XLSX, TXT, Markdown, CSV, HTML, JSON, YAML, XML, RTF, and common source/config formats. It does not index arbitrary binary files, legacy `.doc`/`.xls`/`.ppt`, or image-only/scanned PDF pages (OCR is not included). Files larger than 25 MB are skipped. Hidden folders, Windows `AppData`, cache/dependency folders, reparse points (including symlinks/junctions), and the local `chroma_db` are excluded. Office archive extraction is limited to 100 MB expanded size.

The initial scan starts in the background when the app launches. Use **Refresh vault index** to find files added or changed since that scan. The whole user folder is not watched continuously because doing so would create unnecessary watchers on many folders. Search the file list and select a document to ask questions using only that file; clear the selection to ask across all indexed documents. The local index can be cleared without deleting source files.

To scan a different folder instead, set `LIBRARIAN_SCAN_ROOT` before starting the app. The older `VAULT_DIR` setting is still accepted as a fallback:

```powershell
$env:LIBRARIAN_SCAN_ROOT = "$env:USERPROFILE\Documents"
python -m uvicorn main:app --reload --port 8000
```

## Run locally

### Windows one-click setup

Copy the project folder to `C:\Users\durga\librarian`, then double-click `install_windows.bat`. It creates `.venv`, installs the pinned dependencies, creates `models`, and runs Python syntax checks.

To also download the approximately 1.1 GB LFM3-Omni-2B Q4_K_M GGUF model and the checksum-verified llama.cpp CPU server while online, open PowerShell in the project folder and run:

```powershell
.\install_windows.ps1 -DownloadModel -ModelQuant Q4_K_M
```

After installation, start `start_llama_windows.bat` and leave it running, then double-click `start_librarian_windows.bat` and open `http://127.0.0.1:8000`. The model is downloaded only during setup and inference runs locally. The app health badge reports if the model server is unavailable.

From this directory:

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload --port 8000
```

Open `http://127.0.0.1:8000`.

For an existing local LFM/Omini server, expose its OpenAI-compatible API on port 9931. See [LLAMA_CPP_SETUP.md](LLAMA_CPP_SETUP.md) for manual setup. Set the model explicitly when desired:

```bash
# PowerShell
$env:LLAMA_MODEL_ID="your-local-loaded-model-id"
python -m uvicorn main:app --reload --port 8000

# cmd.exe
set LLAMA_MODEL_ID=your-local-loaded-model-id
python -m uvicorn main:app --reload --port 8000
```

If `LLAMA_MODEL_ID` is unset, Librarian calls `GET http://localhost:9931/v1/models` and automatically uses the first loaded model. No cloud API key is used by the application. `FASTEMBED_MODEL` can override the local embedding model name; the first run may need internet once to cache it, after which the cache can be used offline. If the cache is unavailable, Librarian logs the problem and uses an emergency deterministic vector fallback instead of crashing.

The app starts warming the local embedding model in the background during startup, moving initialization out of the first-query path when warmup finishes first. Background indexing uses small embedding batches, yields to query embeddings, and pauses while the local model generates an answer. The model download/cache still needs to be available for a full semantic embedding; if it is missing, the documented deterministic fallback is used. For shorter local-model response times, `RAG_TOP_K` sets how many evidence chunks are retrieved (default `3`, maximum `10`) and `LLAMA_MAX_TOKENS` caps answer generation (default `80`, range `32`–`2048`). Answers default to 1–2 short, plain-language sentences with source citations. If the model omits a citation, Librarian adds the top retrieved source label. If `LLAMA_MODEL_ID` is not set, the discovered model ID is cached until the app restarts.

The vault sidebar supports filtering indexed files, selecting a single file as the question scope, and switching between list and grid layouts. The interface adapts to narrow screens and honors the operating system's reduced-motion preference. Its file cards show readable, indexed documents rather than every item in File Explorer; unknown/binary formats are intentionally skipped.

## Test the ingestion and similarity pipeline

Run the self-contained smoke test with sample Markdown, TXT, CSV, DOCX, empty PDF, and corrupt PDF fixtures. It uses a temporary scan root and temporary Chroma directory, so it does not modify your user folder or real `chroma_db`:

```bash
python test_pipeline.py
```

Use `python test_pipeline.py --strict` to require the expected handbook result to clear the similarity threshold, or `python test_pipeline.py --keep-temp` to inspect the generated temporary files.

Run the API behavior tests with Python's standard-library test runner:

```bash
python -m unittest test_app.py
```

## Airplane Mode 60-second expo test

1. Before airplane mode, install dependencies, start the local LFM/Omini model server on `localhost:9931`, and run Librarian once to cache FastEmbed.
2. Confirm `http://localhost:9931/v1/models` returns a loaded model and `http://127.0.0.1:8000/api/health` reports the local service.
3. Turn on Airplane Mode and disable Wi-Fi/Ethernet.
4. Open `http://127.0.0.1:8000`, click **Check status**, confirm **Local model ready**, and ask a question whose answer is in a document.
5. Click a citation badge to show the proof chunk on the right. Ask an unrelated question and confirm the exact refusal: `Not found in your local vault.`
6. Add or change a supported document under your selected scan folder, click **Refresh vault index**, and confirm the file/chunk count and live ingestion logs update without internet.

## API

- `GET /api/health` — local SLM, embedding, vector, scan-root, and supported-format status.
- `GET /api/files` — indexed files and chunk counts.
- `GET /api/logs` — ring-buffer ingestion logs.
- `POST /api/reindex` — manual hash-aware re-index.
- `POST /api/clear` — clear the persistent Chroma collection and manifest.
- `POST /api/ask` with `{ "question": "...", "filename": "optional/relative/path.md" }` — grounded answer, refusal flag, score, latency, and source proof. Omit `filename` to search all indexed files.
