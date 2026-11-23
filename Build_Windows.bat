@echo off
rem Builds the ADLX bridge + the rdna4_stress test engine (MSVC via Dev Prompt OR vswhere) and the single-file tuner exe (PyInstaller).
rem Nothing is downloaded at run time: Vulkan headers are in third_party\vulkan, shaders are pre-compiled in rdna4_stress_spirv.h.
setlocal
cd /d "%~dp0"
set "PY=C:\Program Files\Python\python.exe"
if not exist "%PY%" set "PY=python"

echo === 1/3 ADLX bridge ===
where cl.exe >nul 2>&1
if not errorlevel 1 goto compile_bridge

set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
set "VSDIR="
if exist "%VSWHERE%" for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSDIR=%%i"
if not defined VSDIR (
  echo MSVC not found - keeping the existing rdna4_adlx_bridge.exe and rdna4_stress.exe.
  goto exe
)
if not exist "ADLX\SDK\ADLXHelper\Windows\Cpp\ADLXHelper.cpp" (
  echo ADLX SDK not found in .\ADLX - keeping the existing rdna4_adlx_bridge.exe.
  goto exe
)
call "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" >nul

:compile_bridge
if not exist "ADLX\SDK\ADLXHelper\Windows\Cpp\ADLXHelper.cpp" goto stress
if exist rdna4_adlx_bridge.exe copy /y rdna4_adlx_bridge.exe rdna4_adlx_bridge_old.exe >nul
cl.exe /nologo /EHsc /O2 /I ".\ADLX" rdna4_adlx_bridge.cpp ".\ADLX\SDK\ADLXHelper\Windows\Cpp\ADLXHelper.cpp" ".\ADLX\SDK\Platform\Windows\WinAPIs.cpp" /Fe:rdna4_adlx_bridge.exe
if errorlevel 1 (
  echo BRIDGE BUILD FAILED - restoring the previous bridge.
  if exist rdna4_adlx_bridge_old.exe copy /y rdna4_adlx_bridge_old.exe rdna4_adlx_bridge.exe >nul
) else (
  echo Bridge built.
)

:stress
echo === 2/3 rdna4_stress (Vulkan test engine) ===
if exist rdna4_stress.exe copy /y rdna4_stress.exe rdna4_stress_old.exe >nul
cl.exe /nologo /EHsc /O2 /std:c++17 /I ".\third_party\vulkan" rdna4_stress.cpp /Fe:rdna4_stress.exe
if errorlevel 1 (
  echo STRESS ENGINE BUILD FAILED - restoring the previous rdna4_stress.exe.
  if exist rdna4_stress_old.exe copy /y rdna4_stress_old.exe rdna4_stress.exe >nul
) else (
  echo rdna4_stress built.
)

:exe
echo === 3/3 Tuner exe ===
"%PY%" -m pip install --quiet --upgrade pyinstaller
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --uac-admin --hidden-import ai_python_finder --exclude-module PIL --exclude-module numpy --exclude-module setuptools --exclude-module pkg_resources --name RX9070XT_SweetSpot_Tuner app_ui.py
if errorlevel 1 (
  echo EXE BUILD FAILED.
) else (
  copy /y dist\RX9070XT_SweetSpot_Tuner.exe . >nul
  echo Built RX9070XT_SweetSpot_Tuner.exe
  rmdir /s /q build 2>nul
  rmdir /s /q dist 2>nul
  del /q *.spec *.obj rdna4_adlx_bridge_old.exe rdna4_stress_old.exe 2>nul
)
echo.
pause
