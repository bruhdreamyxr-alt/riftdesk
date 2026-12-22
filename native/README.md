# RiftDesk Vulkan stream worker

## Adaptive anti-warp in RiftDesk 1.0

Enable **Adaptive anti-warp** in Motion controls for all six supported model/backend choices and valid frame rates. The original optimized standard RIFE 4.26 Vulkan 2x/4x route is unchanged; other routes use timestamp-aware correction on generated frames. Protected cuts, repeated originals and the final hold are excluded. Use **Match source** to preserve source colors; turn off Adaptive anti-warp to compare unmodified RIFE predictions. Correction varies with motion and no method guarantees warp-free output.

The worker and helper share the signed edge matcher in `ink_motion.h`. A confident direction on a largely stationary background allows a symmetric adjustment of the 4× network inputs at the quarter steps. The frame count, timestamps and midpoint input stay fixed. The renderer uses a steeper occlusion mask on these adjusted predictions. A stronger, unambiguous displacement also allows the CPU helper to recover missing detail using the nearer original frame. It checks local agreement, motion and gradient loss before mixing the displaced sample with the prediction. The foreground detector skips images above 2560 × 1440 pixels in area.

After inference, the CPU examines the source pair and its generated midpoint. A rigid pan can be reconstructed by copying source pixels when a single even displacement explains the entire overlap. For local motion, the native helper matches high-contrast corners in both directions and checks nearby RGB patches, including a border, against both source frames. It only copies pixels where both endpoints support the same change. It avoids blending colors or filtering the full frame. The UI reports how many generated frames were corrected.

On textured shots with a largely stationary background, the helper can also restore an edge pixel when the source pixels match and the surrounding samples show strong agreement. It cannot recover hidden detail or reliably distinguish every scene change, rotation, deforming face or crossing object. Always check a difficult shot in Preview. Original frames stay on the existing export path.

Build the local helper with LLVM-MinGW x64 from the repository root.

~~~powershell
clang -std=c11 -O3 -shared -static -Wall -Wextra -Werror "-Wl,--no-insert-timestamp" native/anti_warp.c -o bin/vulkan426/rift-anti-warp.dll
~~~

The launcher inventory pins both the original optimized DLL and the separate timed DLL. For the timestamp-aware helper, compile current `native/anti_warp.c` to `bin/vulkan426/rift-anti-warp-timed.dll` (use the same compiler command above with the timed output filename), verify its exports and test before updating its inventory hash. Preserve the existing optimized DLL for 2x/4x parity. The source checkout can run the exact pan detector alone if the DLL is absent. For a reproducible 1080p comparison, generate the fixture, export it once with each build at 2× Match source and score the resulting files.

~~~powershell
py -B tests/benchmark_anti_warp.py generate drawings.mkv
py -B tests/benchmark_anti_warp.py score drawings.mkv test3.mp4 test4.mp4
~~~

## Streaming

The Windows x64 worker is restricted to the exact RIFE 4.26 parameter and weights hashes checked in vulkan_stream.py. The distribution keeps the upstream command-line renderer for other models, low memory, incompatible devices and recovery. Set `RIFTDESK_CLASSIC=1` before launching to compare against it.

At binary multipliers, the host can replay predictions for identical ordered pairs. It compares the lossless PNGs, excludes cuts and indexes each prediction by its exact time between the two frames. It asks the worker to hold the corresponding output slots and replaces those placeholders with cached RGB bytes. The cache budget is the smallest of 256 MiB, one sixteenth of free physical memory and the amount available above 2560 MiB. Larger loops use the original file-based reuse path.

One worker owns one model and GPU. It accepts a little-endian header of six 32-bit integers (width, height, source count, output count, inference lanes, folder UTF-16 code units), a UTF-16LE folder name and a byte per output frame for cut holds. It decodes each normalized source PNG once with WIC, retains a rolling pair of frames and their NCNN encoder outputs, and sends packed RGB24 directly to the host. It never reuses a time-dependent flow field. The host verifies the ready and completion signatures, output sizes and count. There is a 120-second idle timeout. CPU, CUDA and other RIFE graphs do not use this worker.

