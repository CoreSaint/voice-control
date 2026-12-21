# One-click Windows native setup for Voice Presenter
# Double-click "Install Voice Presenter.bat" (or run in PowerShell):
#   powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1

$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectDir

Write-Host "=== Voice Presenter — Instalacja Windows ===" -ForegroundColor Cyan

# 1. Install uv if needed
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[1/5] Instalowanie uv..." -ForegroundColor Yellow
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
} else {
    Write-Host "[1/5] uv juz zainstalowany." -ForegroundColor Green
}

# 2. Sync Python 3.12 + faster-whisper + Windows Win32/PowerPoint/audio adapters
Write-Host "[2/5] Instalowanie Pythona 3.12 i zaleznosci (faster-whisper + Windows API)..." -ForegroundColor Cyan
uv sync --extra stt

# 3. Create config.toml defaulting to presentation mode (natural Polish slide cues + "Komputer, ...")
if (-not (Test-Path "config.toml")) {
    $cfgText = Get-Content "config.example.toml" -Raw
    $cfgText = $cfgText -replace 'mode = "prefix"', 'mode = "presentation"'
    Set-Content -Path "config.toml" -Value $cfgText -Encoding UTF8
    Write-Host "[3/5] Utworzono config.toml (tryb prezentacji, jezyk: pl, model: gemma4:e4b)." -ForegroundColor Green
} else {
    Write-Host "[3/5] Zachowano istniejacy config.toml." -ForegroundColor Green
}

# 4. Pre-download Polish Whisper model (auto: large-v3-turbo on CUDA GPU, fast small on CPU)
Write-Host "[4/5] Pobieranie polskiego modelu mowy Whisper (auto: GPU large-v3-turbo / CPU small)..." -ForegroundColor Cyan
uv run python -c "from voice_presenter.audio.stt import FasterWhisperSTT; from voice_presenter.config import STTConfig; s = FasterWhisperSTT(STTConfig(model='auto'), language='pl'); print('Whisper OK:', s.resolved_model, s.resolved_device)"

# 5. Ollama + Gemma 4 E4B check
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    Write-Host "[5/5] Wykryto Ollama. Uruchamianie i pobieranie modelu gemma4:e4b..." -ForegroundColor Cyan
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 -UseBasicParsing | Out-Null
    } catch {
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 3
    }
    ollama pull gemma4:e4b
} else {
    Write-Host "[5/5] UWAGA: Nie znaleziono Ollama." -ForegroundColor Yellow
    Write-Host "      Zainstaluj Ollama z https://ollama.com/download/windows aby wlaczyc inteligentne przelaczanie okien," -ForegroundColor Yellow
    Write-Host "      a potem uruchom ten instalator ponownie (szybkie komendy slajdow dzialaja juz teraz!)." -ForegroundColor Yellow
}

# 6. Create Desktop shortcut "Voice Presenter" (opens clean GUI with zero terminal window)
try {
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $ShortcutPath = Join-Path $Desktop "Voice Presenter.lnk"
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = Join-Path $ProjectDir ".venv\Scripts\voice-presenter-gui.exe"
    $Shortcut.WorkingDirectory = $ProjectDir
    $Shortcut.Description = "Voice Presenter - Sterowanie glosowe prezentacja"
    $Shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,168"
    $Shortcut.Save()
    Write-Host "`nUtworzono skrot na Pulpicie: $ShortcutPath" -ForegroundColor Green
} catch {
    Write-Host "`nNie udalo sie utworzyc skrotu na Pulpicie (mozesz uruchamiac 'Start Voice Presenter.bat')." -ForegroundColor Yellow
}

Write-Host "`n=== GOTOWE! ===" -ForegroundColor Green
Write-Host "Kliknij dwukrotnie ikone 'Voice Presenter' na Pulpicie (lub 'Start Voice Presenter.bat')." -ForegroundColor Green
