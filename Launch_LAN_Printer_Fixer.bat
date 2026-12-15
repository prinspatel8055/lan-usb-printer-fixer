@echo off
title LAN Printer Fixer & Diagnostic Suite
cd /d "%~dp0"

:: Request Administrator privileges automatically so Spooler & Port fixes work smoothly
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator permission for full printer repair access...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

where pythonw >nul 2>&1
if %errorlevel% equ 0 (
    start "" pythonw "%~dp0main.py"
) else (
    python "%~dp0main.py"
)
