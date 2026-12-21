# RiftDesk Desktop · Windows

Already installed? Open **Setup → Check for updates**. To apply the color fix to an older export, open the original source video and render it again with **Match source**.

1. Download [RiftDesk.exe](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest/download/RiftDesk.exe) for Windows x64. Double-click the EXE. Choose **Install RiftDesk** to install under %LOCALAPPDATA%/Programs/RiftDesk and add it to Start and Installed apps. Choose **Run portable** to run without installation, or pass `--portable` to skip the prompt. First launch verifies and prepares a local app cache under %LOCALAPPDATA%/RiftDesk/Builds. Allow 1.5 GB for the cache plus space for videos.
2. The EXE includes Python, Tcl/Tk, FFmpeg, ffprobe, seven RIFE Vulkan models from 4.23 through 4.26, VapourSynth with IMWRI and RIFE, DAIN, and the Practical-RIFE 4.26 checkpoint. Use Vulkan with a compatible AMD, Intel or NVIDIA GPU and driver. The optional NVIDIA PyTorch and TensorRT backends require the [optional CUDA runtime](CUDA-SETUP.md).
3. Choose **Try sample** or drop a video into **Source**. **Add videos** and **Ctrl+O** also open the file picker. Start with **RIFE 4.26 Vulkan**, **2×**, **Auto GPU**, and **Match source**. Choose **Compatible MP4** for everyday playback. The demo should export at **24 fps**.

### Matching source colors

**Match source** is the default. For uncompressed Windows 24-bit RGB AVI footage without color profile tags, it writes another RGB AVI. This avoids a brightness and saturation shift when After Effects imports full-range RGB through its H.264 decoder. Use the original clip as input. At 1080p and 48 fps, uncompressed video needs about 18 GB per minute.

**Compatible MP4** uses conventional 8-bit H.264 High 4:2:0 with limited video range and AAC audio. Choose it if a player rejects High 4:4:4 or if you need a smaller file. Compression and reduced color resolution can change individual pixels.

**RGB AVI** forces uncompressed 8-bit RGB with PCM audio for editing. It cannot preserve the original YUV planes, embedded color profiles, extra bit depth or alpha.

For YUV input, **Match source** supports common 8-bit and 10-bit planar SDR YUV sources with 4:2:0, 4:2:2 or 4:4:4 chroma sampling. At matching timestamps, the encoder takes the original normalized video planes directly from the source. At 2×, these are the first, third, fifth and subsequent odd-numbered frames. Custom rates can have fewer exact matches. The additional source decode runs alongside encoding.

The interpolator still works in 8-bit RGB. RiftDesk converts generated frames back to the source format and range, preserves supported color metadata and uses lossless H.264 encoding. When the source matrix is missing, internal conversions assume BT.709 for HD and SMPTE 170M for SD. The output keeps the matrix unspecified so the same editor can interpret both files alike. Other RGB and unsupported formats fall back to Lossless RGB. HDR is unsupported.

Lossless files can be large, and some players cannot decode all H.264 profiles. Fast, Balanced and High use lossy 4:2:0 encoding. Compare the same original frame in the same viewer. Edited color overrides, incorrectly tagged sources and player settings can still affect the appearance. Re-export older files from their originals to apply these changes.

### CPU, GPU and memory

With **RIFE 4.26 Vulkan** and **Auto GPU**, the GPU generates new frames. The CPU prepares frames and feeds FFmpeg for encoding. When spare memory and CPU cores are available, the streaming worker loads the next source frame and sends a finished frame in the background. The extra two RGB buffers use about 12 MiB at 1080p. No separate switch is needed. The worker keeps the same resolution and model even when memory is tight.

For loops, RiftDesk can keep interpolated RGB frames in memory and replay them when the same two frames appear in the same order at the same interpolation time. This works with RIFE 4.26 Vulkan at 2×, 4×, 8× and 16×. It checks the full source frames and skips scene cuts. The cache uses at most 256 MiB and scales down with free memory.

## Running a source checkout

For **Match source**, use FFmpeg with the zscale filter and libx264. The standalone EXE already includes both.

