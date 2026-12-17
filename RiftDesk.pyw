"""Open the RiftDesk desktop window without a console on Windows."""
from pathlib import Path
import sys
import time

# Use the app beside this launcher even when invoked through a shortcut.
root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
sys.dont_write_bytecode = True

try:
    if sys.version_info < (3, 10):
        raise RuntimeError("RiftDesk needs Python 3.10 or newer.")
    lock = root / ".rift-update.lock"
    deadline = time.monotonic() + 6
    while lock.is_dir() and time.monotonic() < deadline:
        time.sleep(.1)
    if lock.is_dir():
        raise RuntimeError("RiftDesk is still applying an update. Wait a few seconds and reopen.")
    from desktop import main
    sys.exit(main())
except Exception as exc:
    if sys.platform == "win32":
        from ctypes import windll
        help_text = ("Reopen RiftDesk.exe to verify the cached files." if (root / "standalone.json").is_file()
                     else "Try Start RiftDesk.cmd for the error details.")
        if not any(arg.startswith("--smoke-") for arg in sys.argv[1:]):
            windll.user32.MessageBoxW(None, f"RiftDesk couldn't start.\n\n{exc}\n\n{help_text}",
                                       "RiftDesk", 0x10)
    if sys.stderr is not None:
        import traceback
        traceback.print_exc()
    sys.exit(1)
