"""Optional, branded native Windows toast notifications (stdlib only).

Call WindowsNotifications(root.winfo_id) on the Tk main thread, notify from
the same UI thread, and dispose before destroying the root. A true return
means Windows accepted the request, not that Focus Assist or the user's
notification settings permitted display. Registers only RiftDesk’s per-user app identity.
"""
from __future__ import annotations

from collections import OrderedDict
import ctypes
import base64
from pathlib import Path
import subprocess
from xml.sax.saxutils import escape, quoteattr
from ctypes import wintypes
import os
import sys
import threading
import time

APP_ID = "RiftDesk.Desktop"
LOGO = Path(__file__).resolve().parent / "launcher" / "RiftDesk.png"


def configure_windows_identity() -> bool:
    """Set app identity before Tk creates windows; no cross-app registration."""
    if sys.platform != "win32":
        return False
    try:
        shell = ctypes.WinDLL("shell32")
        fn = shell.SetCurrentProcessExplicitAppUserModelID
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_long
        return fn(APP_ID) >= 0
    except (OSError, AttributeError):
        return False


def _register_identity(logo: Path) -> None:
    import winreg
    # The Windows shell uses this own-app key to resolve the toast header.
    # Do not modify users' Windows notification preferences.
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                           r"Software\Classes\AppUserModelId" + chr(92) + APP_ID,
                           0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "RiftDesk")
        winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(logo))


def _toast_xml(title: str, body: str, logo: Path) -> str:
    return ('<toast><visual><binding template="ToastGeneric">'
            '<image placement="appLogoOverride" src=' + quoteattr(logo.as_uri()) + '/>'
            '<text>' + escape(title) + '</text><text>' + escape(body) +
            '</text></binding></visual></toast>')


class _BrandedToast:
    """Use Windows' WinRT toast API, not Python's legacy tray balloon."""
    def __init__(self, hwnd: int):
        if sys.platform != "win32" or not LOGO.is_file():
            raise OSError("RiftDesk notification logo or Windows unavailable")
        self.logo = LOGO.resolve()
        _register_identity(self.logo)
        self.powershell = (Path(os.environ["SystemRoot"]) /
                          "System32/WindowsPowerShell/v1.0/powershell.exe")
        if not self.powershell.is_file():
            raise OSError("Windows PowerShell unavailable")

    def send(self, title: str, body: str) -> bool:
        # XML-escape content, then encode the entire PS script as UTF-16.
        # Text cannot become shell commands (single quote escaping is separate).
        xml = _toast_xml(title, body, self.logo).replace("'", "''")
        script = (
            "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]|Out-Null;"
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]|Out-Null;"
            "$xml=New-Object Windows.Data.Xml.Dom.XmlDocument;"
            "$xml.LoadXml('" + xml + "');"
            "$toast=[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime]::new($xml);"
            "$notifier=[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('" + APP_ID + "');"
            "if($notifier.Setting -ne 'Enabled'){exit 2};$notifier.Show($toast)"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        try:
            result = subprocess.run([str(self.powershell), "-NoLogo", "-NoProfile",
                                     "-NonInteractive", "-EncodedCommand", encoded],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=8,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def close(self) -> None:
        pass


# Legacy Shell_NotifyIconW implementation retained for compatibility tests.
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x2, 0x4, 0x10, 0x80
NIIF_INFO, NIIF_RESPECT_QUIET_TIME = 0x1, 0x80
NOTIFYICON_VERSION_4 = 4
GA_ROOT = 2
IDI_APPLICATION = 32512
_WM_GETICON = 0x007F
_ICON_SMALL2 = 2
# Fixed-width UINT/DWORD, and native-sized HWND/HICON, align naturally as in
# the Win32 header. wchar_t is 16 bit on Windows.
_U32 = ctypes.c_uint32


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", _U32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_uint8 * 8)]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", _U32), ("hWnd", ctypes.c_void_p), ("uID", _U32),
        ("uFlags", _U32), ("uCallbackMessage", _U32),
        ("hIcon", ctypes.c_void_p), ("szTip", ctypes.c_wchar * 128),
        ("dwState", _U32), ("dwStateMask", _U32),
        ("szInfo", ctypes.c_wchar * 256), ("uVersion", _U32),
        ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", _U32),
        ("guidItem", _GUID), ("hBalloonIcon", ctypes.c_void_p),
    ]


def _clip(text: object, units: int) -> str:
    """Bound by UTF-16 code units; strip NUL/control chars safely."""
    text = "".join(" " if ord(c) < 32 or ord(c) == 127 else c
                   for c in str(text)).strip()
    return text.encode("utf-16-le", "replace")[:2 * units].decode(
        "utf-16-le", "ignore")


