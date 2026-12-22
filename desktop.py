"""Native RiftDesk desktop application; no browser, server or extra UI dependency."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
from contextlib import suppress
import math
import hashlib
import stat
import json
import re
from importlib import import_module
from importlib.util import find_spec
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from notifications import WindowsNotifications, configure_windows_identity
from diagnostics import Diagnostics, classify_error
from recovery import fingerprint_source, source_matches, record_options, record_from_job, SAMPLE_BYTES
from storage_guard import estimate_storage, check_space, check_free_floor, human_bytes, StorageError
from provider_workflow import make_plan,run_plan
try:
    from presence import DiscordPresence
except ImportError:
    DiscordPresence = None  # Optional integration; a missing helper must not stop interpolation.
from app import ALLOWED_EXT, CONTROL, MAX_ACTIVE, MAX_BYTES, ROOT, TERMINAL, App, clean_error
from pipeline import _match_format, display_rgb, probe, output_frames, export_suffix, avi_frame_bytes, FACTORS
from live_preview import LivePreview

from studio import (Studio, BG, PANEL, BORDER, TEXT, MUTED, ACCENT, LIVE,
                    GOOD, WARN, BAD, INK, CARD, SMALL, _blend, read_presence_preference, save_presence_preference, appearance_path)
STATUS = {
    "queued": "Queued", "probing": "Analyzing", "decoding": "Decoding",
    "interpolating": "Interpolating", "encoding": "Encoding", "done": "Complete",
    "failed": "Failed", "cancelled": "Cancelled",
}


@dataclass(frozen=True)
class ClipRate:
    source: Fraction
    frames: int
    vfr: bool = False
    hdr: bool = False
    duration: float = 0.0
    matches_source: bool = False
    native_avi: bool = False
    frame_bytes: int = 0
    width: int = 0
    height: int = 0
    info: dict | None = None


def predicted_render(clips, outputs, preset):
    """Output estimates from probed source metadata, not a guessed render rate."""
    if not clips or len(clips)!=len(outputs) or not all(o > 0 for o in outputs):
        return ("—", "—", "—")
    sizes = set()
    for clip in clips:
        w,h=clip.width,clip.height
        if not w or not h:
            sizes.add(None)
            continue
        if preset not in {"Match source","RGB AVI","Lossless RGB"}:
            w,h=w+w%2,h+h%2  # lossy H.264 encodes use the pipeline's even padding
        sizes.add((w,h))
    resolution = ("—" if None in sizes else "Mixed sizes" if len(sizes)>1 else
                  f"{next(iter(sizes))[0]} × {next(iter(sizes))[1]}")
    if any(not r.frames for r in clips):
        return resolution,"—","—"
    counts = [output_frames(r.frames, r.source, out) for r,out in zip(clips,outputs)]
    duration = sum(float(n/out) for n,out in zip(counts,outputs))
    formatted = f"{duration:.3f}s" if duration < 10 else f"{duration:.2f}s" if duration < 60 else clock(duration)
    return resolution, f"{sum(counts):,}", formatted


def allowed_factors(tool_state, model):
    values = model.get("factors") or tool_state.get("factors") or (2, 3, 4)
    clean = tuple(sorted({x for x in values if type(x) is int and 2 <= x <= 128}))
    return clean or (2, 3, 4)


def display_range(rates):
    if not rates:
        return "—"
    low, high = min(rates), max(rates)
    start = fps(float(low))
    return start if low == high else start + "–" + fps(float(high))


# Desktop-only recommendation order. Keep the internal render registry stable
# for existing jobs, CLI compatibility, and previously tested dependency files.
_HIDDEN_PICKER_MODELS = frozenset({"rife-v4.23", "rife-v4.24", "dain", "v426cuda", "v426trt"})
_PICKER_MODELS = (
    ("v426", "RIFE 4.26 · NCNN / Vulkan (recommended)"),
    ("rife-v4.26-large", "RIFE 4.26 Large · NCNN / Vulkan"),
    ("rifevs", "RIFE 4.26 · NCNN / VapourSynth"),
    ("rife-v4.25", "RIFE 4.25 · NCNN / Vulkan"),
    ("rife-v4.25-heavy", "RIFE 4.25 Heavy · NCNN / Vulkan"),
    ("rife-v4.25-lite", "RIFE 4.25 Lite · NCNN / Vulkan (fast)"),
    ("v46", "RIFE 4.6 · External NCNN / Vulkan"),
)


def ranked_models(models):
    """Recommended choices first; unavailable setups last, never legacy choices."""
    rank = {key: i for i, (key, _) in enumerate(_PICKER_MODELS)}
    labels = dict(_PICKER_MODELS)
    visible = [m for m in models if m["id"] not in _HIDDEN_PICKER_MODELS]
    visible.sort(key=lambda m: (not m["available"], rank.get(m["id"], len(rank)), m["id"]))
    return {labels.get(m["id"], f'{m["label"]} · {m["backend"]}') +
            ("" if m["available"] else " [setup]"): m for m in visible}


_PRESET_FORMATS=("Match source","Compatible MP4","RGB AVI","Fast","Balanced","High","Lossless RGB")


def preset_path():
    return appearance_path().with_name("interpolation-presets.json")


def checked_preset_name(value):
    if not isinstance(value,str):
        raise ValueError("Enter a preset name.")
    name=value.strip()
    if not 1<=len(name)<=48 or any(ord(c)<32 for c in name):
        raise ValueError("Use a preset name of 1 to 48 characters.")
    return name


def checked_preset(data):
    if not isinstance(data,dict):
        raise ValueError("Invalid preset.")
    fields=("model","mode","factor","target","quality","audio","protect_cuts","anti_warp","cadence")
    if set(data)!=set(fields):
        raise ValueError("Preset fields are missing or unsupported.")
    if not isinstance(data["model"],str) or data["model"] not in {k for k,_ in _PICKER_MODELS} or data["quality"] not in _PRESET_FORMATS:
        raise ValueError("Preset model or export format is unsupported.")
    if type(data["factor"]) is not int or data["factor"] not in FACTORS or data["mode"] not in ("factor","fps"):
        raise ValueError("Preset multiplier is unsupported.")
    target=data["target"]
    if not isinstance(target,str) or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?",target) or not 1<=Fraction(target)<=480:
        raise ValueError("Preset FPS must be 1–480 with up to three decimal places.")
    if data["mode"]=="fps" and data["model"]=="rifevs":
        raise ValueError("Custom FPS requires a Vulkan model.")
    if any(type(data[key]) is not bool for key in fields[5:]):
        raise ValueError("Invalid preset toggle values.")
    if data["cadence"] and (data["model"]!="v426" or data["mode"]!="factor" or
                            data["factor"] not in (2,4) or not data["protect_cuts"]):
        raise ValueError("Smooth holds is unavailable for those preset settings.")
    return {k:data[k] for k in fields}


def load_presets(path=None):
    path=path or preset_path()
    try:
        value=json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError,ValueError,UnicodeError) as exc:
        raise ValueError("Saved presets could not be read. The file was left untouched.") from exc
    if not isinstance(value,dict) or value.get("version")!=1 or not isinstance(value.get("presets"),dict):
        raise ValueError("Unrecognized preset file. It was left untouched.")
    if len(value["presets"])>32:
        raise ValueError("Too many presets in the file. It was left untouched.")
    records={}
    normalized=set()
    for name,data in value["presets"].items():
        key=checked_preset_name(name)
        if key.casefold() in normalized:raise ValueError("Duplicate preset names.")
        normalized.add(key.casefold());records[key]=checked_preset(data)
    return records


def write_presets(records,path=None):
    path=path or preset_path()
    if len(records)>32:raise ValueError("Save up to 32 interpolation presets.")
    normalized={}
    for name,data in records.items():
        name=checked_preset_name(name)
        if any(k.casefold()==name.casefold() for k in normalized):raise ValueError("Duplicate preset name.")
        normalized[name]=checked_preset(data)
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",prefix=".presets-",dir=path.parent,delete=False,encoding="utf-8") as out:
            temp=Path(out.name);json.dump({"version":1,"presets":normalized},out,indent=2)
        os.replace(temp,path)
    finally:
        if temp:
            with suppress(OSError):temp.unlink(missing_ok=True)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path.home() / "Downloads" / "RiftDesk")
    parser.add_argument("--scratch", type=Path, default=Path(tempfile.gettempdir()))
    for name in ("ffmpeg", "ffprobe", "rife", "rife426", "model-dir", "model-dir426",
                 "dain", "dain-model", "vspipe", "vs-rife-plugin", "vs-rife-model"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--practical", type=Path, default=ROOT / "Practical-RIFE")
    parser.add_argument("--smoke-test", action="store_true", help="Run a local staging test without opening a window")
    parser.add_argument("--smoke-ui", action="store_true", help="Create the native window and close it after startup")
    return parser.parse_args(argv)


def fps(value):
    return (f"{value:.3f}".rstrip("0").rstrip(".")
            if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else "—")


def clock(value):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return "—"
    hours, left = divmod(round(value), 3600)
    minutes, seconds = divmod(left, 60)
    return ((f"{hours}:" if hours else "") + f"{minutes:02d}:{seconds:02d}")


def video_size(path: Path) -> int:
    if path.suffix.lower() not in ALLOWED_EXT or CONTROL.search(path.name):
        raise ValueError("Choose a supported video such as MP4, MOV, or MKV.")
    if not path.is_file():
        raise ValueError("The source file was moved or is no longer available.")
    n = path.stat().st_size
    if not 0 < n <= MAX_BYTES:
        raise ValueError("Choose a nonempty video up to 2 GiB.")
    return n


def _stage_identity(info):
    if not stat.S_ISREG(info.st_mode) or getattr(info,"st_file_attributes",0) & getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400):
        raise ValueError("Choose a regular local source video.")
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns


def _stage_sample(stream,length):
    digest=hashlib.sha256();end=max(0,length-SAMPLE_BYTES)
    for offset in sorted({0,end//2,end}):
        stream.seek(offset);block=stream.read(min(SAMPLE_BYTES,length-offset))
        if len(block)!=min(SAMPLE_BYTES,length-offset):raise ValueError("The source changed while importing.")
        digest.update(offset.to_bytes(8,"little"));digest.update(block)
    stream.seek(0)
    return digest.hexdigest()


def stage_local(path, job, length, callback, cancelled=None):
    initial=_stage_identity(path.lstat())
    expected=getattr(job,"recovery_fingerprint",None)
    with path.open("rb") as source:
        opened=_stage_identity(os.fstat(source.fileno()))
        if opened!=initial or opened[2]!=length or (expected and (opened[2]!=expected["size"] or opened[3]!=expected["mtime_ns"] or _stage_sample(source,length)!=expected["sample_sha256"])):
            raise ValueError("The source changed while importing. Try adding it again.")
        with job.input.open("x+b") as dest:
            remaining,updated=length,0.0
            next_check=0.0
            while remaining:
                if job.cancel.is_set() or (cancelled and cancelled()):raise InterruptedError("Import cancelled.")
                if time.monotonic()>=next_check:
                    check_free_floor(job.input.parent,getattr(job,"destination",None) or job.input.parent)
                    next_check=time.monotonic()+.5
                part=source.read(min(remaining,1024*1024))
                if not part:raise ValueError("The source ended early. Try adding it again.")
                dest.write(part);remaining-=len(part);job.storage_source_remaining=remaining
                now=time.monotonic()
                if now-updated>=.25:callback(100*(length-remaining)/length);updated=now
            if job.cancel.is_set() or (cancelled and cancelled()):raise InterruptedError("Import cancelled.")
            if source.read(1) or _stage_identity(os.fstat(source.fileno()))!=initial or _stage_identity(path.lstat())!=initial:
                raise ValueError("The source changed while importing. Try adding it again.")
            if expected:
                dest.flush()
                if _stage_sample(dest,length)!=expected["sample_sha256"] or _stage_sample(source,length)!=expected["sample_sha256"]:
                    raise ValueError("The copied source does not match the approved fingerprint.")


def open_path(path: Path):
    if not path.exists():
        raise ValueError("This file or folder no longer exists.")
    if os.name == "nt":
        os.startfile(str(path))
    else:
        command = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([command, str(path)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class SystemMeter:
    """Whole-system counters, not attribution to the RiftDesk process tree."""
    def __init__(self):
        self.next_read = 0.0
        self.previous = None
        self.cpu = self.ram = None

    def read(self):
        now = time.monotonic()
        if now < self.next_read:
            return self.cpu, self.ram
        self.next_read = now + 1.2
        try:
            if os.name == "nt":
                import ctypes
                from ctypes import wintypes
                class Mem(ctypes.Structure):
                    _fields_ = [("size", wintypes.DWORD), ("load", wintypes.DWORD)] + [
                        (name, ctypes.c_ulonglong) for name in
                        ("total", "avail", "page", "availpage", "virtual", "availvirtual", "extended")]
                kernel = ctypes.windll.kernel32
                m = Mem()
                m.size = ctypes.sizeof(m)
                if kernel.GlobalMemoryStatusEx(ctypes.byref(m)):
                    self.ram = m.avail / (1024 ** 3)
                times = [wintypes.FILETIME() for _ in range(3)]
                if kernel.GetSystemTimes(*(ctypes.byref(t) for t in times)):
                    idle, kern, used = [(t.dwHighDateTime << 32) + t.dwLowDateTime for t in times]
                    self.update(idle, kern + used)
            elif sys.platform.startswith("linux"):
                with open("/proc/meminfo", encoding="ascii") as mem:
                    for line in mem:
                        if line.startswith("MemAvailable:"):
                            self.ram = int(line.split()[1]) / 1024 ** 2
                            break
                with open("/proc/stat", encoding="ascii") as cpu:
                    line = [int(x) for x in cpu.readline().split()[1:9]]
                self.update(line[3] + line[4], sum(line))
        except (OSError, RuntimeError, ValueError, IndexError, AttributeError):
            pass
        return self.cpu, self.ram

    def update(self, idle, total):
        if self.previous and total > self.previous[1] and idle >= self.previous[0]:
            used = 1 - (idle - self.previous[0]) / (total - self.previous[1])
            self.cpu = round(100 * min(1, max(0, used)))
        self.previous = idle, total


class Desktop(Studio):
    def __init__(self, root, args, app):
        self.root, self.args, self.app = root, args, app
        self.live_feed = app.preview_feed = LivePreview()
        self.live_frame = self.live_key = None
        self.preview_paused = False
        self.events = queue.SimpleQueue()
        self.diagnostics = Diagnostics()
        self.diagnostics.record("startup","started")
        self._diag_seen = {}
        self._diag_data = None
        self._diag_pending = False
        self.notifications = WindowsNotifications(root.winfo_id)
        self.presence = None
        if DiscordPresence is not None:
            with suppress(Exception):
                self.presence = DiscordPresence()
        self.presence_preference = bool(not getattr(args,"smoke_ui",False) and read_presence_preference())
        self.presence_opted_in = False
        self.presence_save_warning = ""
        self._presence_last = None
        self._notified_jobs = set()
        self._notified_release = set()
        self._auto_update_after = None
        self._auto_update_running = False
        from updates import app_version
        self.signed_current=app_version(ROOT)
        self.signed_status=f"Version {self.signed_current} • Ready to check"
        self._signed_state="idle"
        self._signed_offer=None
        self._signed_path=None
        self._signed_worker=None
        self._signed_stop=threading.Event()
        self._signed_handoff=None
        self._signed_progress=0
        self.stop_import = threading.Event()
        self.importer = None
        self.import_job = None
        self.meter = SystemMeter()
        self.setup_worker = None
        self.installing = False
        self.update_operation = None
        self.standalone = (ROOT / "standalone.json").is_file()
        self.public_setup = bool(getattr(app,"public_setup",False))
        self.update_helper = "installed_updates" if self.standalone or self.public_setup else "updates"
        self.stop_setup = threading.Event()
        self._bundle_status={}
        self._bundle_active=False
        self._bundle_percent=0
        self._bundle_text=""
        self.closing = False
        self.selected = []
        self.comparison = None
        self.preview_generation = 0
        self.preview_cancel = threading.Event()
        self.preview_pending = False
        self.preview_note = ""
        self.preview_results = {}
        self.current_factor_values = ()
        self.detail_preview_key = None
        self.follow = True
        self.trace = []
        self.trace_key = None
        self.monitor_job = None
        self.models = {}
        self.last_rows = None
        self.notice = tk.StringVar()
        self.preset = tk.StringVar(value="Balanced")
        self.factor = tk.StringVar(value="2×")
        self.target = tk.StringVar(value="60")
        self.protect_cuts = tk.BooleanVar(value=True)
        self.gpu = tk.StringVar(value="Auto")
        self.audio = tk.BooleanVar(value=True)
        self.model = tk.StringVar()
        self.filter = tk.StringVar(value="All jobs")
        self.path_label = tk.StringVar()
        title="RiftDesk"
        with suppress(OSError,ValueError,ImportError):
            from updates import app_version
            title += " " + app_version(ROOT)
        root.title(title + " · Frame interpolation" + (" · Private test" if os.getenv("RIFTDESK_TEST_BUILD") else ""))
        root.configure(bg=BG)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(1210, max(850, sw-80))}x{min(790, max(580, sh-105))}")
        root.minsize(850, 580)
        root.option_add("*Font", "{Segoe UI} -14")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-o>", lambda _e: self.pick_clips())
        root.bind("<Control-Return>", lambda _e: self.submit())
        root.bind("<F1>", lambda _e: self.setup())
        root.bind("<Escape>", self.escape_cancel)
        self.poster_cancel = threading.Event()
        self.poster_info = self.poster_request = None
        self.poster_pending = False
        self.tick_id = None
        self.last_tick = 0.0
        if os.name == "nt":
            with suppress(tk.TclError):
                root.iconbitmap(default=str(ROOT / "launcher" / "RiftDesk.ico"))
        if not getattr(args,"smoke_ui",False):
            app.open_recovery(appearance_path().with_name("queue-recovery.json"))
        self.build()
        self.scan()
        self.update_recovery_banner()
        if app.recovery_records or app.recovery_warning:
            self.show_workspace("Render queue")
        self.diagnostics.record("startup","ready")
        self.factor.trace_add("write", lambda *_e: self.control_state())
        self.target.trace_add("write", lambda *_e: self.control_state())
        root.bind("<FocusIn>", self.refresh_focus, add="+")
        if self.presence_preference and self.presence is not None and self.presence.available:
            self._set_presence_runtime(True)
        self.tick()
        if self.public_setup and not getattr(args,"smoke_ui",False) and not (app.ffmpeg and app.ffprobe and app.vulkan426):
            root.after(250,self.setup)
        if not getattr(args, "smoke_ui", False):
            self._schedule_update_check(12000)

    def sample_video(self):
        self.set_input_files([ROOT / "Samples" / "RiftDesk Demo 12fps.mp4"])

    def drop_videos(self, paths, count):
        if self.closing or self.is_importing() or self.root.grab_current():
            return
        if count > MAX_ACTIVE or len(paths) != count:
            self.notice.set(f"Choose up to {MAX_ACTIVE} videos per batch.")
        elif not paths or any(p.suffix.lower() not in ALLOWED_EXT for p in paths):
            self.notice.set("Drop video files such as MP4, MOV or MKV.")
        else:
            self.set_input_files(paths)

    def clear_poster(self):
        self.poster_cancel.set()
        self.poster_pending = False
        self.poster_request = None
        self.poster = self.poster_view = self.poster_info = None
        self.metadata.configure(text="")
        self.schedule_redraw()

    def request_poster(self):
        """Prepare one display frame off-thread, independent of export resolution."""
        if (not self.selected or not self.poster_info or self.closing or not self.app.ffmpeg
                or self.is_importing() or self.comparison):
            return
        path, info = self.poster_info
        if path != self.selected[0]:
            return
        ratio = info["width"] * float(Fraction(info.get("sar", "1"))) / info["height"]
        mw = min(960, self.viewport.winfo_width())
        mh = min(540, self.viewport.winfo_height())
        if min(mw, mh) < 8:
            return
        width, height = max(1, min(mw, round(mh * ratio))), max(1, min(mh, round(mw / ratio)))
        key = self.preview_generation, width, height
        if key == self.poster_request:
            return
        resizing = self.poster_request is not None
        self.poster_cancel.set()
        self.poster_request = key
        self.poster_pending = True
        self.poster_cancel = cancel = threading.Event()
        ffmpeg = self.app.ffmpeg

        def decode():
            from pipeline import _VIDEO_INPUT, _PIXELS, _run
            # The first frame should start immediately. Only debounce resizes.
            if resizing and cancel.wait(.18):
                return
            image = None
            try:
                if self.public_setup:self.app.validate_public_tools(media_only=True)
                with tempfile.TemporaryDirectory(prefix="rift-poster-") as folder:
                    args = ["-filter_threads", "1", *_VIDEO_INPUT, "-max_pixels", str(_PIXELS),
                            "-threads", "2", "-ss", str(min(1., info["duration"]*.12)),
                            "-i", str(path.resolve()), "-map", f'0:{info["video_index"]}', "-an","-sn","-dn",
                            "-vf", f"{display_rgb(info)},scale={width}:{height}:flags=bicubic,format=rgb24",
                            "-frames:v","1","-threads:v","1","-f","rawvideo","frame.rgb"]
                    start = time.monotonic()
                    _run(ffmpeg, args, 1, lambda _:None, lambda:cancel.is_set() or time.monotonic()-start>10,
                         folder, "reading the first frame")
                    data = (Path(folder)/"frame.rgb").read_bytes()
                    if len(data) == width * height * 3:
                        image = f"P6\n{width} {height}\n255\n".encode() + data
            except (ValueError, OSError, RuntimeError, KeyError, InterruptedError):
                pass  # A missing poster must never prevent an otherwise valid export.
            finally:
                if not cancel.is_set():
                    self.events.put(("poster", (cancel, image)))
        threading.Thread(target=decode, daemon=False, name="RiftDesk thumbnail").start()
        self.schedule_tick(35)


    def _settings_dialog(self, title, subtitle, height):
        """Shared frame for the two nonmodal utility windows."""
        window = tk.Toplevel(self.root)
        window.title(f"RiftDesk · {title}")
        window.transient(self.root)
        window.configure(bg=PANEL)
        window.bind("<Escape>", lambda _event: window.destroy())
        width = 654
        window.minsize(586, height - 34)
        size = f"{width}x{height}"
        if self.root.winfo_viewable():
            x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
            size += f"+{x}+{max(0, y)}"
        window.geometry(size)
        top = tk.Frame(window, bg=PANEL, padx=24, pady=17)
        top.pack(fill="x")
        heading = tk.Frame(top, bg=PANEL)
        heading.pack(side="left")
        self.label(heading, title, ("Segoe UI Semibold", -23)).pack(anchor="w")
        self.label(heading, subtitle, ("Segoe UI", -13), MUTED).pack(anchor="w", pady=(2, 0))
        tk.Frame(window, bg=BORDER, height=1).pack(fill="x")
        footer = tk.Frame(window, bg=BG, padx=24, pady=12)
        footer.pack(side="bottom", fill="x")
        tk.Frame(window, bg=BORDER, height=1).pack(side="bottom", fill="x")
        body = tk.Frame(window, bg=PANEL)
        body.pack(fill="both", expand=True, padx=24, pady=6)
        return window, top, body, footer

    def advanced(self):
        self.show_workspace("Settings")
        self.gpu_box.focus_set()

    def factors(self):
        model = self.models.get(self.model.get(), {})
        return allowed_factors(self.tool_state, model)

    def current_factor(self):
        factor = self.factor.get()
        try:
            return int(factor.removesuffix("×").strip())
        except ValueError:
            return 0

    def set_input_files(self, files):
        """Select files from any UI path; metadata is read off the UI thread."""
        if self.closing or self.is_importing():
            return
        self.preview_paused = True
        self.update_live(None)
        self._select_files(files)

    def _select_files(self, files):
        self.selected = list(dict.fromkeys(map(Path, files)))
        if self.selected:
            self.show_workspace("Interpolation")
        n = len(self.selected)
        text = self.selected[0].name if n == 1 else f"{n} videos selected" if n else "Choose one or more videos"
        self.clip_label.configure(text=text[:85], fg=TEXT if n else MUTED)
        self.notice.set("")
        self.schedule_preview()
        self.control_state()

    def schedule_preview(self):
        self.clear_poster()
        self.preview_cancel.set()
        self.preview_generation += 1
        self.preview_results.clear()
        self.preview_note = ""
        generation = self.preview_generation
        files = tuple(self.selected)
        self.preview_pending = False
        if not files:
            return
        ffprobe = self.app.ffprobe
        if not ffprobe:
            self.preview_note = "Set up FFmpeg + ffprobe to preview the output frame rate."
            return
        if len(files) > MAX_ACTIVE:
            self.preview_note = f"Choose up to {MAX_ACTIVE} videos per batch."
            return
        self.preview_cancel = cancelled = threading.Event()
        self.preview_pending = True
        def read_rates():
            results = {}
            poster_info = None
            for path in files:
                if cancelled.is_set():
                    return
                try:
                    video_size(path)
                    if self.public_setup:self.app.validate_public_tools(media_only=True)
                    info = probe(ffprobe, path, cancelled=cancelled.is_set)
                    if path == files[0] and info.get("width") and info.get("height"):
                        poster_info = (path,info)
                    results[path] = ClipRate(
                        Fraction(str(info["fps"])), int(info.get("estimated_frames", 0)),
                        bool(info.get("vfr")), bool(info.get("hdr")), float(info.get("duration", 0)),
                        matches_source=bool(_match_format(info)),
                        native_avi=export_suffix(info, "match source") == ".avi",
                        frame_bytes=avi_frame_bytes(info.get("width", 0), info.get("height", 0)),
                        width=info.get("width",0), height=info.get("height",0),info=info)
                except InterruptedError:
                    return
                except (OSError, RuntimeError, KeyError, ValueError, OverflowError, ZeroDivisionError) as exc:
                    # Continue the batch so the user can see all rates and errors.
                    results[path] = clean_error(exc)
            if not cancelled.is_set():
                self.events.put(("preview", (generation, results, poster_info)))
        threading.Thread(target=read_rates, daemon=True, name="RiftDesk FPS preview").start()
        self.schedule_tick(35)

    def rate_summary(self):
        factor = self.current_factor()
        records = [(p, self.preview_results.get(p)) for p in self.selected]
        clips = [r for _, r in records if isinstance(r, ClipRate)]
        sources = [r.source for r in clips]
        model = self.models.get(self.model.get(), {})
        preset = self.preset.get()
        custom = self.custom_fps()
        outputs = ([custom] * len(sources) if custom else
                   [v * factor for v in sources] if factor > 0 else [])
        cap = self.tool_state.get("maxOutputFps", 480)
        max_frames = self.tool_state.get("maxOutputFrames", 60000)
        error = next((f"{p.name[:38]}: {r}" for p, r in records if isinstance(r, str)), "")
        if custom is not None and model.get("id") not in self.app.vulkan_choices:
            error = "Choose a multiplier for this model. Custom FPS uses RIFE NCNN / Vulkan."
        elif custom is not None and not 1 <= custom <= cap:
            error = f"Enter a target between 1 and {cap} FPS, with up to three decimal places."
        elif custom and any(custom <= src or custom > 16 * src for src in sources):
            error = "Target FPS must exceed every source rate and stay within 16× for each video."
        elif custom is None and factor not in self.factors():
            error = "Choose a multiplier supported by the selected model."
        elif self.preview_note:
            error = self.preview_note
        elif any(o > cap for o in outputs):
            allowed = [n for n in self.factors() if all(src * n <= cap for src in sources)]
            tip = f"Use {max(allowed)}× or lower." if allowed else "Use a lower-FPS source."
            error = f"{display_range(outputs)} FPS exceeds the {cap} FPS limit. {tip}"
        elif any(r.hdr for r in clips):
            error = "HDR needs to be tone-mapped to SDR before rendering."
        if self.preview_pending:
            note = "Reading video…"
        elif error:
            note = error
        elif not self.tool_state.get("ffmpeg"):
            note = "FFmpeg is unavailable. Open Settings → Manage tools & updates."
        elif not model.get("available"):
            note = "This model needs setup. Open Settings → Manage tools & updates."
        elif not clips:
            note = ("Add a video to render at 2× with Match source." if factor == 2 and preset == "Match source"
                    else "Add a video to see the output frame rate.")
        elif any(r.frames and output_frames(r.frames, r.source, custom or r.source * factor) > max_frames
                 for r in clips):
            note = f"May exceed {max_frames:,} frames. Split long clips or reduce the multiplier."
        else:
            if preset == "RGB AVI" or (preset == "Match source" and all(r.native_avi for r in clips)):
                size = sum(r.frame_bytes * output_frames(r.frames, r.source, o)
                           for r, o in zip(clips, outputs) if r.frames)
                estimate = (f"{size / 1024**3:.1f} GiB" if size >= 1024**3 else f"{size / 1024**2:.0f} MiB")
                note = f"Uncompressed RGB AVI · about {estimate}. For playback choose Compatible MP4."
            elif preset == "Match source" and any(r.native_avi for r in clips):
                note = "Uncompressed RGB clips stay AVI. Other clips use lossless MP4."
            elif preset == "Match source":
                fallback = sum(not r.matches_source for r in clips)
                if not fallback:
                    note = "Lossless MP4. For wider playback choose Compatible MP4."
                elif len(clips) == 1:
                    note = "Lossless RGB uses 4:4:4. For wider playback choose Compatible MP4."
                else:
                    note = f"{fallback} of {len(clips)} will use Lossless RGB."
            elif preset == "Fast" and model.get("id") == "v426cuda":
                note = "CUDA Fast may reduce precision."
            else:
                note = {"Lossless RGB": "Exact RGB in H.264 4:4:4. Some players cannot decode this format.",
                        "Compatible MP4": "High-quality H.264 4:2:0 for playback. Uses lossy compression.",
                        "Fast": "Faster encoding with more compression.",
                        "Balanced": "Balanced file size and detail.",
                        "High": "Higher detail with slower encoding."}.get(preset, "")
            if any(r.vfr for r in clips):
                note += " Variable FPS normalized."
        return sources, outputs, note, bool(error)

    def update_rates(self):
        src, out, note, invalid = self.rate_summary()
        preset = self.preset.get()
        formats = {"AVI" if r.native_avi else "MP4" for r in self.preview_results.values()
                   if isinstance(r, ClipRate)}
        self.export_format.configure(text=("AVI" if preset == "RGB AVI" else
            "MP4" if preset != "Match source" else " / ".join(sorted(formats)) or "Auto"))
        source_text, output_text = display_range(src), display_range(out)
        # The estimate is always separate from the target editor, including custom FPS.
        for label, value in ((self.rate_source, source_text), (self.rate_output, output_text)):
            size = -10 if len(value)>9 else -12 if len(value)>5 else -15
            label.configure(font=("Segoe UI Semibold",size))
        self.rate_source.configure(text=source_text)
        self.rate_output.configure(text=output_text, fg=BAD if invalid and out else ACCENT)
        clips = [self.preview_results.get(p) for p in self.selected]
        complete = bool(clips) and all(isinstance(r, ClipRate) for r in clips) and not self.preview_pending
        # Preserve source and target rate visibility even in the invalid state,
        # but don't pretend an invalid selection can yield an output.
        resolution, frames, duration = predicted_render(clips,out,preset) if complete and not invalid else ("—","—","—")
        self.estimate_state.configure(text=("Reading clip…" if self.preview_pending else
                                     "Check motion settings" if invalid else
                                     f"{len(clips)} clips · estimate" if complete and len(clips)>1 else
                                     "Estimated output" if complete else "Add a clip"))
        self.estimate_resolution.configure(text=resolution,font=("Segoe UI Semibold",-13 if len(resolution)>11 else -16))
        self.estimate_frames.configure(text=frames)
        self.estimate_duration.configure(text=duration)
        if complete and not invalid and all(c.info for c in clips):
            try:
                model=self.models.get(self.model.get(),{}).get("id")
                plans=[estimate_storage(c.info,self.current_factor() or 2,preset.lower(),target_fps=o,
                    audio=self.audio.get(),output_suffix=export_suffix(c.info,preset.lower())) for c,o in zip(clips,out)]
                estimate=sum(p.output_estimate_bytes for p in plans)
                peak=max(p.decoded_bytes+(0 if model=="rifevs" or (model=="v426" and (not self.public_setup or self.app.public_native)) else p.rendered_bytes) for p in plans)
                note=f"Export est. {human_bytes(estimate)} | scratch est. {human_bytes(peak)} | 1 GiB reserve. " + note
            except (ValueError,KeyError,TypeError,OverflowError):pass
        self.rate_note.configure(text=note[:150], fg=BAD if invalid else MUTED)
        self.rate_details_button.configure(state="normal" if self.preview_results else "disabled")
        self.fill_rate_details()
        return invalid

    def preview_details(self):
        old = getattr(self, "preview_window", None)
        if old is not None and old.winfo_exists():
            old.lift()
            old.focus_set()
            return
        w = self.preview_window = tk.Toplevel(self.root)
        w.title("RiftDesk · Frame rates")
        width = min(800, max(620, self.root.winfo_width() - 80))
        height = min(510, 304 + 32 * min(6, len(self.selected)))
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
        w.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        w.minsize(620, 320)
        w.configure(bg=BG, padx=20, pady=18)
        w.transient(self.root)
        w.bind("<Escape>", lambda _e: w.destroy())
        title = tk.Frame(w, bg=BG)
        title.pack(fill="x")
        self.label(title, "Frame rates", ("Segoe UI Semibold", -21)).pack(side="left")
        self.rate_count = self.label(title, "", ("Segoe UI Semibold", -13), MUTED)
        self.rate_count.pack(side="right")
        self.label(w, "Exact rates are shown as fractions. Output frame counts are estimates.",
                   ("Segoe UI", -13), MUTED).pack(anchor="w", pady=(2, 15))
        footer = tk.Frame(w, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(14, 0))
        self.action(footer, "Done", w.destroy, True).pack(side="right", padx=(12, 0))
        self.preview_detail = self.label(footer, "", ("Segoe UI", -13), MUTED, justify="left")
        self.preview_detail.pack(fill="x", expand=True)
        self.preview_detail.bind("<Configure>", lambda e: self.preview_detail.configure(
            wraplength=max(250, e.width - 6)))
        listing = tk.Frame(w, bg=BORDER, padx=1, pady=1)
        listing.pack(fill="both", expand=True)
        tree = self.preview_tree = ttk.Treeview(listing, columns=("name","source","out","frames"),
                                                show="headings", height=3, selectmode="browse")
        bar = ttk.Scrollbar(listing, command=tree.yview, style="Queue.Vertical.TScrollbar")
        bar.pack(side="right", fill="y")
        tree.pack(side="left", expand=True, fill="both")
        tree.configure(yscrollcommand=bar.set)
        for key, text, width in (("name", "Clip", 180), ("source", "Source FPS", 128),
                                 ("out", "Output FPS", 128), ("frames", "Est. frames", 112)):
            anchor = "w" if key == "name" else "center"
            tree.heading(key, text=text, anchor=anchor)
            tree.column(key, width=width, minwidth=110, stretch=key == "name", anchor=anchor)
        tree.tag_configure("rate-error", foreground=BAD)
        tree.bind("<<TreeviewSelect>>", lambda _ev: self.preview_detail_text())
        self.detail_preview_key = None
        self.fill_rate_details()
        tree.focus_set()

    def fill_rate_details(self):
        window = getattr(self, "preview_window", None)
        if not window or not window.winfo_exists():
            return
        factor = self.current_factor()
        custom = self.custom_fps()
        key = (factor, custom, self.preset.get(), tuple(self.selected), tuple(self.preview_results.items()))
        if getattr(self, "detail_preview_key", None) == key:
            return
        self.detail_preview_key = key
        tree = self.preview_tree
        count = len(self.selected)
        self.rate_count.configure(text="1 clip" if count == 1 else f"{count} clips")
        old = tree.selection()
        tree.delete(*tree.get_children())
        cap = self.tool_state.get("maxOutputFps", 480)
        for i, path in enumerate(self.selected):
            result = self.preview_results.get(path)
            iid = str(i)
            if isinstance(result, ClipRate):
                target = custom if custom is not None else result.source * factor
                frames = output_frames(result.frames, result.source, target) if target > 0 else 0
                tree.insert("", "end", iid=iid, values=(path.name, str(result.source),
                            str(target) if target > 0 else "—", f"≈ {frames:,}" if frames else "—"),
                            tags=("rate-error",) if result.hdr or not result.source < target <= min(cap, 16 * result.source) else ())
            else:
                tree.insert("", "end", iid=iid, values=(path.name, "Unavailable" if result else "Pending", "—", "—"),
                            tags=("rate-error",) if result else ())
        if self.selected:
            row = old[0] if old and tree.exists(old[0]) else "0"
            tree.selection_set(row)
            tree.focus(row)
            tree.see(row)
        self.preview_detail_text()

    def preview_detail_text(self):
        pick = self.preview_tree.selection()
        if not pick or int(pick[0]) >= len(self.selected):
            self.preview_detail.configure(text="")
            return
        path = self.selected[int(pick[0])]
        result = self.preview_results.get(path)
        tone = MUTED
        if isinstance(result, ClipRate):
            custom = self.custom_fps()
            target = custom if custom is not None else result.source * self.current_factor()
            caption = f"{fps(float(result.source))} → {fps(float(target))} FPS"
            if result.hdr:
                caption += "   ·   Convert HDR to SDR first."
                tone = BAD
            elif not result.source < target <= min(self.tool_state.get("maxOutputFps", 480),
                                                     16 * result.source):
                caption += "   ·   Choose a supported output rate."
                tone = BAD
            else:
                tone = ACCENT
                if result.vfr:
                    caption += "   ·   Variable frame rate normalized"
                if self.preset.get() == "RGB AVI" or (self.preset.get() == "Match source" and result.native_avi):
                    caption += "   ·   RGB AVI"
                elif self.preset.get() == "Match source" and not result.matches_source:
                    caption += "   ·   Lossless RGB"
                    tone = WARN
        else:
            caption = result or "Reading clip information…"
            tone = BAD if result else MUTED
        name = path.name if len(path.name) < 54 else path.name[:31] + "…" + path.name[-18:]
        self.preview_detail.configure(text=f"{name}\n{caption[:126]}", fg=tone)

    def scan(self):
        state = self.app.config()
        self.tool_state = state
        preferred = next((m["id"] for title, m in self.models.items()
                          if title == self.model.get() and m["available"]), state["defaultModel"])
        self.models = ranked_models(state["models"])
        # The desktop setup inventory should match the available picker, while
        # the application backend retains its stable compatibility registry.
        self.tool_state = dict(state, models=list(self.models.values()))
        chosen = next((s for s, m in self.models.items() if m["id"] == preferred and m["available"]), None)
        selection = (chosen or next((s for s, m in self.models.items() if m["available"]), None)
                     or next((s for s, m in self.models.items() if m["id"] == preferred), None)
                     or next(iter(self.models), ""))
        self.inline_model.configure(values=tuple(self.models), height=min(10, max(1, len(self.models))))
        self.model.set(selection)
        self.path_label.set(str(self.app.output))
        if self.selected:
            self.schedule_preview()
        self.control_state()

    def is_importing(self):
        return bool(self.importer and self.importer.is_alive())

    def control_state(self):
        if getattr(self,"_applying_preset",False):
            return
        model = self.models.get(self.model.get(), {})
        invalid_provider=bool(self.public_setup and getattr(self.app,"provider_invalid",False))
        missing = invalid_provider or not self.tool_state.get("ffmpeg") or not model.get("available")
        self.ready_label.configure(text="●  Setup needed" if missing else "●  Tools ready",
                                   fg=WARN if missing else GOOD)
        self.encoding_preset_label.configure(text=self.preset.get())
        self.encoding_audio_label.configure(text="Preserve audio" if self.audio.get() else "Video only")
        self.encoding_summary.configure(text=f"Export · {self.preset.get()}" +
                                        (" · audio" if self.audio.get() else " · no audio"))
        self.device_label.configure(text="GPU · " + self.gpu.get())
        self.sync_stage()
        folder = self.app.output
        name = folder.name or str(folder)
        self.dest.configure(text="  " + (name if len(name)<=17 else name[:8]+"…"+name[-7:]))
        factors = self.factors()
        if self.current_factor_values != factors:
            self.current_factor_values = factors
            self.factorbox.configure(values=tuple(f"{x}×" for x in factors) + ("FPS",))
            if self.current_factor() not in factors and self.factor.get() != "FPS":
                self.factor.set(f"{factors[0]}×")
        self.rate_controls(factors)
        native_options = (not missing and model.get("id") == "v426"
                          and self.current_factor() in (2, 4) and self.gpu.get() != "-1")
        helper_ok=not self.public_setup or self.app.public_antiwarp
        native_ok=not self.public_setup or self.app.public_native
        self.set_anti_warp_available(not missing and helper_ok)
        self.set_cadence_available(native_options and self.protect_cuts.get() and native_ok)
        if self.public_setup and not helper_ok:self.anti_warp_toggle.configure(text="Anti-warp (helper unavailable)")
        if self.public_setup and not native_ok:self.cadence_toggle.configure(text="Smooth holds (helper unavailable)")
        invalid = self.update_rates()
        if invalid_provider:self.rate_note.configure(text="Approved tools changed. Recheck local tools in Settings.",fg=BAD)
        importing = self.is_importing()
        with self.app.lock:
            working = any(j.status not in TERMINAL for j in self.app.jobs.values())
        self.go.configure(state="disabled" if missing or importing or self.preview_pending or invalid or self.recovery_blocked()
                          or self.setup_worker or self.comparison or self.closing or not self.selected else "normal",
                          text="Importing…" if importing else "Inspecting…" if self.preview_pending else
                          f"Queue {len(self.selected)} renders" if len(self.selected) > 1 else
                          "Add to queue" if working and self.selected else "Start render")
        self.go.configure(image="" if self.go.instate(["disabled"]) else self.icon("play",INK,17))
        self.pick.configure(state="disabled" if importing or self.closing else "normal")
        self.dest.configure(state="disabled" if importing or working or self.closing else "normal")
        self.clear.configure(state="disabled" if importing else "normal")
        self.dest.configure(image="" if working or importing else self.icon("folder", MUTED, 17))
        self.compare.configure(image="" if working or len(self.selected) != 1
                               or self.go.instate(["disabled"]) else self.icon("play",TEXT,17))
        self.compare.configure(state="disabled" if working or len(self.selected) != 1
                               or self.go.instate(["disabled"]) else "normal")

    def open_comparison(self):
        self.control_state()
        if not self.compare.instate(["disabled"]):
            self.comparison = Comparison(self)
            self.control_state()

    def pick_clips(self):
        if self.closing or self.is_importing():
            return
        files = filedialog.askopenfilenames(parent=self.root, title="Choose source videos",
            filetypes=[("Supported videos", tuple("*" + s for s in sorted(ALLOWED_EXT))), ("All files", "*")])
        if not files:
            return
        self.set_input_files(files)

    def pick_output(self):
        if self.dest.instate(["disabled"]):
            return
        folder = filedialog.askdirectory(parent=self.root, title="Choose where to save exports",
                                         initialdir=str(self.app.output), mustexist=True)
        if not folder:
            return
        try:
            path = Path(folder).resolve(strict=True)
            if not path.is_dir():
                raise ValueError("Choose a folder, not a file.")
            with self.app.lock:
                self.app.output = path
            self.args.output = path
            self.path_label.set(str(path))
            self.notice.set("Future exports will use the selected folder.")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Save folder", clean_error(exc), parent=self.root)

    def custom_fps(self):
        if self.factor.get() != "FPS":
            return None
        raw = self.target.get().strip()
        whole, dot, decimal = raw.partition(".")
        if (not whole.isdigit() or not raw.isascii() or len(whole) > 3 or
                (dot and (not decimal.isdigit() or len(decimal) > 3))):
            return Fraction(0)
        return Fraction(raw)

    def current_preset(self):
        selected=self.models.get(self.model.get(),{})
        if not selected.get("available"):
            raise ValueError("Choose an available model before saving a preset.")
        custom=self.factor.get()=="FPS"
        target=self.target.get().strip() if custom else "60"
        return checked_preset(dict(model=selected.get("id"),mode="fps" if custom else "factor",
            factor=self.current_factor() or 2,target=target,quality=self.preset.get(),audio=self.audio.get(),
            protect_cuts=self.protect_cuts.get(),anti_warp=self.anti_warp_toggle.instate(["!disabled","selected"]),
            cadence=self.cadence_toggle.instate(["!disabled","selected"])))

    def apply_saved_preset(self,data):
        data=checked_preset(data)
        if getattr(self,"public_setup",False) and ((data["anti_warp"] and not self.app.public_antiwarp) or (data["cadence"] and not self.app.public_native)):
            raise ValueError("That preset requires unavailable native motion helpers. No settings were changed.")
        name,row=next(((n,r) for n,r in self.models.items() if r.get("id")==data["model"]),(None,None))
        if not row or not row.get("available"):
            raise ValueError("That preset's model is unavailable. No settings were changed.")
        if data["mode"]=="fps" and data["model"] not in self.app.vulkan_choices:
            raise ValueError("That preset's custom rate is unavailable here. No settings were changed.")
        if data["mode"]=="factor" and data["factor"] not in allowed_factors(self.tool_state,row):
            raise ValueError("That preset's multiplier is unavailable. No settings were changed.")
        if self.is_importing() or self.closing or self.comparison:
            raise ValueError("Finish the current import or preview before applying a preset.")
        self._applying_preset=True
        try:
            self.model.set(name)
            self.preset.set(data["quality"])
            self.audio.set(data["audio"])
            self.protect_cuts.set(data["protect_cuts"])
            self.anti_warp.set(data["anti_warp"])
            self.cadence.set(data["cadence"])
            if data["mode"]=="fps":self.target.set(data["target"])
            self.factor.set("FPS" if data["mode"]=="fps" else f"{data['factor']}\u00d7")
        finally:
            self._applying_preset=False
            self.control_state()

    def saved_presets(self):
        old=getattr(self,"presets_window",None)
        if old and old.winfo_exists():
            old.lift();return
        w,_,body,footer=self._settings_dialog("Saved interpolation presets",
            "Save and reuse model, rate, format and motion options.",400)
        self.presets_window=w
        w.grab_set()
        self.preset_records={}
        self.preset_list=ttk.Treeview(body,columns=("name","settings"),show="headings",height=4,selectmode="browse")
        self.preset_list.heading("name",text="Preset")
        self.preset_list.heading("settings",text="Model • rate • format")
        self.preset_list.column("name",width=155,stretch=False)
        self.preset_list.column("settings",width=355,stretch=True)
        self.preset_list.pack(fill="both",expand=True,pady=(6,3))
        self.preset_list.bind("<<TreeviewSelect>>",lambda _e:self.select_preset())
        self.preset_list.bind("<Double-1>",lambda _e:self.use_preset())
        line=tk.Frame(body,bg=PANEL);line.pack(fill="x",pady=(6,3))
        self.label(line,"Name",SMALL,MUTED).pack(side="left",padx=(0,7))
        self.preset_name=tk.StringVar(w)
        self.preset_entry=tk.Entry(line,textvariable=self.preset_name,bg=CARD,fg=TEXT,insertbackground=TEXT,relief="flat",highlightthickness=1,highlightbackground=BORDER,highlightcolor=ACCENT)
        self.preset_entry.pack(side="left",fill="x",expand=True)
        self.preset_save=self.button(line,"Save current",self.save_current_preset,"add","Soft")
        self.preset_save.pack(side="right",padx=(7,0))
        self.preset_tip=self.label(body,"GPU, folder, theme and Discord consent are not saved.",SMALL,MUTED,wraplength=575)
        self.preset_tip.pack(fill="x",pady=3)
        self.preset_apply=self.action(footer,"Apply preset",self.use_preset,True)
        self.preset_apply.pack(side="right")
        self.action(footer,"Close",w.destroy).pack(side="right",padx=8)
        self.preset_delete=self.button(footer,"Delete",self.delete_preset,"remove","Quiet")
        self.preset_delete.pack(side="left")
        try:
            self.preset_records=load_presets()
            self.refresh_presets()
        except (ValueError,OSError) as exc:
            self.preset_tip.configure(text=clean_error(exc),fg=BAD)
            for button in (self.preset_apply,self.preset_delete,self.preset_save):
                button.configure(state="disabled")
        self.preset_entry.focus_set()

    def refresh_presets(self, selected=None):
        tree=self.preset_list
        tree.delete(*tree.get_children())
        self._preset_names=list(self.preset_records)
        for i,(name,data) in enumerate(self.preset_records.items()):
            rate=data["target"]+" FPS" if data["mode"]=="fps" else str(data["factor"])+"×"
            model=dict(_PICKER_MODELS).get(data["model"],data["model"])
            tree.insert("","end",iid=str(i),values=(name,f"{model} • {rate} • {data['quality']}"))
            if name==selected:tree.selection_set(str(i))
        self.preset_apply.configure(state="normal" if selected else "disabled")
        self.preset_delete.configure(state="normal" if selected else "disabled")

    def selected_preset_name(self):
        chosen=self.preset_list.selection()
        return self._preset_names[int(chosen[0])] if chosen else None

    def select_preset(self):
        name=self.selected_preset_name()
        self.preset_apply.configure(state="normal" if name else "disabled")
        self.preset_delete.configure(state="normal" if name else "disabled")
        if name:
            self.preset_name.set(name)
            data=self.preset_records[name]
            switches=", ".join(label for flag,label in ((data["anti_warp"],"anti-warp"),
                       (data["protect_cuts"],"scene cuts"),(data["cadence"],"smooth holds"),(data["audio"],"audio")) if flag)
            self.preset_tip.configure(text="Enabled: "+(switches or "none")+" • GPU and destination unchanged.",fg=MUTED)

    def save_current_preset(self):
        try:
            name=checked_preset_name(self.preset_name.get())
            value=self.current_preset()
            previous=next((s for s in self.preset_records if s.casefold()==name.casefold()),None)
            if previous and not messagebox.askyesno("Replace saved preset?",f"Replace '{previous}' with current settings?",parent=self.presets_window):
                return
            records=dict(self.preset_records)
            if previous:records.pop(previous)
            records[name]=value
            write_presets(records);self.preset_records=records
            self.refresh_presets(name)
            self.preset_tip.configure(text=f"Saved '{name}'.",fg=GOOD)
        except (ValueError,OSError) as exc:self.preset_tip.configure(text=clean_error(exc),fg=BAD)

    def use_preset(self):
        name=self.selected_preset_name()
        if name:
            try:
                self.apply_saved_preset(self.preset_records[name])
                self.notice.set(f"Applied preset: {name}")
                self.presets_window.destroy()
            except (ValueError,OSError) as exc:self.preset_tip.configure(text=clean_error(exc),fg=BAD)

    def delete_preset(self):
        name=self.selected_preset_name()
        if name and messagebox.askyesno("Delete saved preset?",f"Delete '{name}'?",parent=self.presets_window):
            try:
                records=dict(self.preset_records);records.pop(name)
                write_presets(records);self.preset_records=records
                self.refresh_presets()
                self.preset_tip.configure(text=f"Deleted '{name}'.",fg=MUTED)
            except (ValueError,OSError) as exc:self.preset_tip.configure(text=clean_error(exc),fg=BAD)

    def render_options(self):
        return (self.models[self.model.get()]["id"], self.current_factor() or 2,
                self.preset.get().lower(), None if self.gpu.get() == "Auto" else int(self.gpu.get()),
                self.audio.get(), self.custom_fps(), self.protect_cuts.get(),
                self.anti_warp_toggle.instate(["!disabled", "selected"]),
                self.cadence_toggle.instate(["!disabled", "selected"]))

    def submit(self):
        self.control_state()
        if self.go.instate(["disabled"]):
            return
        with self.app.lock:
            room = MAX_ACTIVE - sum(j.status not in TERMINAL for j in self.app.jobs.values())
        if len(self.selected) > room:
            self.notice.set("The queue has no room." if room == 0 else f"Choose at most {room} more videos.")
            return
        try:
            scope = [(p, video_size(p)) for p in self.selected]
        except (ValueError, OSError) as exc:
            self.notice.set(clean_error(exc))
            return
        selected_backend = self.models[self.model.get()]
        if selected_backend.get("gpuOnly") and self.gpu.get() == "-1":
            self.gpu.set("Auto")
            self.notice.set("This backend uses a Vulkan GPU; switched the GPU setting to Auto.")
        args = self.render_options()
        self.follow = True
        self.filter.set("All jobs")
        self.preview_paused = False
        self.update_live(None)
        self.stop_import.clear()
        self.importer = threading.Thread(target=self.import_files, args=(scope, args),
                                         daemon=True, name="RiftDesk import")
        self.importer.start()
        self.control_state()

    def import_files(self, videos, options, retry=False, recovering=None):
        worker_app = self.app
        failed, queued = [], 0
        recovery_failure=""
        plans={}
        if not recovering:
            try:
                if self.public_setup:worker_app.validate_public_tools(options[0])
                extras=[]
                for idx,(path,length) in enumerate(videos):
                    info=probe(worker_app.ffprobe,path,cancelled=self.stop_import.is_set)
                    model,factor,quality,_,audio,target=options[:6]
                    plan=estimate_storage(info,factor,quality,source_bytes=length,target_fps=target,
                                           audio=audio,output_suffix=export_suffix(info,quality))
                    plans[idx]=plan
                    work=plan.decoded_bytes+(0 if model=="rifevs" or (model=="v426" and (not self.public_setup or self.app.public_native)) else plan.rendered_bytes)
                    extras.append((length,work,plan.output_bytes,worker_app.output))
                worker_app.check_storage(extras)
            except (ValueError,OSError,InterruptedError,RuntimeError) as exc:
                self.events.put(("retried" if retry else "imported",(0,[p for p,_ in videos])))
                self.events.put(("notice",clean_error(exc)))
                return
        for index, (path, length) in enumerate(videos):
            record = recovering[index] if recovering else None
            if self.stop_import.is_set():
                failed.append(path)
                continue
            job = None
            try:
                use_options=record_options(record) if record else options
                if self.public_setup and ((use_options[7] and not worker_app.public_antiwarp) or (use_options[8] and not worker_app.public_native)):
                    raise ValueError("Saved settings require unavailable native motion helpers. Review and add the original clip again.")
                if record and not source_matches(record):
                    raise ValueError("A saved source changed or is missing. Add it again to review settings.")
                destination=Path(record["output"]) if record and record["output"] else worker_app.output
                if not destination.is_dir():raise ValueError("A saved export folder is missing.")
                if record and any(destination.glob("*[[]"+record["id"][:10]+"[]].*")):
                    raise ValueError("An export with this recovered job's identifier already exists. Review it before discarding the saved job.")
                signature=fingerprint_source(path)
                if signature["size"]!=length:raise ValueError("The original source changed before import.")
                plan=plans.get(index)
                if plan is None:
                    info=probe(worker_app.ffprobe,path,cancelled=self.stop_import.is_set)
                    _,factor,quality,_,audio,target=use_options[:6]
                    plan=estimate_storage(info,factor,quality,source_bytes=length,target_fps=target,
                             audio=audio,output_suffix=export_suffix(info,quality))
                job = worker_app.register(path.name, *use_options[:5], length,
                                          recovered_id=record["id"] if record else None,destination=destination,storage_plan=plan)
                job.original_source=path.resolve()
                job.source_signature=(signature["size"],signature["mtime_ns"])
                job.recovery_fingerprint=signature
                job.target_fps, job.protect_cuts, job.anti_warp = use_options[5:8]
                job.cadence = bool(use_options[8]) if len(use_options)>8 else False
                with worker_app.lock:
                    self.import_job = job
                    worker_app.persist_recovery(required=True)
                def advance(percent, item=job):
                    worker_app.change(item, progress=round(percent, 1))
                stage_local(path, job, length, advance, self.stop_import.is_set)
                if fingerprint_source(path)!=signature:
                    raise ValueError("The source changed while importing. Add it again to review settings.")
                with worker_app.lock:
                    if job.cancel.is_set() or self.stop_import.is_set():
                        raise InterruptedError("Import cancelled.")
                    worker_app.change(job, progress=0, message="Waiting in queue")
                    self.import_job = None
                    if record:
                        # Keep unresolved journal record until the new staged job is ready.
                        previous=worker_app.recovery_records[:]
                        worker_app.recovery_records=[r for r in previous if r["id"]!=record["id"]]
                        try:worker_app.persist_recovery(required=True)
                        except ValueError:
                            worker_app.recovery_records=previous
                            raise
                    worker_app.ready.put(job)
                    worker_app.persist_recovery()
                    queued += 1
            except (OSError, ValueError, InterruptedError) as exc:
                if record:recovery_failure=clean_error(exc)
                if job:
                    with suppress(OSError):
                        job.tmp.cleanup()
                    state = "cancelled" if isinstance(exc, InterruptedError) else "failed"
                    worker_app.change(job, status=state, progress=None, message=clean_error(exc))
                    if record:worker_app.abandon(job)
                    with worker_app.lock:
                        self.import_job = None
                else:
                    self.events.put(("notice", clean_error(exc)))
                failed.append(path)
        self.events.put(("recovered" if recovering else "retried" if retry else "imported", (queued, failed)))
        if recovering and recovery_failure:self.events.put(("notice",recovery_failure))

    def recovery_blocked(self):
        app=self.app
        return bool(app.recovery_records or app.recovery_warning)

    def update_recovery_banner(self):
        app=self.app
        count=len(app.recovery_records)
        warning=app.recovery_warning
        if not count and not warning:
            self.recovery_banner.grid_remove()
            return
        self.recovery_banner.grid()
        self.recovery_status.configure(text=warning or f"{count} unfinished render(s) saved from your previous session. Review before starting.")
        self.recovery_review.configure(state="normal" if app.recovery and not self.is_importing() else "disabled")

    def review_recovery(self):
        app=self.app
        if not app.recovery or self.is_importing():return
        records=list(app.recovery_records)
        if not records and not app.recovery_warning:return
        window,_,body,footer=self._settings_dialog("Recover unfinished renders",
           "Nothing restores automatically. Interrupted renders restart from the beginning.",400)
        window.grab_set()
        tree=ttk.Treeview(body,columns=("source","settings"),show="headings",height=5)
        tree.heading("source",text="Source video");tree.heading("settings",text="Saved model / rate")
        tree.column("source",width=280);tree.column("settings",width=240)
        tree.pack(fill="both",expand=True,pady=5)
        for r in records:
            rate=r["target_fps"]+" FPS" if r["target_fps"] else str(r["factor"])+"x"
            tree.insert("","end",values=(Path(r["source"]).name,f'{r["model"]} / {rate} / {r["quality"]}'))
        self.label(body,app.recovery_warning or "Sources and settings will be rechecked; original files stay untouched. Restored jobs remain paused until Resume queue.",
                   SMALL,MUTED,wraplength=550,justify="left").pack(fill="x",pady=6)
        def discard():
            if not messagebox.askyesno("Discard saved records?","Remove the unfinished queue record only? Video files and exports will not be deleted.",parent=window):return
            try:app.discard_recovery()
            except (ValueError,OSError):self.notice.set("Could not discard the saved recovery record.");return
            window.destroy();self.update_recovery_banner();self.control_state()
        def restore():
            if not records:return
            window.destroy()
            app.ready.pause(); self.stop_import.clear()
            self.importer=threading.Thread(target=self.import_files,
               args=([(Path(r["source"]),r["size"]) for r in records],None,False,records),
               daemon=True,name="RiftDesk recovery")
            self.importer.start()
            self.notice.set("Reviewing saved sources and restoring paused jobs...")
            self.control_state()
        self.action(footer,"Restore paused",restore,True).pack(side="right") if records else None
        self.action(footer,"Close",window.destroy).pack(side="right",padx=7)
        self.action(footer,"Discard saved records",discard).pack(side="left")

    def observe_diagnostics(self, jobs):
        # Store transition codes only, never source names, output names, or raw errors.
        seen={}
        for job in jobs:
            state=job.get("status")
            key=job.get("id")
            seen[key]=state
            if self._diag_seen.get(key)==state:
                continue
            code = (classify_error(job.get("message", "")) if state=="failed" else
                    "completed" if state=="done" else "cancelled" if state=="cancelled" else "started")
            self.diagnostics.record(state,code)
        self._diag_seen=seen

    def request_diagnostics(self, force=False):
        if self.closing or self._diag_pending or (self._diag_data is not None and not force):
            return
        self._diag_pending=True
        self.diag_status.configure(text="Checking local system...",fg=MUTED)
        self.diag_export.configure(state="disabled")
        tools={"ffmpeg":bool(self.app.ffmpeg),"ffprobe":bool(self.app.ffprobe),
               "vulkan":bool(self.app.vulkan426),"vapoursynth":bool(self.app.vs_ready)}
        def collect():
            try:data=self.diagnostics.snapshot(tools)
            except Exception:data=None
            self.events.put(("diagnostics",data))
        threading.Thread(target=collect,daemon=True,name="RiftDesk local diagnostics").start()

    def show_diagnostics(self, data):
        self._diag_pending=False
        self._diag_data=data
        if not data:
            self.diag_status.configure(text="Local check failed. Refresh to try again.",fg=BAD)
            return
        names={"ffmpeg":"FFmpeg","ffprobe":"FFprobe","vulkan":"RIFE Vulkan","vapoursynth":"VapourSynth"}
        self.diag_tools.configure(text="\n".join(names.get(k,k)+": "+("Installed" if v else "Not found")
                                                   for k,v in data["tools"].items()))
        devices=data.get("gpus",[])
        self.diag_gpu.configure(text="\n".join(f'{d["name"]} | driver {d["driver"] or "unknown"}' for d in devices)
                                or "Not detected ("+data.get("gpu_status","unavailable")+")")
        if data.get("gpu_status")=="installed":self.diag_gpu.configure(text="Installed display drivers (active adapters unverified):\n"+self.diag_gpu.cget("text"))
        recent=data.get("events",[])[-4:]
        self.diag_recent.configure(text="\n".join(f'{e["stage"].capitalize()} / {e["code"].replace("_"," ")}'
                                                     for e in recent[::-1]) or "No events captured")
        failed=next((e for e in reversed(data.get("events",[])) if e["stage"]=="failed"),None)
        self.diag_error.configure(text=("Latest failure: "+failed["code"].replace("_"," ")+
                                         ". Open the queue's View error for the local message." if failed else "No failed jobs recorded"),
                                  fg=BAD if failed else MUTED)
        self.diag_status.configure(text="Report captured locally. Refresh for newer events.",fg=GOOD)
        self.diag_export.configure(state="normal")

    def export_diagnostics(self):
        if not self._diag_data:return
        path=filedialog.asksaveasfilename(parent=self.root,title="Save privacy-safe diagnostics report",
                                           initialfile="RiftDesk-diagnostics.json",defaultextension=".json",
                                           filetypes=[("JSON report","*.json")])
        if not path:return
        try:self.diagnostics.export(Path(path), self._diag_data)
        except (OSError,ValueError):
            self.diag_status.configure(text="Could not save. Choose a new filename in a writable folder.",fg=BAD)
        else:self.diag_status.configure(text="Diagnostics saved locally.",fg=GOOD)

    def current_jobs(self):
        with self.app.lock:
            pending=list(self.app.ready.snapshot())
            waiting={j.id for j in pending}
            live=[j for j in self.app.jobs.values() if j.status not in TERMINAL|{"queued"}]
            imports=[j for j in self.app.jobs.values() if j.status=="queued" and j.id not in waiting]
            finished=[j for j in reversed(self.app.jobs.values()) if j.status in TERMINAL]
            return [j.public() for j in live+pending+imports+finished]

    def toggle_queue_pause(self):
        if self.app.ready.paused:
            self.app.ready.resume()
            self.notice.set("Queue resumed.")
        else:
            self.app.ready.pause()
            self.notice.set("Waiting jobs paused. Any current render will finish.")
        self.app.persist_recovery()
        self.refresh()

    def move_pending(self,delta):
        job=self.selected_job()
        if job and self.app.ready.move(job,delta):
            self.app.persist_recovery()
            self.notice.set("Waiting job moved.")
        self.refresh()

    def retry_selected(self):
        job=self.selected_job()
        if not job or job.status not in {"failed","cancelled"} or self.is_importing() or self.closing:
            return
        if not job.original_source or not job.source_signature:
            self.notice.set("The original local video is unavailable. Add it again to retry.")
            return
        with self.app.lock:
            if sum(j.status not in TERMINAL for j in self.app.jobs.values())>=MAX_ACTIVE:
                self.notice.set("The queue is full. Wait for a render before retrying.")
                return
        path=job.original_source
        try:
            length=video_size(path);stat=path.stat()
            if (stat.st_size,stat.st_mtime_ns)!=job.source_signature:
                self.notice.set("The original video changed. Add it again to review its new settings.")
                return
        except (ValueError,OSError) as exc:
            self.notice.set(clean_error(exc));return
        opts=(job.model_key,job.factor,job.quality,job.gpu,job.audio,job.target_fps,
              job.protect_cuts,job.anti_warp,job.cadence)
        self.stop_import.clear()
        self.importer=threading.Thread(target=self.import_files,args=([(path,length)],opts,True),
                                      daemon=True,name="RiftDesk retry")
        self.importer.start()
        self.notice.set("Retrying the original clip with its saved render settings. A new output name will be used.")
        self.control_state()

    def follow_active(self):
        self.follow = True
        for row in self.tree.selection():
            self.tree.selection_remove(row)
        self.refresh()

    def tree_selection(self, _event):
        if self.tree.selection():
            self.follow = False
        self.refresh()

    def selected_job(self):
        selection = self.tree.selection()
        with self.app.lock:
            return self.app.jobs.get(selection[0]) if selection else None

    def refresh_focus(self, event):
        # During keyboard navigation, expose newly available actions immediately.
        if not self.closing and event.widget.winfo_toplevel() == self.root:
            self.refresh()

    def escape_cancel(self, event):
        if event.widget.winfo_toplevel() != self.root or event.widget.winfo_class() in {
                "TCombobox", "Combobox", "Listbox", "TSpinbox", "Spinbox", "Entry", "TEntry"}:
            return None
        self.cancel_active()
        return "break"

    def active_target(self):
        # Import copies happen off-thread while a different job can render.
        with self.app.lock:
            return next((j for j in self.app.jobs.values()
                         if j.status not in TERMINAL | {"queued"}), None)

    def cancel_import(self):
        if not self.is_importing() or self.stop_import.is_set():
            return False
        self.stop_import.set()
        with self.app.lock:
            job = self.import_job
            if job and job.status not in TERMINAL:
                job.cancel.set()
                job.message = "Cancelling…"
        self.notice.set("Cancelling file import…")
        self.refresh()
        return True

    def cancel_active(self):
        with self.app.lock:
            job = self.active_target()
            if job is None and not self.is_importing() and not self.app.ready.paused:
                pending=self.app.ready.snapshot()
                job=pending[0] if pending else None
            if job:
                if not job.cancel.is_set():
                    self.app.cancel_job(job)
                    self.notice.set("Cancellation requested. Waiting for tools to stop.")
            elif self.is_importing():
                self.cancel_import()
        self.refresh()

    def cancel_all(self):
        with self.app.lock:
            busy = self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values())
        if not busy or not messagebox.askyesno("Cancel queue?",
                "Cancel the current render, file import and all waiting jobs?",
                parent=self.root, icon="warning"):
            return
        self.stop_import.set()
        with self.app.lock:
            for j in self.app.jobs.values():
                if j.status not in TERMINAL:
                    self.app.cancel_job(j)
        self.notice.set("Stopping the current work and queue…")
        self.refresh()

    def cancel_selected(self):
        j = self.selected_job()
        if j:
            with self.app.lock:
                if j.status not in TERMINAL:
                    self.app.cancel_job(j)
                    self.notice.set("Cancellation requested.")
        self.refresh()

    def open_output(self):
        try:
            open_path(self.app.output)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Output folder", clean_error(exc), parent=self.root)

    def open_result(self):
        j = self.selected_job()
        if j is None and self.filter.get() in {"All jobs", "Completed"}:
            with self.app.lock:
                j = next((job for job in reversed(self.app.jobs.values()) if job.status == "done"), None)
        if j and j.status == "failed":
            messagebox.showerror("Render failed", j.message or "The job could not finish.", parent=self.root)
        elif j and j.status == "done" and j.output:
            try:
                open_path(j.output)
            except (ValueError, OSError) as exc:
                messagebox.showerror("Open video", clean_error(exc), parent=self.root)

    def paint_chart(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 4 or h < 4:
            return
        self.canvas.delete("all")
        if len(self.trace) < 2:
            if w >= 250:
                self.canvas.create_text(w - 4, h / 2, text="Live rate appears during interpolation",
                                        anchor="e", fill=MUTED, font=("Segoe UI", 9))
            return
        for p in range(1, 6):
            x = (w - 16) * p / 6 + 8
            self.canvas.create_line(x, 8, x, h - 10, fill=BORDER)
        for p in range(1, 4):
            y = (h - 16) * p / 4 + 8
            self.canvas.create_line(8, y, w - 8, y, fill=BORDER)
        peak = max(self.trace) * 1.14
        xy = []
        for p, value in enumerate(self.trace):
            xy += [8 + p * (w - 16) / (len(self.trace) - 1),
                   h - 11 - value / peak * (h - 20)]
        self.canvas.create_polygon([8, h - 11] + xy + [w - 8, h - 11], fill=_blend(PANEL, ACCENT, .19), outline="")
        self.canvas.create_line(xy, width=2, fill=LIVE, joinstyle="round")

    def update_inline_monitor(self, live):
        if live is None:
            self.show_inline_render()
            return
        state = live["status"]
        cancelling = str(live.get("message", "")).startswith("Cancelling")
        progress = live.get("progress")
        known = isinstance(progress, (int, float)) and math.isfinite(progress)
        percent = min(100, max(0, progress)) if known else 0
        phase = "Cancelling..." if cancelling else STATUS.get(state, "Rendering")
        title = f"{phase} · {percent:.0f}%" if known else phase
        total = live.get("totalFrames") or 0
        frames = f'{live.get("frames") or 0:,}/{total:,} frames' if total else "Preparing frames"
        speed = fps(live.get("processingFps"))
        eta = clock(live.get("eta")) if state == "interpolating" else "-"
        elapsed = clock(live.get("elapsed"))
        eta_text = ("Stopping tools" if cancelling else
                    "Finalizing export" if state == "encoding" else
                    f"ETA {eta}" if eta != "-" else "ETA estimating")
        detail = "  ·  ".join((frames, f"{speed} FPS" if speed != "-" else "FPS estimating",
                            f"Elapsed {elapsed}", eta_text))
        self.show_inline_render(title, detail, percent, cancelling=cancelling)

    def update_monitor(self, meta):
        self.resource_line(meta)
        if meta is None:
            if self.monitor_job is not None:
                self.trace, self.trace_key, self.monitor_job = [], None, None
                self.paint_chart()
            self.phase.configure(text="Idle", fg=MUTED)
            self.speed.configure(text="—")
            self.speed_head.configure(text="Processing FPS")
            self.progress["value"] = 0
            self.progress_label.configure(text="")
            if self.preview_pending:
                hint = "Inspecting selected videos..."
            elif not self.selected:
                hint = "Add a video to begin."
            elif self.go.instate(["disabled"]):
                hint = "Review the settings and output rate above."
            else:
                hint = "Ready to render."
            self.message.configure(text=hint)
            for s in self.small_stats.values():
                s.configure(text="—")
            return
        state = meta["status"]
        changed = meta["id"] != self.monitor_job
        if changed:
            self.trace, self.trace_key, self.monitor_job = [], None, meta["id"]
        if state == "interpolating" and fps(meta["processingFps"]) != "—":
            mark = (meta["frames"], meta["processingFps"])
            if mark != self.trace_key:
                self.trace_key = mark
                self.trace = (self.trace + [meta["processingFps"]])[-32:]
                changed = True
        if changed:
            self.paint_chart()
        speed = fps(meta["processingFps"])
        self.speed_head.configure(text="Processing FPS" if state == "interpolating" else
                                  "Last measured FPS" if speed != "—" else "Processing FPS")
        self.speed.configure(text=speed)
        cancelling = meta["message"] == "Cancelling…"
        importing = state == "queued" and meta["message"] == "Receiving local video"
        self.phase.configure(text="Cancelling…" if cancelling else "Importing" if importing else STATUS[state],
                             fg=GOOD if state == "done" else BAD if state in {"failed","cancelled"} or cancelling else LIVE)
        values = (fps(meta["sourceFps"]), fps(meta["targetFps"]),
                  clock(meta["elapsed"]) if state != "queued" else "—",
                  clock(meta["eta"]) if state == "interpolating" else "—")
        for child, value in zip(self.small_stats.values(), values):
            child.configure(text=value)
        progress = meta["progress"] if isinstance(meta["progress"], (int, float)) else None
        self.progress["value"] = progress or 0
        self.progress_label.configure(text=f"{progress:.0f}%" if progress is not None
                                      and state not in TERMINAL else "")
        frames = f' · {meta["frames"]:,}/{meta["totalFrames"]:,} frames' if meta["totalFrames"] else ""
        detail = f'{meta["name"]} · {meta["message"]}{frames}'
        if meta.get("warnings"):
            detail += "\n" + " ".join(meta["warnings"])
        self.message.configure(text=detail[:345])

    def resource_line(self, meta):
        cpu, ram = self.meter.read()
        summary = []
        if cpu is not None:
            summary.append(f"System CPU {cpu}%")
        if ram is not None:
            summary.append(f"{ram:.1f} GiB RAM available")
        elif meta is not None and isinstance(meta.get("availableRamMiB"), int):
            summary.append(f"{meta['availableRamMiB'] / 1024:.1f} GiB RAM at start")
        if meta is not None:
            threads = meta.get("cpuThreads") or {}
            stage = meta.get("status")
            key = "decode" if stage == "decoding" else "encode" if stage == "encoding" else None
            if key and threads.get(key + "Read") and threads.get(key + "Write"):
                summary.append(f"FFmpeg threads: {threads[key + 'Read']} read / {threads[key + 'Write']} write")
            elif stage == "interpolating":
                summary.append("Interpolation + encoding" if meta.get("overlap")
                               else "GPU inference · CPU prepares and writes frames")
        self.resources.configure(text="  ·  ".join(summary) or "GPU inference · CPU preparation and export")

    def update_live(self, job):
        feed = self.live_feed
        visible = (not self.closing and not self.preview_paused and self.viewport.winfo_viewable()
                   and not self.comparison)
        feed.viewport = ((min(960, self.viewport.winfo_width()), min(540, self.viewport.winfo_height()))
                         if visible else None)
        latest = feed.latest
        if (visible and job and latest and latest[0] == job["id"] and
                job["status"] in {"interpolating", "encoding"} and job["message"] != "Cancelling…"):
            if self.live_key == latest[:2]:
                return
            with suppress(tk.TclError):
                image = tk.PhotoImage(master=self.root, data=latest[2], format="PPM")
                self.live_key = latest[:2]
                self.live_frame = image, job["name"], latest[1], job["totalFrames"]
                self.schedule_redraw()
        elif self.live_frame:
            self.live_frame = self.live_key = None
            self.schedule_redraw()

    def _notify_completed(self, jobs):
        if self.closing:
            return
        current = {j["id"] for j in jobs}
        self._notified_jobs.intersection_update(current)
        done = [j for j in jobs if j["status"] == "done" and j.get("output") and j["id"] not in self._notified_jobs]
        if not done:
            return
        self._notified_jobs.update(j["id"] for j in done)
        if len(done) == 1:
            body = "One video is ready in your output folder."
        else:
            body = f'{len(done)} videos are ready in your output folder.'
        self.notifications.notify("Interpolation complete", body, key="job:"+":".join(sorted(j["id"] for j in done)))

    def signed_controls(self):
        if not getattr(self,"public_setup",False) or not hasattr(self,"signed_check_button"):return
        self.signed_status_label.configure(text=self.signed_status)
        state=self._signed_state
        self.signed_check_button.pack_forget()
        self.signed_update_button.pack_forget()
        self.signed_cancel_button.pack_forget()
        self.signed_manual_button.pack_forget()
        self.signed_progressbar.pack_forget()
        if state=="downloading":
            self.signed_progressbar.configure(value=self._signed_progress)
            self.signed_progressbar.pack(fill="x",before=self.signed_actions,pady=(0,7))
            self.signed_cancel_button.pack(fill="x")
        elif state in {"offered","staged"}:
            self.signed_update_button.configure(text="Download & update" if state=="offered" else "Open verified setup")
            self.signed_update_button.pack(fill="x")
            self.signed_check_button.configure(text="Check again",state="normal")
            self.signed_check_button.pack(fill="x",pady=(4,0))
        else:
            self.signed_check_button.pack(fill="x")
            self.signed_check_button.configure(text="Checking…" if state=="checking" else "Verifying…" if state=="verifying" else "Check for updates",
              state="disabled" if self._signed_worker or self.closing else "normal")
            if state=="manual":self.signed_manual_button.pack(fill="x",pady=(4,0))

    def check_signed_release(self):
        if self.closing or self._signed_worker:return
        previous=(self._signed_offer,self._signed_path)
        self._signed_offer=self._signed_path=None
        self._signed_state="checking";self.signed_status=f"Version {self.signed_current} • Checking…"
        def worker():
            try:
                from signed_updates import check_signed_update,discard_verified_update
                if all(previous):
                    with suppress(Exception):discard_verified_update(*previous)
                release=check_signed_update(self.signed_current)
                self.events.put(("signed_result",("offer",release)))
            except Exception:
                self.events.put(("signed_result",("manual","Could not verify a signed release. Check again or review the official releases page.")))
        self._signed_worker=threading.Thread(target=worker,daemon=True,name="RiftDesk signed release check")
        self.signed_controls();self._signed_worker.start()

    def signed_update_action(self):
        if self.closing or self._signed_worker or not self._signed_offer:return
        release=self._signed_offer
        if self._signed_state=="offered":
            if not messagebox.askyesno("Download signed RiftDesk update?",f"Download RiftDesk {release.version} ({release.size/1024**2:.1f} MiB)?\n\nThe app verifies the signed release and installer. You will choose whether to open setup afterward. Your current version, videos and tools will remain unchanged.",parent=self.root,default=messagebox.NO):return
            self._signed_stop.clear();self._signed_state="downloading";self._signed_progress=0
            self.signed_status=f"Downloading {release.version}…"
            def worker():
                try:
                    from signed_updates import download_verified_update,discard_verified_update
                    def progress(done,total):
                        self.events.put(("signed_progress",100*done/max(1,total)))
                    path=download_verified_update(release,progress=progress,cancelled=self._signed_stop.is_set)
                    if self._signed_stop.is_set():
                        with suppress(Exception):discard_verified_update(release,path)
                        raise InterruptedError()
                    self.events.put(("signed_result",("staged",path)))
                except InterruptedError:self.events.put(("signed_result",("cancelled",None)))
                except Exception:self.events.put(("signed_result",("manual","Download or signature verification failed. Nothing was installed.")))
            self._signed_worker=threading.Thread(target=worker,daemon=True,name="RiftDesk signed download")
            self.signed_controls();self._signed_worker.start()
        elif self._signed_state=="staged":
            issue=self.signed_queue_issue()
            if issue:
                self.signed_status=issue;self.signed_controls();return
            if not messagebox.askyesno("Open verified RiftDesk setup?",f"Close RiftDesk and open the verified {release.version} setup?\n\nAny paused recoverable queue will be saved. In setup, choose Install or Portable. If cancelled or startup fails, reopen your previous app.",parent=self.root,default=messagebox.NO):return
            self._signed_state="verifying";self.signed_status="Rechecking verified setup…"
            def worker():
                try:
                    from signed_updates import verify_staged_update
                    path=verify_staged_update(release,self._signed_path)
                    self.events.put(("signed_result",("handoff",path)))
                except Exception:self.events.put(("signed_result",("manual","The saved installer could not be reverified. Nothing was installed.")))
            self._signed_worker=threading.Thread(target=worker,daemon=True,name="RiftDesk signed handoff verification")
            self.signed_controls();self._signed_worker.start()

    def cancel_signed_download(self):
        if self._signed_state=="downloading":
            self._signed_stop.set()
            self.signed_status="Cancelling download…"
            self.signed_status_label.configure(text=self.signed_status)
            self.signed_cancel_button.configure(state="disabled")

    def signed_queue_issue(self):
        if self.setup_worker or self.is_importing() or self.comparison:return "Finish imports, previews or tool setup before updating."
        app=self.app
        with app.lock:
            jobs=[j for j in app.jobs.values() if j.status not in TERMINAL]
            pending=set(j.id for j in app.ready.snapshot())
            if any(j.status!="queued" or j.id not in pending for j in jobs):
                return "Let the current render finish before opening setup."
            if jobs and not app.ready.paused:
                return "Pause waiting renders in Render queue before updating."
            if jobs and (not app.recovery or app.recovery_warning or any(not record_from_job(j,j.destination or app.output) for j in jobs)):
                return "Queue recovery is unavailable. Finish the waiting renders before updating."
            # A corrupt or busy journal must never be overwritten by an update.
            if app.recovery_warning:return "Resolve the queue recovery warning before updating."
            if app.recovery:
                try:app.persist_recovery(required=True)
                except Exception:return "Could not save the render queue. Nothing was closed."
        return ""

    def signed_result(self,data):
        state,value=data
        self._signed_worker=None
        self.signed_cancel_button.configure(state="normal")
        if state=="staged" and (self.closing or self._signed_stop.is_set()):
            if not self.closing:
                from signed_updates import discard_verified_update
                release=self._signed_offer
                threading.Thread(target=lambda:discard_verified_update(release,value),daemon=True,name="Discard cancelled update").start()
            else:self._signed_path=value  # shutdown owns cleanup
            state="cancelled"
        if self.closing:return
        if state=="offer":
            self._signed_offer=value
            self._signed_state="offered" if value else "idle"
            self.signed_status=f"Version {self.signed_current} • {value.version} available (signature verified)" if value else f"Version {self.signed_current} • You're up to date."
            if value:self._notify_update_available(value)
        elif state=="staged":
            self._signed_path=value;self._signed_state="staged"
            self.signed_status=f"RiftDesk {self._signed_offer.version} verified. Ready to open setup."
        elif state=="cancelled":
            self._signed_state="offered"
            self.signed_status="Download cancelled. Current version unchanged."
        elif state=="manual":
            self._signed_offer=self._signed_path=None;self._signed_state="manual"
            self.signed_status=value
        elif state=="handoff":
            issue=self.signed_queue_issue()
            if issue:
                self._signed_state="staged";self.signed_status=issue
            else:
                self._signed_handoff=(self._signed_offer,value)
                self.signed_status="Closing safely to open verified setup…"
                self.close()
        self.signed_controls()

    def _notify_update_available(self, release):
        if self.closing or release is None or release.version in self._notified_release:
            return
        self._notified_release.add(release.version)
        self.notifications.notify("New RiftDesk update", f'RiftDesk {release.version} is available. Open Settings to review the update.', key="update:"+release.version)

    def _schedule_update_check(self, delay=6*60*60*1000):
        if not self.closing:
            self._auto_update_after = self.root.after(delay, self._automatic_update_check)

    def _automatic_update_check(self):
        self._auto_update_after = None
        if self.closing:
            return
        if self.setup_worker or self._auto_update_running:
            self._schedule_update_check(60000)
            return
        self._auto_update_running = True
        def worker():
            try:
                helper = import_module(self.update_helper)
                if getattr(self,"public_setup",False):
                    from signed_updates import check_signed_update
                    release=check_signed_update(self.signed_current)
                else:release=helper.check_for_update(ROOT)
            except Exception:
                release = None  # Offline or unavailable release metadata is not a notification.
            self.events.put(("auto_update", release))
        threading.Thread(target=worker, daemon=True, name="RiftDesk release check").start()

    def _set_presence_runtime(self, enabled):
        backend=self.presence
        enabled=bool(enabled and backend is not None and backend.available)
        self._presence_last=None
        self.presence_opted_in=False
        if backend is not None:
            try:
                backend.configure(enabled)
                self.presence_opted_in=enabled
            except Exception:
                # Optional feature only; never interrupt a render or falsely
                # claim a connection if the helper is unavailable.
                self.presence_save_warning="Discord activity unavailable."
                with suppress(Exception):
                    backend.configure(False)
        self.presence_toggle_value.set(self.presence_opted_in)
        self._refresh_presence_status()

    def change_presence_preference(self):
        requested=bool(self.presence_toggle_value.get())
        backend=self.presence
        if requested and (backend is None or not backend.available):
            self._set_presence_runtime(False)
            return
        self.presence_save_warning=""
        if not requested:
            # Clear immediately, even if the filesystem is temporarily read-only.
            self._set_presence_runtime(False)
        try:
            save_presence_preference(requested)
        except OSError:
            self.presence_save_warning=("Unable to save consent; sharing remains off." if requested else
                                       "Sharing is off; unable to save this preference.")
            self._set_presence_runtime(False)
            return
        self.presence_preference=requested
        if requested:
            self._set_presence_runtime(True)
            if self.presence_opted_in:
                self._update_presence(self.current_jobs())
            else:
                with suppress(OSError):
                    save_presence_preference(False)
                self.presence_preference=False

    def _refresh_presence_status(self):
        backend=self.presence
        if self.presence_save_warning:
            status,color=self.presence_save_warning,WARN
        elif backend is None or not backend.available:
            status,color="Unavailable — app identity not configured.",MUTED
        elif not self.presence_opted_in:
            status,color="Off",MUTED
        else:
            status,color=str(backend.status),GOOD if backend.connected else MUTED
        self.presence_status.configure(text=status,fg=color)

    def _update_presence(self,jobs):
        if not self.presence_opted_in or self.closing or self.presence is None:
            return
        # Only fixed stage/model IDs and finite numerical values cross the
        # optional boundary. Never send job names, paths, IDs or metadata.
        stages={"queued","probing","decoding","interpolating","encoding"}
        job=next((j for j in jobs if j.get("status") in stages-{"queued"}),None)
        if job is None:
            job=next((j for j in reversed(jobs) if j.get("status")=="queued"),None)
        if job is None:
            payload=("idle",None,None,None)
        else:
            stage=job["status"]
            with self.app.lock:
                record=self.app.jobs.get(job.get("id"))
                key=getattr(record,"model_key",None)
            known={key for key,_ in _PICKER_MODELS}|{"v426cuda","v426trt","dain"}
            model=key if isinstance(key,str) and key in known else None
            def number(value,low,high):
                return value if type(value) in (float,int) and math.isfinite(value) and low<=value<=high else None
            target=number(job.get("targetFps"),1,480)
            progress=number(job.get("progress"),0,100) if stage in ("interpolating","encoding") else None
            payload=(stage,model,target,progress)
        try:
            if payload!=self._presence_last:
                self.presence.update(*payload)
                self._presence_last=payload
            self._refresh_presence_status()
        except Exception:
            self.presence_save_warning="Discord activity unavailable."
            self._set_presence_runtime(False)

    def refresh(self):
        jobs = self.current_jobs()
        self.observe_diagnostics(jobs)
        self.update_recovery_banner()
        self._update_presence(jobs)
        self._notify_completed(jobs)
        pending=list(self.app.ready.snapshot())
        pending_ids=[j.id for j in pending]
        paused=self.app.ready.paused
        status_filter = {"All jobs": None, "In progress": "active", "Completed": "done",
                         "Failed": "failed", "Cancelled": "cancelled"}[self.filter.get()]
        visible = [x for x in jobs if status_filter is None or
                   (x["status"] not in TERMINAL if status_filter == "active" else x["status"] == status_filter)]
        rows = []
        for j in visible:
            state = ("Cancelling…" if j["message"] == "Cancelling…" else "Importing"
                     if j["status"] == "queued" and j["message"] == "Receiving local video"
                     else STATUS.get(j["status"], j["status"]))
            if j["id"] in pending_ids and paused:
                state="Paused"
            if state not in ("Cancelling…","Paused") and j["status"] not in TERMINAL and j["progress"] is not None:
                state += f'  {round(j["progress"])}%'
            rows.append((j["id"], j["status"], (j["output"] or j["name"], state,
                                                   fps(j["sourceFps"]), fps(j["targetFps"]))))
        selection = self.tree.selection()
        if rows != self.last_rows:
            self.last_rows = rows
            allowed = {entry[0] for entry in rows}
            rem = [s for s in self.tree.get_children() if s not in allowed]
            if rem:
                self.tree.delete(*rem)
            for idx, (iid, tag, columns) in enumerate(rows):
                if self.tree.exists(iid):
                    self.tree.item(iid, values=columns, tags=(tag,))
                    self.tree.move(iid, "", idx)
                else:
                    self.tree.insert("", idx, iid, values=columns, tags=(tag,))
        picked = next((j for j in visible if j["id"] in selection), None)
        live = next((j for j in jobs if j["status"] not in TERMINAL | {"queued"}), None)
        self.update_live(live)
        queued = next((j for j in jobs if j["status"] == "queued"), None)
        target = live or queued or (picked if not self.follow else None) or (jobs[0] if jobs else None)
        self.update_monitor(target)
        self.update_inline_monitor(live)
        working = live or queued
        requested = bool(working and working["message"] == "Cancelling…") or (
            not live and self.is_importing() and self.stop_import.is_set())
        busy = working is not None or self.is_importing()
        self.cancel_active_button.configure(text="Cancelling…" if requested else
            "Cancel import" if not live and self.is_importing() else "Cancel active",
            state="normal" if busy and not requested else "disabled")
        can_stop_queue = sum(j["status"] not in TERMINAL for j in jobs) > 1 or (
            self.is_importing() and live is not None)
        self.cancel_queue_button.configure(state="normal" if can_stop_queue else "disabled")
        if self.is_importing() and (live or self.stop_import.is_set()):
            if not self.cancel_import_button.winfo_manager():
                self.cancel_import_button.pack(side="right", padx=(0, 7))
            self.cancel_import_button.configure(state="disabled" if self.stop_import.is_set() else "normal",
                text="Stopping import…" if self.stop_import.is_set() else "Cancel file import")
        else:
            self.cancel_import_button.pack_forget()
        self.cancel_button.configure(state="normal" if picked and picked is not live and picked["status"] == "queued"
                                     and picked["message"] != "Cancelling…" else "disabled")
        failed = bool(picked and picked["status"] == "failed")
        latest = not picked and any(j["status"] == "done" for j in visible)
        can_open = latest or (picked and picked["status"] in {"done", "failed"})
        self.result_button.configure(state="normal" if can_open else "disabled",
                                     text="View error" if failed else "Play latest" if latest else "Open video")
        self.pause_queue_button.configure(text="Resume queue" if paused else
                                          "Pause after current" if live else "Pause queue",
                                          state="normal" if paused or busy else "disabled")
        position=pending_ids.index(picked["id"]) if picked and picked["id"] in pending_ids else -1
        self.up_button.configure(state="normal" if position>0 else "disabled")
        self.down_button.configure(state="normal" if 0<=position<len(pending_ids)-1 else "disabled")
        retry=False
        if picked and picked["status"] in {"failed","cancelled"} and not self.is_importing():
            with self.app.lock:
                record=self.app.jobs.get(picked["id"])
                retry=bool(record and record.original_source and record.source_signature)
        self.retry_button.configure(state="normal" if retry else "disabled")
        self.queue_add_more.configure(state="disabled" if self.is_importing() else "normal")
        if paused and not live and pending:
            self.phase.configure(text="Queue paused",fg=MUTED)
            self.message.configure(text=f"{len(pending)} waiting job(s). Select Resume queue to continue.")
            self.cancel_active_button.configure(state="disabled")
        self.queue_view(jobs, visible, busy, can_open, not self.cancel_button.instate(["disabled"]),
                        can_stop_queue=can_stop_queue, queue_paused=bool(paused and not live and pending))
        if self.notice.get().startswith("Queue · "):
            remaining = sum(j["status"] not in TERMINAL for j in jobs)
            self.notice.set(f"Queue · {remaining} remaining" if remaining else "")

    def schedule_tick(self, delay):
        if self.tick_id is not None:
            self.root.after_cancel(self.tick_id)
        self.tick_id = self.root.after(delay, self.tick)

    def tick(self):
        self.tick_id = None
        # While waiting for headers or a thumbnail, poll for events without
        # redrawing all the controls or sampling resource usage at that rate.
        now = time.monotonic()
        if self.events.empty() and now - self.last_tick < .28:
            self.schedule_tick(35)
            return
        self.last_tick = now
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "notice":
                self.notice.set(data)
            elif kind == "preview":
                generation, results, poster_info = data
                if generation == self.preview_generation:
                    self.preview_results = results
                    self.preview_pending = False
                    self.poster_info = poster_info
                    if poster_info:
                        _, info = poster_info
                        self.metadata.configure(text=f'{info["width"]} × {info["height"]}    ·    {clock(info["duration"])}')
                    self.schedule_redraw()
            elif kind == "poster":
                request, image = data
                if request is self.poster_cancel and not request.is_set() and self.selected and not self.closing:
                    self.poster_pending = False
                    if image is not None:
                        with suppress(tk.TclError):
                            self.poster = tk.PhotoImage(data=image, format="PPM", master=self.root)
                    self.schedule_redraw()
            elif kind == "diagnostics":
                if not self.closing:self.show_diagnostics(data)
            elif kind == "recovered":
                queued,failed=data
                self.notice.set(f"Restored {queued} paused render(s). {len(failed)} could not be restored; review saved queue." if failed else f"Restored {queued} paused render(s). Resume when ready.")
                self.update_recovery_banner()
            elif kind == "retried":
                queued,remaining=data
                self.notice.set("Retry added to queue." if queued else "Retry could not be queued. Review the failed job.")
            elif kind == "imported":
                queued, remaining = data
                # Keep a single source in view for comparing another rate or preset.
                # For batches, only the files that still need attention stay selected.
                if not (queued == 1 and not remaining and len(self.selected) == 1):
                    self._select_files(remaining)
                elif self.poster is None:
                    self.poster_request = None
                    self.schedule_redraw()
                if self.stop_import.is_set():
                    self.notice.set("File import stopped.")
                elif queued:
                    self.notice.set(f"Queue · {queued} remaining")
            elif kind == "signed_progress":
                if self._signed_state=="downloading" and not self._signed_stop.is_set():
                    self._signed_progress=max(self._signed_progress,min(100,data))
                    self.signed_progressbar.configure(value=self._signed_progress)
                    self.signed_status=f"Downloading update… {self._signed_progress:.0f}%"
                    self.signed_status_label.configure(text=self.signed_status)
            elif kind == "signed_result":
                self.signed_result(data)
            elif kind == "auto_update":
                self._auto_update_running = False
                if not self.closing:
                    self._notify_update_available(data)
                    if self.public_setup and data and self._signed_state=="idle" and not self._signed_worker:
                        self._signed_offer=data;self._signed_state="offered"
                        self.signed_status=f"Version {self.signed_current} • {data.version} available (signature verified)"
                        self.signed_controls()
                    self._schedule_update_check()
            elif kind == "shutdown":
                if self.comparison:
                    self.events.put(("shutdown", None))
                    break
                self.notifications.dispose()
                if data:
                    messagebox.showerror("RiftDesk update",data,parent=self.root)
                self.root.destroy()
                return
            elif kind == "provider_bundle_progress":
                key,state,overall,fraction=data
                self._bundle_status[key]=(state,fraction)
                self._bundle_percent=max(self._bundle_percent,min(100,max(0,overall*100)))
                self._bundle_text=f"{state}: "+{"ffmpeg":"media tools","rife":"RIFE models","vs":"VapourSynth"}.get(key,key)
                self.setup_contents()
            elif kind == "provider_bundle_done":
                result,summary=data
                self._bundle_active=False
                self._bundle_text=summary
                self.notice.set(summary)
                self.setup_contents()
            elif kind == "download":
                self.notice.set(data)
                self.setup_contents()
            elif kind == "update":
                phase, result = data
                self.setup_worker = None
                self.installing = False
                self.update_operation = None
                if self.closing:
                    if phase == "staged" and self.standalone:
                        with suppress(OSError):
                            result.discard()
                    continue
                if phase == "error":
                    self.notice.set(result)
                    self.setup_contents()
                elif phase == "offer":
                    if result is not None:
                        self._notify_update_available(result)
                        self.notice.set(f"RiftDesk {result.version} is available.")
                    self.setup_contents()
                    if result is None:
                        self.notice.set("No newer RiftDesk release found.")
                        self.setup_contents()
                    elif getattr(result,"manual_only",True):
                        if self.setup_window.winfo_exists() and messagebox.askyesno("Manual update available",f"RiftDesk {result.version} is available. Updates are manual; open the official releases page to review the publisher's installer and checksum?",parent=self.setup_window):
                            self.official_release_page()
                    elif self.setup_window.winfo_exists() and messagebox.askyesno(
                            "Download RiftDesk update?",
                            f"RiftDesk {result.version} is available (you have {result.current}).\n\n"
                            f"Download and verify the {max(1, round(result.size / 1024 / 1024))} MiB release? "
                            + ("The full EXE includes the app, models and bundled tools. "
                               "You can review the update before installing." if self.standalone else
                               "Your app files will not change yet."),
                            parent=self.setup_window):
                        self.launch_update("stage", result)
                elif phase == "staged":
                    self.notice.set("Download complete. SHA-256 verified." if self.standalone else
                                    "Update downloaded and verified.")
                    self.setup_contents()
                    if not self.stop_setup.is_set() and self.setup_window.winfo_exists() and messagebox.askyesno(
                            "Install the verified update?",
                            f"Test RiftDesk {result.release.version}, replace this EXE and restart automatically?\n\n"
                            "The bundled models and tools will update too. Your videos will be kept."
                            if self.standalone else
                            "RiftDesk will close so the update can be applied. Reopen it from "
                            "the same launcher afterward. RIFE tools and output videos are kept.",
                            parent=self.setup_window, icon="question"):
                        self.launch_update("install", result)
                    elif self.standalone:
                        try:
                            result.discard()
                            self.notice.set("Update cancelled. The current version is unchanged.")
                        except OSError:
                            self.notice.set("Update cancelled. Windows could not remove the temporary download.")
                        self.setup_contents()
                    else:
                        self.notice.set("The update was staged, but not installed.")
                        self.setup_contents()
                elif phase == "accepted":
                    self.notice.set("Closing so the verified update can be applied…")
                    self.close()
            elif kind == "scan":
                success, result, was_install = data
                self.setup_worker = None
                self.installing = False
                if self.closing:
                    if success:
                        threading.Thread(target=result.shutdown, daemon=True).start()
                    continue
                if success:
                    previous = self.app
                    self.app = result
                    self.app.preview_feed = self.live_feed
                    with previous.lock, self.app.lock:
                        self.app.jobs.update(previous.jobs)
                        # No active render during rescan; transfer ownership of
                        # the journal lock without closing or recreating it.
                        self.app.recovery=previous.recovery
                        self.app.recovery_records=previous.recovery_records
                        self.app.recovery_warning=previous.recovery_warning
                        self.app._last_recovery=previous._last_recovery
                        previous.recovery=None
                    self.scan()
                    self.notice.set("RIFE 4.26 Vulkan files ready. Run a short render to check your GPU." if was_install
                                    else "Checked the local tools.")
                    self.setup_contents()
                    threading.Thread(target=previous.shutdown, daemon=True).start()
                else:
                    self.notice.set(result)
                    self.setup_contents()
        self.control_state()
        self.refresh()
        self.schedule_tick(35 if not self.closing and (self.preview_pending or self.poster_pending) else 300)

    def setup(self):
        window = getattr(self, "setup_window", None)
        if window and window.winfo_exists():
            window.lift()
            return
        edition = "External tools edition" if self.public_setup else "Windows app" if self.standalone else "Source build"
        version = "RiftDesk"
        with suppress(OSError, ValueError, ImportError):
            from updates import app_version
            version += " " + app_version(ROOT)
        window, top, body, footer = self._settings_dialog(
            "Tools and setup", f"{version}   ·   {edition}", 564)
        self.setup_window = window
        self.update_button = self.action(top, "Official releases" if self.public_setup else "Check for updates",
            self.official_release_page if self.public_setup else lambda: self.launch_update("check"), not self.public_setup)
        self.update_button.pack(side="right")

        tools = tk.Frame(body, bg=PANEL)
        tools.pack(fill="x", pady=(8, 9))
        self.label(tools, "Local tools", ("Segoe UI Semibold", -16)).pack(side="left")
        self.recheck = self.action(tools, "Check again", self.rescan)
        self.recheck.pack(side="right")
        if self.public_setup:
            self.action(tools,"Setup guide",lambda:open_path(ROOT/"START-HERE.md")).pack(side="right",padx=8)
        else:self.action(tools, "App folder", lambda: open_path(ROOT)).pack(side="right", padx=8)

        actions = tk.Frame(body, bg=PANEL)
        actions.pack(fill="x", side="bottom", pady=(12, 9))
        self.install_button = self.action(actions, "Get RIFE 4.26", self.get_vulkan)
        if self.public_setup:
            # One primary action; granular downloads and manual trust remain
            # available without forcing the user through three consent prompts.
            main=tk.Frame(actions,bg=PANEL);main.pack(fill="x",pady=(0,8))
            self.get_all_button=self.action(main,"Get everything",self.get_everything,True)
            self.get_all_button.pack(side="right")
            helper=("Native worker & anti-warp verified" if self.app.public_native and self.app.public_antiwarp else
                    "Classic NCNN; native motion helpers unavailable")
            self.label(main,helper,SMALL,MUTED,wraplength=300,justify="left").pack(side="left",fill="x",expand=True)
            individual=tk.Frame(actions,bg=PANEL);individual.pack(fill="x",pady=(0,7))
            self.install_button.destroy()
            self.install_button=self.action(individual,"Get RIFE models",lambda:self.download_provider("rife"))
            self.ffmpeg_button=self.action(individual,"Get media tools",lambda:self.download_provider("ffmpeg"))
            self.vs_download=self.action(individual,"Get VapourSynth",lambda:self.download_provider("vs"))
            for b in (self.ffmpeg_button,self.install_button,self.vs_download):b.pack(side="left",padx=(0,6))
            manual=tk.Frame(actions,bg=PANEL);manual.pack(fill="x")
            self.ffmpeg_choose=self.action(manual,"Use installed FFmpeg",self.choose_media_tools)
            self.ffmpeg_choose.pack(side="left",padx=(0,6))
            self.vs_choose=self.action(manual,"Manual VapourSynth setup",self.choose_vapoursynth)
            self.vs_choose.pack(side="left")
            self.setup_progress_frame=tk.Frame(body,bg=PANEL)
            self.setup_progress_frame.pack(side="bottom",fill="x",pady=(4,0))
            self.setup_progress_label=self.label(self.setup_progress_frame,"",SMALL,MUTED)
            self.setup_progress_label.pack(fill="x")
            self.setup_progress=ttk.Progressbar(self.setup_progress_frame,maximum=100,style="Render.Horizontal.TProgressbar")
            self.setup_progress.pack(fill="x",pady=(4,0))
            self.setup_progress_frame.pack_forget()
        elif self.standalone:
            self.cuda_button = self.action(actions, "Import CUDA ZIP…", self.import_cuda)
            self.cuda_button.pack(side="left", padx=8)
            self.action(actions, "GitHub releases", lambda: os.startfile(
                "https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest")).pack(side="right")
        else:
            self.install_button.pack(side="right")

        self.setup_list = tk.Frame(body, bg=PANEL)
        self.setup_list.pack(fill="both", expand=True)
        self._setup_rows = None
        self.action(footer, "Close", window.destroy).pack(side="right")
        self.stop_install = self.action(footer, "Cancel", self.stop_setup.set)
        self.setup_details = self.action(footer, "Details", lambda: messagebox.showinfo(
            "Tools and setup", self._setup_message, parent=window))
        self.setup_note = self.label(footer, tone=MUTED, font=("Segoe UI", -13),
                                     wraplength=385, justify="left")
        self.setup_note.pack(side="left", fill="x", expand=True)
        self.setup_note.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(180, e.width - 6)))
        self.setup_contents()

    def official_release_page(self):
        # Explicit user action only, no download or executable validation here.
        import webbrowser
        webbrowser.open("https://github.com/bruhdreamyxr-alt/riftdesk/releases")

    def provider_operation(self, operation, description):
        if self.setup_worker or self.comparison or self.closing:return
        with self.app.lock:
            if self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values()):
                self.notice.set("Finish active renders before changing local tools.");self.setup_contents();return
        self._bundle_status={}
        self.stop_setup.clear();self.installing=True
        def worker():
            try:
                def progress(received,total):
                    self.events.put(("download",description+ (f" {received/total:.0%}" if total else "")))
                operation(progress,self.stop_setup.is_set)
                self.events.put(("scan",(True,App(self.args),False)))
            except InterruptedError:self.events.put(("scan",(False,"Tool setup cancelled. Existing files are unchanged.",False)))
            except Exception as exc:self.events.put(("scan",(False,clean_error(exc),False)))
        self.setup_worker=threading.Thread(target=worker,daemon=True,name="RiftDesk verified provider setup")
        self.notice.set(description);self.setup_contents();self.control_state();self.setup_worker.start()

    def get_everything(self):
        self.setup_selected_providers()

    def download_provider(self, tool):
        self.setup_selected_providers({tool})

    def setup_selected_providers(self,keys=None):
        import rife_dependency as provider
        if self.setup_worker or self.comparison or self.closing:return
        with self.app.lock:
            if self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values()):
                self.notice.set("Finish active renders before adding tools.");self.setup_contents();return
        plan=make_plan(provider,self.app.provider_state,keys)
        if not plan.components:
            self.notice.set("Everything selected is already verified." if not plan.blocked else "Automatic setup needs review. "+"; ".join(reason for _,reason in plan.blocked))
            self.setup_contents();return
        lines=[f"• {c.title} — {c.publisher}: {human_bytes(c.download)} download" for c in plan.components]
        omitted=[f"• {key}: {reason}" for key,reason in plan.blocked]
        body="From the official pinned providers, RiftDesk will download only the missing approved components:\n\n"+"\n".join(lines)
        body+=f"\n\nTotal download: about {human_bytes(plan.download)}. Conservative setup space allowance: {human_bytes(plan.peak)} plus a 1 GiB free-space reserve."
        if any(c.key=="vs" for c in plan.components):body+="\nVapourSynth requires an existing supported Microsoft VC++ runtime. Setup never installs the system runtime automatically."
        if plan.ready:body+="\nAlready verified tools will be kept; no repeat downloads."
        if omitted:body+="\n\nNot included automatically:\n"+"\n".join(omitted)
        body+="\n\nVerified files stay in your local dependency folder. No system installation, elevation, PATH changes or unverified downloads. Continue?"
        if not messagebox.askyesno("Get everything" if keys is None else "Download verified tools",body,parent=self.setup_window,icon="question"):return
        self._bundle_status={};self._bundle_active=True;self._bundle_percent=0;self._bundle_text="Checking available storage and verified files..."
        self.stop_setup.clear();self.installing=True
        def worker():
            last={}
            def progress(key,state,overall,fraction):
                now=time.monotonic();old=last.get(key)
                if not old or old[0]!=state or now-old[1]>=.15 or fraction>=1:
                    last[key]=(state,now)
                    self.events.put(("provider_bundle_progress",(key,state,overall,fraction)))
            try:result=run_plan(provider,plan,progress=progress,stopped=self.stop_setup.is_set)
            except Exception as exc:
                from provider_workflow import SetupResult
                result=SetupResult((),(("setup",clean_error(exc)),),False)
            if self.closing:return
            if result.cancelled:summary="Setup cancelled. Verified completed downloads were kept. Get everything retries missing tools."
            elif result.failed:summary="Setup incomplete. "+"; ".join(f"{key}: {reason}" for key,reason in result.failed)
            else:summary="All selected tools are verified and ready."
            try:self.events.put(("scan",(True,App(self.args),False)))
            except Exception as exc:self.events.put(("scan",(False,clean_error(exc),False)))
            self.events.put(("provider_bundle_done",(result,summary)))
        self.setup_worker=threading.Thread(target=worker,daemon=True,name="RiftDesk combined provider setup")
        self.notice.set(self._bundle_text);self.setup_contents();self.control_state();self.setup_worker.start()

    def choose_media_tools(self):
        from rife_dependency import trust_ffmpeg_folder
        folder=filedialog.askdirectory(parent=self.setup_window,title="Select your installed FFmpeg / ffprobe folder",mustexist=True)
        if not folder:return
        if not messagebox.askyesno("Trust selected external tools?", "Use only a trusted FFmpeg installation. RiftDesk will fingerprint the selected x64 executable pair; other builds may be unverified by RiftDesk; executables may load surrounding DLLs and their code will execute when rendering. A changed file requires approval again. Continue with the selected folder?",parent=self.setup_window,icon="warning"):return
        self.provider_operation(lambda p,s:trust_ffmpeg_folder(Path(folder),allow_unverified=True),"Checking and fingerprinting selected tools...")

    def choose_vapoursynth(self):
        from rife_dependency import trust_vapoursynth,PROVIDER_GUIDES
        error=str(self.app.provider_state.get("vs_error", ""))
        if ("runtime" in error.casefold() and ("microsoft" in error.casefold() or "vc++" in error.casefold())):
            if messagebox.askyesno("Microsoft runtime required",error+"\n\nRiftDesk never installs the system runtime automatically. Open the official Microsoft instructions?",parent=self.setup_window):
                import webbrowser
                webbrowser.open("https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/")
                return
        if not messagebox.askyesno("Optional VapourSynth setup", "VapourSynth is not bundled. Install the official x64 runtime and matching RIFE 4.26 NCNN plugin, IMWRI and model as described in Setup guide. Place imwri.dll beside the RIFE DLL. Configure trusted files already installed? Choose No to open the official runtime instructions.",parent=self.setup_window):
            import webbrowser
            if messagebox.askyesno("Open official instructions?","Open the VapourSynth installation instructions in your browser?",parent=self.setup_window):webbrowser.open(PROVIDER_GUIDES["vapoursynth"])
            return
        pipe=filedialog.askopenfilename(parent=self.setup_window,title="Select installed vspipe.exe",filetypes=[("VSPipe executable","vspipe.exe")]);
        if not pipe:return
        plug=filedialog.askopenfilename(parent=self.setup_window,title="Select matching RIFE plugin DLL",filetypes=[("RIFE plugin","librife_windows_x86-64.dll")]);
        if not plug:return
        weights=filedialog.askdirectory(parent=self.setup_window,title="Select rife-v4.26_ensembleFalse model",mustexist=True)
        if not weights:return
        if not (Path(plug).parent/"imwri.dll").is_file():self.notice.set("Place the trusted IMWRI DLL beside the RIFE plugin first.");self.setup_contents();return
        if not messagebox.askyesno("Trust selected external runtime?","VSPipe and plugins execute native code, and its installed runtime may load other plugins. Only proceed if you trust the complete installation. RiftDesk fingerprints the selected files; they are not audited or sandboxed by RiftDesk. Continue?",parent=self.setup_window,icon="warning"):return
        self.provider_operation(lambda p,s:trust_vapoursynth(Path(pipe),Path(plug),Path(weights),allow_unverified=True),"Checking selected VapourSynth files...")

    def import_cuda(self):
        if self.setup_worker or self.comparison or self.closing:
            return
        with self.app.lock:
            if self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values()):
                self.setup_note.configure(text="Wait for current jobs to finish before importing CUDA.")
                return
        from latest import portable_install, CUDA_RELEASE
        path = filedialog.askopenfilename(parent=self.setup_window,
            title="Choose RiftDesk-CUDA-runtime.zip from the GitHub release",
            initialfile=CUDA_RELEASE, filetypes=[("RiftDesk NVIDIA runtime", "*.zip")])
        if not path:
            return
        self.stop_setup.clear()
        self.installing = True
        def install():
            try:
                def progress(n, total):
                    self.events.put(("download", f"Importing NVIDIA runtime · {n / total:.0%}"))
                portable_install(path, progress, self.stop_setup.is_set)
                self.events.put(("scan", (True, App(self.args), False)))
                self.events.put(("download", "CUDA runtime imported. NVIDIA hardware and driver required."))
            except InterruptedError:
                self.events.put(("scan", (False, "CUDA import cancelled.", False)))
            except Exception as exc:
                self.events.put(("scan", (False, clean_error(exc), False)))
        self.setup_worker = threading.Thread(target=install, daemon=True, name="RiftDesk CUDA import")
        self.notice.set("Verifying NVIDIA archive…")
        self.control_state()
        self.setup_contents()
        self.setup_worker.start()

    def setup_contents(self):
        if not getattr(self, "setup_window", None) or not self.setup_window.winfo_exists():
            return
        if self.public_setup:
            from provider_workflow import components
            import rife_dependency as provider
            state=self.app.provider_state
            tools=[]
            captions={"ffmpeg":("FFmpeg + ffprobe","Media tools"),"rife":("RIFE models","5 NCNN / Vulkan variants"),"vs":("RIFE v4.26","NCNN / VapourSynth")}
            for c in components(provider):
                title,backend=captions[c.key]
                progress=getattr(self,"_bundle_status",{}).get(c.key)
                if progress:
                    label,fraction=progress
                    step=f"{label} {fraction:.0%}" if label=="Downloading" else label
                    color=GOOD if label=="Verified" else WARN if label=="Needs review" else MUTED
                elif state.get(c.ready_key):
                    step="Trusted external" if state.get("ffmpeg_external" if c.key=="ffmpeg" else "vs_external" if c.key=="vs" else "rife_external") else "Verified"
                    color=GOOD
                elif state.get(c.error_key) or state.get("provider_error"):
                    step="Needs review";color=WARN
                elif c.install is None:
                    step="Manual setup";color=WARN
                else:step="Not installed";color=WARN
                tools.append((title,backend,step,color))
        else:
            tools = [("FFmpeg + ffprobe", "Media tools", self.tool_state["ffmpeg"], False)]
            variants = [m for m in self.tool_state["models"] if m["id"].startswith("rife-v4")]
            tools.extend((m["label"], m["backend"], m["available"], m["id"] in ("v426cuda", "v426trt"))
                         for m in self.tool_state["models"] if not m["id"].startswith("rife-v4"))
            if variants: tools.insert(3, (f"{len(variants)} more RIFE models", "NCNN / Vulkan", all(m["available"] for m in variants), False))
            tools.sort(key=lambda item: item[3])
            tools=[(label,backend,"Found" if available else "Optional" if optional else "Not installed",GOOD if available else MUTED if optional else WARN) for label,backend,available,optional in tools]
        if self._setup_rows != tools:
            self._setup_rows = tools
            for child in self.setup_list.winfo_children():child.destroy()
            for label,backend,row_status,color in tools:
                tk.Frame(self.setup_list,height=1,bg=BORDER).pack(fill="x")
                row=tk.Frame(self.setup_list,bg=PANEL);row.pack(fill="both",expand=True)
                row.columnconfigure(0,weight=1,uniform="tools");row.columnconfigure(1,weight=1,uniform="tools");row.columnconfigure(2,minsize=134);row.rowconfigure(0,weight=1)
                self.label(row,label,("Segoe UI Semibold",-14)).grid(row=0,column=0,sticky="w")
                self.label(row,backend,("Segoe UI",-13),MUTED).grid(row=0,column=1,sticky="w")
                self.label(row,row_status,("Segoe UI Semibold",-13),color).grid(row=0,column=2,sticky="e")
            tk.Frame(self.setup_list,height=1,bg=BORDER).pack(fill="x")
        self.recheck.configure(state="disabled" if self.setup_worker else "normal")
        if self.public_setup:
            plan=make_plan(provider,state)
            enabled=lambda key: "normal" if not self.setup_worker and any(c.key==key for c in plan.components) else "disabled"
            self.get_all_button.configure(text="Everything ready" if len(plan.ready)==3 else "Get everything",state="normal" if not self.setup_worker and plan.components else "disabled")
            self.ffmpeg_button.configure(state=enabled("ffmpeg"))
            self.install_button.configure(state=enabled("rife"))
            self.vs_download.configure(state=enabled("vs"))
            self.ffmpeg_choose.configure(state="disabled" if self.setup_worker else "normal")
            self.vs_choose.configure(state="disabled" if self.setup_worker else "normal")
            if getattr(self,"_bundle_active",False):
                if not self.setup_progress_frame.winfo_manager():self.setup_progress_frame.pack(side="bottom",fill="x",pady=(4,0))
                self.setup_progress.configure(value=self._bundle_percent)
                self.setup_progress_label.configure(text=f"{self._bundle_text}   ·   {self._bundle_percent:.0f}% transfer")
            else:self.setup_progress_frame.pack_forget()
        else:
            self.install_button.configure(state="disabled" if self.setup_worker or not find_spec("rife_dependency") or any(m["id"]=="v426" and m["available"] for m in self.tool_state["models"]) else "normal")
        if self.installing:
            self.stop_install.pack(side="right", padx=8, before=self.setup_note)
        else:
            self.stop_install.pack_forget()
        self.update_button.configure(state="disabled" if self.setup_worker or not find_spec(self.update_helper) else "normal")
        hint = ("Get everything checks and downloads all missing verified providers. Manual local-tool setup remains available." if self.public_setup else "Vulkan supports AMD, Intel and NVIDIA GPUs."
                if self.standalone else "After adding tools, select Check again. See START-HERE.md for setup instructions.")
        provider_problem=next((self.app.provider_state.get(k) for k in ("provider_error","rife_error","ffmpeg_error","vs_error") if self.app.provider_state.get(k)),"") if self.public_setup else ""
        self._setup_message = self.notice.get() or provider_problem
        if len(self._setup_message) > 92:
            self.setup_details.pack(side="right", padx=8, before=self.setup_note)
            self.setup_note.configure(text=self._setup_message[:58].rstrip() + "…")
        else:
            self.setup_details.pack_forget()
            self.setup_note.configure(text=self._setup_message or hint)

    def rescan(self):
        if self.setup_worker or self.comparison or self.closing:
            return
        with self.app.lock:
            busy = self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values())
        if busy:
            self.setup_note.configure(text="Wait for active renders before rescanning tools.")
            return
        self._bundle_status={}
        self.go.configure(state="disabled")
        def check():
            try:
                self.events.put(("scan", (True, App(self.args), False)))
            except (OSError, RuntimeError, ValueError) as exc:
                self.events.put(("scan", (False, clean_error(exc), False)))
        self.setup_worker = threading.Thread(target=check, daemon=True, name="RiftDesk setup")
        self.setup_worker.start()
        self.notice.set("Checking local tools…")
        self.setup_contents()

    def get_vulkan(self):
        if self.public_setup:self.download_provider("rife");return
        if self.setup_worker or self.comparison or self.closing:
            return
        with self.app.lock:
            busy = self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values())
        if busy:
            self.setup_note.configure(text="Wait for active renders before adding tools.")
            return
        if not messagebox.askyesno("Get RIFE 4.26 Vulkan?",
            "Download the RIFE 4.26 executable and model files from the TNTwise GitHub release?\n\n"
            "RiftDesk checks the downloaded files and stores them in its app folder. "
            "Nothing will be run until you start a render.",
            icon="question", parent=self.setup_window):
            return
        self.stop_setup.clear()
        self.installing = True
        def install():
            last = 0.0
            def progress(received, total):
                nonlocal last
                now = time.monotonic()
                if now - last >= .4 or received == total:
                    last = now
                    shown = f" {100 * received / total:.0f}%" if total else ""
                    self.events.put(("download", "Downloading and verifying RIFE files…" + shown))
            try:
                from rife_dependency import install_vulkan426
                install_vulkan426(ROOT, progress, self.stop_setup.is_set)
                if not self.closing:
                    self.events.put(("scan", (True, App(self.args), True)))
            except InterruptedError:
                self.events.put(("scan", (False, "RIFE download cancelled.", True)))
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                self.events.put(("scan", (False, clean_error(exc), True)))
        self.setup_worker = threading.Thread(target=install, daemon=True, name="RiftDesk dependency")
        self.setup_worker.start()
        self.notice.set("Getting RIFE 4.26 Vulkan from GitHub…")
        self.setup_contents()

    def launch_update(self, phase, payload=None):
        if self.public_setup:self.notice.set("Updates are manual. Open Official releases to review the next installer.");self.setup_contents();return
        if self.setup_worker or self.comparison or self.closing:
            return
        if not find_spec(self.update_helper):
            self.notice.set("This RiftDesk build does not include the update helper.")
            self.setup_contents()
            return
        with self.app.lock:
            busy = self.is_importing() or any(j.status not in TERMINAL for j in self.app.jobs.values())
        if busy:
            self.notice.set("Finish active renders before checking for or installing updates.")
            self.setup_contents()
            return
        self.stop_setup.clear()
        self.installing = phase == "stage"
        self.update_operation = phase
        def worker():
            try:
                helper = import_module(self.update_helper)
                if phase == "check":
                    self.events.put(("update", ("offer", helper.check_for_update(ROOT))))
                elif phase == "stage":
                    last = 0.0
                    def progress(done, total):
                        nonlocal last
                        now = time.monotonic()
                        if now - last >= .4 or done == total:
                            last = now
                            if self.standalone and total and done == total:
                                note = "Download complete. Verifying the EXE and SHA-256 digest…"
                            else:
                                percent = f" {100 * done / total:.0f}%" if total else ""
                                note = "Downloading and verifying update…" + percent
                            self.events.put(("download", note))
                    plan = helper.stage_update(ROOT, payload, progress, self.stop_setup.is_set)
                    if self.standalone and self.stop_setup.is_set():
                        plan.discard()
                        raise InterruptedError
                    self.events.put(("update", ("staged", plan)))
                elif phase == "install" and not self.stop_setup.is_set():
                    helper.schedule_install(payload)
                    self.events.put(("update", ("accepted", None)))
            except InterruptedError:
                self.events.put(("update", ("error", "Update download cancelled.")))
            except Exception as exc:
                self.events.put(("update", ("error", clean_error(exc))))
        self.notice.set({"check":"Checking for updates…", "stage":"Preparing update download…",
                         "install":("Testing the new EXE before restart. This can take a minute…"
                                    if self.standalone else "Starting the verified install helper…")}[phase])
        self.setup_worker = threading.Thread(target=worker, daemon=True, name="RiftDesk update")
        self.setup_worker.start()
        self.control_state()
        self.setup_contents()

    def close(self):
        if self.closing:
            return
        if self.standalone and self.update_operation == "install":
            self.notice.set("Waiting for the new app to pass its startup test before restarting…")
            self.setup_contents()
            return
        app = self.app
        with app.lock:
            busy = (any(j.status not in TERMINAL for j in app.jobs.values()) or self.is_importing()
                    or self.installing or (self.comparison and self.comparison.worker))
        if busy and not getattr(self,"_signed_handoff",None) and not messagebox.askyesno("Exit RiftDesk?",
                                            "Save unfinished queue and close? Active renders restart from the beginning next time." if app.recovery and not app.recovery_warning else "Cancel active work and close? Queue recovery is unavailable.",
                                            parent=self.root, icon="warning"):
            return
        app.freeze_recovery()
        self.closing = True
        if self.presence is not None:
            with suppress(Exception):
                self.presence.configure(False)
        self.presence_opted_in=False
        if self._auto_update_after is not None:
            with suppress(tk.TclError):
                self.root.after_cancel(self._auto_update_after)
            self._auto_update_after = None
        if self.comparison:
            self.comparison.close()
        self.stop_import.set()
        self.stop_setup.set()
        self._signed_stop.set()
        self.preview_cancel.set()
        self.poster_cancel.set()
        self.control_state()
        self.notice.set("Closing RiftDesk…")
        def finish():
            if self.presence is not None:
                with suppress(Exception):
                    self.presence.close()
            with app.lock:
                for job in app.jobs.values():
                    if job.status not in TERMINAL:
                        job.cancel.set()
            if self.importer:
                self.importer.join()
            worker = self.setup_worker
            if worker:
                worker.join(timeout=None if self.standalone and self.update_operation == "stage" else 5)
            signed_worker=self._signed_worker
            if signed_worker:signed_worker.join(timeout=20)
            # The worker may have returned a complete staged file just before
            # close/cancel. Only the backend may discard its own verified stage.
            if not self._signed_handoff and self._signed_offer and self._signed_path:
                with suppress(Exception):
                    from signed_updates import discard_verified_update
                    discard_verified_update(self._signed_offer,self._signed_path)
            app.shutdown()
            error=None
            if self._signed_handoff:
                try:
                    from signed_updates import verified_launch_guard
                    release,path=self._signed_handoff
                    # Keep a no-write/no-delete handle until direct process creation.
                    with verified_launch_guard(release,path) as checked:
                        subprocess.Popen([str(checked),"--signed-update"],cwd=str(checked.parent),shell=False)
                except Exception:
                    error="Could not open the verified setup. Your previous app was not replaced. Reopen RiftDesk to try again."
            self.events.put(("shutdown",error))
        threading.Thread(target=finish, daemon=True, name="RiftDesk shutdown").start()


def comparison_lengths(clip, target):
    """Small exact-rate samples at the full source resolution.
    Cap the uncompressed output estimate at 256 MiB and 120 output slots;
    this limits temporary playback and export overhead without changing quality.
    """
    choices=[]
    if clip.source<=0 or target<=clip.source or clip.frames<2:
        return choices
    bytes_per_frame=max(clip.frame_bytes,clip.width*clip.height*3)
    if not bytes_per_frame or clip.duration<=0:
        return choices
    # A short clip may be below 0.25 seconds. Permit its complete duration
    # if two normalized source frames are available.
    candidates=sorted({round(max(.1,min(clip.duration,n)),3) for n in (.25,.5,1.,2.,3.)})
    for seconds in candidates:
        frames=max(2,round(seconds*float(clip.source)))
        count=output_frames(frames,clip.source,target)
        if count<=120 and bytes_per_frame*count<=256*1024*1024:
            choices.append(seconds)
    return choices


def save_sample_file(source,destination,cancelled=lambda:False):
    """Exclusive copy: never overwrite an original, prior export, or partial file."""
    if destination.resolve()==source.resolve():
        raise ValueError("Choose a different filename for the saved test render.")
    check_space([(destination.parent,source.stat().st_size)])
    created=False
    next_check=0.0
    try:
        with source.open("rb") as inp,destination.open("xb") as out:
            created=True
            while not cancelled():
                if time.monotonic()>=next_check:
                    check_free_floor(destination.parent);next_check=time.monotonic()+.5
                block=inp.read(1024*1024)
                if not block:
                    return
                out.write(block)
            raise InterruptedError("Test render save cancelled.")
    except BaseException:
        if created:
            with suppress(OSError):
                destination.unlink()
        raise


def _comparison_frames(app, job, folder, stopped):
    """Decode small display copies only after the real render has completed."""
    from pipeline import _PIXELS, _VIDEO_INPUT, _run
    if getattr(app,"public_setup",False):app.validate_public_tools(job.model_key)
    info = probe(app.ffprobe, job.input, cancelled=stopped)
    # Display every output frame on demand. Both views are fitted to identical
    # bounds, taking anamorphic pixels and FFmpeg autorotation into account.
    ratio = info["width"] * float(Fraction(info["sar"])) / info["height"]
    width = max(1, min(400, round(225 * ratio)))
    height = max(1, min(225, round(400 / ratio)))
    scale = f"scale={width}:{height}:flags=bicubic,format=rgb24"
    exported = probe(app.ffprobe, job.output, cancelled=stopped)
    filters = ["setpts=PTS-STARTPTS"]
    if info["interlaced"]:
        filters.append("bwdif=mode=send_frame:parity=auto:deint=all")
    filters.extend([f"fps=fps={job.sourceRate}:start_time=0:round=near", display_rgb(info), scale])
    source, target = Fraction(job.sourceRate), Fraction(job.targetRate)
    # Never retain more source frames than playback could reference.
    needed = int((job.frames - 1) * source / target) + 1
    seek = job.preview_start + info["video_offset"]
    check_space([(folder,width*height*3*(needed+job.frames))])
    next_check=0.0
    def stop_display():
        nonlocal next_check
        if stopped():return True
        if time.monotonic()>=next_check:
            check_free_floor(folder);next_check=time.monotonic()+.5
        return False
    counts = []
    for path, stream, start, vf, count, name in (
            (job.input, info["video_index"], seek, ",".join(filters), needed, "source"),
            (job.output, 0, None, display_rgb(exported) + "," + scale, job.frames, "render")):
        args = ["-filter_threads", "2", *_VIDEO_INPUT, "-max_pixels", str(_PIXELS),
                "-threads", "2", *(["-ss", f"{start:.9f}"] if start is not None else []),
                "-i", str(path), "-map", f"0:{stream}", "-an", "-sn", "-dn",
                "-vf", vf, "-fps_mode", "passthrough", "-frames:v", str(count),
                "-threads:v", "1", "-f", "rawvideo", name + ".rgb"]
        n = _run(app.ffmpeg, args, count, lambda _: None, stop_display, folder, "preparing preview")
        if (n < 1 or (name == "render" and n != job.frames)
                or (folder / (name + ".rgb")).stat().st_size != n * width * height * 3):
            raise ValueError("Incomplete preview. Try a different section.")
        counts.append(n)
    return width, height, source, target, *counts


class Comparison:
    """Modal preview. One background render, no entries in the user's queue."""

    def __init__(self, owner):
        self.owner = owner
        self.path = owner.selected[0]
        self.options = owner.render_options()
        clip = owner.preview_results[self.path]
        self.worker = self.cache = self.job = self.timer = None
        self.saver = None
        self.saved_error = None
        self.files = []
        self.stopped = threading.Event()
        self.closing = False
        w = self.window = tk.Toplevel(owner.root)
        w.withdraw()
        w.title("RiftDesk · Compare motion")
        w.transient(owner.root)
        w.configure(bg=BG, padx=18, pady=12)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.bind("<Escape>", lambda e: self.close())
        w.bind("<Left>", lambda e: self.step(-1) if e.widget != self.seek else None)
        w.bind("<Right>", lambda e: self.step(1) if e.widget != self.seek else None)
        w.bind("<space>", lambda e: self.toggle() if e.widget in (w, self.timeline) else None)
        title = tk.Frame(w, bg=BG)
        title.pack(fill="x")
        small = ("Segoe UI", -13)
        strong = ("Segoe UI Semibold", -14)
        owner.label(title, "Compare motion", ("Segoe UI Semibold", -21)).pack(side="left")
        owner.label(title, owner.preset.get() + "   ·   Silent preview", small, MUTED).pack(side="right")
        name = self.path.name
        if len(name) > 72:
            name = name[:49] + "…" + name[-19:]
        owner.label(w, name, small, MUTED).pack(fill="x", pady=(0, 11))
        top = tk.Frame(w, bg=PANEL, padx=14, pady=8)
        top.pack(fill="x", pady=(0, 12))
        owner.label(top, "Start", strong).pack(side="left")
        self.start_label = owner.label(top, "0.00 s", ("Consolas", -14), ACCENT, width=11)
        self.start_label.pack(side="left", padx=(8, 0))
        self.render = owner.action(top, "Render preview", self.start, True)
        self.render.pack(side="right")
        self.duration = clip.duration
        target = self.options[5] or clip.source * self.options[1]
        self.lengths = comparison_lengths(clip,target)
        values=tuple(f"{n:g} s" for n in self.lengths)
        default = min(self.lengths,key=lambda n:abs(n-.5)) if self.lengths else .25
        self.length = tk.StringVar(top,f"{default:g} s")
        self.range_label = owner.label(top, "", small, MUTED)
        self.range_label.pack(side="right", padx=8)
        self.length_box=ttk.Combobox(top,textvariable=self.length,values=values,state="readonly",width=6,style="Small.TCombobox")
        self.length_box.pack(side="right",padx=7)
        self.length_box.bind("<<ComboboxSelected>>",lambda _e:self.length_changed())
        style = ttk.Style(w)
        style.configure("Preview.Horizontal.TScale", background=ACCENT, troughcolor=BORDER,
                        darkcolor=ACCENT, lightcolor=ACCENT, bordercolor=PANEL,
                        sliderlength=14, sliderthickness=14)
        style.map("Preview.Horizontal.TScale", background=[("disabled", MUTED), ("active", TEXT)])
        self.limit=max(0.,clip.duration-default)
        self.seek = ttk.Scale(top, from_=0, to=max(.01,self.limit),
                              style="Preview.Horizontal.TScale", command=self.segment)
        self.seek.pack(side="left", fill="x", expand=True)
        self.seek.configure(state="normal" if self.limit and values else "disabled")
        if not values:
            self.length_box.configure(state="disabled")
            self.render.configure(state="disabled")
        self.segment(0)
        self.views = []
        self.headings = []
        pair = tk.Frame(w, bg=BG)
        pair.pack(fill="both", expand=True)
        pair.columnconfigure((0, 1), weight=1, uniform="pane")
        pair.rowconfigure(1, weight=1)
        target = self.options[5] or clip.source * self.options[1]
        for column, (title, color, rate) in enumerate((
                ("Source", TEXT, clip.source), ("Interpolated", ACCENT, target))):
            gap = (0, 6) if not column else (6, 0)
            head = tk.Frame(pair, bg=PANEL, padx=10, pady=6)
            head.grid(row=0, column=column, sticky="ew", padx=gap)
            owner.label(head, title, strong, color).pack(side="left")
            heading = owner.label(head, f"{fps(float(rate))} FPS", ("Consolas", -14), color)
            heading.pack(side="right")
            view = tk.Canvas(pair, bg="#090a0c", width=400, height=225, highlightthickness=0)
            view.grid(row=1, column=column, sticky="nsew", padx=gap)
            view.bind("<Configure>", lambda e: e.widget.coords("frame", e.width // 2, e.height // 2))
            self.views.append(view)
            self.headings.append(heading)
        self.timeline = tk.Canvas(w, bg=BG, height=26, highlightthickness=0, takefocus=True)
        self.timeline.pack(fill="x", pady=(8, 4))
        self.timeline.create_line(0, 0, 0, 0, width=4, capstyle="round", fill=BORDER, tags="track")
        self.timeline.create_line(0, 0, 0, 0, width=4, capstyle="round", fill=ACCENT, tags="fill")
        self.timeline.create_oval(0, 0, 0, 0, fill=ACCENT, outline=ACCENT, tags="head")
        self.timeline.bind("<Configure>", lambda e: self.draw_timeline())
        self.timeline.bind("<FocusIn>", lambda e: self.draw_timeline())
        self.timeline.bind("<FocusOut>", lambda e: self.draw_timeline())
        self.timeline.bind("<Button-1>", self.scrub)
        self.timeline.bind("<B1-Motion>", self.scrub)
        self.timeline.bind("<Home>", lambda e: self.step(-self.index) if self.files else None)
        self.timeline.bind("<End>", lambda e: self.step(self.count - 1 - self.index) if self.files else None)
        controls = tk.Frame(w, bg=BG)
        controls.pack(fill="x")
        self.play = owner.action(controls, "Play loop", self.toggle)
        self.play.configure(width=10)
        self.buttons = [self.play, owner.action(controls, "Previous", lambda: self.step(-1)),
                        owner.action(controls, "Next", lambda: self.step(1))]
        for button in self.buttons:
            button.configure(state="disabled")
            button.pack(side="left", padx=(0, 7))
        self.exit = owner.action(controls, "Close", self.close)
        self.exit.pack(side="right")
        self.save = owner.action(controls, "Save test render", self.save_render)
        self.save.configure(state="disabled")
        self.save.pack(side="right",padx=(0,7))
        self.position = owner.label(controls, "", ("Consolas", -14), TEXT)
        self.position.pack(side="left", padx=12)
        hint=("Choose a start and length. Preview uses the selected model, FPS and quality. Silent; temporary until saved."
              if self.lengths else "This resolution and FPS exceed the short-preview budget. Select a lower target FPS to compare.")
        self.note = owner.label(w, hint, small, MUTED, justify="left", wraplength=800, height=2)
        self.note.pack(fill="x", pady=(4, 0))
        self.idle_views()
        w.update_idletasks()
        height = max(540, w.winfo_reqheight())
        w.minsize(858, height)
        width = 878
        x = owner.root.winfo_rootx() + (owner.root.winfo_width() - width) // 2
        y = owner.root.winfo_rooty() + (owner.root.winfo_height() - height) // 2
        w.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        w.deiconify()
        w.grab_set()
        w.focus_set()

    def chosen_seconds(self):
        return float(self.length.get().split()[0])

    def length_changed(self):
        self.limit=max(0.,self.duration-self.chosen_seconds())
        value=min(self.limit,float(self.seek.get()))
        self.seek.configure(to=max(.01,self.limit),state="normal" if self.limit else "disabled")
        self.seek.set(value)
        self.segment(value)

    def segment(self, value):
        start = min(self.limit, float(value))
        self.start_label.configure(text=f"{start:.2f} s")
        end = min(start + self.chosen_seconds(), self.duration)
        self.range_label.configure(text=f"End {end:.2f} s")
        if self.files:
            changed=abs(start-self.offset)>=.005 or abs(self.chosen_seconds()-self.segment_length)>.001
            self.note.configure(text=(
                f"Showing preview from {self.offset:.2f} s. Render again to see the changed selection."
                if changed else self.playback_hint))

    def idle_views(self):
        poster = getattr(self.owner, "poster", None)
        for i, view in enumerate(self.views):
            view.delete("all")
            x, y = view.winfo_width() // 2, view.winfo_height() // 2
            if i == 0 and poster:
                # Match the rendered comparison's display bounds without
                # rounding a slightly oversize poster down to half its size.
                pw, ph = poster.width(), poster.height()
                candidates = [(min(400 // math.ceil(pw / d), 225 // math.ceil(ph / d)), d)
                              for d in range(1, 17)]
                zoom, divisor = max(candidates, key=lambda pair: pair[0] / pair[1])
                if zoom:
                    view.image = poster.copy(zoom=zoom, subsample=divisor)
                else:
                    size = max(1, math.ceil(pw / 400), math.ceil(ph / 225))
                    view.image = poster.subsample(size, size)
                view.create_image(x, y, image=view.image, tags="frame")
            else:
                view.create_text(x, y, text="Preview not rendered" if i else "Original clip",
                                 font=("Segoe UI", -14), fill=MUTED, tags="frame")

    def draw_timeline(self, progress=0):
        bar = self.timeline
        length = max(1, bar.winfo_width() - 16)
        loaded = bool(self.files)
        fraction = self.index / max(1, self.count - 1) if loaded else progress
        x = 8 + round(length * min(1, max(0, fraction)))
        bar.coords("track", 8, 13, 8 + length, 13)
        bar.coords("fill", 8, 13, x, 13)
        bar.itemconfigure("fill", state="normal" if x > 8 else "hidden")
        bar.itemconfigure("head", state="normal" if loaded else "hidden")
        if loaded:
            bar.coords("head", x - 6, 7, x + 6, 19)
            bar.itemconfigure("head", outline=TEXT if bar.focus_get() == bar else ACCENT)

    def scrub(self, event):
        if self.files:
            self.timeline.focus_set()
            self.pause()
            position = (event.x - 8) / max(1, self.timeline.winfo_width() - 16)
            self.show(round(min(1, max(0, position)) * (self.count - 1)))

    def start(self):
        if self.worker or self.saver or self.closing or not self.lengths:
            return
        self.release()
        self.offset = min(self.limit,float(self.seek.get()))
        self.segment_length=self.chosen_seconds()
        self.length_box.configure(state="disabled")
        self.seek.configure(state="disabled")
        self.render.configure(state="disabled")
        self.exit.configure(text="Cancel")
        self.views[1].itemconfigure("frame", text="Rendering…", fill=ACCENT)
        self.note.configure(text="Preparing preview…", fg=MUTED)
        self.error = self.job = None
        args = argparse.Namespace(**vars(self.owner.args))
        self.worker = threading.Thread(target=self.run, args=(args,), daemon=True,
                                       name="RiftDesk comparison")
        self.worker.start()
        self.window.after(100, self.poll)

    def run(self, args):
        try:
            video_size(self.path)
            self.cache = tempfile.TemporaryDirectory(dir=args.scratch, prefix="rift-preview-")
            args.output = Path(self.cache.name)
            preview = App(args)
            try:
                job = preview.register(self.path.name, *self.options[:5], 0)
                job.input, job.audio = self.path, False
                job.preview_start = self.offset
                job.preview_seconds = self.segment_length
                job.target_fps, job.protect_cuts, job.anti_warp = self.options[5:8]
                job.cadence = bool(self.options[8]) if len(self.options)>8 else False
                job.cancel = self.stopped
                self.job = job
                preview.perform(job)
                if job.status != "done":
                    raise ValueError(job.message)
                self.data = _comparison_frames(preview, job, args.output, self.stopped.is_set)
            finally:
                preview.shutdown()
        except Exception as exc:
            self.error = clean_error(exc)

    def poll(self):
        if self.worker.is_alive():
            if self.job and not self.closing:
                label = "Preparing playback" if self.job.status == "done" else self.job.message
                self.note.configure(text=f"{label}  ·  {self.job.progress or 0:.0f}%")
                self.draw_timeline((self.job.progress or 0) / 100)
            self.window.after(100, self.poll)
            return
        self.worker = None
        if self.closing:
            self.close()
            return
        self.seek.configure(state="normal" if self.limit else "disabled")
        self.length_box.configure(state="readonly")
        self.render.configure(state="normal")
        self.exit.configure(text="Close")
        if not self.error:
            self.width, self.height, self.source, self.target, self.n_source, self.count = self.data
            try:
                for name, rate, heading in zip(("source", "render"), (self.source, self.target), self.headings):
                    self.files.append((Path(self.cache.name) / (name + ".rgb")).open("rb"))
                    heading.configure(text=f"{fps(float(rate))} FPS")
            except OSError as exc:
                self.error = clean_error(exc)
        if self.error:
            self.release()
            self.note.configure(text=self.error, fg=BAD)
            return
        self.playback_hint = "Scaled for display. Drag the timeline or use ← and → to step through frames. Space toggles playback."
        self.note.configure(text=self.playback_hint, fg=MUTED)
        self.timeline.configure(cursor="hand2")
        self.timeline.focus_set()
        for button in self.buttons:
            button.configure(state="normal")
        self.save.configure(state="normal")
        self.index = -1
        self.show(0)
        self.toggle()

    def save_render(self):
        if not self.files or self.worker or self.saver or self.closing or not self.job or not self.job.output:
            return
        output=self.job.output
        path=filedialog.asksaveasfilename(parent=self.window,title="Save the actual silent test render",
            defaultextension=output.suffix,initialdir=str(self.owner.app.output),
            initialfile=output.stem+" - test"+output.suffix,
            filetypes=[(output.suffix.upper().lstrip(".")+" video","*"+output.suffix)])
        if not path:
            return
        dest=Path(path)
        if dest.suffix.lower()!=output.suffix.lower() or dest.resolve()==self.path.resolve():
            self.note.configure(text="Choose a new filename with the rendered file extension.",fg=BAD)
            return
        self.save.configure(state="disabled")
        self.render.configure(state="disabled")
        self.saved_error=None
        def copy():
            try: save_sample_file(output,dest,self.stopped.is_set)
            except (ValueError,OSError,InterruptedError) as exc:self.saved_error=clean_error(exc)
        self.saver=threading.Thread(target=copy,daemon=True,name="RiftDesk test export")
        self.saver.start()
        def poll_save():
            if self.saver.is_alive():
                self.window.after(80,poll_save)
                return
            self.saver=None
            if self.closing:
                self.close()
                return
            self.save.configure(state="normal")
            self.render.configure(state="normal")
            self.note.configure(text=self.saved_error or ("Test render saved: "+dest.name),
                                fg=BAD if self.saved_error else GOOD)
        self.window.after(80,poll_save)

    def show(self, index):
        if index == self.index:
            return
        previous = self.index
        self.index = index
        left = min(self.n_source - 1, int(index * self.source / self.target))
        size = self.width * self.height * 3
        header = f"P6\n{self.width} {self.height}\n255\n".encode("ascii")
        try:
            for handle, n, view in zip(self.files, (left, index), self.views):
                # Source frames are held across multiple output samples.
                if view is self.views[0] and previous >= 0 and int(previous * self.source / self.target) == left:
                    continue
                handle.seek(n * size)
                image = tk.PhotoImage(master=view, data=header + handle.read(size), format="PPM")
                if view.type("frame") == "image":
                    view.itemconfigure("frame", image=image)
                else:
                    view.delete("frame")
                    view.create_image(view.winfo_width() // 2, view.winfo_height() // 2,
                                      image=image, tags="frame")
                view.image = image
        except (OSError, tk.TclError):
            self.release()
            self.note.configure(text="Preview is no longer readable. Render it again.", fg=BAD)
            return
        instant = self.offset + index / float(self.target)
        self.position.configure(text=f"{instant:.3f} s   ·   Frame {index + 1} / {self.count}")
        self.draw_timeline()

    def pause(self):
        if self.timer is not None:
            self.window.after_cancel(self.timer)
            self.timer = None
        self.play.configure(text="Play loop")

    def toggle(self):
        if not self.files:
            return
        if self.timer is not None:
            self.pause()
            return
        self.play.configure(text="Pause")
        self.epoch = time.monotonic() - self.index / float(self.target)
        self.animate()

    def animate(self):
        # Derive position from elapsed time so a slow UI never causes drift.
        self.timer = None
        self.show(int((time.monotonic() - self.epoch) * float(self.target)) % self.count)
        if self.files:
            self.timer = self.window.after(15, self.animate)

    def step(self, delta):
        if self.files:
            self.pause()
            self.show((self.index + delta) % self.count)
            return "break"

    def release(self):
        self.pause()
        for handle in self.files:
            handle.close()
        self.files.clear()
        for view in self.views:
            view.delete("all")
            view.image = None
        self.timeline.configure(cursor="")
        self.draw_timeline()
        if not self.closing:
            self.idle_views()
        self.position.configure(text="")
        self.save.configure(state="disabled")
        for button in self.buttons:
            button.configure(state="disabled")
        if self.cache:
            with suppress(OSError):
                self.cache.cleanup()
            self.cache = None

    def close(self):
        self.closing = True
        self.stopped.set()
        if self.worker:
            self.note.configure(text="Stopping preview…")
            self.exit.configure(state="disabled")
            return
        self.release()
        self.window.destroy()
        self.owner.comparison = None
        self.owner.control_state()
        self.owner.schedule_redraw()



def self_test():
    from types import SimpleNamespace
    assert fps(23.976) == "23.976" and fps(None) == "—"
    assert clock(3661) == "1:01:01" and clock(None) == "—"
    assert display_range([Fraction(24000, 1001) * 16]) == "383.616"
    assert allowed_factors({"factors":[2, 8, 16]}, {"factors":[2, 4]}) == (2, 4)
    with tempfile.TemporaryDirectory(prefix="rift-smoke-") as temp:
        d = Path(temp)
        src = d / "test.mp4"
        src.write_bytes(b"\x12" * (1024 ** 2 + 15))
        job = SimpleNamespace(input=d / "stage.mp4", cancel=threading.Event())
        stage_local(src, job, video_size(src), lambda _n: None)
        assert src.read_bytes() == job.input.read_bytes()
        job = SimpleNamespace(input=d / "cancel.mp4", cancel=threading.Event())
        job.cancel.set()
        try:
            stage_local(src, job, video_size(src), lambda _n: None)
        except InterruptedError:
            pass
        else:
            raise AssertionError("Cancelled staging must abort")
    print("RiftDesk native staging and monitor formatting: PASS")


def signal_migration_ready():
    """A legacy bridge can request one bounded UI-startup acknowledgement.
    This uses a randomly named local event, not any caller-supplied file path.
    Normal launches have no handshake and no side effect.
    """
    name=os.environ.pop("RIFTDESK_MIGRATION_READY_EVENT", "")
    if os.name!="nt" or not re.fullmatch(r"Local\\RiftDeskMigrationReady-[a-f0-9]{32}",name):return
    import ctypes
    from ctypes import wintypes
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.OpenEventW.argtypes=(wintypes.DWORD,wintypes.BOOL,wintypes.LPCWSTR)
    kernel.OpenEventW.restype=wintypes.HANDLE
    kernel.SetEvent.argtypes=(wintypes.HANDLE,);kernel.SetEvent.restype=wintypes.BOOL
    kernel.CloseHandle.argtypes=(wintypes.HANDLE,);kernel.CloseHandle.restype=wintypes.BOOL
    handle=kernel.OpenEventW(2,False,name)
    if handle:
        try:kernel.SetEvent(handle)
        finally:kernel.CloseHandle(handle)


def main(argv=None):
    args = parse_args(argv)
    if args.smoke_test:
        self_test()
        return
    if os.name == "nt":
        with suppress(Exception):
            import ctypes
            configure_windows_identity()
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    if args.smoke_ui:
        root.withdraw()
    try:
        app = App(args)
    except (OSError, ValueError, RuntimeError) as exc:
        if args.smoke_ui:
            root.destroy()
            raise
        messagebox.showerror("RiftDesk could not start", clean_error(exc), parent=root)
        root.destroy()
        return
    window = None
    try:
        window = Desktop(root, args, app)
        if args.smoke_ui:
            root.update_idletasks()
            assert window.go.winfo_exists() and window.speed.cget("text") == "—"
            print("RiftDesk native Tk window constructed: PASS")
            root.destroy()
        else:
            root.update_idletasks()
            signal_migration_ready()
            root.mainloop()
    finally:
        if window is None:
            app.shutdown()
        else:
            window.notifications.dispose()
            if window.presence is not None:
                with suppress(Exception):
                    window.presence.close()
            if not window.closing:
                window.app.shutdown()


if __name__ == "__main__":
    main()
