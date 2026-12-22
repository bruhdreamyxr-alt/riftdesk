# RiftDesk 1.0.5 - Render reliability hotfix

- A live progress bar and Cancel render button are now visible directly under the source preview during rendering, with overall progress, frames processed, processing FPS, elapsed time and estimated remaining interpolation time. Estimating and finalizing are distinguished from a numeric ETA.
- Balanced encoding is now the default for new sessions. Match source remains available for exact source color and format preservation where supported.
- Adaptive anti-warp validates both source and generated frame streams at every supported output rate. Recoverable streaming failures retry using numbered frames without turning off anti-warp or silently changing the selected model. VapourSynth has its own file-render fallback and preserves scene-cut settings.
- Windows Start and known pinned shortcuts now use the same application identity as the live RiftDesk window, avoiding distinct launcher and app taskbar groups. Existing matching shortcuts without an explicit identity are repaired with backups. Custom arguments, unknown targets and explicitly different identities are left untouched.
- Existing signed updates, tools, media and migration from official 0.8.5 stay supported. This hotfix does not promise warp-free or duplicate-free output for every clip.

Upgrade from 1.0.3 or later using Settings > App updates > Check for updates. Wait for active renders to finish, then open verified setup and choose Install/Replace. Users of 1.0.0-1.0.2 need a one-time manual install from the official Releases page.
