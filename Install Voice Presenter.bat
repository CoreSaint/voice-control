@echo off
title Voice Presenter - Instalacja
cd /d "%~dp0"
echo ====================================================
echo   Voice Presenter - Jednorazowa instalacja (Windows)
echo ====================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-windows.ps1"
echo.
pause
