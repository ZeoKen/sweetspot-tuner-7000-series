@echo off
rem Startet den Sweet-Spot-Tuner aus dem Quellcode mit Administratorrechten (noetig fuer ADLX).
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
set "PY=C:\Program Files\Python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" app_ui.py
if errorlevel 1 pause
