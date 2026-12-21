# RiftDesk performance and verification

## 0.8.5 Test 4 · Adaptive anti-warp

The private Test 4 build enables Adaptive anti-warp on the standard RIFE 4.26 Vulkan 2× path. The baseline is the unmodified private Test 3 executable. Both use the same model, Vulkan worker, source and FFmpeg. The test calls each extracted bundle's own Python runtime and desktop export pipeline. Timing covers staging through the finished MP4. Preview, first-launch extraction and verification are outside the timer. The benchmark sets both builds to one inference lane because available system memory varied enough to change the automatic lane count.

### Was the predicted motion more accurate?

The [reproducible fixture](../tests/benchmark_anti_warp.py) draws four 1080p animation scenes at 24 FPS. The apps receive only every other frame at 12 FPS. Each export contains 32 original frames, 28 scored midpoints, three transitions and a final hold. The table gives the mean absolute RGB channel error on a 0–255 scale against the withheld frames. Lower is better.

| Scene | Test 3 | Test 4 | Improved midpoints |
|---|---:|---:|---:|
| Fast line art | 0.382533 | 0 | 7/7 |
| Camera pan | 1.984984 | 0 | 7/7 |
| Motion over texture | 1.019966 | 0.917602 | 7/7 |
| Crossing objects | 1.285182 | 0.968859 | 7/7 |
| Overall | 1.168166 | 0.471615 | 28/28 |

Mean error fell by 59.6% on this fixture. The number of individual channel errors of at least 32 fell from 1,765,821 to 661,754. All 32 original frames matched the source exactly. The transitions and final hold matched Test 3. All 112 sampled colors across the generated frames matched their references. Disabling anti-warp reproduced the Test 3 animation MP4 byte for byte.

The compressed version used limited-range BT.709 4:2:0 H.264 at CRF 16. All 32 original YUV frames matched the compressed source. Color tags, 112 flat color samples, transitions and the final hold agreed with Test 3. Compared with the known drawings converted to YUV, mean absolute luma error fell by 10.2% and the two chroma errors fell by 1.5% and 3.2%. Separate moving test patterns with limited BT.709, full SMPTE 170M and unspecified color tags also preserved the sampled colors.

These tests favor rigid motion and high-contrast artwork. Per-frame error can improve while individual pixels get worse. A different clip may receive no corrections, or an incorrect motion estimate can introduce a new artifact.

### How long did the 1080p exports take?

| Input | Test 3 | Test 4 |
|---|---:|---:|
| RGB animation, Test 3 first | 15.03 s | 13.92 s |
| RGB animation, Test 4 first | 12.72 s | 12.95 s |
| RGB animation mean | 13.88 s | 13.43 s |
| Compressed animation, Test 4 first | 12.35 s | 12.79 s |
| Crowd Run, Test 4 first | 52.35 s | 58.47 s |

The two RGB pairs reversed order. The compressed clip ran once per build. Variation between trials is comparable to the small timing differences. The adaptive step adds CPU work and offers no guaranteed speed improvement.

The ten-second Crowd Run clip ran once per build at 12 → 24 FPS on the Ryzen 5 7530U with integrated Radeon graphics. The detector checked 119 moving pairs and made no changes. The two 240-frame MP4 files, including audio, were byte-identical. Test 4 took 6.12 seconds longer in this pair. Separate automatic-resource runs selected different GPU lane counts and were excluded from timing. Their decoded frames and audio also matched.

## 0.8.5 private test · RIFE 4.26 Vulkan

Windows on a Ryzen 5 7530U with integrated Radeon graphics. Each trial used a fresh app process with its own packaged Python, tools, model and worker from the private EXE. Timing includes local staging, probing, decoding, interpolation and MP4 encoding. App extraction, live preview and verification were outside the timer. The input was the ten-second Crowd Run fixture documented below, at 1920 × 1080, 12 → 24 FPS with Match source and audio enabled.

| Trial order | Test 2 | Test 3 |
|---|---:|---:|
| Test 3 first | 57.61 s | 56.63 s |
| Test 2 first | 63.27 s | 49.51 s |
| Mean | 60.44 s | 53.07 s |

Test 3 used 12.2% less time on average across these two pairs. Both builds used two GPU inference lanes throughout the table. Timing varied with system load. Earlier development trials with the Vulkan and export optimizations averaged 49.90 s versus 60.65 s for Test 2. Those trials preceded the final CPU buffering changes and are separate from the packaged results. In a separate low-memory run the prototype switched to one lane and took 111.47 s. That run had 3,934 MiB of available RAM and is outside this two-lane comparison.

