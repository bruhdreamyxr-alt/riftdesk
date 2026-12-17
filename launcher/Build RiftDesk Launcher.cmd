@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "CSC=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo Windows .NET Framework x64 C# compiler not found.
  exit /b 1
)
set "OUT=%~dp0RiftDesk.exe"
if not "%~1"=="" set "OUT=%~f1"
"%CSC%" /nologo /noconfig /target:winexe /platform:x64 /optimize+ /debug- /utf8output /r:System.dll /out:"%OUT%" "%~dp0RiftDeskLauncher.cs"
exit /b %ERRORLEVEL%
