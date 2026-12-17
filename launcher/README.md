# Build the RiftDesk Windows launcher

From the launcher source folder on Windows:

```bat
"Build RiftDesk Launcher.cmd" "C:\Temp\RiftDesk.exe"
```

Omit the output path to place the result beside the C# source. No NuGet packages
or extra compiler downloads are used: the build uses the x64 Windows .NET
Framework C# compiler at `%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`.
The result is a Windows GUI-subsystem PE file, not a renamed script. RiftDesk
itself still requires 64-bit Python 3.10+ with Tcl/Tk, plus the GPU and video
tools documented in START-HERE.md.

Copy the built EXE beside `RiftDesk.pyw`, not into a system folder. It finds a
deliberate local `.venv` or an installed CPython via the official PythonCore
registry/path, then launches `pythonw.exe` as a child, with no shell, console,
browser, network request or automatic dependency installation. Ordinary
arguments (for example, `--scratch`) are forwarded intact.

## Verification

- Run `RiftDesk.exe --launcher-self-test` with a Windows process runner that waits
  for a GUI application. Exit 0 means the native Windows argument-round-trip
  and path checks passed. This test does not start Python.
- From a full app folder, `RiftDesk.exe --smoke-test` and `--smoke-ui` wait for the
  Python child and report its exit status. Set any time limit in the caller's
  test harness; normal app startup detaches.
- A real Windows window launch and GPU job are separate from a launcher test.

## Release packaging

The EXE or EXE-edition ZIP is a separate release asset. Never put the EXE into
the hash-verified source-update ZIP consumed by previous installations.
The existing updater accepts only source/docs, and preserves an already
installed `RiftDesk.exe`. Use a source-only build to bridge older app versions.
