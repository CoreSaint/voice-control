@echo off
title Voice Control - Instalacja
cd /d "%~dp0"
echo ====================================================
echo   Voice Control - Jednorazowa instalacja (Windows)
echo ====================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-windows.ps1"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
    echo [BLAD] Instalacja zakonczyla sie bledem (kod %RC%).
)
if /I not "%~1"=="--no-pause" pause
exit /b %RC%
