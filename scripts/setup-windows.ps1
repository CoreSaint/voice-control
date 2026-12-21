# Windows native setup script for Voice Presenter
# Run in PowerShell on the target Windows presentation machine:
#   powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1

$ErrorActionPreference = "Stop"

Write-Host "=== Voice Presenter — Windows Setup ===" -ForegroundColor Cyan

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..." -ForegroundColor Yellow
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Syncing Python environment + faster-whisper STT..." -ForegroundColor Cyan
uv sync --extra stt

if (-not (Test-Path "config.toml")) {
    Copy-Item "config.example.toml" "config.toml"
    Write-Host "Created config.toml from config.example.toml" -ForegroundColor Green
}

if (Get-Command ollama -ErrorAction SilentlyContinue) {
    Write-Host "Ollama detected. Pulling recommended Polish-capable router model (gemma4:e4b)..." -ForegroundColor Cyan
    ollama pull gemma4:e4b
} else {
    Write-Host "Ollama not found. Install from https://ollama.com/download/windows (or point config.toml at llama-server / LM Studio)." -ForegroundColor Yellow
}

Write-Host "`nRunning diagnostics..." -ForegroundColor Cyan
uv run voice-presenter doctor
Write-Host "`nReady! Test with: uv run voice-presenter test-command 'nastepny slajd'" -ForegroundColor Green
