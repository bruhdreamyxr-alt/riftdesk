# Practical-RIFE 4.26 on Windows (optional NVIDIA backend)

## Single-file Windows release

Use **RIFE 4.26 · NCNN / Vulkan** for offline rendering with just RiftDesk.exe, including on NVIDIA GPUs. The EXE includes all supported Vulkan models and the Practical-RIFE 4.26 weights.

Both optional NVIDIA backends use **RiftDesk-CUDA-runtime.zip** from [the latest release](https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest). With a compatible NVIDIA GPU and CUDA 13 driver, open **Setup → Import CUDA ZIP** and select the ZIP as downloaded. RiftDesk verifies SHA-256 before extracting it under %LOCALAPPDATA%/RiftDesk/CUDA. Allow 3.5 GB free in addition to the archive. Select **RIFE v4.26 · CUDA / Practical-RIFE** in Settings. This runtime includes Python 3.11, PyTorch 2.9.1 with CUDA 13.0, torchvision, NumPy and OpenCV.

CPU checks covered the original and cached models, ONNX export, and ONNX Runtime inference. CUDA and TensorRT execution still need testing on NVIDIA hardware.

## Experimental TensorRT 10 backend

This mode runs the full-size RIFE 4.26 network in FP32. It disables TF32 and does not request reduced precision, even with the Fast video preset. Use the standard Vulkan renderer for offline use with no additional setup.