class _ShellTray:
    """One icon identified by our own top-level HWND and ID; no global hooks."""

    def __init__(self, hwnd: int):
        if sys.platform != "win32":
            raise OSError("Windows notification area is unavailable")
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        user = ctypes.WinDLL("user32", use_last_error=True)
        self._notify = shell.Shell_NotifyIconW
        self._notify.argtypes = [_U32, ctypes.POINTER(_NOTIFYICONDATAW)]
        self._notify.restype = wintypes.BOOL
        user.GetAncestor.argtypes = [ctypes.c_void_p, _U32]
        user.GetAncestor.restype = ctypes.c_void_p
        user.IsWindow.argtypes = [ctypes.c_void_p]
        user.IsWindow.restype = wintypes.BOOL
        user.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(_U32)]
        user.GetWindowThreadProcessId.restype = _U32
        hwnd = int(hwnd)
        if not hwnd or not user.IsWindow(hwnd):
            raise OSError("Notification window is no longer available")
        # Tk exposes its child HWND; the Shell identifies the top-level window.
        self.hwnd = user.GetAncestor(hwnd, GA_ROOT) or hwnd
        pid = _U32()
        if not user.GetWindowThreadProcessId(self.hwnd, ctypes.byref(pid)) or pid.value != os.getpid():
            raise OSError("Notification window is not owned by this application")
        # Tk's icon is borrowed. Fall back to the shared system icon, which
        # must not be destroyed (LoadIconW owns its lifetime).
        user.SendMessageW.argtypes = [ctypes.c_void_p, _U32, ctypes.c_size_t, ctypes.c_ssize_t]
        user.SendMessageW.restype = ctypes.c_ssize_t
        user.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user.LoadIconW.restype = ctypes.c_void_p
        self.icon = user.SendMessageW(self.hwnd, _WM_GETICON, _ICON_SMALL2, 0)
        if not self.icon:
            self.icon = user.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        if not self.icon:
            raise OSError("No notification icon is available")
        self.registered = False

    def _data(self) -> _NOTIFYICONDATAW:
        data = _NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd = self.hwnd
        data.uID = 1  # unique for this HWND, not system-wide
        return data

    def _call(self, command: int, data: _NOTIFYICONDATAW) -> bool:
        return bool(self._notify(command, ctypes.byref(data)))

    def _add(self) -> bool:
        data = self._data()
        data.uFlags = NIF_ICON | NIF_TIP | NIF_SHOWTIP
        data.hIcon = self.icon
        data.szTip = "RiftDesk"
        self.registered = self._call(NIM_ADD, data)
        if self.registered:
            version = self._data()
            version.uVersion = NOTIFYICON_VERSION_4
            # Older shells may not support v4; the basic balloon is still valid.
            self._call(NIM_SETVERSION, version)
        return self.registered

    def _show(self, title: str, body: str) -> bool:
        data = self._data()
        data.uFlags = NIF_INFO
        data.szInfoTitle = _clip(title, 63)
        data.szInfo = _clip(body, 255)
        data.dwInfoFlags = NIIF_INFO | NIIF_RESPECT_QUIET_TIME
        return self._call(NIM_MODIFY, data)

    def send(self, title: str, body: str) -> bool:
        if not self.registered and not self._add():
            return False
        if self._show(title, body):
            return True
        # The taskbar may have restarted, losing our icon. Re-register once,
        # then retry only after Shell explicitly rejected the previous request.
        self.close()
        return bool(self._add() and self._show(title, body))

    def close(self) -> None:
        if self.registered:
            try:
                self._call(NIM_DELETE, self._data())
            finally:
                self.registered = False


class WindowsNotifications:
    """Best-effort notification dispatcher bound to its creating UI thread.

    hwnd may be a root.winfo_id callable or an integer HWND. Event keys are
    remembered for the session (bounded to 128). Without a key, identical
    title/body messages coalesce for 30 seconds. No modal fallback on failure.
    """

    def __init__(self, hwnd, *, backend_factory=None, clock=time.monotonic):
        self._hwnd = hwnd
        self._factory = backend_factory or _BrandedToast
        self._clock = clock
        self._backend = None
        self._thread = threading.get_ident()
        self._disposed = False
        self._seen = OrderedDict()
        self._failed_until = 0.0

    def notify(self, title: str, body: str, *, key: str | None = None) -> bool:
        if self._disposed or threading.get_ident() != self._thread:
            return False
        title = _clip(title, 63)
        body = _clip(body, 255)
        if not body:
            return False
        now = self._clock()
        identity = ("key", str(key)) if key is not None else ("text", title, body)
        previous = self._seen.get(identity)
        if previous is not None and (key is not None or now - previous < 30.0):
            return False
        if now < self._failed_until:
            return False
        try:
            if self._backend is None:
                handle = self._hwnd() if callable(self._hwnd) else self._hwnd
                self._backend = self._factory(int(handle))
            if not self._backend.send(title or "RiftDesk", body):
                self._failed_until = now + 10.0
                return False
        except Exception:
            # A notification is never required for app operation. If Shell,
            # Explorer, Tk, or a non-Windows OS rejects it, UI notice remains.
            self._failed_until = now + 10.0
            self._release_backend()
            return False
        self._seen[identity] = now
        self._seen.move_to_end(identity)
        while len(self._seen) > 128:
            self._seen.popitem(last=False)
        return True

    def _release_backend(self) -> None:
        backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass

    def dispose(self) -> None:
        """Dispose the Windows notification backend before Tk shuts down."""
        if self._disposed or threading.get_ident() != self._thread:
            return
        self._disposed = True
        self._release_backend()
        self._seen.clear()