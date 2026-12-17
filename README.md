# RiftDesk

[**Download RiftDesk.exe for Windows x64**](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest/download/RiftDesk.exe) · [Releases](https://github.com/bruhdreamyxr-alt/riftdesk/releases) · [User guide](START-HERE.md)

**One EXE is enough.** Double-click it and choose **Setup → Sample clip** to try a render. The first launch verifies and unpacks the included files into a per-user cache. Rendering works offline with a compatible Vulkan GPU and driver. No Python, FFmpeg, GitHub CLI or separate model installation is required.

- **36 Vulkan models** from the RIFE v4 family, including standard, Lite, Heavy and Large variants. RIFE 4.26 is selected by default.
- **VapourSynth RIFE and DAIN** with their native tools, plugins and weights.
- **Preview 3 s** to compare motion, protect cuts, and step through a result.
- **Custom FPS** or up to 16× interpolation, capped at 480 FPS and 60,000 output frames.
- **Lossless RGB** video by default. Switch to Fast, Balanced or High for smaller MP4 files and wider playback support.

NVIDIA cards also work with Vulkan. The EXE includes the Practical-RIFE 4.26 checkpoint. The separate **[CUDA runtime](CUDA-SETUP.md)** is optional and only needed for the PyTorch backend.

## Development

Run `py -B desktop.py` in a source checkout. See [source prerequisites](START-HERE.md#running-a-source-checkout) and [Windows packaging](launcher/README.md). Run the tests with `py -B -m unittest discover -s tests -v`. Third-party binaries and models are distributed through Releases and kept out of Git.
