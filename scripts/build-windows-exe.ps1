# Optional: package Voice Presenter into a standalone Windows .exe using PyInstaller
# Run on Windows after `uv sync --extra stt`:
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows-exe.ps1

$ErrorActionPreference = "Stop"

uv pip install pyinstaller
uv run pyinstaller `
    --name voice-presenter `
    --onedir `
    --console `
    --collect-all faster_whisper `
    --collect-all ctranslate2 `
    src/voice_presenter/cli.py

Write-Host "`nBuilt standalone folder in dist\voice-presenter\voice-presenter.exe" -ForegroundColor Green
