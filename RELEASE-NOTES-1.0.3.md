# RiftDesk 1.0.3 — Signed app updates

## What changed

- Settings now has an **App updates** panel with the installed version and a prominent **Check for updates** button.
- New signed releases can be downloaded directly from the app with explicit consent, progress and cancellation. The manifest is authenticated with a pinned RSA public key; the exact Setup executable is verified before it is opened.
- A verified download offers **Open verified setup**. Finish active renders, pause any waiting jobs and save a valid recoverable queue first. The current app closes safely before setup starts. Choose Install or Portable in the normal setup window; installed replacement waits for successful new UI startup. If setup is cancelled or fails, reopen the previous launcher.
- Missing, invalid or unavailable signed release data offers a manual official-release fallback; no unverified executable is automatically launched.
- Existing local model/provider installations, output videos, preferences and optional Discord settings remain separate. The 1.0.2 Get everything provider setup is unchanged.
- The official 0.8.5 compatibility bridge remains a separate release asset.

## Updating once from older releases

If you already use 1.0.0–1.0.2, obtain the official 1.0.3 Setup executable from GitHub once and review its SHA-256. These older versions don't have the pinned trust key. Later signed releases will be available directly in Settings. Official 0.8.5 can migrate through its existing updater; the legacy-only bridge is not the regular installer.

This verifies RiftDesk's release signature and installer integrity, not Windows Authenticode certification or an independent security audit. Manual installs rely on choosing the trusted official publisher. Do not run an unexpected or unverified installer. Provider runtime requirements are unchanged.