All four packaged exports had identical MP4 bytes, including audio and color metadata. The decoded comparison verified the 120 source-aligned YUV frames against the input and all 240 frames against Test 2. Separate limited BT.709, full SMPTE 170M and untagged tests preserved the original frames in both export and comparison playback. Four static color patches per clip showed zero RGB channel change at the sample points across five generated frames each. These are observations on one GPU and driver.

## 0.8.2 · Ten-second 1080p exports

| Input | Rate | Frames | RiftDesk 0.8.2 | Flowframes classic | Less time |
|---|---|---:|---:|---:|---:|
| Synthetic motion | 24 → 48 FPS | 480 | 114.39 s | 295.66 s | 61.3% |
| Crowd Run | 12 → 24 FPS | 240 | 98.23 s | 151.74 s | 35.3% |

All 720 decoded RGB frames and both exported AAC streams matched their respective references byte for byte by SHA-256. This checks the output against the reference renderer on these inputs. Interpolation still predicts new motion, and the RGB conversion and audio processing are shared by both renderers.

These timings preceded the final SDR metadata and comparison-viewer fixes. The two input clips have no declared matrix or primaries. Rechecking both clips after the fix produced identical RGB hashes for all 360 source frames. Separate 1080p tests used limited-range BT.709 and full-range SMPTE 170M video. Every source-aligned frame matched its decoded original in both the Lossless RGB export and the comparison viewer.

Each time is **one cold export** on a Ryzen 5 7530U with integrated Radeon graphics on Windows. Both used full-resolution RIFE 4.26, GPU 0, the same FFmpeg and model files, libx264rgb CRF 0 and AAC. The clock includes staging, probing, decoding, interpolation, encoding and publishing the output file. Frame and audio verification ran afterward. The [raw results](1080p-082.csv) include stage times, thread counts, the SHA-256 of the concatenated per-frame RGB hashes and the SHA-256 of the exported ADTS audio stream.

The reference uses the [Flowframes classic NCNN renderer](https://github.com/n00mkrad/flowframes/tree/3fe2ecb755591201bda5624d97e6c513bfabd611/Pkgs/rife-ncnn) in the 0.8.1 RiftDesk host with the native worker disabled and AutoEncode thread counts of 2:2:4. RiftDesk used the 0.8.2 host with automatic resource selection. The comparison includes changes to PNG compression and the streaming encoder. It does not measure the complete Flowframes desktop app, its VapourSynth or CUDA paths, or performance on other GPUs. The reference runs preceded the RiftDesk runs. Background load and available RAM varied. Use repeated, alternating pairs before extrapolating the timings.

### Isolating the Vulkan worker change

Two additional cold pairs used the same host, one inference lane and the half-second 1080p motion input below. Only the worker changed. The 0.8.1 worker took 15.40 and 12.11 seconds. The 0.8.2 worker took 9.30 and 9.48 seconds. Order reversed on the second pair. All four outputs had the same decoded RGB and AAC hashes. This small sample is separate from the ten-second comparison. See [worker comparison instructions](README.md).

### Inputs and reproduction

The motion pattern is generated at 24 FPS. The crowd fixture uses the first 240 frames of [Xiph's Crowd Run 1080p50 test sequence](https://media.xiph.org/video/derf/), sampled every other frame and retimed to 12 FPS **before** either render. Each input uses a generated tone to verify audio. The commands below assume a local copy of the Y4M file. The footage is not distributed with RiftDesk.

~~~powershell
ffmpeg -f lavfi -i "testsrc2=size=1920x1080:rate=24:d=10" -f lavfi -i "sine=frequency=330:sample_rate=48000:d=10" -c:v ffv1 -threads 4 -c:a pcm_s16le motion10.mkv
ffmpeg -i crowd_run_1080p50.y4m -f lavfi -i "sine=frequency=440:sample_rate=48000:d=10" -vf "trim=end_frame=240,select='not(mod(n,2))',setpts=N/(12*TB)" -r 12 -c:v ffv1 -threads 3 -c:a pcm_s16le crowd10.mkv
~~~

To rerun both renderers in the **current** host, stage the matching bin directory and supply the standalone Flowframes renderer. This holds the PNG predictor constant. Each command checks the count, RGB and audio hashes and rejects native fallback or warnings. Increase `--pairs` for repeated runs.

~~~powershell
py -B tests/benchmark_1080p.py motion10.mkv C:\Path\To\Flowframes\Pkgs\rife-ncnn\rife-ncnn-vulkan.exe --factor 2 --pairs 1 --cold
py -B tests/benchmark_1080p.py crowd10.mkv C:\Path\To\Flowframes\Pkgs\rife-ncnn\rife-ncnn-vulkan.exe --factor 2 --pairs 1 --cold
~~~

## 0.8.0 · 1080p lossless benchmark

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
