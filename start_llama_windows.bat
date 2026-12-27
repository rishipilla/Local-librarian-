@echo off
setlocal
cd /d "%~dp0"

set "LLAMA_SERVER=%~dp0models\llama.cpp\llama-server.exe"
set "LLAMA_MODEL_FILE=LFM3-Omni-2B-Q4_K_M.gguf"
if exist "%~dp0models\llama-model.txt" set /p "LLAMA_MODEL_FILE="<"%~dp0models\llama-model.txt"
set "LLAMA_MODEL=%~dp0models\%LLAMA_MODEL_FILE%"

if not exist "%LLAMA_SERVER%" (
  echo llama.cpp CPU server is missing.
  echo Run install_windows.ps1 -DownloadModel first, or see LLAMA_CPP_SETUP.md.
  pause
  exit /b 1
)

if not exist "%LLAMA_MODEL%" (
  echo LFM3-Omni model is missing.
  echo Run install_windows.ps1 -DownloadModel first, or see LLAMA_CPP_SETUP.md.
  pause
  exit /b 1
)

echo Starting the local model API at http://127.0.0.1:9931
echo Keep this window open while using Librarian.
"%LLAMA_SERVER%" -m "%LLAMA_MODEL%" --host 127.0.0.1 --port 9931 -c 4096 -np 1 --reasoning off --temp 0
if errorlevel 1 (
  echo.
  echo The local model server exited with an error.
  pause
)
