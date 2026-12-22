"""Opt-in Discord desktop Rich Presence via local Windows IPC, stdlib only.
Protocol: https://github.com/discord/discord-api-docs/blob/main/developers/topics/rpc.mdx
https://github.com/discord/discord-rpc/blob/master/documentation/hard-mode.md
No tokens, network, filenames or source media data. No I/O on the UI thread.
"""
from __future__ import annotations
import ctypes
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
import threading
import time
import uuid

_HANDSHAKE, _FRAME, _CLOSE, _PING, _PONG = range(5)
_MAX_FRAME = 1 << 20
_HEADER = struct.Struct("<II")
_STAGES = {
    "idle": "Ready to interpolate", "queued": "Preparing interpolation",
    "probing": "Analyzing clip", "decoding": "Decoding frames",
    "interpolating": "Interpolating frames", "encoding": "Encoding output",
    "done": "Ready to interpolate", "failed": "Ready to interpolate",
    "cancelled": "Ready to interpolate", "canceled": "Ready to interpolate",
}
_ACTIVE = {"queued", "probing", "decoding", "interpolating", "encoding"}
_MODELS = {
    "v426": "RIFE 4.26 Vulkan", "v426cuda": "RIFE 4.26 CUDA",
    "v426trt": "RIFE 4.26 TensorRT", "rifevs": "RIFE 4.26 VapourSynth",
    "v46": "RIFE 4.6 Vulkan", "rife-v4.23": "RIFE 4.23 Vulkan",
    "rife-v4.24": "RIFE 4.24 Vulkan", "rife-v4.25": "RIFE 4.25 Vulkan",
    "rife-v4.25-lite": "RIFE 4.25 Lite Vulkan",
    "rife-v4.25-heavy": "RIFE 4.25 Heavy Vulkan",
    "rife-v4.26-large": "RIFE 4.26 Large Vulkan", "dain": "DAIN Vulkan",
}

def _valid_id(value):
    return (isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{16,19}", value)
            and int(value) <= 2**64 - 1)

def _read_id(path):
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(4097)
        if len(raw) > 4096: return None
        data = json.loads(raw)
        if not isinstance(data, dict): return None
        a = data.get("application_id", data.get("client_id"))
        if "client_id" in data and data["client_id"] != a: return None
        return a if _valid_id(a) else None
    except (OSError, ValueError, TypeError):
        return None

def _activity(stage, model=None, target_fps=None, progress=None):
    """Only fixed safe enums and finite bounded numbers become public."""
    if not isinstance(stage, str) or stage not in _STAGES: return None
    fields = []
    if stage in _ACTIVE:
        if isinstance(model, str) and model in _MODELS:
            fields.append(_MODELS[model])
        if type(target_fps) in (int, float) and 1 <= target_fps <= 1000 and math.isfinite(target_fps):
            fields.append(f"{target_fps:.2f}".rstrip("0").rstrip(".") + " FPS")
        if type(progress) in (int, float) and 0 <= progress <= 100 and math.isfinite(progress):
            fields.append(f"{int(progress // 5) * 5}%")
    result = {"type": 0, "details": _STAGES[stage]}
    if fields: result["state"] = " · ".join(fields)
    return result

