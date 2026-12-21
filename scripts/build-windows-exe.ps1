# Optional: package the Polish GUI into a standalone Windows .exe (no terminal window)
# Run on Windows after `uv sync --extra stt`:
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows-exe.ps1

$ErrorActionPreference = "Stop"

uv pip install pyinstaller
uv run pyinstaller `
    --name VoicePresenter `
    --onedir `
    --windowed `
    --collect-all faster_whisper `
    --collect-all ctranslate2 `
    src/voice_presenter/gui.py

Copy-Item "config.example.toml" "dist\VoicePresenter\config.toml" -Force
Write-Host "`nBuilt standalone GUI app in dist\VoicePresenter\VoicePresenter.exe" -ForegroundColor Green
