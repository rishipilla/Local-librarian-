# Librarian

Librarian is a 100% local RAG document assistant for a college expo. It watches `./vault_docs`, stores persistent vectors in `./chroma_db`, uses FastEmbed locally, and calls an OpenAI-compatible llama.cpp/llama.app server at `http://localhost:9931/v1`.

## Run locally

### Windows one-click setup

Copy the project folder to `C:\Users\durga\librarian`, then double-click `install_windows.bat`. It creates `.venv`, installs the pinned dependencies, creates `vault_docs` and `models`, and runs Python syntax checks.

To also download the approximately 1.1 GB LFM3-Omni-2B Q4_K_M GGUF model while online, open PowerShell in the project folder and run:

```powershell
.\install_windows.ps1 -DownloadModel -ModelQuant Q4_K_M
```

After installation, double-click `start_librarian_windows.bat` and open `http://127.0.0.1:8000`. The llama.cpp server remains a separate local process; configure it using [LLAMA_CPP_SETUP.md](LLAMA_CPP_SETUP.md).

From this directory:

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p vault_docs
python -m uvicorn main:app --reload --port 8000
```

Open `http://127.0.0.1:8000`.

For the local LFM/Omini model, start llama.cpp/llama.app separately with its OpenAI-compatible server on port 9931. See [LLAMA_CPP_SETUP.md](LLAMA_CPP_SETUP.md) for the current LFM3-Omni-2B GGUF download and Windows llama.cpp commands. Set the model explicitly when desired:

```bash
# PowerShell
$env:LLAMA_MODEL_ID="your-local-loaded-model-id"
python -m uvicorn main:app --reload --port 8000

# cmd.exe
set LLAMA_MODEL_ID=your-local-loaded-model-id
python -m uvicorn main:app --reload --port 8000
```

If `LLAMA_MODEL_ID` is unset, Librarian calls `GET http://localhost:9931/v1/models` and automatically uses the first loaded model. No cloud API key is used by the application. `FASTEMBED_MODEL` can override the local embedding model name; the first run may need internet once to cache it, after which the cache can be used offline. If the cache is unavailable, Librarian logs the problem and uses an emergency deterministic vector fallback instead of crashing.

## Test the ingestion and similarity pipeline

Run the self-contained smoke test with sample Markdown, TXT, CSV, DOCX, empty PDF, and corrupt PDF fixtures. It uses a temporary vault and temporary Chroma directory, so it does not modify your real `vault_docs` or `chroma_db`:

```bash
python test_pipeline.py
```

Use `python test_pipeline.py --strict` to require the expected handbook result to clear the similarity threshold, or `python test_pipeline.py --keep-temp` to inspect the generated temporary files.

## Airplane Mode 60-second expo test

1. Before airplane mode, install dependencies, start the local LFM/Omini model server on `localhost:9931`, run Librarian once to cache FastEmbed, and place a few PDF/DOCX/TXT/MD/CSV files in `vault_docs`.
2. Confirm `http://localhost:9931/v1/models` returns a loaded model and `http://127.0.0.1:8000/api/health` reports the local service.
3. Turn on Airplane Mode and disable Wi-Fi/Ethernet.
4. Open `http://127.0.0.1:8000`, click **Health check**, confirm the red **OFFLINE — Localhost:9931** badge, and ask a question whose answer is in a document.
5. Click a citation badge to show the proof chunk on the right. Ask an unrelated question and confirm the exact refusal: `Not found in your local vault.`
6. Copy a document into `vault_docs`, click **Re-index vault**, and confirm the file/chunk count and live ingestion logs update without internet.

## API

- `GET /api/health` — local SLM, embedding, and vector status.
- `GET /api/files` — indexed files and chunk counts.
- `GET /api/logs` — ring-buffer ingestion logs.
- `POST /api/reindex` — manual hash-aware re-index.
- `POST /api/clear` — clear the persistent Chroma collection and manifest.
- `POST /api/ask` with `{ "question": "..." }` — grounded answer, refusal flag, score, latency, and source proof.
