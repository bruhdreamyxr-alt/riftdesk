# RiftDesk Vulkan stream worker

The Windows x64 worker is restricted to the exact RIFE 4.26 parameter and weights hashes checked in vulkan_stream.py. The distribution keeps the upstream command-line renderer for other models, low memory, incompatible devices and recovery. Set `RIFTDESK_CLASSIC=1` before launching to compare against it.

At binary multipliers, the host can replay predictions for identical ordered pairs. It compares the lossless PNGs, excludes cuts and indexes each prediction by its exact time between the two frames. It asks the worker to hold the corresponding output slots and replaces those placeholders with cached RGB bytes. The cache budget is the smallest of 256 MiB, one sixteenth of free physical memory and the amount available above 2560 MiB. Larger loops use the original file-based reuse path.

One worker owns one model and GPU. It accepts a little-endian header of six 32-bit integers (width, height, source count, output count, inference lanes, folder UTF-16 code units), a UTF-16LE folder name and a byte per output frame for cut holds. It decodes each normalized source PNG once with WIC, retains a rolling pair of frames and their NCNN encoder outputs, and sends packed RGB24 directly to the host. It never reuses a time-dependent flow field. The host verifies the ready and completion signatures, output sizes and count. There is a 120-second idle timeout. CPU, CUDA and other RIFE graphs do not use this worker.

While the GPU interpolates, the CPU can decode one upcoming PNG and send one completed RGB frame to the encoder. The two RGB buffers together hold about 11.9 MiB at 1920 × 1080. At job start this needs at least four logical processors and at least 2 GiB plus four RGB frame sizes of available physical memory and commit headroom. Otherwise the worker uses serial input and output. All Vulkan resources stay on the rendering side. The writer finishes each frame before the next write and flushes the last frame before the job trailer.

Set `RIFTDESK_SERIAL_IO=1` before launching to disable the extra overlap for comparison. Run `py -B tests/check_vulkan_io.py C:\Path\To\bin` on a capable Windows machine to compare the staged worker's serial and automatic output for two requests in one process.

To compare two worker builds on your own footage, run the following from the source checkout.

~~~powershell
py -B tests/benchmark_vulkan_io.py clip.mp4 C:\Stable\bin C:\Preview\bin --pairs 2
~~~

Each 2× lossless export starts a fresh renderer. The order reverses on alternate pairs. Both workers use one GPU lane, GPU 0, and the same candidate model and FFmpeg tools. The test checks the frame count, decoded RGB hashes and exported audio. A warning or fallback to the classic renderer disqualifies a timing pair. The worker can still disable background I/O under memory pressure, so the result measures the automatic behavior of each build. More trials and different source clips help distinguish a small timing change from normal variation.

## GPU passes

The graph generator replaces forty sequences of multiply, add and leaky ReLU with one GPU dispatch each. It keeps both intermediate half-storage rounding steps and FP32 arithmetic. The NCNN scalar cast patch preserves subnormal half values to match F16C round-toward-zero on the reference build.

Starting in 0.8.2, `RefineInput` prepares all 28 input channels of each of the four RIFE refinement blocks in one dispatch per block. The shader reads the two RGB images, their encoded features, the timestep, the previous block's output and the accumulated motion. It writes directly into the packed layout expected by the next convolution. This avoids writing the full-resolution warped images and concatenated tensors to temporary GPU buffers. Devices with fewer than eight storage buffer bindings per compute stage or descriptor set fall back to the classic renderer.

The model still runs at the original resolution with the original weights, number of refinement blocks and timesteps. The first three refinement blocks already use 8×, 4× and 2× bilinear downsampling. With RIFE's 64-pixel padding and NCNN's half-pixel coordinates, each destination pixel uses the central four source pixels in its region. The shader computes exactly those four warps, including edge clamping and half-storage rounding, then averages horizontally and vertically. It rounds resized flow before scaling. The last block reads every pixel directly at full resolution. The final output warps and blending remain upstream operations.

Changing the toolchain or shaders requires rerunning RGB parity tests. Compare against a previously validated worker using the benchmark above, including footage with fast motion and non-multiple-of-64 dimensions such as 1920 × 1080. The serial I/O check alone cannot detect shader differences between builds.

## Build

Use a disposable build tree. The configuration script edits the staged NCNN scalar conversion in place. Use the following directories and revisions.

- `rife/` contains the source files directly from [TNTwise src](https://github.com/TNTwise/rife-ncnn-vulkan/tree/5eea93c6e7079dda69d7a0ce9c1106ff5e641143/src).
- `ncnn/` contains [NCNN b4ba207](https://github.com/Tencent/ncnn/tree/b4ba207c18d3103d6df890c0e3a97b469b196b26). Place [glslang 86ff4bc](https://github.com/KhronosGroup/glslang/tree/86ff4bca1ddc7e2262f119c16e7228d0efb67610) in `ncnn/glslang/`.
- Use the Vulkan SDK import library and [Vulkan headers 1.3.290](https://github.com/KhronosGroup/Vulkan-Headers/tree/v1.3.290). Use the pinned model from the release with its original line endings.
- The release was built with LLVM-MinGW UCRT x64, Ninja and CMake 3.31.6. From the source checkout with those tools on PATH, point `$tree` at the staged dependencies, `$model` at the unmodified flownet.param and `$sdk` at the Windows Vulkan SDK.

~~~powershell
py -B native/configure.py $tree $model
cmake -S $tree -B "$tree/build" -GNinja -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_BUILD_TYPE=Release "-DCMAKE_CXX_FLAGS_RELEASE=-O1 -DNDEBUG" -DNCNN_OPENMP=OFF -DNCNN_RUNTIME_CPU=OFF -DNCNN_AVX=OFF -DNCNN_SSE2=OFF "-DVulkan_INCLUDE_DIR=$sdk/Include" "-DVulkan_LIBRARY=$sdk/Lib/vulkan-1.lib"
ninja -C "$tree/build" -j 5 rift-vulkan
~~~

Rerun `native/configure.py` after modifying `native/fuse.py`, `native/residual.h` or `native/refine.h`. The script generates the graph from the pinned release model and copies the shader headers into the disposable tree. No external conversion tools are required.

Place rift-vulkan.exe next to bin/vulkan426/rife-ncnn-vulkan.exe. Include third-party license notices and refresh only the corresponding rows of the launcher inventory after checking the build.
