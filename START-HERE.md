# RiftDesk Desktop · Windows

1. **Extract the whole ZIP** to a local folder. Use a new folder rather than replacing the browser edition.
2. Double-click **RiftDesk.pyw**. It opens a desktop window, not a browser. If Windows doesn't associate `.pyw` with Python, double-click **Start RiftDesk.cmd** instead.
3. If you see **Setup needed**, open **Setup** and click **Get RIFE 4.26**. It downloads about 12.4 MiB from the pinned upstream release, verifies the files, and places them in the app folder. No administrator access or system-wide install.
4. Choose the included **Samples/RiftDesk Demo 12fps.mp4** or a clip of your own. Start with **RIFE 4.26 Vulkan**, **2×**, **Auto GPU**, and **Fast**. The demo should export at **24 fps**.

RiftDesk needs 64-bit Windows, a Vulkan-capable GPU with working drivers, [Python 3.10 or newer with Tcl/Tk](https://www.python.org/downloads/windows/), and [FFmpeg plus ffprobe](https://ffmpeg.org/download.html#build-windows). It uses the FFmpeg tools on your PATH or beside each other in `bin`. No Python packages are needed for Vulkan. The RIFE 4.26 Vulkan EXE and matching model live together in `bin\vulkan426`. Radeon users do **not** need CUDA or legacy 4.6.

## Rendering

- **Cancel active** (or **Esc**) stops the current render without selecting a queue row. Use the queue controls to cancel a selected item or cancel the whole queue.
- **Source FPS** and **output FPS** are playback rates. **Processing FPS** measures the interpolation stage, including original frames that pass through. Decoding and exporting also take time.
- RIFE normally synthesizes frames on the GPU. FFmpeg uses CPU threads for video and image preparation. The thread budgets adapt to frame size and available RAM; this avoids excess buffering when memory is tight rather than trying to fill RAM. The desktop meter reports whole-system CPU and RAM usage, not GPU use or app-only memory.
- **Fast** tries AMD AMF hardware encoding on Windows and falls back to software H.264 when needed. The other presets use software H.264. Export encoding is separate from AI interpolation.
- Default exports: `%USERPROFILE%\Downloads\RiftDesk`. Pick another destination in the app. For a different temporary drive: `"Start RiftDesk.cmd" --scratch "D:\RiftTemp" --output "D:\RiftExports"`.
- Start with a short clip. Scratch PNGs can use much more space than the MP4. Inputs up to 2 GiB, output up to 60,000 frames or 480 FPS. Variable rates are normalized to constant FPS. Use SDR; output is 8-bit without transparency. The first audio track can be kept; subtitles are not copied.

## Updating

Open **Setup → Check for updates** in RiftDesk to check the pinned private GitHub repository. RiftDesk uses the account already signed in to **GitHub CLI**. Sign in with `gh auth login` in a terminal if you're not signed in; RiftDesk never asks you for a token. Download and install only after the app asks, then reopen RiftDesk. App files update separately from your exports, settings, and AI models.

## Manual Vulkan setup (if your network blocks partial downloads)

From [the same pinned GitHub release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112), download `windows.zip` (789 MiB). In the extracted release, locate `rife-ncnn-vulkan.exe`, `vcomp140.dll`, and the complete `rife-v4.26` model folder. Put those files into `bin\vulkan426` next to one another, then use **Setup → Check again**. Don't substitute the older 4.6 executable.

## Other engines (optional)

- For older **RIFE 4.6**, use [nihui's Windows release](https://github.com/nihui/rife-ncnn-vulkan/releases/tag/20221029). Its EXE and DLLs go in `bin`; its complete model directory goes in `models\rife-v4.6`. Do not mix versions.
- On a supported **NVIDIA** GPU, [CUDA-SETUP.md](CUDA-SETUP.md) covers the optional Practical-RIFE setup. Use the CMD launcher to prefer a local `.venv` if you created one.

RIFE 4.26 Vulkan upstream: [TNTwise's release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112). Model family: [Practical-RIFE](https://github.com/hzwer/Practical-RIFE).