While the GPU interpolates, the CPU can decode upcoming PNGs and send one completed RGB frame to the encoder. With four logical processors and 2 GiB plus four RGB frames of available physical memory and commit headroom, the worker decodes one frame ahead. With six logical processors and 3 GiB plus eight frames of headroom, two decoders can prepare up to three frames ahead, including work in progress. The three incoming buffers and one outgoing buffer together hold about 23.7 MiB at 1920 × 1080. Under memory pressure the worker uses serial input and output. All Vulkan resources stay on the rendering side. The writer finishes each frame before the next write and flushes the last frame before the job trailer.

On machines with at least four logical processors and 3 GiB available memory, RiftDesk can start loading the Vulkan model during source decoding. Each GPU lane keeps its timestep buffer until the value changes. Integrated GPUs with coherent, CPU-visible allocations can read the upload directly. With a single lane, the worker records the new frame's feature extraction and its prediction together.

For 2× Match source exports with a supported YUV format, the host validates the full raw stream but sends only intermediate RGB frames to FFmpeg at source rate. FFmpeg converts each once and duplicates it for the output clock. The existing blend filter replaces the aligned slots with original decoded YUV, including cuts, repeats and the final hold. Other export rates keep the full input stream.

On machines with at least 12 logical processors and enough free memory for ten simultaneous HD frames and the decoder's working buffers, the PNG encoder can use ten threads. The MP4 encoder keeps its existing thread budget.

Set `RIFTDESK_SERIAL_IO=1` before launching to disable the extra overlap for comparison. Run `py -B tests/check_vulkan_io.py C:\Path\To\bin` on a capable Windows machine to compare the staged worker's serial and automatic output for two requests in one process. Add `--reference-bin C:\Stable\bin` to compare the returned bytes with a previous worker on the same GPU.

To compare two worker builds on your own footage, run the following from the source checkout.

~~~powershell
py -B tests/benchmark_vulkan_io.py clip.mp4 C:\Stable\bin C:\Preview\bin --pairs 2
~~~

Each 2× lossless export starts a fresh renderer. The order reverses on alternate pairs. Both workers use one GPU lane, GPU 0, and the same candidate model and FFmpeg tools. The test checks the frame count, decoded RGB hashes and exported audio. A warning or fallback to the classic renderer disqualifies a timing pair. The worker can still disable background I/O under memory pressure, so the result measures the automatic behavior of each build. More trials and different source clips help distinguish a small timing change from normal variation.

## GPU passes

The graph generator replaces forty sequences of multiply, add and leaky ReLU with one GPU dispatch each. It keeps both intermediate half-storage rounding steps and FP32 arithmetic. The NCNN scalar cast patch preserves subnormal half values to match F16C round-toward-zero on the reference build.

Starting in 0.8.2, `RefineInput` prepares all 28 input channels of each of the four RIFE refinement blocks in one dispatch per block. The shader reads the two RGB images, their encoded features, the timestep, the previous block's output and the accumulated motion. It writes directly into the packed layout expected by the next convolution. This avoids writing the full-resolution warped images and concatenated tensors to temporary GPU buffers. Devices with fewer than eight storage buffer bindings per compute stage or descriptor set fall back to the classic renderer.

The model still runs at the original resolution with the original weights, number of refinement blocks and timesteps. The first three refinement blocks already use 8×, 4× and 2× bilinear downsampling. With RIFE's 64-pixel padding and NCNN's half-pixel coordinates, each destination pixel uses the central four source pixels in its region. The shader computes exactly those four warps, including edge clamping and half-storage rounding, then averages horizontally and vertically. It rounds resized flow before scaling. The last block reads every pixel directly at full resolution.

The first flow block now concatenates its inputs after the existing 1/16 resize and uses the worker's padded timestep directly. Each of four FlowUpdate dispatches computes the full motion field and only the auxiliary samples its next refinement will read. FinalBlend reads the pixel shuffle channels directly, warps both images and blends the result. The shaders preserve the half-precision rounding boundaries between operations. Compare raw RGB against a reference worker on the target driver before distributing a new build.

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

Rerun `native/configure.py` after modifying `native/fuse.py` or any shader header, including `flow_update.h` and `final_blend.h`. The script generates the graph from the pinned release model and copies the shader headers into the disposable tree. No external conversion tools are required.

Place rift-vulkan.exe next to bin/vulkan426/rife-ncnn-vulkan.exe. Include third-party license notices and refresh only the corresponding rows of the launcher inventory after checking the build.
