# RiftDesk 1.0.5

**Frame interpolation with a workflow built for video editing.** Turn lower-frame-rate footage into higher-frame-rate video with local RIFE inference, precise output controls, real motion previews and a dedicated render queue.

[Download v1.0.5 (Windows)](https://github.com/bruhdreamyxr-alt/riftdesk/releases/download/v1.0.5/RiftDesk-Setup.exe) | [Releases](https://github.com/bruhdreamyxr-alt/riftdesk/releases) · [First-run guide](START-HERE.md) · [What's new in 1.0](RELEASE-NOTES-1.0.0.md) · [Render controls and reliability 1.0.5](RELEASE-NOTES-1.0.5.md) | [Shortcut repair 1.0.4](RELEASE-NOTES-1.0.4.md) · [Signed updates 1.0.3](RELEASE-NOTES-1.0.3.md) · [One-click setup 1.0.2](RELEASE-NOTES-1.0.2.md) · [Legacy migration](RELEASE-NOTES-1.0.1.md) · [Security and third-party notices](THIRD-PARTY-NOTICES.md)

> **Release format:** the public distribution is `RiftDesk-Setup.exe`, a small native Windows launcher with the app's own files. It does not redistribute Python, FFmpeg, upstream RIFE/model binaries, VapourSynth or Microsoft runtime DLLs. The public setup requires an official installed Python and explicitly approved local dependencies. Builds are verified before launch; installer/update publication is handled by the maintainer after review. Full dependency-bundled EXEs are for private local testing only.

**Upgrading from 1.0.0–1.0.2?** Install 1.0.5 once from the official Releases page to establish the trusted update key. Future signed releases appear under **Settings → Check for updates**. Finish active renders and pause waiting jobs before opening verified setup.

**Upgrading from official 0.8.5?** The 1.0.1-and-later compatibility bridge restores the old Check for updates path. Finish current renders, then use **Setup -> Check for updates** and confirm the migration. The legacy-only `RiftDesk.exe` bridge preserves the exact previous executable before opening the new setup. If setup is cancelled or cannot start, the updater restores 0.8.5. Private/test versions should instead use [RiftDesk-Setup.exe](https://github.com/bruhdreamyxr-alt/riftdesk/releases/download/v1.0.5/RiftDesk-Setup.exe) directly. The prior 1.0.0 release may have displayed `GitHub did not provide a unique RiftDesk.exe release`; 1.0.1 resolves discovery for official 0.8.5.

## The workspace

![RiftDesk 1.0 workspace before selecting a source](docs/workspace-1.0.png)

| Interpolation | Render queue | Encoding | Settings | Diagnostics |
| --- | --- | --- | --- | --- |
| Source preview, model, rate, live render progress and cancellation, real test rendering and saved presets | Batch jobs, reordering, pause/resume, retry and interruption recovery | Output format, audio and destination | Appearance, GPU preference, Discord and tool setup | Local tool/GPU status and optional privacy-safe reports |

- **Motion comparison:** render a short silent test sample using the actual selected settings; compare synchronized original and interpolated frames, scrub, step or play. Keep the test render only when you choose Save.
- **Customizable design:** Obsidian, Midnight and Paper, custom accent colors, responsive layout and keyboard navigation (Alt+1–5).
- **Output control:** multiplier or custom FPS where supported; source-to-output estimates and up to six queued/importing/active jobs. Preserve supported source color formats with Match source, or choose compatible H.264, Lossless RGB or RGB AVI.
- **Safer rendering:** storage estimates, 1 GiB per-volume reserve, guarded copies and exports, explicit queue recovery, and no silent overwrite. Interrupted jobs restart from the beginning and restored jobs remain paused.
- **Notifications:** RiftDesk-branded completion/update alerts without media filenames. Optional Discord Rich Presence is off by default.

## Interpolation models

| Model/backend | Role |
| --- | --- |
| RIFE 4.26 NCNN / Vulkan | Recommended starting point; optimized native helper path where verified helpers are present |
| RIFE 4.26 Large NCNN / Vulkan | Larger model variant |
| RIFE 4.26 NCNN / VapourSynth | Optional externally installed runtime and compatible plugins |
| RIFE 4.25 NCNN / Vulkan | Alternative model |
| RIFE 4.25 Heavy NCNN / Vulkan | Larger inference variant |
| RIFE 4.25 Lite NCNN / Vulkan | Lighter inference variant |

The five NCNN model variants are available through the pinned TNTwise provider setup. VapourSynth is optional and can be obtained through the verified managed provider setup or approved manually. Legacy RIFE 4.23/4.24, DAIN and experimental CUDA/TensorRT options are hidden. GMFSS is not included.

The release includes the three audited native helper binaries with source and license notices. Once verified, they enable optimized standard RIFE 4.26 interpolation, Adaptive anti-warp across the supported models/rates, and Smooth holds on its compatible settings. In a stripped developer/app-only build without those helpers, the app clearly identifies the classic NCNN path and disables unsupported motion switches rather than silently dropping the requested correction. No model can guarantee zero warping or perfectly reconstruct occluded detail.

## Getting started (Windows x64)

1. Install **official CPython 3.14 x64 with Tcl/Tk** from [python.org](https://www.python.org/downloads/windows/) if not present. The launcher checks the installed Python executable/DLL's Authenticode trust, publisher, architecture and version and tests Tk. It does not install Python or elevate privileges.
2. Download `RiftDesk-Setup.exe` from the official [v1.0.5 release](https://github.com/bruhdreamyxr-alt/riftdesk/releases/tag/v1.0.5). Verify its SHA-256 against the release information. Open it and choose per-user installation or portable mode. Older bundled installations are left in place.
3. Open **Settings → Manage tools**. Choose **Get everything** to acquire all missing verified components with one consent, or **Get media tools** for the pinned [Gyan FFmpeg 8.1.1](https://github.com/GyanD/codexffmpeg/releases/tag/8.1.1) download (about 240.5 MiB), **Get RIFE models** for the pinned [TNTwise 20250112 release](https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112) selection (about 81.2 MiB), or explicitly select trusted installed FFmpeg tools. Get everything includes compatible managed VapourSynth (about 70.5 MiB) when its existing VC++ runtime prerequisite is met. All three total about 392.2 MiB; the consent lists storage allowance and skips already verified components. Downloads are opt-in, hash-verified, bounded and stored separately from the app cache; no system install or PATH changes.
4. Choose **Try sample** or add an SDR video. Start with RIFE 4.26, 2x, Auto GPU and Match source. Use Compatible MP4 for everyday playback and smaller files. Check a short sample on difficult motion before starting a full render.

![First-run setup with the verified native worker and motion helpers](docs/provider-setup-1.0.png)

5. Optional: choose **Get VapourSynth** (also included in Get everything), or manually install and approve a compatible [VapourSynth](https://www.vapoursynth.com/doc/installation.html) runtime, [IMWRI](https://github.com/vapoursynth/vs-imwri/releases/tag/R2), and [RIFE plugin + weights](https://github.com/styler00dollar/VapourSynth-RIFE-ncnn-Vulkan/releases/tag/r9_mod_v33). See the first-run guide for exact filenames. This external runtime may load native plugins, so only approve an installation you trust.

A Vulkan-capable AMD, Intel or NVIDIA GPU with a current driver is required; hands-on testing has focused on AMD Radeon Graphics, not every device or codec. SDR only; outputs up to 16x source rate, 480 FPS and 60,000 frames. Raw RGB AVI and fallback temporary PNGs can require significant storage.

## Security and privacy

- The launcher does not execute downloads, install drivers, use bundled credentials, elevate, or search arbitrary PATH entries for Python. It accepts official locally installed Python after cached Authenticode validation and a Tcl/Tk check. This is not live revocation or whole-runtime attestation; keep Python, Windows and GPU drivers current.
- RiftDesk's managed providers are pinned, fetched over HTTPS, checked against expected hashes and bounded before publication. Unexpected files, links and changed managed providers fail closed. Manually approved external tools are fingerprinted, not audited or sandboxed; they can execute their surrounding runtime/DLLs. Prefer the verified provider option.
- The app's separate versioned cache verifies all allowed files and refuses unexpected entries. User presets, tools, recovery data and exports stay outside that cache. Nothing automatically removes your media.
- Source videos are processed locally. Diagnostic reports exclude filenames, paths, media contents and raw error messages. Discord activity is opt-in and limited to rendering status. Public update checks read anonymous release metadata. From 1.0.3, Settings verifies the signed release manifest with a pinned RSA public key, downloads and checks the setup only with consent, and opens the verified setup only after a separate confirmation. Unsigned/unverified releases are never executed by the updater.
- These controls reduce accidental corruption and unsafe dependency selection, not all threats from malware already running as your Windows user. Review external providers and licensing terms before use.

## Roadmap

- **AI upscaling** with a dedicated workflow.
- Additional interpolation models and backends, individually evaluated for quality, speed and support.
- More temporal-consistency and anti-warp research, especially occlusions and complicated motion.
- Continued source-color fidelity, rendering performance and usability improvements.

These are planned, not features already shipped.

## Development

Use official CPython 3.14 x64 with Tcl/Tk. From a trusted source checkout, run `py -3.14 -B desktop.py`. For the external-tools release build run `py -3.14 -B launcher/build_public.py <new-output-dir>/RiftDesk-Setup.exe`. Optional audited native helper packaging and first-party cache validation are documented in [launcher/README.md](launcher/README.md). `launcher/build_standalone.py --private-test` is only for approved private local test payloads; do not publish the dependency bundle. Run source tests using `py -3.14 -B -m unittest discover -s tests -v`.

See [third-party notices](THIRD-PARTY-NOTICES.md) for exact component provenance and obligations.

## Updating from official 0.8.5

Use the old app's **Setup → Check for updates** to migrate once to the current release. The asset `RiftDesk.exe` is an explicitly compatible migration bridge that preserves the exact verified official 0.8.5 executable before opening the real new setup. If you decline or setup cannot start, the legacy updater restores the old executable. Always use `RiftDesk-Setup.exe` for new installs and manual fallback updates. Unknown/private legacy versions should use the setup directly. [Migration details](RELEASE-NOTES-1.0.1.md).
