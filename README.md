# RiftDesk

[**Download RiftDesk.exe for Windows x64**](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest/download/RiftDesk.exe) · [Releases](https://github.com/bruhdreamyxr-alt/riftdesk/releases) · [User guide](START-HERE.md)

**One EXE is enough.** Double-click it and choose **Install RiftDesk** to install for your Windows account or **Run portable** to run portable. Drop a video into **Source** or select **Try sample** for a two-second motion study. The first launch verifies and unpacks the included files into a per-user cache. Rendering works offline with a compatible Vulkan GPU and driver. No Python, FFmpeg, GitHub CLI or separate model installation is required.

- **36 Vulkan models** from the RIFE v4 family, including standard, Lite, Heavy and Large variants. RIFE 4.26 is selected by default.
- **VapourSynth RIFE and DAIN** with their native tools, plugins and weights.
- **Preview 3 s** to compare motion, protect cuts, and step through a result.
- **Custom FPS** or up to 16× interpolation, capped at 480 FPS and 60,000 output frames.
- **Lossless RGB** video by default. Switch to Fast, Balanced or High for smaller MP4 files and wider playback support.

NVIDIA cards also work with Vulkan. The EXE includes the Practical-RIFE 4.26 checkpoint. The separate **[CUDA runtime](CUDA-SETUP.md)** is optional and used by both optional NVIDIA backends.

## New in 0.8.1

![RiftDesk showing a source clip and the new render settings panel](docs/workspace.png)

- **Redesigned workspace.** Drop videos onto the window, see the source frame and adjust the model, frame rate and quality alongside it. The live monitor appears during renders. A single clip stays loaded after export.
- **Compare motion.** Play the source and interpolated video in sync, scrub the timeline or step through individual frames. Select **Try sample** to test the new 12 FPS orbit animation.
- **Settings and setup.** Choose a GPU, audio and scene-cut options in **Settings**. Open **Setup** to check local tools and install updates.
- **CPU and GPU overlap.** RIFE 4.26 Vulkan can prepare the next input frame and send finished RGB frames to FFmpeg while the GPU interpolates. It uses bounded buffers and checks available memory before enabling this work. Speed varies by clip and hardware.

To upgrade from 0.8.0, open **Setup → Check for updates**. The private repository requires GitHub CLI signed in with repository access. Users on 0.7.1 or earlier can download the latest EXE directly.

## New in 0.8.0

- **Windows installation.** Installed copies appear in Start and Windows Settings → Apps. **Setup → Check for updates** verifies the next full EXE, tests its startup and restarts with the new app, runtime, models and tools. Private releases require access through a signed-in GitHub CLI. The optional NVIDIA runtime is kept separately.
- **Faster rendering.** The default 4.26 Vulkan path keeps the model warm for two minutes, shares per-frame GPU features and pipes lossless pixels to FFmpeg. Other models keep the original renderer. The VapourSynth backend now streams directly too. Short renders help tune worker counts to the available GPU queues and memory.
- **Optional NVIDIA acceleration.** CUDA can reuse encoder features. TensorRT 10 is available with additional packages and a compatible NVIDIA driver. See [NVIDIA setup and validation](CUDA-SETUP.md).

## Development

Run `py -B desktop.py` in a source checkout. See [source prerequisites](START-HERE.md#running-a-source-checkout) and [Windows packaging](launcher/README.md). Run the tests with `py -B -m unittest discover -s tests -v`. Third-party binaries and models are distributed through Releases and kept out of Git.
