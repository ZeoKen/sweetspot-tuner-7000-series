@echo off
cd /d "%~dp0"
if exist "RX9070XT_SweetSpot_Tuner.exe" (
  powershell -NoProfile -Command "Start-Process '%~dp0RX9070XT_SweetSpot_Tuner.exe' -Verb RunAs"
) else (
  powershell -NoProfile -Command "Start-Process python -ArgumentList '\"%~dp0app_ui.py\"' -Verb RunAs"
)
