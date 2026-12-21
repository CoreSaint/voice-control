# Optional: package the Polish GUI into a standalone Windows .exe (no terminal window)
# Run on Windows after `uv sync --extra stt`:
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows-exe.ps1

$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectDir

uv pip install pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Failed to install pyinstaller" }

uv run pyinstaller `
    --name VoicePresenter `
    --onedir `
    --windowed `
    --collect-all faster_whisper `
    --collect-all ctranslate2 `
    --collect-all sounddevice `
    --collect-all _sounddevice_data `
    --collect-all onnxruntime `
    --hidden-import voice_presenter.adapters.windows `
    --hidden-import win32gui `
    --hidden-import win32process `
    --hidden-import win32con `
    --hidden-import win32com.client `
    --hidden-import pythoncom `
    --hidden-import pycaw `
    --hidden-import comtypes `
    src/voice_presenter/gui.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$cfgText = [System.IO.File]::ReadAllText((Join-Path $ProjectDir "config.example.toml"), $Utf8NoBom)
$cfgText = $cfgText.Replace('mode = "prefix"', 'mode = "presentation"')
[System.IO.File]::WriteAllText((Join-Path $ProjectDir "dist\VoicePresenter\config.toml"), $cfgText, $Utf8NoBom)

Write-Host "`nBuilt standalone GUI app in dist\VoicePresenter\VoicePresenter.exe" -ForegroundColor Green