def _frame(opcode, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(body) > _MAX_FRAME: raise ValueError("IPC frame too large")
    return _HEADER.pack(opcode, len(body)) + body

class _Decoder:
    def __init__(self):
        self.buffer = bytearray()
    def feed(self, data):
        self.buffer.extend(data)
        frames = []
        while len(self.buffer) >= _HEADER.size:
            op, size = _HEADER.unpack_from(self.buffer)
            if op not in range(5) or size > _MAX_FRAME:
                raise OSError("Invalid Discord IPC frame")
            end = _HEADER.size + size
            if len(self.buffer) < end: break
            frames.append((op, bytes(self.buffer[_HEADER.size:end])))
            del self.buffer[:end]
        if len(self.buffer) > _MAX_FRAME + _HEADER.size:
            raise OSError("Discord IPC receive buffer exceeded")
        return frames

class _PipeTransport:
    """Local NT named pipe in NOWAIT / byte mode; no WaitNamedPipe or TCP."""
    _UINT = ctypes.c_uint32
    _VOID = ctypes.c_void_p
    _INVALID = ctypes.c_void_p(-1).value
    def __init__(self, names=None):
        if sys.platform != "win32": raise OSError("Desktop IPC unavailable")
        self._dll = ctypes.WinDLL("kernel32", use_last_error=True)
        k = self._dll
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, self._UINT, self._UINT,
                                 self._VOID, self._UINT, self._UINT, self._VOID]
        k.CreateFileW.restype = self._VOID
        k.SetNamedPipeHandleState.argtypes = [self._VOID, ctypes.POINTER(self._UINT),
                                             self._VOID, self._VOID]
        k.SetNamedPipeHandleState.restype = ctypes.c_int
        for name in ("ReadFile", "WriteFile"):
            method = getattr(k, name)
            method.argtypes = [self._VOID, self._VOID, self._UINT,
                               ctypes.POINTER(self._UINT), self._VOID]
            method.restype = ctypes.c_int
        k.CloseHandle.argtypes = [self._VOID]
        k.CloseHandle.restype = ctypes.c_int
        self.handle = None
        if names is None:
            names = [r"\\?\pipe\discord-ipc-" + str(i) for i in range(10)]
        for name in names:
            handle = k.CreateFileW(name, 0xC0000000, 0, None, 3, 0, None)
            if handle is None or handle == self._INVALID: continue
            mode = self._UINT(1)  # PIPE_READMODE_BYTE | PIPE_NOWAIT
            if not k.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None):
                k.CloseHandle(handle)
                continue
            self.handle = handle
            break
        if self.handle is None: raise OSError("Discord desktop unavailable")
    def read(self):
        if self.handle is None: raise OSError("Discord IPC closed")
        buf = ctypes.create_string_buffer(65536)
        count = self._UINT()
        ok = self._dll.ReadFile(self.handle, buf, len(buf), ctypes.byref(count), None)
        if ok or ctypes.get_last_error() == 234: return buf.raw[:count.value]
        if ctypes.get_last_error() == 232: return b""
        raise OSError("Discord IPC disconnected")
    def write(self, data):
        if self.handle is None: raise OSError("Discord IPC closed")
        buf = ctypes.create_string_buffer(data)
        deadline = time.monotonic() + .25
        while True:
            count = self._UINT()
            ok = self._dll.WriteFile(self.handle, buf, len(data), ctypes.byref(count), None)
            err = ctypes.get_last_error() if not ok else 0
            if ok and count.value == len(data): return
            # A partial frame is not safe to resend; reconnect instead.
            if count.value or (not ok and err != 232) or time.monotonic() >= deadline:
                raise OSError("Discord IPC write failed")
            time.sleep(.01)
    def close(self):
        handle, self.handle = self.handle, None
        if handle is not None: self._dll.CloseHandle(handle)

class _Session:
    def __init__(self, transport):
        self.transport = transport
        self.decoder = _Decoder()
    def _poll(self):
        messages = []
        for _ in range(16):
            data = self.transport.read()
            if not data: break
            for op, payload in self.decoder.feed(data):
                if op == _PING:
                    self.transport.write(_frame(_PONG, payload))
                elif op == _CLOSE:
                    raise OSError("Discord IPC closed")
                elif op == _FRAME:
                    response = json.loads(payload)
                    if not isinstance(response, dict): raise OSError("Bad RPC response")
                    messages.append(response)
        return messages
    def _wait(self, predicate, timeout, abort):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if abort and abort(): raise InterruptedError("Presence disabled")
            for response in self._poll():
                if response.get("evt") == "ERROR": raise OSError("Discord rejected activity")
                if predicate(response): return
            time.sleep(.015)
        raise OSError("Discord did not acknowledge activity")
    def handshake(self, app_id, abort=None):
        self.transport.write(_frame(_HANDSHAKE, {"v": 1, "client_id": app_id}))
        self._wait(lambda item: item.get("cmd") == "DISPATCH" and item.get("evt") == "READY",
                   1.5, abort)
    def activity(self, activity, timeout=1.0, abort=None):
        nonce = str(uuid.uuid4())
        self.transport.write(_frame(_FRAME, {"cmd": "SET_ACTIVITY", "args": {
            "pid": os.getpid(), "activity": activity}, "nonce": nonce}))
        self._wait(lambda item: item.get("nonce") == nonce and item.get("cmd") == "SET_ACTIVITY",
                   timeout, abort)
    def close(self):
        self.transport.close()

