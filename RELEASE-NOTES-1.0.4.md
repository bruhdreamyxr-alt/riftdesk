# RiftDesk 1.0.4 — Shortcut repair

- Fixes the repeated legacy migration prompt caused by old RiftDesk Start or pinned taskbar shortcuts opening the 0.8.5 compatibility bridge.
- Choosing Install/Replace updates only the two known current-user RiftDesk shortcut names when their target exactly matches the old launcher and no custom arguments are set. The original shortcut is preserved in a unique local backup. Unknown targets, customized arguments, unsafe links or inaccessible files remain unchanged.
- The new legacy bridge opens an exact matching verified installed edition directly. If the installed executable is missing, changed or a different version, it keeps the existing explicit migration prompt; it never launches an unverified file.
- The installed app and normal Start shortcut are now named **RiftDesk**. A verified redundant external-tools Start shortcut is archived, not overwritten or removed if customized. Internal install locations remain separate from legacy builds.
- Signed in-app updates, Get everything, rendering and local preferences are otherwise unchanged.

If upgrading from 1.0.3, use Settings → Check for updates. Choose **Install/Replace** when verified setup opens. Portable runs do not rewrite installed shortcuts. If an old custom shortcut was not repaired, open **RiftDesk** from Start (or the external-tools fallback if its plain name is already occupied). Older 1.0.0–1.0.2 releases still need a one-time manual installation of the newer signed edition from the official Releases page.
