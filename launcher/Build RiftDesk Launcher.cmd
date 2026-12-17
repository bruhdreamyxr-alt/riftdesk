@echo off
setlocal EnableExtensions DisableDelayedExpansion
if "%~2"=="" (
    echo Usage: "Build RiftDesk Launcher.cmd" "C:\Build\payload" "C:\Build\dist\RiftDesk.exe"
    echo See launcher\README.md for the standalone dependency inventory.
    exit /b 2
)
py -3.14 -B "%~dp0build_standalone.py" "%~f1" "%~f2"
exit /b %ERRORLEVEL%