class DiscordPresence:
    """One opt-in asynchronous presence. No thread or IPC until enabled.
    configured/available indicate a valid local public ID / OS capability,
    connected indicates an acknowledged session. close is bounded.
    """
    def __init__(self, app_id=None, *, config_path=None, transport_factory=None):
        path = config_path if config_path is not None else Path(__file__).with_name("discord_presence.json")
        self._app_id = (app_id if _valid_id(app_id) else None) if app_id is not None else _read_id(path)
        self._factory = transport_factory or _PipeTransport
        self.configured = bool(self._app_id)
        self.available = self.configured and (sys.platform == "win32" or transport_factory is not None)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._enabled = False
        self._closed = False
        self._connected = False
        self._thread = None
        self._desired = _activity("idle")
        self._interval = 15.0
        self._retry_min = 3.0
        self._poll_interval = .25
    @property
    def connected(self):
        with self._lock: return self._connected
    @property
    def status(self):
        with self._lock:
            if not self.configured: return "Not configured"
            if not self.available: return "Unavailable"
            if not self._enabled or self._closed: return "Disabled"
            return "Connected" if self._connected else "Waiting for Discord"
    def configure(self, enabled):
        with self._lock:
            if self._closed: return False
            self._enabled = bool(enabled) and self.available
            if self._enabled and self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True,
                                                name="RiftDesk Discord presence")
                self._thread.start()
            result = self._enabled
        self._wake.set()
        return result
    set_enabled = configure
    def update(self, stage, model=None, target_fps=None, progress=None):
        desired = _activity(stage, model, target_fps, progress)
        if desired is None: return False
        with self._lock:
            if self._closed: return False
            changed = self._desired != desired
            self._desired = desired
            enabled = self._enabled
        if changed and enabled: self._wake.set()
        return changed
    def _state(self):
        with self._lock: return self._enabled, self._closed, self._desired
    def _set_connected(self, value):
        with self._lock: self._connected = value
    def _abort(self):
        enabled, closed, _ = self._state()
        return not enabled or closed
    def _run(self):
        session = None
        published = False
        last = None
        last_send = -float("inf")
        retry_at = 0.0
        backoff = self._retry_min
        def disconnect(clear=False):
            nonlocal session, published, last
            if session is not None:
                if clear and published:
                    try: session.activity(None, timeout=.25)
                    except Exception: pass
                try: session.close()
                except Exception: pass
            session, published, last = None, False, None
            self._set_connected(False)
        try:
            while True:
                self._wake.clear()
                enabled, closed, desired = self._state()
                if closed or not enabled:
                    disconnect(clear=True)
                    if closed: break
                    retry_at, backoff = 0.0, self._retry_min
                    self._wake.wait()
                    continue
                now = time.monotonic()
                if session is None:
                    if now < retry_at:
                        self._wake.wait(min(retry_at-now, self._poll_interval))
                        continue
                    try:
                        session = _Session(self._factory())
                        session.handshake(self._app_id, self._abort)
                        self._set_connected(True)
                        backoff = self._retry_min
                    except Exception:
                        disconnect()
                        retry_at = time.monotonic() + backoff
                        backoff = min(30.0, backoff*2)
                        continue
                try:
                    session._poll()
                    enabled, closed, desired = self._state()
                    if closed or not enabled: continue
                    now = time.monotonic()
                    if desired != last and now-last_send >= self._interval:
                        last_send = now
                        published = True
                        session.activity(desired, abort=self._abort)
                        last = desired
                    self._wake.wait(self._poll_interval)
                except InterruptedError:
                    disconnect(clear=True)
                except Exception:
                    disconnect()
                    retry_at = time.monotonic() + backoff
                    backoff = min(30.0, backoff*2)
        finally:
            disconnect(clear=True)
    def close(self):
        with self._lock:
            if self._closed: return
            self._closed = True
            self._enabled = False
            thread = self._thread
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(.45)