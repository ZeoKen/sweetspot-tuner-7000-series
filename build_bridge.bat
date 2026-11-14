@echo off
echo Building rdna4_adlx_bridge.exe using MSVC...
echo Ensure the official AMD ADLX SDK folder is placed at .\ADLX\

cl.exe /EHsc /O2 /I ".\ADLX" rdna4_adlx_bridge.cpp ".\ADLX\SDK\ADLXHelper\Windows\Cpp\ADLXHelper.cpp" ".\ADLX\SDK\Platform\Windows\WinAPIs.cpp" /Fe:rdna4_adlx_bridge.exe

if %ERRORLEVEL% EQU 0 (
    echo Build successful!
) else (
    echo Build failed. Make sure you run this from a Visual Studio Developer Command Prompt and ADLX SDK is present.
)
pause