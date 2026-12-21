@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\voice-control-gui.exe" (
    echo Pierwsze uruchomienie - uruchamianie instalacji...
    call "%~dp0Install Voice Control.bat" --no-pause
    if not exist ".venv\Scripts\voice-control-gui.exe" (
        pause
        exit /b 1
    )
)

start "" /D "%~dp0" "%~dp0.venv\Scripts\voice-control-gui.exe"
exit /b 0
