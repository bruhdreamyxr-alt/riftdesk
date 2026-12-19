# Windows x64 standalone build

The release asset is **RiftDesk.exe**. The Python and Tcl/Tk runtime, tools, models, sample, and application are inside the executable. It validates each file against a compiled SHA-256 manifest and prepares a per-user copy in `%LOCALAPPDATA%\RiftDesk\Builds\<build-id>`. Each build gets a separate directory. The launcher starts the bundled interpreter with an isolated module path. The optional PyTorch runtime has a separate import step for NVIDIA users.

The launcher uses up to four workers to verify the full inventory, opening the embedded archive only for missing or damaged files. The build also includes precompiled copies of the standard library modules imported by the desktop. These are covered by the same inventory as the rest of the runtime.

## Rebuild

Use Windows x64, CPython 3.14 with Tcl/Tk, and the .NET Framework 4.x C# compiler. No NuGet, PyInstaller, or system-wide installation is part of the distributed app. For a rebuilt version, start with the verified dependency folders from a previous standalone build. **Setup → App folder** opens the local build containing them. Use the extraction script below to stage only the currently supported dependencies.

| Staged folder | Contents |
|---|---|
| `bin` | Static FFmpeg and ffprobe, native NCNN engines with matching DLLs, portable VapourSynth, models and plugins |
| `models` | Eight RIFE 4.22–4.26 variants alongside the default 4.26 model in bin/vulkan426 |
| `Practical-RIFE` | Practical-RIFE source and SHA-256 checked 4.26 checkpoint |
| `licenses` | Dependency licenses, build information and model source manifests |

Keep developer files, test output and credentials out of staging. The release builder packages only those folders and the application files named in the script. To stage exactly the approved dependency set from a previously downloaded EXE, use the included extraction script.

```powershell
py -3.14 -B launcher/stage_release.py C:\Downloads\RiftDesk.exe C:\Build\payload
py -3.14 -B launcher/build_standalone.py C:\Build\payload C:\Build\dist\RiftDesk.exe
```

The inventory file emitted beside the EXE is for build verification. Users need only the EXE. When changing an upstream component, verify it independently and update the pinned dependency list before building.

## Offline acceptance

Copy only the EXE into an empty test folder. Run the following with PowerShell and a usable Vulkan driver. Use a fresh output path for each test.

```powershell
$env:PATH = "$env:SystemRoot\System32"
$job = Start-Process -FilePath .\RiftDesk.exe -ArgumentList '--verify-bundle','C:\Build\fresh-test' -Wait -PassThru
$job.ExitCode
Get-Content C:\Build\fresh-test\checks.jsonl
```

This creates the native windows offscreen and runs a real short render on every bundled Vulkan model, VapourSynth RIFE and DAIN. Exit code 0 and `passed.txt` indicate success. The NVIDIA-only runtime needs separate hardware testing.

## Startup measurements

Run the following from the repository root with a trusted EXE and a fresh directory. Windows PowerShell loads the launcher's file check and runs the bundled desktop with a hidden window. It also verifies recovery from a same-size change to a file in the isolated copy. Keep the output separate from your installed build.

```powershell
powershell.exe -NoProfile -File tests\measure_startup.ps1 -Exe C:\Build\dist\RiftDesk.exe -NewDirectory C:\Build\startup-test
```

Compare the first run separately from the median of the five warm runs. These timings exclude Windows starting the launcher process and drawing the progress dialog.

## Updates

Setup checks for complete EXE updates using the pinned GitHub repository and verifies the GitHub asset digest. A private release needs an authenticated GitHub CLI. The old source-only updater remains available for compatible source trees. Older folder builds have a fixed allowlist that omits new modules, so migrate those installations with the standalone EXE.

See [the Vulkan build notes](../native/README.md) when changing the native worker.
