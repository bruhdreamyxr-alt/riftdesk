# RiftDesk 1.0 — First-run setup for Windows x64

## Official public launcher (external tools)

1. Install [official Python 3.14 x64 with Tcl/Tk](https://www.python.org/downloads/windows/) if you do not already have it. Use the current stable patch release. RiftDesk checks the local Python executables and core DLL for the Python Software Foundation signature, x64 and version 3.14, and opens/closes Tk in a bounded startup test. It never automatically installs Python. Verification uses cached Windows Authenticode trust; it does not attest the whole runtime or check live revocation.
2. Obtain **RiftDesk-Setup.exe** from the official [GitHub releases page](https://github.com/bruhdreamyxr-alt/riftdesk/releases). Compare SHA-256 with the release's checksum. Select **Install RiftDesk** (per-account external-tools app and its own Start shortcut) or **Run portable** (no registration). No elevation. `--portable` skips install selection. The launcher stores app-only verified files in a separate `%LOCALAPPDATA%/RiftDesk/PublicBuilds/<build-id>` cache and leaves previous bundled installations untouched.
3. First run opens **Settings → Manage tools** if essential tools are missing. Choose **Get everything** for one approval to acquire all missing verified providers: Gyan FFmpeg 8.1.1 (240.5 MiB), TNTwise RIFE five-model suite (81.2 MiB), and compatible managed VapourSynth RIFE (70.5 MiB) where prerequisites are present. All three total about 392.2 MiB of downloads. The dialog estimates peak setup space using sequential download/staging and retained earlier components, plus a 1 GiB reserve. Verified tools are skipped; completed downloads stay if a later component fails or setup is cancelled. Retry Get everything for only the missing components. Individual buttons remain available. Files are obtained directly from the pinned official providers, stored under `%LOCALAPPDATA%/RiftDesk/Dependencies`, and verified before use; no system installer, elevation or PATH edits. Existing changed/conflicting files are not overwritten. Use Check again after correcting an invalid local installation.
4. Already have FFmpeg? Select **Use installed tools**, choose a folder containing `ffmpeg.exe` and `ffprobe.exe` (or their `bin` folder), and explicitly approve it. RiftDesk fingerprints the pair; a modified file invalidates trust. Native executables can load accompanying DLLs and are not sandboxed. Prefer the pinned managed provider.
5. Optional VapourSynth: **Get VapourSynth** (included in Get everything) obtains the pinned portable runtime, matching Python embed files, IMWRI, RIFE plugin and model. This requires an existing supported Microsoft VC++ runtime; if unavailable, follow the official Microsoft guide shown in Setup. RiftDesk does not automatically install this runtime. Alternatively, follow official [runtime instructions](https://www.vapoursynth.com/doc/installation.html), install [IMWRI R2](https://github.com/vapoursynth/vs-imwri/releases/tag/R2), and [NCNN RIFE r9_mod_v33](https://github.com/styler00dollar/VapourSynth-RIFE-ncnn-Vulkan/releases/tag/r9_mod_v33). Place `imwri.dll` beside `librife_windows_x86-64.dll` and obtain the matching `rife-v4.26_ensembleFalse` model folder containing `flownet.param` and `flownet.bin`. Select **Optional VapourSynth**, choose VSPipe, RIFE plugin and model folder, and approve the entire trusted external runtime. No external plugin auto-download; local files are fingerprinted. The runtime may load other installed plugins, so only use an installation you trust.
6. Drop a video into Source or choose Try sample. Start with **RIFE 4.26 NCNN / Vulkan**, **2x**, Auto GPU and **Match source**. Choose Compatible MP4 if you need broadly playable smaller files. If the audited first-party native helpers are included and verified, standard 4.26 optimized rendering, Adaptive anti-warp and compatible Smooth holds are enabled. Otherwise the app clearly indicates the classic path and disables unavailable helper options; saved presets requiring them are rejected instead of silently changed.

**Updates:** In 1.0.3 and later, open **Settings → App updates → Check for updates**. A signed newer version offers **Download & update**; the transfer is cancellable. Once verified, choose **Open verified setup** after active renders finish (pause waiting jobs to save a recoverable queue). Setup asks Install or Portable before applying changes. Installed application replacement is deferred until the new UI starts successfully. If setup is cancelled, no runtime is available, or the new UI cannot start, reopen the previous launcher. Settings, providers and media stay separate. Versions 1.0.0–1.0.2 require a one-time manual install of 1.0.5 from the official release page to establish the trust key. If a newer release is unavailable or cannot be authenticated, the app offers the official release page; no unsigned download is executed. Manual review is always available from local tools.

If RiftDesk refuses an unexpected app-cache file or link, close other RiftDesk instances and move that specific `PublicBuilds/<build-id>` cache out of the cache directory yourself; reopening the trusted launcher recreates known app files. Do not add tools, Python files or plugins to the verified app cache. Media, presets, recovery data and separately installed providers remain outside it.

### Matching source colors

**Balanced** is the default for new sessions. Choose **Match source** for exact original-frame color preservation. For uncompressed Windows 24-bit RGB AVI footage without color profile tags, it writes another RGB AVI. This avoids a brightness and saturation shift when After Effects imports full-range RGB through its H.264 decoder. Use the original clip as input. At 1080p and 48 fps, uncompressed video needs about 18 GB per minute.

**Compatible MP4** uses conventional 8-bit H.264 High 4:2:0 with limited video range and AAC audio. Choose it if a player rejects High 4:4:4 or if you need a smaller file. Compression and reduced color resolution can change individual pixels.

**RGB AVI** forces uncompressed 8-bit RGB with PCM audio for editing. It cannot preserve the original YUV planes, embedded color profiles, extra bit depth or alpha.

For YUV input, **Match source** supports common 8-bit and 10-bit planar SDR YUV sources with 4:2:0, 4:2:2 or 4:4:4 chroma sampling. At matching timestamps, the encoder takes the original normalized video planes directly from the source. At 2×, these are the first, third, fifth and subsequent odd-numbered frames. Custom rates can have fewer exact matches. The additional source decode runs alongside encoding.

The interpolator still works in 8-bit RGB. RiftDesk converts generated frames back to the source format and range, preserves supported color metadata and uses lossless H.264 encoding. When the source matrix is missing, internal conversions assume BT.709 for HD and SMPTE 170M for SD. The output keeps the matrix unspecified so the same editor can interpret both files alike. Other RGB and unsupported formats fall back to Lossless RGB. HDR is unsupported.

Lossless files can be large, and some players cannot decode all H.264 profiles. Fast, Balanced and High use lossy 4:2:0 encoding. Compare the same original frame in the same viewer. Edited color overrides, incorrectly tagged sources and player settings can still affect the appearance. Re-export older files from their originals to apply these changes.

### CPU, GPU and memory

With **RIFE 4.26 Vulkan** and **Auto GPU**, the GPU generates new frames. The CPU prepares frames and feeds FFmpeg for encoding. When spare memory and CPU cores are available, the streaming worker loads the next source frame and sends a finished frame in the background. The extra two RGB buffers use about 12 MiB at 1080p. No separate switch is needed. The worker keeps the same resolution and model even when memory is tight.

For loops, RiftDesk can keep interpolated RGB frames in memory and replay them when the same two frames appear in the same order at the same interpolation time. This works with RIFE 4.26 Vulkan at 2×, 4×, 8× and 16×. It checks the full source frames and skips scene cuts. The cache uses at most 256 MiB and scales down with free memory.

## Running a source checkout

For **Match source**, use FFmpeg with the zscale filter and libx264. The pinned media-tools provider uses a build that provides both.

Start a source build with `py -B desktop.py`. These manual dependencies are for developers and legacy folder releases only. A source checkout needs 64-bit Windows, a Vulkan-capable GPU with working drivers, [Python 3.14 x64 with Tcl/Tk](https://www.python.org/downloads/windows/), and [FFmpeg plus ffprobe](https://ffmpeg.org/download.html#build-windows). It uses the FFmpeg tools on your PATH or beside each other in `bin`. No Python packages are needed for Vulkan. The RIFE 4.26 Vulkan EXE and matching model live together in `bin\vulkan426`. Radeon users do **not** need CUDA or legacy 4.6.

**Upgrading from official 0.8.5?** The 1.0.1-and-later compatibility bridge restores the old Check for updates path. Finish current renders, then use **Setup -> Check for updates** and confirm the migration. The legacy-only `RiftDesk.exe` bridge preserves the exact previous executable before opening the new setup. If setup is cancelled or cannot start, the updater restores 0.8.5. Private/test versions should instead use [RiftDesk-Setup.exe](https://github.com/bruhdreamyxr-alt/riftdesk/releases/download/v1.0.4/RiftDesk-Setup.exe) directly. The prior 1.0.0 release may have displayed `GitHub did not provide a unique RiftDesk.exe release`; 1.0.1 resolves discovery for official 0.8.5.

## Rendering

In **Interpolation**, choose an AI model, multiplier or target FPS, and motion options. The media preview and render estimate show resolution, source → target FPS, estimated frame count and duration. Choose **Start render** (Ctrl+Enter). **Encoding** contains format, Keep audio and the output folder. **Settings** contains GPU, appearance, optional Discord Rich Presence (off by default), and **Manage tools**. Alt+1–4 and Ctrl+Tab switch workspaces.

- **Saved presets** stores named model, rate, quality, audio and motion choices. Applying a preset does not change your GPU, output folder, theme, or Discord consent. Invalid or unavailable combinations are rejected.
- **Render queue** shows active, waiting, completed, failed and cancelled jobs. Select Add videos for batches (up to six active/importing/waiting jobs). Pause after current lets the active render finish; Resume queue releases waiting jobs. Select a waiting job and Move up/down to change only the pending order.
- Cancel selected stops a waiting job immediately even if paused. Cancel active stops only the current work; Cancel queue stops current, waiting jobs and imports. Retry a failed/cancelled local import using its original unchanged source and saved job settings; retry creates a new job and unique filename rather than overwriting a prior export. If the file moved or changed, add it again. Scratch files from cancelled or finished jobs are cleaned.
- Custom FPS is available on NCNN/Vulkan models. Enter an output rate above your source, at most 16× source and 480 FPS. Rate details shows exact fractions. Output frame counts/duration are estimates until rendering.
- **Match source** preserves supported source color/format; untagged raw RGB AVI stays uncompressed AVI. Choose Compatible MP4 for smaller, wider-playback files. Lossless RGB preserves rendered pixels but can be much larger. Protect scene cuts holds the preceding image across abrupt cuts, and Adaptive anti-warp may reduce some artifacts; preview difficult motion rather than assuming perfect reconstruction.
- The default destination is `%USERPROFILE%\Downloads\RiftDesk`. Inputs up to 2 GiB, output capped at 60,000 frames/480 FPS. Temporary PNGs and uncompressed RGB AVI can use substantial storage. Preview uses a small raw-byte estimate cap; test renders are silent by design. A separate temporary drive may be specified with `RiftDesk.exe --scratch "D:\RiftTemp" --output "D:\RiftExports"`.
- RIFE uses GPU inference and CPU video preparation. Fast may use AMD AMF then software fallback; other encoding choices remain separate from model choice. Use SDR footage. Variable input rates may be normalized; subtitles are not copied.

## Updating and removal

Public external-tools installations can check for signed updates in Settings as described above. Use Windows Settings → Apps → Installed apps → **RiftDesk** (the current version, not the legacy entry) → Uninstall to remove this edition. Its own application files and registration are removed; media, settings, other builds and separately downloaded provider files remain untouched. Portable mode keeps no installation registration. The older bundled edition is a separate install.

The private local dependency-bundled test builder is developer-only. It is not a supported public migration/install path.

**Repeated legacy migration dialog?** Install or update to 1.0.4 and choose Install/Replace (not Portable). Setup redirects an existing unmodified current-user RiftDesk Start/taskbar shortcut that points to the old launcher, retaining its original link in local ShortcutBackups. Customized links, unknown targets, and links with arguments are left unchanged. The normal Start shortcut is now **RiftDesk**. If its name is occupied by an unrelated/custom link, setup retains the external-tools fallback instead.

## Manual Vulkan setup for source builds

From [the same pinned GitHub release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112), download `windows.zip` (789 MiB). In the extracted release, locate `rife-ncnn-vulkan.exe`, `vcomp140.dll`, and the complete `rife-v4.26` model folder. Put those files into `bin\vulkan426` next to one another, then use **Setup → Check again**. Don't substitute the older 4.6 executable.

## Other engines for source builds

- On a supported **NVIDIA** GPU, [CUDA-SETUP.md](CUDA-SETUP.md) covers the optional Practical-RIFE setup. RiftDesk.exe prefers a local `.venv` if you deliberately created one.

RIFE 4.26 Vulkan upstream: [TNTwise's release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112). Model family: [Practical-RIFE](https://github.com/hzwer/Practical-RIFE).

## Optional Windows interpolation backends for source builds

The 1.0 desktop picker exposes NCNN/Vulkan and VapourSynth RIFE options. Legacy CUDA/TensorRT and DAIN setup information below is retained for developer/backend reference, not as an available 1.0 desktop choice. After installing compatible source dependencies, restart RiftDesk.

## RIFE 4.26 NCNN / VapourSynth

This is not the CUDA or PyTorch implementation. Use an x64 VapourSynth
installation with a working native VSPipe and the x64 IMWRI plugin:
- [VapourSynth installation](https://www.vapoursynth.com/doc/installation.html)
- [IMWRI x64 release](https://github.com/vapoursynth/vs-imwri/releases/tag/R2)
- [RIFE plugin r9_mod_v33](https://github.com/styler00dollar/VapourSynth-RIFE-ncnn-Vulkan/releases/tag/r9_mod_v33)
- [Matching RIFE v4.26 models](https://github.com/styler00dollar/VapourSynth-RIFE-ncnn-Vulkan/tree/r9_mod_v33/models)

Place the RIFE x64 DLL at `bin/vapoursynth/librife_windows_x86-64.dll` and its
matching `rife-v4.26_ensembleFalse` model folder beside it. IMWRI can be
autoloaded by VapourSynth, or placed as `imwri.dll` beside the RIFE DLL.
Keep the actual native VSPipe on PATH, in `bin/vapoursynth`, or in the
Scripts directory of the local `bin/vapoursynth/runtime` environment.
Alternatively set `--vspipe`, `--vs-rife-plugin`, and `--vs-rife-model`.
Use a Vulkan GPU and try a short 2x render first.

## DAIN NCNN / Vulkan (legacy developer reference, hidden in 1.0)

Extract the [tested 2021 Windows release](https://github.com/nihui/dain-ncnn-vulkan/releases/tag/20210210)
under `bin/dain`, keeping the `best` model and DLL beside its executable.
The original ZIP's wrapper directory is supported. You can also use
`--dain` and `--dain-model`. The newer 20220728 build crashed on the tested Radeon. The 20210210
build completed an actual GPU render. Prefer RIFE for everyday jobs.

RiftDesk will not silently substitute another engine, fake missing frames,
or save a partial export if one of these options fails.

### Local diagnostics, recovery, and storage protection

- **Diagnostics** checks locally installed tools and graphics driver names on demand. A small optional JSON report includes device/driver details and bounded safe event codes, never file names, paths, media, or raw errors. No automatic upload. View the local render queue error for details.
- **Queue recovery** records unfinished desktop jobs locally (source location, sampled fingerprint, original render options and destination). On reopening, review the saved queue explicitly; restored work stays paused and interrupted jobs restart from the beginning. Changed or missing sources, missing destinations, and pre-existing exports are refused. One app instance owns the journal; discard clears only the saved record, not media.
- **Storage protection** estimates export and temporary working bytes before staging a batch, aggregates queued exports and the serial scratch peak by drive, and preserves a 1 GiB free-space reserve per required volume. RGB AVI video bytes use row padding and frame counts; container/audio and normalized frame count are estimates until known. MP4 compression varies. Native streaming needs less scratch; a file-based fallback is checked before it starts. Free-space checks continue while writing, but cannot guarantee space against unrelated writes by other apps. Nothing automatically deletes your media or exports.

### Updating from official 0.8.5 (one-time migration)

Finish active renders and use **Setup → Check for updates** in the official public 0.8.5. Confirm the current release offer. The legacy compatibility asset `RiftDesk.exe` verifies its embedded official `RiftDesk-Setup.exe`, checks that the preserved old backup exactly matches official 0.8.5, and asks whether to preserve the prior copy and open the new setup. If you cancel, Python is missing, or the new UI cannot start, the old updater restores your previous executable. The actual setup still requires explicit install/portable and provider choices. The bridge never downloads additional executables or automatically installs Python/tools. For private/test versions or new installations, use `RiftDesk-Setup.exe` directly. Future signed public updates are available in Settings from 1.0.3; the official Releases page remains the manual fallback. See [1.0.1 migration release notes](RELEASE-NOTES-1.0.1.md).
