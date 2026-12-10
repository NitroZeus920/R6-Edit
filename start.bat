@echo off
title R6 Montage Generator
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: installing dependencies...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
  if errorlevel 1 (
    echo Installation failed. See the messages above.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" -m r6montage.cli serve
if errorlevel 1 pause
