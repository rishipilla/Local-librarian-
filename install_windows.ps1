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
    Set-Content -LiteralPath (Join-Path $ProjectRoot "models\llama-model.txt") -Value $modelFile -NoNewline -Encoding Ascii

    $llamaVersion = "b13731"
    $llamaArchiveName = "llama-$llamaVersion-bin-win-cpu-x64.zip"
    $llamaArchive = Join-Path $ProjectRoot "models\$llamaArchiveName"
    $llamaDirectory = Join-Path $ProjectRoot "models\llama.cpp"
    $llamaServer = Join-Path $llamaDirectory "llama-server.exe"
    if (-not (Test-Path $llamaServer)) {
        Write-Step "Downloading official llama.cpp $llamaVersion Windows CPU build"
        Invoke-WebRequest `
            -Uri "https://github.com/ggml-org/llama.cpp/releases/download/$llamaVersion/$llamaArchiveName" `
            -OutFile $llamaArchive
        $archiveHash = (Get-FileHash -LiteralPath $llamaArchive -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($archiveHash -ne "39f6c4a3ef813a31f9fab7a39aeead035d79f6e988ec7e0de18d0be23fe82d70") {
            Remove-Item -LiteralPath $llamaArchive -Force
            Fail "The llama.cpp archive checksum did not match the official release."
        }
        Expand-Archive -LiteralPath $llamaArchive -DestinationPath $llamaDirectory -Force
        Remove-Item -LiteralPath $llamaArchive -Force
        if (-not (Test-Path $llamaServer)) { Fail "The llama.cpp archive did not contain llama-server.exe." }
    } else {
        Write-Host "llama.cpp CPU server already exists: $llamaServer" -ForegroundColor DarkGray
    }
} else {
    Write-Host "Skipping LFM/Omini model download. Use -DownloadModel to download LFM3-Omni-2B-$ModelQuant.gguf." -ForegroundColor Yellow
}

Write-Step "Running syntax verification"
& $venvPython -m py_compile (Join-Path $ProjectRoot "ingest.py") (Join-Path $ProjectRoot "main.py") (Join-Path $ProjectRoot "test_pipeline.py")
if ($LASTEXITCODE -ne 0) { Fail "Python syntax verification failed." }

Write-Step "Installation complete"
Write-Host "Next steps:" -ForegroundColor Green
if ($DownloadModel) {
    Write-Host "  1. Run .\start_llama_windows.bat and leave its window open."
} else {
    Write-Host "  1. Start your local llama.cpp server on localhost:9931 using LLAMA_CPP_SETUP.md."
    Write-Host "     Or run .\install_windows.ps1 -DownloadModel to download the local model and CPU server."
}
Write-Host "  2. Run .\start_librarian_windows.bat and open http://127.0.0.1:8000"
Write-Host "  3. Librarian scans supported documents in your user folder at startup."
Write-Host "  4. Select an indexed document in the UI to ask about that file only."
Write-Host ""
Write-Host "Optional model download command:" -ForegroundColor DarkGray
Write-Host "  .\install_windows.ps1 -DownloadModel -ModelQuant Q4_K_M" -ForegroundColor DarkGray
