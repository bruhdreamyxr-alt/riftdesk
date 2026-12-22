# Windows x64 public launcher and private test builder

## Public distribution (app-only)

`RiftDesk-Setup.exe` is a small verified-cache launcher containing source, first-party branding and a sample, not third-party Python/FFmpeg/NCNN/model/VapourSynth/MS redistributables. Build on Windows x64 with CPython 3.14 and the built-in .NET Framework C# compiler:

~~~powershell
py -3.14 -B launcher/build_public.py C:\Build\dist\RiftDesk-Setup.exe
~~~

The launcher validates a local fixed-drive official PSF-signed CPython 3.14 x64 installation and Tcl/Tk, without searching arbitrary PATH or using a potentially auto-installing Python launcher. It refuses unexpected files/directories or links in the immutable app cache and validates manifest hashes before launching. It maintains separate registration from older bundled builds. No downloads or launch of unsigned updates. First-run dependency setup is opt-in inside the app.

Optional **audit-approved native helpers** must be the exact three pinned files, with separately supplied audited notices. The public builder explicitly validates their approved hashes and sizes. If omitted, the setup clearly uses classic NCNN rendering with unavailable native motion options disabled.

~~~powershell
py -3.14 -B launcher/build_public.py C:\Build\dist\RiftDesk-Setup.exe --native-helpers C:\Approved\bin --native-notices C:\Approved
~~~

Use an unused output filename. `--launcher-self-test` checks extraction; `--smoke-ui` uses the approved installed Python and checks app startup, without installer registration, provider downloads, Discord or update checks. Dependency-backed rendering tests must use separately verified local provider roots. The public installer supports separately signed application updates from 1.0.3; it is still not a replacement asset for older bundled automatic updaters.

## Private local test bundle (not for public distribution)



Use Windows x64, CPython 3.14 with Tcl/Tk, and the .NET Framework 4.x C# compiler. No NuGet, PyInstaller, or system-wide installation is part of the distributed app. For a rebuilt version, start with the verified dependency folders from a previous standalone build. **Settings → Manage tools & updates → App folder** opens the local build containing them. Use the extraction script below to stage only the currently supported dependencies.

| Staged folder | Contents |
|---|---|
| `bin` | Static FFmpeg and ffprobe, native NCNN engines with matching DLLs, portable VapourSynth, models and plugins |
| `models` | Four RIFE 4.25/4.26 variants (4.25, Heavy, Lite, 4.26 Large) alongside the standard 4.26 model in `bin/vulkan426` |
| `Practical-RIFE` | Not included in 1.0; NVIDIA-only options remain hidden |
| `licenses` | Dependency licenses, build information and model source manifests |

Keep developer files, test output and credentials out of staging. The release builder packages only those folders and the application files named in the script. To stage exactly the approved dependency set from a previously downloaded EXE, use the included extraction script.

```powershell
py -3.14 -B launcher/stage_release.py C:\Downloads\RiftDesk.exe C:\Build\payload
py -3.14 -B launcher/build_standalone.py C:\Build\payload C:\Build\dist\RiftDesk.exe --private-test
```

Use an approved payload matching the current inventory; older public EXEs do not include the new timed helper or worker. Place the verified timed helper at `bin/vulkan426/rift-anti-warp-timed.dll` in the source checkout (git-ignored). The full builder requires `--private-test` and must not be published. Public releases use `build_public.py`. Windows PE Product/File version is generated from `VERSION` and the same value is embedded in the runtime manifest. The inventory file emitted beside the EXE is for build verification. Users need only the EXE. When changing an upstream component, verify it independently and update the pinned dependency list before building.

## Offline acceptance

Copy only the EXE into an empty test folder. Run the following with PowerShell and a usable Vulkan driver. Use a fresh output path for each test.

```powershell
$env:PATH = "$env:SystemRoot\System32"
$job = Start-Process -FilePath .\RiftDesk.exe -ArgumentList '--verify-bundle','C:\Build\fresh-test' -Wait -PassThru
$job.ExitCode
Get-Content C:\Build\fresh-test\checks.jsonl
```

This creates the native windows offscreen and runs a real short render on every bundled Vulkan model, and VapourSynth RIFE. Exit code 0 and `passed.txt` indicate success. The NVIDIA-only runtime needs separate hardware testing.

## Startup measurements

Run the following from the repository root with a trusted EXE and a fresh directory. Windows PowerShell loads the launcher's file check and runs the bundled desktop with a hidden window. It also verifies recovery from a same-size change to a file in the isolated copy. Keep the output separate from your installed build.

```powershell
powershell.exe -NoProfile -File tests\measure_startup.ps1 -Exe C:\Build\dist\RiftDesk.exe -NewDirectory C:\Build\startup-test
```

Compare the first run separately from the median of the five warm runs. These timings exclude Windows starting the launcher process and drawing the progress dialog.

## Updates

Public 1.0.3+ verifies the release manifest signature using the pinned RSA public key in source, then verifies the exact Setup EXE and rechecks it before explicit launch. Use the maintainer-only `sign_release.ps1` with the named nonexportable Windows CNG signing key to produce the signed manifest and signature for the official Setup EXE. The signing private key is never part of the repository/payload. Loss or rotation of that key requires a new manual trusted installation to establish the replacement key. Public users need neither the signing key nor GitHub CLI. Legacy private update code remains gated behind explicit private-test configuration. The 0.8.5 compatibility bridge is separate from the signed public update flow.

See [the Vulkan build notes](../native/README.md) when changing the native worker.

## Shortcut migration (1.0.4)

Once the user chooses Install/Replace and public registration succeeds, setup checks only the fixed current-user legacy RiftDesk Start and pinned TaskBar shortcut names. Exact old-target links with no arguments are copied to unique backups and atomically redirected to the installed external-tools launcher. The installed app and canonical Start shortcut are named RiftDesk; exact duplicate external-tools Start links are archived only once the plain shortcut is safe. Unknown, customized or unsafe links are left intact. The matching bridge can open the byte-identical installed setup directly; other versions still require explicit confirmation.

## Legacy compatibility bridge (1.0.1 and later) (official 0.8.5 updater only)

Build and independently verify the actual public `RiftDesk-Setup.exe` first. Then pin its exact SHA-256 when building the legacy asset in a new output directory:

~~~powershell
$hash = (Get-FileHash C:\Build\dist\RiftDesk-Setup.exe -Algorithm SHA256).Hash
py -3.14 -B launcher/build_migration.py C:\Build\dist\RiftDesk-Setup.exe C:\Build\dist\RiftDesk.exe --setup-sha $hash
~~~

The bridge's appended ZIP carries only `VERSION` for 0.8.5 updater compatibility; the actual setup bytes are a pinned compiled resource. `--smoke-ui` verifies them resource-only and requires no Python. `--post-update` is specifically for the legacy updater: it checks the one exact official 0.8.5 backup, preserves that executable under a unique filename, requests explicit migration consent and invokes setup with the bounded `--legacy-migration` readiness handshake. Any failure or declined setup returns nonzero, prompting the old updater's rollback. The manual fallback path remains `RiftDesk-Setup.exe`; never rename or alias the compatibility bridge as the general installer.
