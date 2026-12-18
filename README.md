# RiftDesk

[**Download RiftDesk.exe for Windows x64**](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest/download/RiftDesk.exe) · [Releases](https://github.com/bruhdreamyxr-alt/riftdesk/releases) · [User guide](START-HERE.md)

**One EXE is enough.** Double-click it and choose **Install RiftDesk** to install for your Windows account or **Run portable** to run portable. Drop a video into **Source** or select **Try sample** for a two-second motion study. The first launch verifies and unpacks the included files into a per-user cache. Rendering works offline with a compatible Vulkan GPU and driver. No Python, FFmpeg, GitHub CLI or separate model installation is required.

- **36 Vulkan models** from the RIFE v4 family, including standard, Lite, Heavy and Large variants. RIFE 4.26 is selected by default.
- **VapourSynth RIFE and DAIN** with their native tools, plugins and weights.
- **Preview 3 s** to compare motion, protect cuts, and step through a result.
- **Custom FPS** or up to 16× interpolation, capped at 480 FPS and 60,000 output frames.
- **Lossless RGB** video by default. Switch to Fast, Balanced or High for smaller MP4 files and wider playback support.

NVIDIA cards also work with Vulkan. The EXE includes the Practical-RIFE 4.26 checkpoint. The separate **[CUDA runtime](CUDA-SETUP.md)** is optional and used by both optional NVIDIA backends.

## Desktop preview

The preview puts the source video, frame rate, output quality and queue in one workspace. Choose **Preview 3 s** for synchronized playback and frame stepping. A single video stays loaded after you start a render, so you can compare settings or queue another export. **Settings** includes GPU selection, audio and scene cuts. **Setup** lists installed tools and updates.

The GitHub download above points to the latest stable release. The redesigned workspace is available in the local preview build.

## New in 0.8.0

- **Windows installation.** Installed copies appear in Start and Windows Settings → Apps. **Setup → Check for updates** verifies the next full EXE, tests its startup and restarts with the new app, runtime, models and tools. Private releases require access through a signed-in GitHub CLI. The optional NVIDIA runtime is kept separately.
- **Faster rendering.** The default 4.26 Vulkan path keeps the model warm for two minutes, shares per-frame GPU features and pipes lossless pixels to FFmpeg. Other models keep the original renderer. The VapourSynth backend now streams directly too. Short renders help tune worker counts to the available GPU queues and memory.
- **Optional NVIDIA acceleration.** CUDA can reuse encoder features. TensorRT 10 is available with additional packages and a compatible NVIDIA driver. See [NVIDIA setup and validation](CUDA-SETUP.md).

## Development

Run `py -B desktop.py` in a source checkout. See [source prerequisites](START-HERE.md#running-a-source-checkout) and [Windows packaging](launcher/README.md). Run the tests with `py -B -m unittest discover -s tests -v`. Third-party binaries and models are distributed through Releases and kept out of Git.
