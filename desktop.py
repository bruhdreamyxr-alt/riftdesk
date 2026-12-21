"""Native RiftDesk desktop application; no browser, server or extra UI dependency."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
from contextlib import suppress
import math
from importlib import import_module
from importlib.util import find_spec
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from app import ALLOWED_EXT, CONTROL, MAX_ACTIVE, MAX_BYTES, ROOT, TERMINAL, App, clean_error
from pipeline import _match_format, display_rgb, probe, output_frames, export_suffix, avi_frame_bytes
from live_preview import LivePreview

from studio import (Studio, BG, PANEL, BORDER, TEXT, MUTED, ACCENT, LIVE,
                    GOOD, WARN, BAD)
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


def stage_local(path, job, length, callback, cancelled=None):
    with path.open("rb") as source, job.input.open("xb") as dest:
        if os.fstat(source.fileno()).st_size != length:
            raise ValueError("The source changed while importing. Try adding it again.")
        remaining, updated = length, 0.0
        while remaining:
            if job.cancel.is_set() or (cancelled and cancelled()):
                raise InterruptedError("Import cancelled.")
            part = source.read(min(remaining, 1024 * 1024))
            if not part:
                raise ValueError("The source ended early. Try adding it again.")
            dest.write(part)
            remaining -= len(part)
            now = time.monotonic()
            if now - updated >= .25:
                callback(100 * (length - remaining) / length)
                updated = now
        if job.cancel.is_set() or (cancelled and cancelled()):
            raise InterruptedError("Import cancelled.")
        if source.read(1) or os.fstat(source.fileno()).st_size != length:
            raise ValueError("The source changed while importing. Try adding it again.")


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
        self.stop_import = threading.Event()
        self.importer = None
        self.import_job = None
        self.meter = SystemMeter()
        self.setup_worker = None
        self.installing = False
        self.update_operation = None
        self.standalone = (ROOT / "standalone.json").is_file()
        self.update_helper = "installed_updates" if self.standalone else "updates"
        self.stop_setup = threading.Event()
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
        self.preset = tk.StringVar(value="Match source")
        self.factor = tk.StringVar(value="2×")
        self.target = tk.StringVar(value="60")
        self.protect_cuts = tk.BooleanVar(value=True)
        self.gpu = tk.StringVar(value="Auto")
        self.audio = tk.BooleanVar(value=True)
        self.model = tk.StringVar()
        self.filter = tk.StringVar(value="All jobs")
        self.path_label = tk.StringVar()
        root.title("RiftDesk · Frame interpolation" + (" · Private test" if os.getenv("RIFTDESK_TEST_BUILD") else ""))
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
        self.build()
        self.scan()
        self.factor.trace_add("write", lambda *_e: self.control_state())
        self.target.trace_add("write", lambda *_e: self.control_state())
        root.bind("<FocusIn>", self.refresh_focus, add="+")
        self.tick()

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
        old = getattr(self, "advanced_window", None)
        if old and old.winfo_exists():
            old.lift()
            old.focus_set()
            return
        w, _, body, footer = self._settings_dialog(
            "Settings", "Changes apply to new renders and previews.", 306)
        self.advanced_window = w
        body.columnconfigure(0, weight=1)
        body.rowconfigure((0, 3), weight=1)
        self.label(body, "Graphics processor", ("Segoe UI Semibold", -15)).grid(
            row=0, column=0, sticky="sw")
        self.label(body, "Use Auto unless you need a specific GPU.", ("Segoe UI", -13), MUTED).grid(
            row=1, column=0, sticky="nw", pady=(2, 0))
        self.gpu_box = ttk.Combobox(body, textvariable=self.gpu, state="readonly",
                                    values=("Auto",) + tuple(str(i) for i in range(16)),
                                    font=("Segoe UI", -14), width=13, height=10)
        self.gpu_box.grid(row=0, column=1, rowspan=2, sticky="se")
        self.gpu_box.bind("<<ComboboxSelected>>", lambda _event: self.control_state())
        tk.Frame(body, height=1, bg=BORDER).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        self.label(body, "Output folder", ("Segoe UI Semibold", -15)).grid(
            row=3, column=0, columnspan=2, sticky="sw")
        # Let the user select and copy even a very long path. The actual
        # folder picker lives only in the main render panel.
        tk.Entry(body, textvariable=self.path_label, state="readonly", readonlybackground=PANEL,
                 fg=MUTED, relief="flat", highlightthickness=0, font=("Segoe UI", -13)).grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(4, 16))
        self.action(footer, "Done", w.destroy, True).pack(side="right")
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
                    info = probe(ffprobe, path, cancelled=cancelled.is_set)
                    if path == files[0] and info.get("width") and info.get("height"):
                        poster_info = (path,info)
                    results[path] = ClipRate(
                        Fraction(str(info["fps"])), int(info.get("estimated_frames", 0)),
                        bool(info.get("vfr")), bool(info.get("hdr")), float(info.get("duration", 0)),
                        matches_source=bool(_match_format(info)),
                        native_avi=export_suffix(info, "match source") == ".avi",
                        frame_bytes=avi_frame_bytes(info.get("width", 0), info.get("height", 0)))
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
        elif not model.get("available"):
            note = "This model needs setup. Open Setup to check its requirements."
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
        for label, value in ((self.rate_source, source_text), (self.rate_output, output_text)):
            size = -14 if len(value)>11 else -17 if len(value)>7 else -21
            label.configure(font=("Segoe UI Semibold",size))
        self.rate_source.configure(text=source_text)
        self.rate_output.configure(text=output_text, fg=BAD if invalid and out else ACCENT)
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
        self.models = {f'{m["label"]} · {m["backend"]}' + ("" if m["available"] else " (setup)"): m
                       for m in state["models"]}
        chosen = next((s for s, m in self.models.items() if m["id"] == preferred and m["available"]), None)
        selection = (chosen or next((s for s, m in self.models.items() if m["available"]), None)
                     or next((s for s, m in self.models.items() if m["id"] == preferred), None)
                     or next(iter(self.models), ""))
        self.inline_model.configure(values=tuple(self.models))
        self.model.set(selection)
        self.path_label.set(str(self.app.output))
        if self.selected:
            self.schedule_preview()
        self.control_state()

    def is_importing(self):
        return bool(self.importer and self.importer.is_alive())

    def control_state(self):
        model = self.models.get(self.model.get(), {})
        missing = not self.tool_state.get("ffmpeg") or not model.get("available")
        self.ready_label.configure(text="●  Setup needed" if missing else "●  Tools ready",
                                   fg=WARN if missing else GOOD)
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
        self.set_anti_warp_available(not missing and model.get("id") == "v426"
                                     and self.current_factor() == 2 and self.gpu.get() != "-1")
        invalid = self.update_rates()
        importing = self.is_importing()
        with self.app.lock:
            working = any(j.status not in TERMINAL for j in self.app.jobs.values())
        self.go.configure(state="disabled" if missing or importing or self.preview_pending or invalid
                          or self.setup_worker or self.comparison or self.closing or not self.selected else "normal",
                          text="Importing…" if importing else "Inspecting…" if self.preview_pending else
                          f"Queue {len(self.selected)} renders" if len(self.selected) > 1 else
                          "Add to queue" if working and self.selected else "Start render")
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

    def render_options(self):
        return (self.models[self.model.get()]["id"], self.current_factor() or 2,
                self.preset.get().lower(), None if self.gpu.get() == "Auto" else int(self.gpu.get()),
                self.audio.get(), self.custom_fps(), self.protect_cuts.get(),
                self.anti_warp_toggle.instate(["!disabled", "selected"]))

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

    def import_files(self, videos, options):
        worker_app = self.app
        failed, queued = [], 0
        for path, length in videos:
            if self.stop_import.is_set():
                failed.append(path)
                continue
            job = None
            try:
                job = worker_app.register(path.name, *options[:5], length)
                job.target_fps, job.protect_cuts, job.anti_warp = options[5:]
                with worker_app.lock:
                    self.import_job = job
                def advance(percent, item=job):
                    worker_app.change(item, progress=round(percent, 1))
                stage_local(path, job, length, advance, self.stop_import.is_set)
                with worker_app.lock:
                    if job.cancel.is_set() or self.stop_import.is_set():
                        raise InterruptedError("Import cancelled.")
                    worker_app.change(job, progress=0, message="Waiting in queue")
                    self.import_job = None
                    worker_app.ready.put(job)
                    queued += 1
            except (OSError, ValueError, InterruptedError) as exc:
                if job:
                    with suppress(OSError):
                        job.tmp.cleanup()
                    state = "cancelled" if isinstance(exc, InterruptedError) else "failed"
                    worker_app.change(job, status=state, progress=None, message=clean_error(exc))
                    with worker_app.lock:
                        self.import_job = None
                else:
                    self.events.put(("notice", clean_error(exc)))
                failed.append(path)
        self.events.put(("imported", (queued, failed)))

    def current_jobs(self):
        with self.app.lock:
            return [j.public() for j in reversed(self.app.jobs.values())]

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
            if job is None and not self.is_importing():
                job = next((j for j in self.app.jobs.values() if j.status == "queued"), None)
            if job:
                if not job.cancel.is_set():
                    job.cancel.set()
                    job.message = "Cancelling…"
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
                    j.cancel.set()
                    j.message = "Cancelling…"
        self.notice.set("Stopping the current work and queue…")
        self.refresh()

    def cancel_selected(self):
        j = self.selected_job()
        if j:
            with self.app.lock:
                if j.status not in TERMINAL:
                    j.cancel.set()
                    j.message = "Cancelling…"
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
        self.canvas.create_polygon([8, h - 11] + xy + [w - 8, h - 11], fill="#2c3a23", outline="")
        self.canvas.create_line(xy, width=2, fill=LIVE, joinstyle="round")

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

    def refresh(self):
        jobs = self.current_jobs()
        status_filter = {"All jobs": None, "In progress": "active", "Completed": "done",
                         "Failed": "failed", "Cancelled": "cancelled"}[self.filter.get()]
        visible = [x for x in jobs if status_filter is None or
                   (x["status"] not in TERMINAL if status_filter == "active" else x["status"] == status_filter)]
        rows = []
        for j in visible:
            state = ("Cancelling…" if j["message"] == "Cancelling…" else "Importing"
                     if j["status"] == "queued" and j["message"] == "Receiving local video"
                     else STATUS.get(j["status"], j["status"]))
            if state != "Cancelling…" and j["status"] not in TERMINAL and j["progress"] is not None:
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
        queued = next((j for j in reversed(jobs) if j["status"] == "queued"), None)
        target = live or queued or (picked if not self.follow else None) or (jobs[0] if jobs else None)
        self.update_monitor(target)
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
        self.cancel_button.configure(state="normal" if picked and picked is not working and picked["status"] == "queued"
                                     and picked["message"] != "Cancelling…" else "disabled")
        failed = bool(picked and picked["status"] == "failed")
        latest = not picked and any(j["status"] == "done" for j in visible)
        can_open = latest or (picked and picked["status"] in {"done", "failed"})
        self.result_button.configure(state="normal" if can_open else "disabled",
                                     text="View error" if failed else "Play latest" if latest else "Open video")
        self.queue_view(jobs, visible, busy, can_open, not self.cancel_button.instate(["disabled"]),
                        can_stop_queue=can_stop_queue)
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
            elif kind == "shutdown":
                if self.comparison:
                    self.events.put(("shutdown", None))
                    break
                self.root.destroy()
                return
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
                        self.notice.set(f"RiftDesk {result.version} is available.")
                    self.setup_contents()
                    if result is None:
                        self.notice.set("No newer RiftDesk release found.")
                        self.setup_contents()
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
        edition = "Windows app" if self.standalone else "Source build"
        version = "RiftDesk"
        with suppress(OSError, ValueError, ImportError):
            from updates import app_version
            version += " " + app_version(ROOT)
        window, top, body, footer = self._settings_dialog(
            "Tools and setup", f"{version}   ·   {edition}", 564)
        self.setup_window = window
        self.update_button = self.action(top, "Check for updates", lambda: self.launch_update("check"), True)
        self.update_button.pack(side="right")

        tools = tk.Frame(body, bg=PANEL)
        tools.pack(fill="x", pady=(8, 9))
        self.label(tools, "Local tools", ("Segoe UI Semibold", -16)).pack(side="left")
        self.recheck = self.action(tools, "Check again", self.rescan)
        self.recheck.pack(side="right")
        self.action(tools, "App folder", lambda: open_path(ROOT)).pack(side="right", padx=8)

        actions = tk.Frame(body, bg=PANEL)
        actions.pack(fill="x", side="bottom", pady=(12, 9))
        self.install_button = self.action(actions, "Get RIFE 4.26", self.get_vulkan)
        if self.standalone:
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
        tools = [("FFmpeg + ffprobe", "Media tools", self.tool_state["ffmpeg"], False)]
        variants = [m for m in self.tool_state["models"] if m["id"].startswith("rife-v4")]
        tools.extend((m["label"], m["backend"], m["available"], m["id"] in ("v426cuda", "v426trt"))
                     for m in self.tool_state["models"] if not m["id"].startswith("rife-v4"))
        if variants:
            tools.insert(3, (f"{len(variants)} more RIFE models", "NCNN / Vulkan", True, False))
        tools.sort(key=lambda item: item[3])
        # Progress events change the footer only. Rebuild the inventory after a rescan.
        if self._setup_rows != tools:
            self._setup_rows = tools
            for child in self.setup_list.winfo_children():
                child.destroy()
            for label, backend, available, optional in tools:
                tk.Frame(self.setup_list, height=1, bg=BORDER).pack(fill="x")
                row = tk.Frame(self.setup_list, bg=PANEL)
                row.pack(fill="both", expand=True)
                row.columnconfigure(0, weight=1, uniform="tools")
                row.columnconfigure(1, weight=1, uniform="tools")
                row.columnconfigure(2, minsize=114)
                row.rowconfigure(0, weight=1)
                self.label(row, label, ("Segoe UI Semibold", -14)).grid(row=0, column=0, sticky="w")
                self.label(row, backend, ("Segoe UI", -13), MUTED).grid(row=0, column=1, sticky="w")
                state = "Found" if available else "Optional" if optional else "Not installed"
                color = GOOD if available else MUTED if optional else WARN
                self.label(row, f"●   {state}", ("Segoe UI Semibold", -13), color).grid(
                    row=0, column=2, sticky="e")
            tk.Frame(self.setup_list, height=1, bg=BORDER).pack(fill="x")
        self.recheck.configure(state="disabled" if self.setup_worker else "normal")
        self.install_button.configure(state="disabled" if self.setup_worker or not find_spec("rife_dependency")
                                      or any(m["id"] == "v426" and m["available"] for m in self.tool_state["models"])
                                      else "normal")
        if self.installing:
            self.stop_install.pack(side="right", padx=8, before=self.setup_note)
        else:
            self.stop_install.pack_forget()
        self.update_button.configure(state="disabled" if self.setup_worker or not find_spec(self.update_helper) else "normal")
        if self.standalone:
            self.cuda_button.configure(state="disabled" if self.setup_worker else "normal")
        hint = ("Vulkan supports AMD, Intel and NVIDIA GPUs. CUDA and TensorRT require NVIDIA."
                if self.standalone else "After adding tools, select Check again. See START-HERE.md for setup instructions.")
        self._setup_message = self.notice.get()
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
        if busy and not messagebox.askyesno("Exit RiftDesk?", "Cancel active work and close?",
                                            parent=self.root, icon="warning"):
            return
        self.closing = True
        if self.comparison:
            self.comparison.close()
        self.stop_import.set()
        self.stop_setup.set()
        self.preview_cancel.set()
        self.poster_cancel.set()
        self.control_state()
        self.notice.set("Closing RiftDesk…")
        def finish():
            with app.lock:
                for job in app.jobs.values():
                    if job.status not in TERMINAL:
                        job.cancel.set()
            if self.importer:
                self.importer.join()
            worker = self.setup_worker
            if worker:
                worker.join(timeout=None if self.standalone and self.update_operation == "stage" else 5)
            app.shutdown()
            self.events.put(("shutdown", None))
        threading.Thread(target=finish, daemon=True, name="RiftDesk shutdown").start()


def _comparison_frames(app, job, folder, stopped):
    """Decode small display copies only after the real render has completed."""
    from pipeline import _PIXELS, _VIDEO_INPUT, _run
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
    counts = []
    for path, stream, start, vf, count, name in (
            (job.input, info["video_index"], seek, ",".join(filters), needed, "source"),
            (job.output, 0, None, display_rgb(exported) + "," + scale, job.frames, "render")):
        args = ["-filter_threads", "2", *_VIDEO_INPUT, "-max_pixels", str(_PIXELS),
                "-threads", "2", *(["-ss", f"{start:.9f}"] if start is not None else []),
                "-i", str(path), "-map", f"0:{stream}", "-an", "-sn", "-dn",
                "-vf", vf, "-fps_mode", "passthrough", "-frames:v", str(count),
                "-threads:v", "1", "-f", "rawvideo", name + ".rgb"]
        n = _run(app.ffmpeg, args, count, lambda _: None, stopped, folder, "preparing preview")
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
        self.limit = max(0., clip.duration - 3)
        self.duration = clip.duration
        self.range_label = owner.label(top, "", small, MUTED)
        self.range_label.pack(side="right", padx=14)
        style = ttk.Style(w)
        style.configure("Preview.Horizontal.TScale", background=ACCENT, troughcolor=BORDER,
                        darkcolor=ACCENT, lightcolor=ACCENT, bordercolor=PANEL,
                        sliderlength=14, sliderthickness=14)
        style.map("Preview.Horizontal.TScale", background=[("disabled", MUTED), ("active", TEXT)])
        self.seek = ttk.Scale(top, from_=0, to=max(.01, self.limit),
                              style="Preview.Horizontal.TScale", command=self.segment)
        self.seek.pack(side="left", fill="x", expand=True)
        self.seek.configure(state="normal" if self.limit else "disabled")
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
        self.position = owner.label(controls, "", ("Consolas", -14), TEXT)
        self.position.pack(side="left", padx=12)
        hint = ("Choose a start point to compare three seconds of motion." if self.limit else
                "Render the full clip to compare the original and interpolated motion.")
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

    def segment(self, value):
        start = min(self.limit, float(value))
        self.start_label.configure(text=f"{start:.2f} s")
        end = min(start + 3, self.duration)
        self.range_label.configure(text=f"End   {end:.2f} s" if self.duration else "Up to 3 s")
        if self.files:
            self.note.configure(text=(
                f"Showing the preview from {self.offset:.2f} s. Render again to see the new selection."
                if abs(start - self.offset) >= .005 else self.playback_hint))

    def idle_views(self):
        poster = getattr(self.owner, "poster", None)
        for i, view in enumerate(self.views):
            view.delete("all")
            x, y = view.winfo_width() // 2, view.winfo_height() // 2
            if i == 0 and poster:
                size = max(1, math.ceil(poster.width() / 400), math.ceil(poster.height() / 225))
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
        if self.worker or self.closing:
            return
        self.release()
        self.offset = float(self.seek.get())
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
                job.target_fps, job.protect_cuts, job.anti_warp = self.options[5:]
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
        self.index = -1
        self.show(0)
        self.toggle()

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


def main(argv=None):
    args = parse_args(argv)
    if args.smoke_test:
        self_test()
        return
    if os.name == "nt":
        with suppress(Exception):
            import ctypes
            if os.environ.get("RIFTDESK_APP_ID"):
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(os.environ["RIFTDESK_APP_ID"])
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
            root.mainloop()
    finally:
        if window is None:
            app.shutdown()
        elif not window.closing:
            window.app.shutdown()


if __name__ == "__main__":
    main()
