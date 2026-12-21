# RiftDesk

[**Download RiftDesk.exe for Windows x64**](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest/download/RiftDesk.exe) · [Releases](https://github.com/bruhdreamyxr-alt/riftdesk/releases) · [User guide](START-HERE.md)

**One EXE is enough.** Double-click it and choose **Install RiftDesk** to install for your Windows account or **Run portable** to run portable. Drop a video into **Source** or select **Try sample** for a two-second motion study. The first launch verifies and unpacks the included files into a per-user cache. Rendering works offline with a compatible Vulkan GPU and driver. No Python, FFmpeg, GitHub CLI or separate model installation is required.

- **Seven Vulkan models** from RIFE 4.23 through 4.26, including standard, Lite, Heavy and Large variants. RIFE 4.26 is selected by default.
- **VapourSynth RIFE and DAIN** with their native tools, plugins and weights.
- **Preview 3 s** to compare motion, protect cuts, and step through a result.
- **Custom FPS** or up to 16× interpolation, capped at 480 FPS and 60,000 output frames.
- **Match source** color and lossless encoding by default. Untagged raw 24-bit RGB AVI stays in RGB AVI for editing. Choose **Compatible MP4** for smaller files and wider playback support.

NVIDIA cards also work with Vulkan. The EXE includes the Practical-RIFE 4.26 checkpoint. The separate **[CUDA runtime](CUDA-SETUP.md)** is optional and used by both optional NVIDIA backends.

## New in 0.8.5

- **After Effects color fix.** Reopen the original uncompressed 24-bit RGB AVI and select **Match source**. Untagged footage stays in RGB AVI to avoid a shift in brightness and saturation on import. See [matching source colors](START-HERE.md#matching-source-colors) for file sizes and format limits.
- **Compatible MP4** uses H.264 High 4:2:0 for players that reject High 4:4:4. It uses lossy compression. **RGB AVI** provides uncompressed 8-bit RGB for editing.
- **Adaptive anti-warp** can stabilize some rigid motion and stationary background edges with standard RIFE 4.26 Vulkan at 2×. Check complex motion in Preview.

- **AI model** lists the newest versions first, with all 4.26 options together and Vulkan selected by default. This build removes the 4.22 models.
- **Live preview** shows recent frames in the workspace during a render. Minimizing the app or selecting another source stops preview sampling. The encoder always receives the full frames.
- **Match source** keeps the original chroma placement for supported SDR 4:2:0 clips. Preview and export use the same RGB conversion on these clips.
- **Startup** reuses unchanged large models and tools from a previous local build after verification. Updates still download the complete EXE.

## New in 0.8.4

- **Faster startup.** RiftDesk checks bundled files in parallel and ships precompiled Python libraries for the desktop. The opening message stays visible while the workspace loads.
- **More room for video.** The empty queue takes one line and expands when there's a job. Keep audio and Protect scene cuts remain visible on smaller screens.
- **Clearer previews.** The first preview starts as soon as the clip is ready. Match source tells you when a clip will use Lossless RGB instead.

## New in 0.8.3

- **Match source** keeps original frames in their source YUV format for supported SDR videos. It encodes generated frames with the same range, matrix and chroma sampling. Other RGB and unsupported formats use Lossless RGB. See [matching source colors](START-HERE.md#matching-source-colors).
- **Smaller download.** This release removed the older Vulkan renderer and models.
- Update through **Setup → Check for updates**. If your editor has an older export, render again with **Match source** and import the new file.

## New in 0.8.2

- **Color preservation.** SDR exports keep supported source primaries and transfer curves. Lossless RGB stores full-range RGB. The comparison viewer converts both sides to RGB before resizing so colors can be compared on the same basis.
- **Full-resolution interpolation.** The RIFE 4.26 Vulkan worker combines four groups of GPU operations to reduce memory traffic. It keeps the model weights, resolution and intermediate rounding. See the [1080p comparisons](native/BENCHMARKS.md).
- **HD scratch files.** Lossless PNG compression now uses differences between adjacent rows to reduce temporary storage on detailed footage.
- **Repeated motion.** RIFE 4.26 Vulkan can reuse exact predictions in memory for loops at 2×, 4×, 8× and 16×. The cache adapts to available RAM and has a 256 MiB ceiling.
- **Windows updates.** Temporary locks now trigger automatic retries during replacement. For persistent locks, the updater offers **Retry** and **Cancel**. If an older version shows **WinError 5**, close RiftDesk and run the latest installer once. See [updates and removal](START-HERE.md#updates-and-removal).

## New in 0.8.1

![RiftDesk showing a source clip and the new render settings panel](docs/workspace.png)

- **Redesigned workspace.** Drop videos onto the window, see the source frame and adjust the model, frame rate and quality alongside it. The live monitor appears during renders. A single clip stays loaded after export.
- **Compare motion.** Play the source and interpolated video in sync, scrub the timeline or step through individual frames. Select **Try sample** to test the new 12 FPS orbit animation.
- **Settings and setup.** Choose a GPU in **Settings**. Use **Keep audio** and **Protect scene cuts** in the render panel. Open **Setup** to check local tools and updates.
- **CPU and GPU overlap.** RIFE 4.26 Vulkan can prepare the next input frame and send finished RGB frames to FFmpeg while the GPU interpolates. It uses bounded buffers and checks available memory before enabling this work. Speed varies by clip and hardware.

To upgrade from 0.8.0 or later, open **Setup → Check for updates**. Users on 0.7.1 or earlier can download the latest EXE directly.

## New in 0.8.0

- **Windows installation.** Installed copies appear in Start and Windows Settings → Apps. **Setup → Check for updates** verifies the next full EXE, tests its startup and restarts with the new app, runtime, models and tools. Private releases require access through a signed-in GitHub CLI. The optional NVIDIA runtime is kept separately.
- **Faster rendering.** The default 4.26 Vulkan path keeps the model warm for two minutes, shares per-frame GPU features and pipes lossless pixels to FFmpeg. Other models keep the original renderer. The VapourSynth backend now streams directly too. Short renders help tune worker counts to the available GPU queues and memory.
- **Optional NVIDIA acceleration.** CUDA can reuse encoder features. TensorRT 10 is available with additional packages and a compatible NVIDIA driver. See [NVIDIA setup and validation](CUDA-SETUP.md).

## Development

Run `py -B desktop.py` in a source checkout. See [source prerequisites](START-HERE.md#running-a-source-checkout) and [Windows packaging](launcher/README.md). Run the tests with `py -B -m unittest discover -s tests -v`. Third-party binaries and models are distributed through Releases and kept out of Git.
