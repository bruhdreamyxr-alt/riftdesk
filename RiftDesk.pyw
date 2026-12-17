"""Open the RiftDesk desktop window without a console on Windows."""
from pathlib import Path
import sys

# Use the app beside this launcher even when invoked through a shortcut.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

try:
    if sys.version_info < (3, 10):
        raise RuntimeError("RiftDesk needs Python 3.10 or newer.")
    from desktop import main
    sys.exit(main())
except Exception as exc:
    if sys.platform == "win32":
        from ctypes import windll
        windll.user32.MessageBoxW(None, f"RiftDesk couldn't start.\n\n{exc}\n\n"
                                   "Try Start RiftDesk.cmd for the error details.",
                                   "RiftDesk", 0x10)
    if sys.stderr is not None:
        import traceback
        traceback.print_exc()
    sys.exit(1)
