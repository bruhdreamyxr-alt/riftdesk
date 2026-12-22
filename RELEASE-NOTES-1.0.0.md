# RiftDesk 1.0.0 — The motion update

**Release format:** 1.0.0 public app-only setup uses official installed Python and explicitly approved external providers. It does not redistribute the Python, FFmpeg, upstream RIFE/models or VapourSynth binaries. A full dependency bundle remains a private test artifact only.

RiftDesk 1.0 is a major step forward from 0.8.5. The focus is smoother, more controllable frame interpolation, a cleaner editing workflow, and safer handling of longer or multiple renders. It remains a local Windows frame-interpolation app, not an AI upscaler yet.

**Upgrading from 0.8.x?** Older bundled builds may display `GitHub did not provide a unique RiftDesk.exe release`. This is expected for the new external-tools release: finish current renders and close the old app, then download [RiftDesk-Setup.exe](https://github.com/bruhdreamyxr-alt/riftdesk/releases/download/v1.0.0/RiftDesk-Setup.exe) directly, verify the published SHA-256, and choose Install or Portable. The separate v1 installation leaves the older executable and existing media intact. Approve the first-run dependency setup once; future v1 update notices open the official releases page.

## A workspace built for motion

- A redesigned, responsive interface with five distinct workspaces: **Interpolation**, **Render queue**, **Encoding**, **Settings**, and **Diagnostics**. A clean navigation rail and compact navigation on small windows put the video first. Switch with Alt+1–5 or Ctrl+Tab.
- A larger source preview, grouped motion controls, model and target FPS selection, clear output resolution/frame count/duration estimates, and a dedicated Start render action.
- Obsidian, Midnight and Paper themes, plus your own accent color. Appearance changes instantly and persists after closing the app.
- Better toggle spacing, keyboard focus states, consistent control styling, and a quieter status footer. Windows completion and update notifications now use RiftDesk branding; system notification preferences may suppress banners.

## Interpolation and motion quality

- **Six model/backend choices** (VapourSynth optional; first-run tools installed separately), in recommended family order: RIFE 4.26 NCNN/Vulkan, 4.26 Large NCNN/Vulkan, 4.26 NCNN/VapourSynth, 4.25 NCNN/Vulkan, 4.25 Heavy NCNN/Vulkan and 4.25 Lite NCNN/Vulkan. Standard 4.26 is the recommended starting point. Legacy 4.23/4.24, DAIN and experimental CUDA/TensorRT choices are removed from the desktop picker; GMFSS is not shipped.
- **Adaptive anti-warp** now works across these supported models and their accepted frame rates. The release includes the audited native helper set and accompanying notice/source files; the optimized standard 4.26 Vulkan 2x/4x path remains intact; other routes use timestamp-aware correction. The processing respects protected cuts, repeated original frames and the final hold. Improvement depends on the motion; it cannot reconstruct every occlusion, rotation, or deforming image.
- **Smooth holds** requires the verified native worker and is an optional motion-consistency tool for standard RIFE 4.26 Vulkan at 2x/4x with scene-cut protection. Short repeated drawing groups may be retimed while genuine drawing anchors, audio timing and long holds are preserved. It is off by default.
- Use custom output FPS with supported NCNN/Vulkan models, or model-appropriate multipliers. Output is limited to 16x source rate, 480 FPS and 60,000 frames. Scene-cut protection, live preview and supported Match source color preservation remain available.
- When verified first-party native helpers are present, native Vulkan routing adapts worker lanes to device/queue capacity, resolution, memory band and job size. Sustained measurements tune future compatible jobs without trusting a single warm-up outlier. Bounded processing and worker reuse reduce avoidable overhead; startup reuses verified unchanged cached files and retains full hash verification. Actual speed varies by model, resolution, memory, drivers and compression; no universal percentage improvement is claimed.

## Compare before committing to a render

- **Compare / test** renders a real silent sample with the selected model, rate and motion settings. Choose a short start/length, inspect original and interpolated frames at shared timestamps, scrub, step or loop the playback.
- Short samples are normally 0.25–3 seconds and capped by an estimated raw-output budget and frame limit. Save the actual test render explicitly if you want to keep it; otherwise comparison data is removed after a normal close. Feedback is based on a real result, not a simulated preview.
- **Saved presets** save named models, frame rate, encoding, audio and motion choices. Applying one does not silently change appearance, GPU preference, Discord consent or the export folder.

## A safer render workflow

- Batch import up to six active/importing/waiting jobs. Pause after the current render, resume, move waiting jobs up or down, cancel waiting or active jobs, and retry a failed/cancelled job when its original source is unchanged. Retried jobs use unique output names.
- **Queue recovery** stores unfinished local jobs in an atomic, single-instance journal. After an interruption, review the saved queue; restored jobs remain paused until you resume. Interrupted jobs restart from the beginning, never from an invented mid-frame checkpoint. Source fingerprints include size, modification time and a sampled digest; changed or missing sources are refused. Existing outputs are never silently overwritten.
- **Storage protection** estimates export and temporary working space before staging a batch and accounts for existing reservations. Each required volume keeps a 1 GiB safety reserve; capacity is checked again after decoding and before a file-render fallback, with periodic checks while writes are in progress. RGB AVI video payload is calculated with row padding; audio, container overhead and compressed exports are estimates. Other software can still use space concurrently, so this is protection rather than a guarantee.

## Local diagnostics and privacy

- Diagnostics checks local display adapters/drivers and installed tools only on request. It records bounded safe event categories, and can save a small privacy-conscious JSON report. Paths, media contents, filenames and raw error messages are excluded. Full local job errors remain viewable in the render queue. Nothing uploads automatically.
- Optional Discord Rich Presence is disabled by default. If enabled and configured, it reports rendering stage, model, target FPS and progress to Discord desktop, not media filenames or paths. You can disable it in Settings.
- Anonymous update availability checks do not download or execute updates. From **Settings → Manage tools & updates → Official releases**, review the published version/checksum and explicitly run the new public setup. Rendering works offline after dependency setup.

## Compatibility and known limits

Windows x64, an appropriate Vulkan-capable GPU and current driver, adequate storage and memory are required. Official Python 3.14 x64 with Tcl/Tk is required; the public setup obtains the pinned five NCNN choices directly from their provider with consent. FFmpeg is separately acquired; optional VapourSynth is user-installed/trusted. Native helper capabilities are displayed honestly and disabled if unavailable. The development hardware was AMD Radeon Graphics; NVIDIA and Intel hardware have not received the same hands-on coverage. This is an SDR interpolation tool, not a guarantee of perfectly smooth or artifact-free video. Unsupported HDR, missing color metadata, variable frame rates, abrupt cuts and complex occlusions may require preprocessing or different settings. Match source retains supported color metadata and exact source planes where the normalized timeline allows; generated frames are inferred in 8-bit RGB. Lossless RGB and raw RGB AVI can be large, while compatible MP4 is lossy. Short samples can help you choose settings before rendering a whole video.

## What comes next (planned, not shipped)

- **AI upscaling** with a dedicated workflow and visually verified model choices.
- More interpolation models and backends, evaluated independently for speed, visual fidelity and hardware compatibility before inclusion.
- Further anti-warp research, better temporal consistency on difficult motion and occlusion, and more reliable frame-to-frame quality.
- Continued work on performance, resource use, source-color fidelity and a smoother general editing experience.

## Release validation

The Windows development build ran 246 regression tests (243 passed, 3 skipped for unavailable source-only dependencies). All six model/backend choices completed actual short renders on AMD Radeon graphics. Direct FFmpeg and RIFE provider downloads, SHA-256 checks, launch/cache integrity, and the basic setup workflow were verified. Other hardware and long-form workflows need wider testing. The launcher is not independently code-signed; download from the official repository and compare the published SHA-256.

Thank you for testing RiftDesk and helping shape the first 1.0 release.
