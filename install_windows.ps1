[CmdletBinding()]
param(
    [switch]$DownloadModel,
    [ValidateSet("Q4_0", "Q4_K_M", "Q8_0")]
    [string]$ModelQuant = "Q4_K_M",
    [switch]$SkipDependencyInstall
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

function Write-Step([string]$Message) {
    Write-Host "`n==> $Message" -ForegroundColor Cyan
}

function Fail([string]$Message) {
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

Write-Host "Librarian Windows Installer" -ForegroundColor Red
Write-Host "Project: $ProjectRoot"

Write-Step "Checking Python 3"
$py = Get-Command py -ErrorAction SilentlyContinue
$python = Get-Command python -ErrorAction SilentlyContinue
if ($py) {
    & py -3 --version
    if ($LASTEXITCODE -ne 0) { Fail "Python 3 was not found. Install Python 3.11 or newer from https://www.python.org/downloads/windows/ and enable 'Add Python to PATH'." }
    $pythonLauncher = "py"
    $pythonLauncherArgs = @("-3")
} elseif ($python) {
    & python --version
    if ($LASTEXITCODE -ne 0) { Fail "The python command failed." }
    $pythonLauncher = "python"
    $pythonLauncherArgs = @()
} else {
    Fail "Python 3 is not installed. Install Python 3.11 or newer from https://www.python.org/downloads/windows/ and enable 'Add Python to PATH'."
}

$venv = Join-Path $ProjectRoot ".venv"
$venvPython = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Step "Creating the virtual environment"
    & $pythonLauncher @pythonLauncherArgs -m venv $venv
    if ($LASTEXITCODE -ne 0) { Fail "Could not create .venv." }
} else {
    Write-Host "Virtual environment already exists: $venv" -ForegroundColor DarkGray
}

if (-not $SkipDependencyInstall) {
    Write-Step "Installing pinned Python dependencies"
    & $venvPython -m pip install --upgrade pip
    & $venvPython -m pip install -r (Join-Path $ProjectRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) { Fail "Dependency installation failed." }
} else {
    Write-Host "Skipping dependency installation because -SkipDependencyInstall was supplied." -ForegroundColor Yellow
}

Write-Step "Creating Librarian folders"
New-Item -ItemType Directory -Force (Join-Path $ProjectRoot "vault_docs") | Out-Null
New-Item -ItemType Directory -Force (Join-Path $ProjectRoot "models") | Out-Null

if ($DownloadModel) {
    Write-Step "Installing Hugging Face download helper"
    & $venvPython -m pip install --upgrade huggingface_hub
    if ($LASTEXITCODE -ne 0) { Fail "Could not install huggingface_hub." }

    $hfExe = Join-Path $venv "Scripts\hf.exe"
    if (-not (Test-Path $hfExe)) { Fail "The hf command was not created in .venv\Scripts." }

    $modelFile = "LFM3-Omni-2B-$ModelQuant.gguf"
    Write-Step "Downloading $modelFile (the Q4_K_M file is approximately 1.1 GB)"
    & $hfExe download "LiquidAI/LFM3-Omni-2B-GGUF" $modelFile --local-dir (Join-Path $ProjectRoot "models")
    if ($LASTEXITCODE -ne 0) { Fail "The model download failed. Re-run with internet access or download the GGUF manually into .\models." }
} else {
    Write-Host "Skipping LFM/Omini model download. Use -DownloadModel to download LFM3-Omni-2B-$ModelQuant.gguf." -ForegroundColor Yellow
}

Write-Step "Running syntax verification"
& $venvPython -m py_compile (Join-Path $ProjectRoot "ingest.py") (Join-Path $ProjectRoot "main.py") (Join-Path $ProjectRoot "test_pipeline.py")
if ($LASTEXITCODE -ne 0) { Fail "Python syntax verification failed." }

Write-Step "Installation complete"
Write-Host "Next steps:" -ForegroundColor Green
Write-Host "  1. Start llama.cpp on localhost:9931 using LLAMA_CPP_SETUP.md."
Write-Host "  2. Put PDF, DOCX, TXT, MD, or CSV files in .\vault_docs."
Write-Host "  3. Run .\start_librarian_windows.bat"
Write-Host "  4. Open http://127.0.0.1:8000"
Write-Host ""
Write-Host "Optional model download command:" -ForegroundColor DarkGray
Write-Host "  .\install_windows.ps1 -DownloadModel -ModelQuant Q4_K_M" -ForegroundColor DarkGray
