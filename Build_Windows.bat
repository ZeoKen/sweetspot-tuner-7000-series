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
goto aiprobe

:aiprobe
echo === 2b rdna4_aiprobe (precise AI test - loads AMD hipBLASLt from ai_pack at run time, no SDK needed) ===
where cl.exe >nul 2>&1
if errorlevel 1 goto exe
if exist rdna4_aiprobe.exe copy /y rdna4_aiprobe.exe rdna4_aiprobe_old.exe >nul
cl.exe /nologo /EHsc /O2 /MT /std:c++17 rdna4_aiprobe.cpp /Fe:rdna4_aiprobe.exe
if errorlevel 1 (
  echo AI PROBE BUILD FAILED - restoring the previous rdna4_aiprobe.exe.
  if exist rdna4_aiprobe_old.exe copy /y rdna4_aiprobe_old.exe rdna4_aiprobe.exe >nul
) else (
  echo rdna4_aiprobe built.
)

:exe
echo === 3/3 Tuner exe ===
rem v3.5.9 (Malwarebytes flagged v3.5.8 as "Malware.AI"): fewer antivirus-heuristic triggers
rem  - PyInstaller is NOT upgraded on every build any more (a new bootloader = new unknown hash); installed once if missing
rem  - one-folder build (exe + _internal) instead of a self-extracting one-file exe
rem  - never UPX-packed, version information (company, product, version) inside the exe
"%PY%" -m pip show pyinstaller >nul 2>&1 || "%PY%" -m pip install --quiet "pyinstaller>=6.10,<7"
"%PY%" -m pip show pyinstaller | findstr /b "Version:"
"%PY%" make_version_info.py
"%PY%" -m PyInstaller --noconfirm --clean --onedir --noupx --windowed --uac-admin --version-file version_info.txt --hidden-import ai_python_finder --hidden-import ai_pack --exclude-module PIL --exclude-module numpy --exclude-module setuptools --exclude-module pkg_resources --name RX9070XT_SweetSpot_Tuner app_ui.py
if errorlevel 1 (
  echo EXE BUILD FAILED.
  goto done
)
if exist _internal rmdir /s /q _internal
robocopy dist\RX9070XT_SweetSpot_Tuner\_internal _internal /E /NFL /NDL /NJH /NJS /NP >nul
copy /y dist\RX9070XT_SweetSpot_Tuner\RX9070XT_SweetSpot_Tuner.exe . >nul
echo Built RX9070XT_SweetSpot_Tuner.exe + _internal\
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
del /q *.spec *.obj rdna4_adlx_bridge_old.exe rdna4_stress_old.exe rdna4_aiprobe_old.exe version_info.txt 2>nul

rem Optional code signing: create sign_config.bat (not in git) that sets SIGN_CMD, e.g. for a Certum certificate.
rem The certificate names the person ("Open Source Developer, <name>"); /d adds "RDNA 4 Sweet-Spot Tuner (SpawnItems)"
rem as the program name in the Windows admin prompt and /du the project URL.
rem   set "SIGN_CMD=signtool sign /fd sha256 /tr http://time.certum.pl /td sha256 /sha1 THUMBPRINT_OF_YOUR_CERTIFICATE"
if exist sign_config.bat call sign_config.bat
if defined SIGN_CMD (
  echo === Signing ===
  for %%f in (RX9070XT_SweetSpot_Tuner.exe rdna4_adlx_bridge.exe rdna4_stress.exe rdna4_aiprobe.exe) do (
    %SIGN_CMD% /d "RDNA 4 Sweet-Spot Tuner (SpawnItems)" /du "https://gitlab.com/spawnitems-group/sweetspot-tuner" "%%f"
    if errorlevel 1 echo SIGNING FAILED: %%f
  )
) else (
  echo Not signed ^(no sign_config.bat^).
)

:done
echo.
pause
