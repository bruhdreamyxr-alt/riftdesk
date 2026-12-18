# RiftDesk Vulkan stream worker

The Windows x64 worker is restricted to the exact RIFE 4.26 parameter and weights hashes checked in vulkan_stream.py. The distribution keeps the upstream command-line renderer for other models, repeated motion loops, low memory, incompatible devices and recovery. Set `RIFTDESK_CLASSIC=1` before launching to compare against it.

One worker owns one model and GPU. It accepts a little-endian header of six 32-bit integers (width, height, source count, output count, inference lanes, folder UTF-16 code units), a UTF-16LE folder name and a byte per output frame for cut holds. It decodes each normalized source PNG once with WIC, retains a rolling pair of frames and their NCNN encoder outputs, and sends packed RGB24 directly to the host. It never reuses a time-dependent flow field. The host verifies the ready and completion signatures, output sizes and count. There is a 120-second idle timeout. CPU, CUDA and other RIFE graphs do not use this worker.

The graph generator replaces forty sequences of multiply, add and leaky ReLU with one GPU dispatch each. It keeps both intermediate half-storage rounding steps and FP32 arithmetic. The NCNN scalar cast patch preserves subnormal half values to match F16C round-toward-zero on the reference build. Changing the toolchain or shaders requires rerunning RGB parity tests.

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

Place rift-vulkan.exe next to bin/vulkan426/rife-ncnn-vulkan.exe. Include third-party license notices and refresh only the corresponding rows of the launcher inventory after checking the build. The generated graph uses the release model as input. No external model conversion tools are required.
