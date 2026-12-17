# RiftDesk Desktop · Windows

1. **Open RiftDesk from the Windows Start menu**, or double-click **RiftDesk.exe** in its installed folder. No terminal or browser opens.
2. For a fresh Windows download, extract the entire RiftDesk-Windows-EXE.zip, then open RiftDesk.exe from the extracted folder. Keep it beside RiftDesk.pyw; the EXE is not a standalone installer.
3. If you see **Setup needed**, open **Setup** and click **Get RIFE 4.26**. It downloads about 12.4 MiB from the pinned upstream release, verifies the files, and places them in the app folder. No administrator access or system-wide install.
4. Choose the included **Samples/RiftDesk Demo 12fps.mp4** or a clip of your own. Start with **RIFE 4.26 Vulkan**, **2×**, **Auto GPU**, and **Fast**. The demo should export at **24 fps**.

RiftDesk needs 64-bit Windows, a Vulkan-capable GPU with working drivers, [Python 3.10 or newer with Tcl/Tk](https://www.python.org/downloads/windows/), and [FFmpeg plus ffprobe](https://ffmpeg.org/download.html#build-windows). It uses the FFmpeg tools on your PATH or beside each other in `bin`. No Python packages are needed for Vulkan. The RIFE 4.26 Vulkan EXE and matching model live together in `bin\vulkan426`. Radeon users do **not** need CUDA or legacy 4.6.

## Rendering

**New render** holds your source, multiplier, and output FPS preview. **Render monitor** shows the active stage, progress, processing FPS, and cancellation. Use **Render queue** to find completed outputs or manage pending jobs. **Settings** holds the interpolation model, export preset, GPU, and audio options.

- **Cancel active** (or **Esc**) stops the current render without selecting a queue row. Use the queue controls to cancel a selected item or cancel the whole queue.
- Choose a clip, then switch **Multiplier** to preview the playback rate before rendering. Presets: **2×, 3×, 4×, 5×, 6×, 8×, 10×, 12×, 16×**. The preview rounds to three decimals; **Rate details** shows exact fractions. **Processing FPS** measures the interpolation stage, including original frames that pass through.
- RIFE normally synthesizes frames on the GPU. FFmpeg uses CPU threads for video and image preparation. The thread budgets adapt to frame size and available RAM; this avoids excess buffering when memory is tight rather than trying to fill RAM. The desktop meter reports whole-system CPU and RAM usage, not GPU use or app-only memory.
- **Fast** tries AMD AMF hardware encoding on Windows and falls back to software H.264 when needed. Above 120 FPS, Fast also uses software H.264. The other presets use software H.264. Export encoding is separate from AI interpolation.
- Default exports: `%USERPROFILE%\Downloads\RiftDesk`. Pick another destination in the app. For a different temporary drive: `RiftDesk.exe --scratch "D:\RiftTemp" --output "D:\RiftExports"`.
- Start with a short clip. Scratch PNGs can use much more space than the MP4. Inputs up to 2 GiB, output up to 60,000 frames or 480 FPS. Higher multipliers take longer and use more temporary space, but they do not slow the clip. Very high output rates may not play smoothly in every player. Variable rates are normalized to constant FPS. Use SDR; output is 8-bit without transparency. The first audio track can be kept; subtitles are not copied.

## Updating

Open **Setup → Check for updates** in RiftDesk to check the pinned private GitHub repository. RiftDesk uses the account already signed in to **GitHub CLI**. Sign in with `gh auth login` in a terminal if you're not signed in; RiftDesk never asks you for a token. Download and install only after the app asks, then reopen RiftDesk. App files update separately from your launcher, exports, settings, and AI models. If you installed a copy before 0.4 and still use the old shortcut, use the Windows Start menu to open the EXE edition once it is installed.

## Manual Vulkan setup (if your network blocks partial downloads)

From [the same pinned GitHub release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112), download `windows.zip` (789 MiB). In the extracted release, locate `rife-ncnn-vulkan.exe`, `vcomp140.dll`, and the complete `rife-v4.26` model folder. Put those files into `bin\vulkan426` next to one another, then use **Setup → Check again**. Don't substitute the older 4.6 executable.

## Other engines (optional)

- For older **RIFE 4.6**, use [nihui's Windows release](https://github.com/nihui/rife-ncnn-vulkan/releases/tag/20221029). Its EXE and DLLs go in `bin`; its complete model directory goes in `models\rife-v4.6`. Do not mix versions.
- On a supported **NVIDIA** GPU, [CUDA-SETUP.md](CUDA-SETUP.md) covers the optional Practical-RIFE setup. RiftDesk.exe prefers a local `.venv` if you deliberately created one.

RIFE 4.26 Vulkan upstream: [TNTwise's release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112). Model family: [Practical-RIFE](https://github.com/hzwer/Practical-RIFE).

# Optional Windows interpolation backends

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