Start a source build with `py -B desktop.py`. These manual dependencies are for developers and legacy folder releases only. A source checkout needs 64-bit Windows, a Vulkan-capable GPU with working drivers, [Python 3.10 or newer with Tcl/Tk](https://www.python.org/downloads/windows/), and [FFmpeg plus ffprobe](https://ffmpeg.org/download.html#build-windows). It uses the FFmpeg tools on your PATH or beside each other in `bin`. No Python packages are needed for Vulkan. The RIFE 4.26 Vulkan EXE and matching model live together in `bin\vulkan426`. Radeon users do **not** need CUDA or legacy 4.6.

## Rendering options

- **Live preview** shows a sample of the frames being processed after you choose **Start render**. Minimize the window to pause the preview while rendering continues.
- **Adaptive anti-warp** works with standard RIFE 4.26 Vulkan at 2×. It uses matching detail in the original frames to correct some rigid motion and stationary background edges. It can still miss bent limbs and overlapping objects. Compare a short preview with the option on and off.

- **Frame rate** offers multipliers and an **FPS** option. With any RIFE NCNN / Vulkan model, select FPS and type a rate such as 59.94, 60, 120 or 144. Enter up to three decimal places. The target must exceed every input rate and stay within 16× and 480 FPS. The engine renders the nearest whole frame count for the original duration. Custom rates can change the duration by up to half an output frame. Other backends retain the multiplier choices.
- **Preview 3 s** works with one selected clip while the queue is idle. Choose a start point, then **Render preview**. The full-resolution result and source play silently side by side, scaled to fit the window. Pause and use the arrow keys to inspect individual frames. Close the viewer to remove the temporary files. Previewing does not add a job to the export queue.
- **Protect scene cuts** is on by default. RiftDesk detects abrupt changes during decoding and holds the previous image up to the next shot. Check flashes and rapid edits in Preview. Turn protection off in the render panel if a transition is misclassified.
- **Lossless RGB** uses libx264rgb at CRF 0 with the ultrafast preset. It retains the exact rendered 8-bit RGB pixels, including odd dimensions. Files can be much larger and some devices cannot play RGB H.264. Use Fast, Balanced or High for conventional 4:2:0 MP4. Input conversion, generated motion, and audio conversion remain separate from lossless video encoding.
- RIFE NCNN / Vulkan uses exact image matches for stills. At 2×, 4×, 8× and 16× it also reuses repeated frame pairs when this can remove at least 5% of input frames. The renderer keeps every output slot. Inference runs at the original resolution. On systems with enough memory and CPU workers, FFmpeg starts encoding while the GPU is working. Publication waits for final validation. During overlapping work, the encoder timer measures the time left after interpolation.
- **Play latest** opens the most recent completed export when no queue row is selected.

## Rendering

Choose an **AI model**, **Frame rate** and **Export quality** in the right panel. The folder button lets you change where exports go. Choose **Start render** or press **Ctrl+Enter**. The live monitor appears above the queue while work is running. A single clip stays loaded so you can change its settings and export again. Choose **Change videos** to replace it or **Remove** to clear the selection.

**Settings** shows the GPU selection and full output path. **Keep audio** and **Protect scene cuts** are in the render panel. **Setup** lists local models, optional tools and app updates.

- **Cancel active** (or **Esc**) stops the current render without selecting a queue row. Use the queue controls to cancel a selected item or cancel the whole queue.
- Choose a clip, then select a multiplier to see the output FPS. The arrow beside **FPS** opens the full list of multipliers, including **2×, 3×, 4×, 5×, 6×, 8×, 10×, 12×, 16×**. The preview rounds to three decimals; **Rate details** shows exact fractions. **Processing FPS** measures the interpolation stage, including original frames that pass through.
- RIFE normally synthesizes frames on the GPU. FFmpeg uses CPU threads for video and image preparation. The thread budgets adapt to frame size and available RAM; this avoids excess buffering when memory is tight rather than trying to fill RAM. The desktop meter reports whole-system CPU and RAM usage, not GPU use or app-only memory.
- **Fast** tries AMD AMF hardware encoding on Windows and falls back to software H.264 when needed. Above 120 FPS, Fast also uses software H.264. The other MP4 presets use software H.264. Lossless RGB needs FFmpeg with libx264rgb enabled. Export encoding is separate from AI interpolation.
- Default exports: `%USERPROFILE%\Downloads\RiftDesk`. Pick another destination in the app. For a different temporary drive: `RiftDesk.exe --scratch "D:\RiftTemp" --output "D:\RiftExports"`.
- Start with a short clip. Scratch PNGs can use much more space than the MP4. Inputs up to 2 GiB, output up to 60,000 frames or 480 FPS. Higher multipliers take longer and use more temporary space, but they do not slow the clip. Very high output rates may not play smoothly in every player. Variable rates are normalized to constant FPS. Use SDR footage. Interpolation uses 8-bit RGB without transparency. The first audio track can be kept; subtitles are not copied.

## Updating

For the standalone app, choose **Setup → GitHub releases**, download the latest RiftDesk.exe and open it.

## Updates and removal

In the installed or portable EXE, open **Setup → Check for updates**. Allow the download, then confirm installation. RiftDesk checks GitHub’s SHA-256 digest, checks the version, runs a startup test and replaces the current EXE. It restarts automatically. The new EXE includes its matching runtime, models and tools. If startup fails, the updater attempts to restore the previous EXE. Keep room for a second download, backup and expanded cache. Old caches can remain after upgrades. The optional NVIDIA runtime and external TensorRT packages are separate.

Starting with 0.8.2, the updater waits for temporary Windows file locks. If prompted, close other copies of RiftDesk and choose **Retry**. **Cancel** keeps the installed version and discards the download. If an older updater shows **WinError 5**, close RiftDesk and download the [latest EXE](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest/download/RiftDesk.exe). Run it and choose **Install RiftDesk** to update your installation.

For private releases, install GitHub CLI in its standard Windows location and sign in once with `gh auth login` using an account with access. Offline rendering needs no login. Users of the 0.7.1 standalone EXE should download the latest RiftDesk.exe once to enable in-app updates.

To uninstall, open Windows Settings → Apps → Installed apps → RiftDesk → Uninstall. Videos, settings and optional CUDA files are retained.

For older folder installations, use the standalone EXE to migrate to the current build. Open RiftDesk from the Windows Start menu after installing.

## Manual Vulkan setup for source builds

From [the same pinned GitHub release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112), download `windows.zip` (789 MiB). In the extracted release, locate `rife-ncnn-vulkan.exe`, `vcomp140.dll`, and the complete `rife-v4.26` model folder. Put those files into `bin\vulkan426` next to one another, then use **Setup → Check again**. Don't substitute the older 4.6 executable.

## Other engines for source builds

- On a supported **NVIDIA** GPU, [CUDA-SETUP.md](CUDA-SETUP.md) covers the optional Practical-RIFE setup. RiftDesk.exe prefers a local `.venv` if you deliberately created one.

RIFE 4.26 Vulkan upstream: [TNTwise's release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112). Model family: [Practical-RIFE](https://github.com/hzwer/Practical-RIFE).

## Optional Windows interpolation backends for source builds

RiftDesk keeps the existing **RIFE NCNN / Vulkan** and CUDA options. There are
two additional choices in the model selector. A missing dependency is listed
as setup-required. After installing dependencies, restart RiftDesk.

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

## DAIN NCNN / Vulkan (legacy)

Extract the [tested 2021 Windows release](https://github.com/nihui/dain-ncnn-vulkan/releases/tag/20210210)
under `bin/dain`, keeping the `best` model and DLL beside its executable.
The original ZIP's wrapper directory is supported. You can also use
`--dain` and `--dain-model`. The newer 20220728 build crashed on the tested Radeon. The 20210210
build completed an actual GPU render. Prefer RIFE for everyday jobs.

RiftDesk will not silently substitute another engine, fake missing frames,
or save a partial export if one of these options fails.
