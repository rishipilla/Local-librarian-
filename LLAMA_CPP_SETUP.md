# Local LFM/Omini GGUF with llama.cpp

Librarian talks to a local llama.cpp server through the OpenAI-compatible API at `http://localhost:9931/v1`. For the current LFM Omni GGUF, use LiquidAI's **LFM3-Omni-2B-GGUF** with llama.cpp **v0.8.0 (b11960) or newer**.

Official references:

- [Liquid AI llama.cpp guide](https://docs.liquid.ai/deployment/on-device/llama-cpp)
- [LFM3-Omni-2B-GGUF model card](https://huggingface.co/LiquidAI/LFM3-Omni-2B-GGUF)
- [llama.cpp server API](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)

## Recommended Windows setup

The project installer can download a supported GGUF and the checksum-verified llama.cpp CPU server:

```powershell
.\install_windows.ps1 -DownloadModel -ModelQuant Q4_K_M
.\start_llama_windows.bat
```

Leave the model-server window running, then start Librarian with `start_librarian_windows.bat`. The installer records the selected quantization locally so the launcher starts the matching model. These downloads are only needed during setup; inference runs on localhost.

## 1. Download the GGUF locally

From PowerShell in the Librarian project folder:

```powershell
python -m pip install --upgrade huggingface_hub
New-Item -ItemType Directory -Force .\models | Out-Null

hf download LiquidAI/LFM3-Omni-2B-GGUF `
  LFM3-Omni-2B-Q4_K_M.gguf `
  --local-dir .\models
```

For text-only RAG, the main GGUF is enough. If you also want the model's vision/audio projector available locally, download it too:

```powershell
hf download LiquidAI/LFM3-Omni-2B-GGUF `
  mmproj-LFM3-Omni-2B-Q8_0.gguf `
  --local-dir .\models
```

The Q4_K_M file is about 1.1 GB. Substitute your own filename if you already have a different LFM/Omini GGUF.

## 2. Start llama.cpp on port 9931

Use the project-local model path and run the llama.cpp server:

```powershell
$model = (Resolve-Path .\models\LFM3-Omni-2B-Q4_K_M.gguf).Path
.\llama.exe serve `
  -m $model `
  --host 127.0.0.1 `
  --port 9931 `
  -c 4096 `
  --reasoning off `
  --temp 0
```

If your build uses the older `llama-server.exe` entry point, the equivalent command is:

```powershell
$model = (Resolve-Path .\models\LFM3-Omni-2B-Q4_K_M.gguf).Path
.\llama-server.exe `
  -m $model `
  --host 127.0.0.1 `
  --port 9931 `
  -c 4096 `
  --reasoning off `
  --temp 0
```

Add `-ngl 99` if your GPU is available and you want GPU offload. For a CPU-only demo, omit it. If you want multimodal input, add `--mmproj` with the path to `mmproj-LFM3-Omni-2B-Q8_0.gguf`; Librarian's document RAG only needs text generation.

## 3. Verify the local API

```powershell
curl.exe http://127.0.0.1:9931/v1/models
```

Or in PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:9931/v1/models | ConvertTo-Json -Depth 5
```

The response should contain a `data` array with the loaded model. Copy the exact `id` if you want to pin it.

## 4. Point Librarian at the model

```powershell
$env:LLAMA_BASE_URL = "http://localhost:9931/v1"
$env:LLAMA_MODEL_ID = "LFM3-Omni-2B-Q4_K_M.gguf"
$env:SIMILARITY_THRESHOLD = "0.35"

python -m uvicorn main:app --reload --port 8000
```

`LLAMA_MODEL_ID` is optional. If it is unset or empty, Librarian calls `GET /v1/models` and uses the first loaded model automatically. Set it only when you want to pin a specific model ID. The `LLAMA_BASE_URL` default is already `http://localhost:9931/v1`.

## 5. Offline test

1. Confirm the model answers once while online.
2. Turn on Airplane Mode and disable Wi-Fi/Ethernet.
3. Open `http://127.0.0.1:8000`.
4. Click **Check status**. The UI should continue to show **Local model ready** while llama.cpp is running locally.
5. Ask a question answerable by an indexed document under the configured scan root, then click the citation to inspect the proof chunk.

## Troubleshooting

- **Connection refused:** llama.cpp is not running, or it is on a different port. Confirm `http://127.0.0.1:9931/v1/models` first.
- **No model in `/v1/models`:** the model may still be loading. Wait for llama.cpp to finish loading, then retry.
- **Unknown model or bad request:** copy the exact `id` from `/v1/models` into `LLAMA_MODEL_ID`.
- **LFM3 fails to load:** update llama.cpp to v0.8.0 (b11960) or newer.
- **Slow first answer:** the model is still loading or warming up. Keep the llama.cpp window open for the expo demo.
