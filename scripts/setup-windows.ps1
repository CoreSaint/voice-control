# One-click Windows native setup for Voice Presenter (PowerShell 5.1 & 7+ safe)
# Double-click "Install Voice Presenter.bat" or run:
#   powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1

$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectDir

$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)

Write-Host "=== Voice Presenter - Instalacja Windows ===" -ForegroundColor Cyan

# 1. Install uv if needed
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[1/5] Instalowanie uv..." -ForegroundColor Yellow
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "Nie udalo sie zainstalowac narzedzia uv."
    }
} else {
    Write-Host "[1/5] uv juz zainstalowany." -ForegroundColor Green
}

# 2. Sync Python 3.12 + faster-whisper + Windows Win32/PowerPoint/audio adapters
Write-Host "[2/5] Instalowanie Pythona 3.12 i zaleznosci (faster-whisper + Windows API)..." -ForegroundColor Cyan
uv sync --extra stt
if ($LASTEXITCODE -ne 0) {
    throw "uv sync --extra stt zakonczylo sie bledem (kod $LASTEXITCODE)."
}

# 3. Create config.toml as BOM-free UTF-8 (avoids PowerShell 5.1 ANSI mojibake & UTF-8 BOM crash)
$ConfigPath = Join-Path $ProjectDir "config.toml"
$ExamplePath = Join-Path $ProjectDir "config.example.toml"
if (-not (Test-Path $ConfigPath)) {
    $cfgText = [System.IO.File]::ReadAllText($ExamplePath, $Utf8NoBom)
    $cfgText = $cfgText.Replace('mode = "prefix"', 'mode = "presentation"')
    [System.IO.File]::WriteAllText($ConfigPath, $cfgText, $Utf8NoBom)
    Write-Host "[3/5] Utworzono config.toml (UTF-8 bez BOM, tryb prezentacji, model: gemma4:e4b)." -ForegroundColor Green
} else {
    Write-Host "[3/5] Zachowano istniejacy config.toml." -ForegroundColor Green
}

# 4. Pre-download Polish Whisper model (auto: large-v3-turbo on CUDA GPU, fast small on CPU)
Write-Host "[4/5] Pobieranie polskiego modelu mowy Whisper (auto: GPU large-v3-turbo / CPU small)..." -ForegroundColor Cyan
uv run python -c "from voice_presenter.audio.stt import FasterWhisperSTT; from voice_presenter.config import STTConfig; s = FasterWhisperSTT(STTConfig(model='auto'), language='pl'); print('Whisper OK:', s.resolved_model, s.resolved_device)"
if ($LASTEXITCODE -ne 0) {
    throw "Pobieranie/test modelu Whisper nie powiodlo sie (kod $LASTEXITCODE)."
}

# 5. Ollama + Gemma 4 E4B check (supports PATH and default %LOCALAPPDATA%\Programs\Ollama location)
$OllamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
$OllamaBin = if ($OllamaCmd) { $OllamaCmd.Source } else { Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe" }

if ($OllamaBin -and (Test-Path $OllamaBin)) {
    Write-Host "[5/5] Wykryto Ollama. Uruchamianie i pobieranie modelu gemma4:e4b..." -ForegroundColor Cyan
    $ollamaReady = $false
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 -UseBasicParsing | Out-Null
        $ollamaReady = $true
    } catch {
        $env:OLLAMA_KEEP_ALIVE = "60m"
        Start-Process -FilePath $OllamaBin -ArgumentList "serve" -WindowStyle Hidden
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Seconds 1
            try {
                Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 1 -UseBasicParsing | Out-Null
                $ollamaReady = $true
                break
            } catch {}
        }
    }
    if (-not $ollamaReady) {
        Write-Host "UWAGA: Ollama nie odpowiedzialo na porcie 11434. Uruchom aplikacje Ollama recznie i ponow instalator." -ForegroundColor Yellow
    } else {
        & $OllamaBin pull gemma4:e4b
        if ($LASTEXITCODE -ne 0) {
            Write-Host "UWAGA: Nie udalo sie pobrac gemma4:e4b (kod $LASTEXITCODE). Szybkie komendy slajdow dzialaja bez AI." -ForegroundColor Yellow
        }
    }
} else {
    Write-Host "[5/5] UWAGA: Nie znaleziono Ollama." -ForegroundColor Yellow
    Write-Host "      Zainstaluj Ollama z https://ollama.com/download/windows aby wlaczyc inteligentne przelaczanie okien," -ForegroundColor Yellow
    Write-Host "      a potem uruchom ten instalator ponownie (szybkie komendy slajdow dzialaja juz teraz!)." -ForegroundColor Yellow
}

# 6. Create Desktop shortcut "Voice Presenter" (opens clean GUI with zero terminal window)
$GuiExe = Join-Path $ProjectDir ".venv\Scripts\voice-presenter-gui.exe"
if (-not (Test-Path $GuiExe)) {
    throw "Brak pliku $GuiExe po instalacji."
}
try {
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $ShortcutPath = Join-Path $Desktop "Voice Presenter.lnk"
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $GuiExe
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
