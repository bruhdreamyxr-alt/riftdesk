@echo off
setlocal EnableExtensions DisableDelayedExpansion
title RiftDesk
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=0"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "ERRORLEVEL="
set "RD_PY="
set "RD_ARGS="
pushd "%~dp0" >nul 2>&1
if errorlevel 1 goto open_error
if not exist "app.py" goto missing_files
if not exist "desktop.py" goto missing_files
if not exist "RiftDesk.pyw" goto missing_files
if not exist "engine.py" goto missing_files
if not exist "latest.py" goto missing_files
if not exist "pipeline.py" goto missing_files

echo RiftDesk / Desktop
echo.
if not exist ".venv\Scripts\python.exe" goto check_launcher
set "RD_PY=%CD%\.venv\Scripts\python.exe"
"%RD_PY%" -I -B -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if "%ERRORLEVEL%"=="0" goto python_ready
echo [!] The local Python environment is broken or older than Python 3.10.
echo See CUDA-SETUP.md to check the optional environment.
goto failed

:check_launcher
for %%I in (py.exe) do set "RD_PY=%%~$PATH:I"
set "RD_ARGS=-3"
if not defined RD_PY goto check_python
"%RD_PY%" -3 -I -B -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if "%ERRORLEVEL%"=="0" goto python_ready

:check_python
set "RD_ARGS="
set "RD_PY="
for %%I in (python.exe) do set "RD_PY=%%~$PATH:I"
if not defined RD_PY goto missing_python
"%RD_PY%" -I -B -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not "%ERRORLEVEL%"=="0" goto missing_python

:python_ready
"%RD_PY%" %RD_ARGS% -E -s -B -X utf8 "RiftDesk.pyw" %*
set "RD_EXIT=%ERRORLEVEL%"
popd
if "%RD_EXIT%"=="0" exit /b 0
echo.
echo RiftDesk stopped. Check the error above and START-HERE.md.
pause
exit /b %RD_EXIT%

:missing_python
echo [!] Install Python 3.10 or newer from https://www.python.org/downloads/windows/
echo Make sure the py or python command is available. Then open this file again.
goto failed

:missing_files
echo [!] Extract the full ZIP before launching RiftDesk.
echo Keep this file beside RiftDesk.pyw and the rest of the app.

:failed
popd
pause
exit /b 1

:open_error
echo [!] Extract RiftDesk into a local folder you can open.
pause
exit /b 1
