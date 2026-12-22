# RiftDesk 1.0.1 — Safe migration from 0.8.5

This maintenance release keeps the 1.0 motion workspace, six interpolation choices, verified optional helpers, diagnostics, storage protection and manual provider setup. It adds a narrowly scoped one-time migration path for users of the **official 0.8.5 bundled release**.

## Updating from official 0.8.5

1. Finish any active jobs. Open Setup → Check for updates in 0.8.5 and review the 1.0.1 offer. The legacy updater downloads the compatibility bridge named `RiftDesk.exe` and checks its published SHA-256 and version. The bridge checks its embedded official `RiftDesk-Setup.exe` before the old updater attempts to replace anything. It does not install Python or download providers.
2. When prompted, select Yes if you want to preserve your exact previous executable and open the new setup. The bridge accepts only the known verified official 0.8.5 backup, preserves it under a unique filename beside the legacy launcher, and validates it again. Select No to cancel and let the previous updater restore the original executable.
3. The official external-tools Setup still asks whether to install for your account or run portable, requires official installed Python 3.14 x64 with Tk, and offers direct provider downloads only with explicit consent. If Setup is cancelled, prerequisites are missing or app startup does not acknowledge readiness, the legacy updater restores 0.8.5. The preserved backup remains available if needed.
4. After a successful migration, use the new **RiftDesk (external tools)** Start shortcut if you chose install or run `RiftDesk-Setup.exe` directly. The old shortcut now offers opening the verified new setup/matching install or the exact preserved 0.8.5 copy; this always requires your choice.

The compatibility bridge does not accept arbitrary private/test or modified legacy versions. Those users should download the official `RiftDesk-Setup.exe` directly and leave their previous executable unchanged. Existing media and exports are untouched, as are separately stored settings and recovery preferences; finish old work first because 0.8.5 did not have the 1.0 queue journal.

## Safety boundary

The legacy updater's exact asset name is `RiftDesk.exe`; it is a **one-time compatibility bridge only**. `RiftDesk-Setup.exe` is the real current application setup. The bridge verifies exact SHA-256 bytes, sizes and versions, and does not execute an arbitrary backup or fetch any executable. It does not elevate or change registration itself. Public updates after 1.0 remain manual, with anonymous availability notifications and explicitly reviewed releases. SHA-256 verification provides integrity against the published hash, not independent publisher signing. The 1.0.1 release does not add upscaling or interpolation models; those remain planned.

## Verification

The genuine official 0.8.5 update replacement contract was tested in an isolated temporary copy, including cancel, ambiguous backup rejection, and a successful preservation of the original executable. Real 1.0.1 setup startup acknowledgement and dialog cancellation passed. 248 regression tests ran: 245 passed and 3 were skipped on the dependency-limited checkout. All existing 1.0 features and the [1.0 roadmap](https://github.com/bruhdreamyxr-alt/riftdesk/releases/tag/v1.0.0) remain unchanged.