1. Complete the CUDA ZIP setup and try an ordinary CUDA export first.
2. Install 64-bit Python 3.11 with pip if needed for this one-time setup. Use the following PowerShell commands to put the optional [NVIDIA TensorRT](https://pypi.org/project/tensorrt-cu13/10.14.1.48/) and [ONNX](https://pypi.org/project/onnx/1.19.1/) packages alongside the portable environment. Allow several GB for dependencies and build caches. Installation requires a network connection.

   ```powershell
   $packages = Join-Path $env:LOCALAPPDATA "RiftDesk\TensorRT\py311-cu13"
   py -3.11 -m pip install --target $packages "tensorrt-cu13==10.14.1.48" "onnx==1.19.1" "numpy==2.2.6"
   ```

3. Restart RiftDesk, select **TensorRT** in Settings and render a short moving clip. For a source checkout, install the same packages into the Python 3.11 CUDA virtual environment using its own pip without the `--target` argument.

The renderer does not install packages or download engines. On first use it exports a fixed-size ONNX graph from the local checkpoint, builds an engine, then caches it under `%LOCALAPPDATA%\RiftDesk\TensorRT\engines`. The build can take several minutes. Different padded resolutions, GPU models and runtime versions can require separate builds. Only use engines created locally. To reclaim space, close RiftDesk and remove its generated `.plan` files in that folder.

RiftDesk compares sample frames against the original PyTorch implementation during the render. Lossless RGB requires exact equality of the checked 8-bit RGB values. For explicitly selected TensorRT with a compressed output preset, each checked channel can differ by at most one 8-bit level and the mean absolute difference must be at most 0.01 levels. A failed check or recoverable engine error switches to the original PyTorch implementation and reports a warning. These are sample checks. They cannot guarantee pixel identity on untested frames or across GPU drivers. For strict reproducibility keep the same backend, model, GPU and driver.

## Manual setup for a source checkout

Use this route for the **4.26** checkpoint. It is separate from the prebuilt Vulkan program and requires an NVIDIA GPU with a working CUDA driver. The [official model list](https://github.com/hzwer/Practical-RIFE#trained-model) lists 4.26 as the highest numbered standard model at the time of this build; the author recommends 4.25 for most scenes. A newer release number does not guarantee faster or better output. No models, GPU drivers or Python packages are included.

## One-time setup

1. Install Python **3.11 x64** (3.10 is also supported here), plus FFmpeg and FFprobe as described in START-HERE.md. In the extracted RiftDesk folder, open PowerShell and run:

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   ```

2. Use the [official PyTorch installer selector](https://pytorch.org/get-started/locally/) for Windows, Pip, Python and a supported **CUDA** option. In its install command replace the leading `pip` or `pip3` with `.\.venv\Scripts\python.exe -m pip`. Install the matching **torch and torchvision** builds, not CPU-only builds. Use current supported versions, PyTorch 2.6 or newer. Then run:

   ```powershell
   .\.venv\Scripts\python.exe -m pip install numpy opencv-python
   .\.venv\Scripts\python.exe -c "import torch, torchvision, cv2, numpy; print('CUDA available:', torch.cuda.is_available())"
   ```

   Expect `CUDA available: True`. This adapter runs the upstream network directly with its own PNG I/O, so it does not use the video demo's MoviePy, sk-video or tqdm dependencies.

3. Get the [official Practical-RIFE source](https://github.com/hzwer/Practical-RIFE) and extract it as **Practical-RIFE** alongside `app.py`. From that repository's [trained model list](https://github.com/hzwer/Practical-RIFE#trained-model), download **4.26** (standard, not heavy). Copy the model archive's Python files and `flownet.pkl` together into the checkout's `train_log` folder. Avoid an extra nested directory:

   ```text
   RiftDesk/
     app.py
     latest.py
     .venv/Scripts/python.exe
     Practical-RIFE/
       inference_video.py
       model/
         loss.py
         warplayer.py
         ...other official project files...
       train_log/
         RIFE_HDv3.py
         IFNet_HDv3.py
         flownet.pkl
         ...other files from the model archive...
   ```

   **Only use trusted upstream files.** The checkout and the archive contain executable Python code, not just weights. The worker is a separate process for clean cancellation, not a security sandbox. The app checks the 4.26 weights against the following expected SHA-256 before attempting to load them:

   ```text
   45c7f74156704769dc9f85cfcaf8552e1e926f9399dcfa3a553dee88fac6f53f
   ```

   This is a consistency check against [public 4.26 file metadata](https://huggingface.co/lopi999/rife_v4.26/blob/main/flownet.pkl) and [independent comparison notes](https://github.com/HerRei/local-upscale/blob/main/docs/model-licenses.md), **not** an upstream signature or authentication of the Python source. It will reject repacked or different weights. The worker requests PyTorch's weights-only loading mode. Simply renaming another model does not work.

4. Double-click **Start RiftDesk.cmd**. It prefers the local `.venv`. Select the **4.26 / CUDA** backend and try a short clip at **2×** first. Initial setup checks inspect the files and installed modules; only the first real job confirms CUDA, compatible dependencies and a successful model load. If more than one GPU is present, use the CUDA device index, not necessarily the same number as a Vulkan device.

## Performance notes

- RiftDesk reuses each 4.26 input frame's image features across neighboring pairs and timesteps. Flow and blending are recomputed for every generated frame. The CUDA feature cache must match the original implementation on checked pixels in all presets.
- On the standard CUDA backend, Fast attempts mixed precision on GPUs with CUDA capability 7.0 or newer. For images with a longest edge of at least 2560 pixels it uses 0.5 model scale, retaining the original output dimensions. Balanced, High and Lossless RGB use the full-size model with float32 input.
- A short warm-up is normal. Processing FPS counts completed output frames (including original samples), not just generated in-between frames. The live rate follows recent writes; the final rate includes worker startup and disk I/O. It is **not** an expected playback rate or a guarantee of speed on your GPU.
- Use local SSD storage for the working folder. Output holds the final source frame for the final source-frame interval, so 2×, 3× and 4× maintain the original duration. The adapter overlaps frame input and PNG output with inference and reuses original images when possible.
- If you run out of GPU memory, close other GPU-heavy apps or use a lower-resolution input. A 2× multiplier reduces overall work but does not necessarily lower peak VRAM. For non-NVIDIA hardware use the separate Vulkan instructions.
