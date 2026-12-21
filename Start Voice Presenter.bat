@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\voice-presenter-gui.exe" (
    echo Pierwsze uruchomienie - uruchamianie instalacji...
    call "%~dp0Install Voice Presenter.bat" --no-pause
    if not exist ".venv\Scripts\voice-presenter-gui.exe" (
        pause
        exit /b 1
    )
)

start "" /D "%~dp0" "%~dp0.venv\Scripts\voice-presenter-gui.exe"
exit /b 0
