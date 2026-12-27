@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Librarian is not installed yet.
  echo Run install_windows.bat first.
  pause
  exit /b 1
)

set LLAMA_BASE_URL=http://localhost:9931/v1
if "%LLAMA_MODEL_ID%"=="" set LLAMA_MODEL_ID=
if "%SIMILARITY_THRESHOLD%"=="" set SIMILARITY_THRESHOLD=0.35

 echo Starting Librarian at http://127.0.0.1:8000
 echo Keep this window open during the expo.
 echo Press Ctrl+C to stop.
.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000
pause
