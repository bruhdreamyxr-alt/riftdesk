# RiftDesk 0.8.0 performance and verification

## 1080p lossless benchmark

The native RIFE 4.26 worker completed the tested exports in less time than the [classic Flowframes NCNN executable](https://github.com/n00mkrad/flowframes/tree/3fe2ecb755591201bda5624d97e6c513bfabd611/Pkgs/rife-ncnn). Timing includes source staging, probe, decode, interpolation, concurrent lossless encoding and final file publication. Frame verification took place after timing stopped.

| 1920 × 1080 output | RiftDesk 0.8.0 | Flowframes classic | Reduction in median time |
|---|---:|---:|---:|
| 24 → 48 FPS | 8.00 s | 8.57 s | 6.6% |
| 24 → 96 FPS | 24.75 s | 30.03 s | 17.6% |

The test used a Ryzen 5 7530U with integrated Radeon graphics on Windows and a half-second synthetic movement clip. Both backends ran in the same RiftDesk pipeline using the same full-resolution RIFE 4.26 weights, FFmpeg binaries, GPU 0, audio processing and libx264rgb CRF 0. The Flowframes executable used two inference workers and the classic AutoEncode thread counts. RiftDesk used automatic worker selection. The first 2× run included worker startup. The worker could remain loaded between runs.

Three renders per backend per multiplier ran in interleaved order. The raw results are in [1080p-results.csv](1080p-results.csv). All 432 decoded RGB frames matched the corresponding baseline hashes, and all exported AAC streams had the same SHA-256 digest. This checks equality for this input, renderer, model and hardware combination. The 4× timings varied considerably. Full application launch, Flowframes’ separate VapourSynth backend, longer footage, different graphics drivers and other GPUs were outside this comparison.

A separate 2-second run at 24 → 48 FPS took 29.19 s with RiftDesk and 31.40 s with the classic renderer. All 96 decoded RGB frames and the AAC stream matched between the two exports. This was one run per renderer, excluded from the medians above.

## Repeat the comparison

Use the matching Windows release files and an independently obtained copy of the pinned classic renderer. The test uses the Vulkan worker from the checkout’s bin/vulkan426 folder. The bundled runtime and tools are in the app directory under Setup. Keep the files from the same build together. In a Windows source checkout with the staged bin folder, use these commands.

~~~powershell
ffmpeg -f lavfi -i "testsrc2=size=1920x1080:rate=24:d=0.5" -f lavfi -i "sine=frequency=330:sample_rate=48000:d=0.5" -c:v ffv1 -c:a pcm_s16le motion1080.mkv
py -B tests/benchmark_1080p.py motion1080.mkv C:\Path\To\Flowframes\Pkgs\rife-ncnn\rife-ncnn-vulkan.exe
~~~

For a stronger long-form comparison, vary source motion, noise, scene cuts and held animation frames. Record cold starts separately and use at least five runs for each configuration.
