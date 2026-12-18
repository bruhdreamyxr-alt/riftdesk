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
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from app import ALLOWED_EXT, CONTROL, MAX_ACTIVE, MAX_BYTES, ROOT, TERMINAL, App, clean_error
from pipeline import probe, output_frames

BG, PANEL, CARD, BORDER = "#111419", "#1a1f27", "#252c37", "#394552"
TEXT, MUTED, ACCENT, INK = "#f0f5fb", "#b6c3d0", "#a4e9c4", "#152d24"
LIVE, FOCUS = "#9edcff", "#a4e9c4"
GOOD, WARN, BAD = "#a4e9c4", "#ffd38e", "#ffb1a9"
RATE_BG, RATE_LINE = "#202a32", "#40596a"
CONTROL_EDGE = "#687a8b"
FONT, MONO = ("Segoe UI", 10), ("Cascadia Mono", 12)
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


class Desktop:
    def __init__(self, root, args, app):
        self.root, self.args, self.app = root, args, app
        self.events = queue.SimpleQueue()
        self.stop_import = threading.Event()
        self.importer = None
        self.import_job = None
        self.modelbox = None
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
        self.preset = tk.StringVar(value="Lossless RGB")
        self.factor = tk.StringVar(value="2×")
        self.target = tk.StringVar(value="60")
        self.protect_cuts = tk.BooleanVar(value=True)
        self.gpu = tk.StringVar(value="Auto")
        self.audio = tk.BooleanVar(value=True)
        self.model = tk.StringVar()
        self.filter = tk.StringVar(value="All jobs")
        self.path_label = tk.StringVar()
        root.title("RiftDesk · Frame interpolation")
        root.configure(bg=BG)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(1050, max(850, sw-100))}x{min(710, max(550, sh-105))}")
        root.minsize(850, 550)
        root.option_add("*Font", "{Segoe UI} 10")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-o>", lambda _e: self.pick_clips())
        root.bind("<Control-Return>", lambda _e: self.submit())
        root.bind("<F1>", lambda _e: self.setup())
        root.bind("<Escape>", self.escape_cancel)
        self.styles()
        self.build()
        self.scan()
        self.factor.trace_add("write", lambda *_e: self.control_state())
        self.target.trace_add("write", lambda *_e: self.control_state())
        root.bind("<FocusIn>", self.refresh_focus, add="+")
        self.tick()

    def styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        for name, fg, bg, hover in (
            ("TButton", TEXT, CARD, "#303b49"),
            ("Accent.TButton", INK, ACCENT, "#cef8e0"),
            ("Stop.TButton", BAD, "#412b32", "#583842"),
        ):
            busy = name.startswith("Accent")
            style.configure(name, background=bg, foreground=fg, bordercolor=CONTROL_EDGE,
                            darkcolor=bg, lightcolor=bg, focuscolor=FOCUS,
                            padding=(11, 5) if busy else (9, 4),
                            font=("Segoe UI Semibold", 10))
            style.map(name, background=[("disabled", "#29313c"), ("pressed", hover),
                                       ("active", hover)],
                      foreground=[("disabled", "#a4afbf")],
                      bordercolor=[("disabled", BORDER), ("focus", FOCUS), ("active", FOCUS)])
        style.configure("TCombobox", fieldbackground=CARD, background=CARD, foreground=TEXT,
                        arrowcolor=TEXT, bordercolor=CONTROL_EDGE, darkcolor=CARD, lightcolor=CARD,
                        padding=(6, 4))
        style.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)],
                  bordercolor=[("focus", FOCUS)], arrowcolor=[("active", ACCENT)])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#324553")
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        bordercolor=BORDER, darkcolor=PANEL, lightcolor=PANEL,
                        rowheight=max(25, round(self.root.winfo_fpixels("1p") * 18)), font=FONT)
        style.map("Treeview", background=[("selected", "#324553")],
                  foreground=[("selected", TEXT)], bordercolor=[("focus", FOCUS)])
        style.configure("Treeview.Heading", background=CARD, foreground=TEXT,
                        bordercolor=BORDER, darkcolor=CARD, lightcolor=CARD,
                        padding=(8, 4), font=("Segoe UI Semibold", 9))
        style.configure("Vertical.TScrollbar", background=CARD, troughcolor=BG,
                        bordercolor=BORDER, darkcolor=CARD, lightcolor=CARD, arrowcolor=MUTED)
        style.layout("Queue.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"sticky": "nswe", "unit": 1}),
            ]}),
        ])
        style.configure("Queue.Vertical.TScrollbar", background=CONTROL_EDGE, troughcolor=PANEL,
                        bordercolor=PANEL, darkcolor=CONTROL_EDGE, lightcolor=CONTROL_EDGE,
                        relief="flat", gripcount=0, width=10)
        style.map("Queue.Vertical.TScrollbar", background=[("pressed", FOCUS), ("active", MUTED)],
                  darkcolor=[("pressed", FOCUS), ("active", MUTED)],
                  lightcolor=[("pressed", FOCUS), ("active", MUTED)])
        style.configure("Render.Horizontal.TProgressbar", background=LIVE,
                        lightcolor=LIVE, darkcolor=LIVE, troughcolor=CARD, bordercolor=CARD, thickness=6)
        style.configure("TCheckbutton", background=PANEL, foreground=TEXT, indicatorcolor=BG,
                        focuscolor=FOCUS)
        style.map("TCheckbutton", background=[("active", PANEL)], indicatorcolor=[("selected", ACCENT)])

    def label(self, parent, text="", font=FONT, tone=TEXT, **kwargs):
        return tk.Label(parent, text=text, font=font, fg=tone,
                        bg=parent.cget("bg"), anchor="w", **kwargs)

    def box(self, parent, bg=PANEL):
        return tk.Frame(parent, bg=bg, highlightbackground=BORDER, highlightthickness=1)

    def action(self, parent, text, command, primary=False):
        return ttk.Button(parent, text=text, command=command,
                          style="Accent.TButton" if primary else "TButton")

    def build(self):
        heading = ("Segoe UI Semibold", 13)
        small = ("Segoe UI", 9)
        strong_small = ("Segoe UI Semibold", 9)
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=18, pady=(10, 10))
        symbol = tk.Canvas(head, width=32, height=32, bg=BG, highlightthickness=0, takefocus=False)
        symbol.create_rectangle(1, 1, 31, 31, fill=ACCENT, outline="")
        for x, y in ((8, 18), (14, 13), (20, 8)):
            symbol.create_rectangle(x, y, x + 3, y + 5, fill=INK, outline="")
        symbol.pack(side="left", padx=(0, 10))
        self.label(head, "RiftDesk", ("Segoe UI Semibold", 20)).pack(side="left")
        self.label(head, "Frame interpolation", small, MUTED).pack(side="left", padx=(12, 0))
        self.action(head, "Setup", self.setup).pack(side="right", padx=(7, 0))
        self.action(head, "Settings", self.advanced).pack(side="right", padx=(7, 0))
        self.ready_label = tk.Label(head, text="Checking tools...", font=strong_small,
                                    bg=CARD, fg=WARN, padx=9, pady=4)
        self.ready_label.pack(side="right", padx=(5, 4))

        layout = tk.Frame(self.root, bg=BG)
        layout.pack(expand=True, fill="both", padx=18, pady=(0, 10))

        render = self.box(layout)
        render.pack(fill="x")
        render_head = tk.Frame(render, bg=PANEL)
        render_head.pack(fill="x", padx=12, pady=(8, 4))
        self.label(render_head, "New render", heading).pack(side="left")
        self.engine_summary = self.label(render_head, "", small, MUTED)
        self.engine_summary.pack(side="right")

        inputs = tk.Frame(render, bg=PANEL)
        inputs.pack(fill="x", padx=12, pady=(0, 7))
        self.pick = self.action(inputs, "Add videos...", self.pick_clips)
        self.pick.pack(side="left")
        self.rate_details_button = self.action(inputs, "Rate details...", self.preview_details)
        self.rate_details_button.pack(side="right")
        self.compare = self.action(inputs, "Preview 3 s", self.open_comparison)
        self.compare.pack(side="right", padx=(0, 6))
        self.clip_label = self.label(inputs, "Choose one or more videos", font=FONT, tone=MUTED,
                                     justify="left")
        self.clip_label.pack(side="left", fill="x", expand=True, padx=10)
        inputs.bind("<Configure>", lambda ev: self.clip_label.configure(
            wraplength=max(100, ev.width - self.pick.winfo_reqwidth() -
                           self.rate_details_button.winfo_reqwidth() - self.compare.winfo_reqwidth() - 30)))

        ratecard = tk.Frame(render, bg=RATE_BG, highlightthickness=1, highlightbackground=RATE_LINE)
        ratecard.pack(fill="x", padx=12, pady=(0, 5))
        self.go = self.action(ratecard, "Start render", self.submit, True)
        self.go.pack(side="right", padx=(8, 8), pady=5)
        factor = tk.Frame(ratecard, bg=RATE_BG)
        factor.pack(side="right", padx=(8, 0))
        self.label(factor, "Rate", strong_small, MUTED).pack(side="left", padx=(0, 6))
        self.factorbox = ttk.Combobox(factor, textvariable=self.factor, values=("2x", "3x", "4x"),
                                      state="readonly", width=4)
        self.factorbox.pack(side="left", pady=4)
        self.targetbox = ttk.Combobox(factor, textvariable=self.target, width=7,
                                      values=("24", "30", "48", "50", "60", "90", "120", "144", "165", "240", "480"))
        rates = tk.Frame(ratecard, bg=RATE_BG)
        rates.pack(side="left", fill="x", expand=True, padx=(10, 3), pady=2)
        self.label(rates, "Source FPS", strong_small, MUTED).pack(side="left")
        self.rate_source = self.label(rates, "-", ("Segoe UI Semibold", 17))
        self.rate_source.pack(side="left", padx=(7, 10))
        self.label(rates, "→", ("Segoe UI", 13), MUTED).pack(side="left", padx=(0, 10))
        self.label(rates, "Output FPS", strong_small, MUTED).pack(side="left")
        self.rate_output = self.label(rates, "-", ("Segoe UI Semibold", 17), ACCENT)
        self.rate_output.pack(side="left", padx=(7, 0))
        self.rate_note = self.label(render, "Add a video to preview its output frame rate.",
                                    small, MUTED, justify="left", wraplength=750)
        self.rate_note.pack(fill="x", padx=13, pady=(0, 6))
        render.bind("<Configure>", lambda ev: self.rate_note.configure(wraplength=max(200, ev.width - 28)))

        monitor = self.box(layout)
        monitor.pack(fill="x", pady=(8, 0))
        title = tk.Frame(monitor, bg=PANEL)
        title.pack(fill="x", padx=12, pady=(7, 3))
        self.label(title, "Render monitor", heading).pack(side="left")
        self.phase = tk.Label(title, text="Idle", font=strong_small, fg=MUTED,
                              bg=CARD, padx=7, pady=3)
        self.phase.pack(side="left", padx=(10, 0))
        self.cancel_active_button = ttk.Button(title, text="Cancel active", style="Stop.TButton",
                                                command=self.cancel_active, takefocus=True)
        self.cancel_active_button.pack(side="right")
        self.cancel_import_button = self.action(title, "Cancel file import", self.cancel_import)

        chart = tk.Frame(monitor, bg=PANEL)
        chart.pack(fill="x", padx=12, pady=(0, 4))
        stats = tk.Frame(chart, bg=PANEL)
        stats.pack(side="left", fill="x")
        big = tk.Frame(stats, bg=PANEL)
        big.grid(row=0, column=0, sticky="w", padx=(0, 18))
        self.speed_head = self.label(big, "Processing FPS", strong_small, MUTED)
        self.speed_head.pack(anchor="w")
        self.speed = self.label(big, "-", ("Segoe UI Semibold", 23), LIVE)
        self.speed.pack(anchor="w")
        self.small_stats = {}
        for i, caption in enumerate(("Source FPS", "Output FPS", "Elapsed", "RIFE ETA"), start=1):
            cell = tk.Frame(stats, bg=PANEL)
            cell.grid(row=0, column=i, sticky="w", padx=(0, 14))
            self.label(cell, caption, small, MUTED).pack(anchor="w")
            self.small_stats[caption] = self.label(cell, "-", font=MONO)
            self.small_stats[caption].pack(anchor="w", pady=(3, 0))
        self.canvas = tk.Canvas(chart, bg=PANEL, borderwidth=0, highlightthickness=0, width=80, height=40)
        self.trace_container = chart
        self.canvas.pack(side="right", fill="both", expand=True, padx=(4, 0))
        self.canvas.bind("<Configure>", lambda _e: self.paint_chart())

        meter = tk.Frame(monitor, bg=PANEL)
        meter.pack(fill="x", padx=12, pady=(0, 3))
        self.progress_label = self.label(meter, "", small, MUTED)
        self.progress_label.pack(side="right", padx=(8, 0))
        self.progress = ttk.Progressbar(meter, maximum=100, style="Render.Horizontal.TProgressbar")
        self.progress.pack(side="left", fill="x", expand=True)
        self.message = self.label(monitor, "Add a video to begin.", strong_small,
                                  wraplength=690, justify="left")
        self.message.pack(fill="x", padx=12)
        monitor.bind("<Configure>", lambda ev: self.message.configure(wraplength=max(250, ev.width - 28)))
        self.resources = self.label(monitor, "System resources update during rendering.", small, MUTED)
        self.resources.pack(fill="x", padx=12, pady=(1, 6))

        queue_box = self.box(layout)
        queue_box.pack(fill="both", expand=True, pady=(8, 0))
        bar = tk.Frame(queue_box, bg=PANEL)
        bar.pack(fill="x", padx=12, pady=(6, 5))
        self.queue_title = self.label(bar, "Render queue", heading)
        self.queue_title.pack(side="left")
        filterbox = ttk.Combobox(bar, textvariable=self.filter, state="readonly", width=11,
                                 values=("All jobs", "In progress", "Completed", "Failed", "Cancelled"))
        filterbox.pack(side="right")
        filterbox.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        self.cancel_queue_button = self.action(bar, "Cancel queue...", self.cancel_all)
        self.cancel_queue_button.pack(side="right", padx=(0, 7))

        actions = tk.Frame(queue_box, bg=PANEL)
        actions.pack(side="bottom", fill="x", padx=12, pady=6)
        self.action(actions, "Output folder", self.open_output).pack(side="right")
        self.dest = self.action(actions, "Change folder...", self.pick_output)
        self.dest.pack(side="right", padx=(7, 7))
        self.result_button = self.action(actions, "Open video", self.open_result)
        self.result_button.pack(side="right")
        self.cancel_button = self.action(actions, "Cancel selected", self.cancel_selected)
        self.cancel_button.pack(side="left")
        self.label(actions, textvariable=self.notice, tone=MUTED, font=small).pack(
            side="left", fill="x", expand=True, padx=9)
        listing = tk.Frame(queue_box, bg=PANEL)
        listing.pack(fill="both", expand=True, padx=12)
        self.tree = ttk.Treeview(listing, columns=("name", "stage", "source", "out"), show="headings",
                                 height=3)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(listing, orient="vertical", command=self.tree.yview,
                                  style="Queue.Vertical.TScrollbar")
        scrollbar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scrollbar.set)
        for col, caption, width, minimum in (("name", "Video", 260, 140), ("stage", "Status", 135, 95),
                                             ("source", "Source FPS", 95, 70), ("out", "Output FPS", 95, 70)):
            self.tree.heading(col, text=caption, anchor="w" if col in {"name", "stage"} else "center")
            self.tree.column(col, width=width, minwidth=minimum, stretch=col in {"name", "stage"},
                             anchor="w" if col in {"name", "stage"} else "center")
        self.tree.bind("<<TreeviewSelect>>", self.tree_selection)
        self.tree.bind("<Double-1>", lambda _e: self.open_result())
        self.tree.bind("<Return>", lambda _e: self.open_result())
        self.tree.tag_configure("done", foreground=GOOD)
        self.tree.tag_configure("failed", foreground=BAD)
        self.queue_empty = self.label(listing, "Renders appear here when you start a job.", small, MUTED)

    def advanced(self):
        old = getattr(self, "advanced_window", None)
        if old and old.winfo_exists():
            old.lift()
            old.focus_set()
            return
        w = self.advanced_window = tk.Toplevel(self.root)
        w.title("RiftDesk · Settings")
        w.geometry("580x475")
        w.minsize(540, 445)
        w.configure(bg=PANEL, padx=18, pady=15)
        w.transient(self.root)
        w.bind("<Escape>", lambda _event: w.destroy())
        self.label(w, "Render settings", ("Segoe UI Semibold", 17)).pack(anchor="w", pady=(0, 3))
        self.label(w, "Changes apply to new renders.", ("Segoe UI", 9), MUTED).pack(anchor="w", pady=(0, 11))
        for name, var, values in (
            ("Interpolation model", self.model, tuple(self.models)),
            ("Render preset", self.preset, ("Fast", "Balanced", "High", "Lossless RGB")),
            ("GPU index", self.gpu, ("Auto",) + tuple(str(i) for i in range(16))),
        ):
            self.label(w, name, ("Segoe UI Semibold", 10)).pack(fill="x")
            select = ttk.Combobox(w, textvariable=var, values=values, state="readonly")
            select.pack(fill="x", pady=(3, 9))
            select.bind("<<ComboboxSelected>>", lambda _event: self.control_state())
            if var is self.model:
                self.modelbox = select
        ttk.Checkbutton(w, text="Keep source audio", variable=self.audio).pack(anchor="w", pady=(0, 8))
        ttk.Checkbutton(w, text="Protect hard cuts from interpolation", variable=self.protect_cuts).pack(
            anchor="w", pady=(0, 8))
        hint = self.label(w, "Lossless RGB preserves rendered pixels but makes much larger files. CUDA Fast may reduce precision.",
                          ("Segoe UI", 9), MUTED, justify="left", wraplength=520)
        hint.pack(fill="x")
        w.bind("<Configure>", lambda ev: hint.configure(wraplength=max(180, ev.width - 38))
               if ev.widget is w else None)
        self.label(w, textvariable=self.path_label, tone=MUTED, font=("Segoe UI", 9)).pack(
            fill="x", pady=(7, 0))
        self.action(w, "Done", w.destroy, True).pack(anchor="e", pady=(8, 0))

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
        self.selected = list(dict.fromkeys(map(Path, files)))
        n = len(self.selected)
        text = self.selected[0].name if n == 1 else f"{n} videos selected" if n else "Choose one or more videos"
        self.clip_label.configure(text=text[:85], fg=TEXT if n else MUTED)
        self.notice.set("")
        self.schedule_preview()
        self.control_state()

    def schedule_preview(self):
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
            for path in files:
                if cancelled.is_set():
                    return
                try:
                    video_size(path)
                    info = probe(ffprobe, path, cancelled=cancelled.is_set)
                    results[path] = ClipRate(
                        Fraction(str(info["fps"])), int(info.get("estimated_frames", 0)),
                        bool(info.get("vfr")), bool(info.get("hdr")), float(info.get("duration", 0)))
                except InterruptedError:
                    return
                except (OSError, RuntimeError, KeyError, ValueError, OverflowError, ZeroDivisionError) as exc:
                    # Continue the batch so the user can see all rates and errors.
                    results[path] = clean_error(exc)
            if not cancelled.is_set():
                self.events.put(("preview", (generation, results)))
        threading.Thread(target=read_rates, daemon=True, name="RiftDesk FPS preview").start()

    def rate_summary(self):
        factor = self.current_factor()
        records = [(p, self.preview_results.get(p)) for p in self.selected]
        sources = [r.source for _, r in records if isinstance(r, ClipRate)]
        custom = self.custom_fps()
        outputs = ([custom] * len(sources) if custom else
                   [v * factor for v in sources] if factor > 0 else [])
        cap = self.tool_state.get("maxOutputFps", 480)
        max_frames = self.tool_state.get("maxOutputFrames", 60000)
        error = next((f"{p.name[:38]}: {r}" for p, r in records if isinstance(r, str)), "")
        if custom is not None and self.models.get(self.model.get(), {}).get("id") not in self.app.vulkan_choices:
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
        elif any(r.hdr for _, r in records if isinstance(r, ClipRate)):
            error = "HDR needs to be tone-mapped to SDR before rendering."
        if self.preview_pending:
            note = "Inspecting video headers…"
        elif error:
            note = error
        elif sources:
            note = ("Uses normalized source FPS (variable-rate clip)." if any(
                r.vfr for _, r in records if isinstance(r, ClipRate)) else
                f"{len(sources)} clips · MP4 · {self.preset.get()}" if len(sources) > 1 else
                f"MP4 · {self.preset.get()} preset")
            if self.preset.get() == "Lossless RGB":
                note += " · Large files, requires RGB H.264 playback"
            if any(r.frames and output_frames(r.frames, r.source, custom or r.source * factor) > max_frames
                   for _, r in records if isinstance(r, ClipRate)):
                note = f"May exceed {max_frames:,} frames. Split long clips or reduce the multiplier."
        else:
            note = "Add a clip, then choose a multiplier or select FPS to enter a target rate."
        return sources, outputs, note, bool(error)

    def update_rates(self):
        src, out, note, invalid = self.rate_summary()
        source_text, output_text = display_range(src), display_range(out)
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
        w.title("RiftDesk · Output preview")
        w.geometry("665x335")
        w.minsize(550, 285)
        w.configure(bg=PANEL, padx=14, pady=12)
        w.transient(self.root)
        w.bind("<Escape>", lambda _e: w.destroy())
        self.label(w, "Output preview", ("Segoe UI Semibold", 16)).pack(anchor="w")
        self.label(w, "Exact rates shown as fractions. Frame totals are estimates.",
                   ("Segoe UI", 9), MUTED).pack(anchor="w", pady=(3, 9))
        listing = tk.Frame(w, bg=PANEL)
        listing.pack(fill="both", expand=True)
        tree = self.preview_tree = ttk.Treeview(listing, columns=("name","source","out","frames"),
                                                show="headings", height=4)
        tree.pack(side="left", expand=True, fill="both")
        bar = ttk.Scrollbar(listing, command=tree.yview)
        bar.pack(side="right", fill="y")
        tree.configure(yscrollcommand=bar.set)
        for key, text, width in (("name", "Video", 190), ("source", "Source FPS", 113),
                                 ("out", "Output FPS", 113), ("frames", "Est. frames", 98)):
            tree.heading(key, text=text)
            tree.column(key, width=width, minwidth=76, stretch=key == "name",
                        anchor="w" if key == "name" else "center")
        tree.tag_configure("rate-error", foreground=BAD)
        tree.bind("<<TreeviewSelect>>", lambda _ev: self.preview_detail_text())
        self.preview_detail = self.label(w, "", tone=MUTED, font=("Segoe UI",9),
                                         wraplength=590, justify="left")
        self.preview_detail.pack(fill="x", pady=(7, 0))
        self.action(w, "Done", w.destroy, True).pack(anchor="e", pady=(4, 0))
        self.detail_preview_key = None
        self.fill_rate_details()

    def fill_rate_details(self):
        window = getattr(self, "preview_window", None)
        if not window or not window.winfo_exists():
            return
        factor = self.current_factor()
        custom = self.custom_fps()
        key = (factor, custom, tuple(self.selected), tuple(self.preview_results.items()))
        if getattr(self, "detail_preview_key", None) == key:
            return
        self.detail_preview_key = key
        tree = self.preview_tree
        old = tree.selection()
        tree.delete(*tree.get_children())
        cap = self.tool_state.get("maxOutputFps", 480)
        for i, path in enumerate(self.selected):
            result = self.preview_results.get(path)
            iid = str(i)
            if isinstance(result, ClipRate):
                target = custom if custom is not None else result.source * factor
                frames = output_frames(result.frames, result.source, target)
                tree.insert("", "end", iid=iid, values=(path.name, str(result.source),
                            str(target), f"≈ {frames:,}" if result.frames else "—"),
                            tags=("rate-error",) if result.hdr or not result.source < target <= min(cap, 16 * result.source) else ())
            else:
                tree.insert("", "end", iid=iid, values=(path.name, "Unavailable" if result else "Pending", "—", "—"),
                            tags=("rate-error",) if result else ())
        if old and tree.exists(old[0]):
            tree.selection_set(old[0])
        elif self.selected:
            tree.selection_set("0")
        self.preview_detail_text()

    def preview_detail_text(self):
        pick = self.preview_tree.selection()
        if not pick or int(pick[0]) >= len(self.selected):
            self.preview_detail.configure(text="")
            return
        result = self.preview_results.get(self.selected[int(pick[0])])
        if isinstance(result, ClipRate):
            factor = self.current_factor()
            target = self.custom_fps() or result.source * factor
            caption = f"{float(result.source):.3f} → {float(target):.3f} FPS"
            if result.vfr:
                caption += " · normalized source rate"
            if result.hdr:
                caption += " · tone-map HDR to SDR first"
        else:
            caption = result or "Still inspecting metadata."
        self.preview_detail.configure(text=caption[:200])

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
        if self.modelbox and self.modelbox.winfo_exists():
            self.modelbox.configure(values=tuple(self.models))
        self.model.set(selection)
        self.path_label.set("Save to " + self.short_path(self.app.output))
        if self.selected:
            self.schedule_preview()
        self.control_state()

    @staticmethod
    def short_path(p):
        text = str(p)
        return text if len(text) <= 69 else text[:20] + "…" + text[-47:]

    def is_importing(self):
        return bool(self.importer and self.importer.is_alive())

    def control_state(self):
        model = self.models.get(self.model.get(), {})
        missing = not self.tool_state.get("ffmpeg") or not model.get("available")
        self.ready_label.configure(text="Setup needed" if missing else "Tools found",
                                   fg=WARN if missing else GOOD)
        cut_status = "Cuts protected" if self.protect_cuts.get() else "Cut protection off"
        self.engine_summary.configure(text=f"{model.get('label', 'No model')}  ·  {cut_status}  ·  {self.preset.get()}")
        factors = self.factors()
        if self.current_factor_values != factors:
            self.current_factor_values = factors
            self.factorbox.configure(values=tuple(f"{x}×" for x in factors) + ("FPS",))
            if self.current_factor() not in factors and self.factor.get() != "FPS":
                self.factor.set(f"{factors[0]}×")
        if self.factor.get() == "FPS":
            if not self.targetbox.winfo_manager():
                self.targetbox.pack(side="left", padx=(6, 0))
        elif self.targetbox.winfo_manager():
            self.targetbox.pack_forget()
        invalid = self.update_rates()
        importing = self.is_importing()
        self.go.configure(state="disabled" if missing or importing or self.preview_pending or invalid
                          or self.setup_worker or self.comparison or self.closing or not self.selected else "normal",
                          text="Importing…" if importing else "Inspecting…" if self.preview_pending else
                          f"Queue {len(self.selected)} renders" if len(self.selected) > 1 else "Start render")
        self.pick.configure(state="disabled" if importing or self.closing else "normal")
        with self.app.lock:
            working = any(j.status not in TERMINAL for j in self.app.jobs.values())
        self.dest.configure(state="disabled" if importing or working or self.closing else "normal")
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
            self.path_label.set("Save to " + self.short_path(path))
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
                self.audio.get(), self.custom_fps(), self.protect_cuts.get())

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
                job.target_fps, job.protect_cuts = options[5:]
                with worker_app.lock:
                    self.import_job = job
                def advance(percent):
                    worker_app.change(job, progress=round(percent, 1))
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
        self.canvas.create_polygon([8, h - 11] + xy + [w - 8, h - 11], fill="#294354", outline="")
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
        self.progress_label.configure(text=f"Estimated progress · {progress:.0f}%" if progress is not None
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
                summary.append("Interpolation + MP4 encoding" if meta.get("overlap")
                               else "GPU inference · CPU prepares and writes frames")
        self.resources.configure(text="  ·  ".join(summary) or "GPU inference · CPU preparation and export")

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
        self.cancel_queue_button.configure(state="normal" if busy else "disabled")
        if self.is_importing() and (live or self.stop_import.is_set()):
            if not self.cancel_import_button.winfo_manager():
                self.cancel_import_button.pack(side="right", padx=(0, 7))
            self.cancel_import_button.configure(state="disabled" if self.stop_import.is_set() else "normal",
                text="Stopping import…" if self.stop_import.is_set() else "Cancel file import")
        else:
            self.cancel_import_button.pack_forget()
        self.queue_title.configure(text=f"Render queue ({len(jobs)})" if jobs else "Render queue")
        if not visible:
            empty = "No renders match this filter." if jobs else "Renders appear here when you start a job."
            self.queue_empty.configure(text=empty)
            self.queue_empty.place(relx=.5, rely=.68, anchor="center")
        else:
            self.queue_empty.place_forget()
        self.cancel_button.configure(state="normal" if picked and picked["status"] not in TERMINAL
                                     and picked["message"] != "Cancelling…" else "disabled")
        failed = bool(picked and picked["status"] == "failed")
        latest = not picked and any(j["status"] == "done" for j in visible)
        can_open = latest or (picked and picked["status"] in {"done", "failed"})
        self.result_button.configure(state="normal" if can_open else "disabled",
                                     text="View error" if failed else "Play latest" if latest else "Open video")
        if self.notice.get().startswith("Queue · "):
            remaining = sum(j["status"] not in TERMINAL for j in jobs)
            self.notice.set(f"Queue · {remaining} remaining" if remaining else "")

    def tick(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "notice":
                self.notice.set(data)
            elif kind == "preview":
                generation, results = data
                if generation == self.preview_generation:
                    self.preview_results = results
                    self.preview_pending = False
            elif kind == "imported":
                queued, remaining = data
                self.selected = remaining
                self.preview_results = {path: result for path, result in self.preview_results.items()
                                        if path in remaining}
                self.preview_pending = False
                if not remaining:
                    self.clip_label.configure(text="Choose one or more videos", fg=MUTED)
                elif len(remaining) != 1:
                    self.clip_label.configure(text=f"{len(remaining)} videos selected", fg=TEXT)
                else:
                    self.clip_label.configure(text=remaining[0].name[:85], fg=TEXT)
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
        self.root.after(350, self.tick)

    def setup(self):
        window = getattr(self, "setup_window", None)
        if window and window.winfo_exists():
            window.lift()
            return
        window = self.setup_window = tk.Toplevel(self.root)
        window.title("RiftDesk · Tools and setup")
        window.geometry("665x545" if self.standalone else "665x475")
        window.minsize(565, 320)
        window.configure(bg=PANEL, padx=18, pady=13)
        window.transient(self.root)
        self.label(window, "Tools and setup", ("Segoe UI Semibold", 17)).pack(anchor="w", pady=(0, 6))
        self.setup_list = tk.Frame(window, bg=PANEL)
        self.setup_list.pack(fill="x", pady=(3, 8))
        standalone = self.standalone
        status = ("Choose a model in Settings. Vulkan works on compatible AMD, Intel and NVIDIA GPUs.\n"
                  "The optional PyTorch backend needs NVIDIA CUDA." if standalone else
                  "Radeon: choose RIFE 4.26 Vulkan. CUDA is NVIDIA-only.\n"
                  "Check again after placing tools in the folders listed in START-HERE.md.")
        self.label(window, status,
                   tone=MUTED, justify="left").pack(fill="x", pady=(0, 12))
        button_bar = tk.Frame(window, bg=PANEL)
        button_bar.pack(fill="x")
        self.recheck = self.action(button_bar, "Check again", self.rescan)
        self.recheck.pack(side="left")
        self.action(button_bar, "App folder", lambda: open_path(ROOT)).pack(side="left", padx=8)
        self.install_button = self.action(button_bar, "Get RIFE 4.26", self.get_vulkan, True)
        if not standalone:
            self.install_button.pack(side="left")
        else:
            self.action(button_bar, "Sample clip", lambda: self.use_demo(window)).pack(side="left")
        self.stop_install = self.action(button_bar, "Cancel download", self.stop_setup.set)
        if not standalone:
            self.stop_install.pack(side="left", padx=8)
        self.action(button_bar, "Close", window.destroy).pack(side="right")
        update_bar = tk.Frame(window, bg=PANEL)
        update_bar.pack(fill="x", pady=(8, 0))
        self.update_button = self.action(update_bar, "Check for updates", lambda: self.launch_update("check"))
        self.update_button.pack(side="left")
        if standalone:
            self.cuda_button = self.action(update_bar, "Import CUDA ZIP…", self.import_cuda)
            self.cuda_button.pack(side="left", padx=7)
            self.action(update_bar, "GitHub releases", lambda: os.startfile(
                "https://github.com/bruhdreamyxr-alt/riftdesk/releases/latest")).pack(side="right")
            self.stop_install.pack(in_=button_bar, side="left", padx=6)
            self.stop_install.configure(text="Cancel")
        self.setup_note = self.label(window, tone=MUTED, font=("Segoe UI", 9), wraplength=550, justify="left")
        self.setup_note.pack(fill="x", pady=(9, 0))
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

    def use_demo(self, window):
        self.set_input_files([ROOT / "Samples" / "RiftDesk Demo 12fps.mp4"])
        window.destroy()

    def setup_contents(self):
        if not getattr(self, "setup_window", None) or not self.setup_window.winfo_exists():
            return
        for child in self.setup_list.winfo_children():
            child.destroy()
        tools = [("FFmpeg + ffprobe", self.tool_state["ffmpeg"])]
        variants = [m for m in self.tool_state["models"] if m["id"].startswith("rife-v4")]
        if variants:
            tools.append((f"{len(variants)} additional RIFE Vulkan models · Settings", True))
        tools.extend((f'{m["label"]} · {m["backend"]}', m["available"])
                     for m in self.tool_state["models"] if m not in variants)
        for label, available in tools:
            row = tk.Frame(self.setup_list, bg=CARD, padx=8, pady=4)
            row.pack(fill="x", pady=2)
            self.label(row, label).pack(side="left")
            state = "Found" if available else "Optional · NVIDIA" if ("CUDA" in label or "TensorRT" in label) else "Not installed"
            self.label(row, state, tone=GOOD if available else MUTED if ("CUDA" in label or "TensorRT" in label) else WARN).pack(side="right")
        self.recheck.configure(state="disabled" if self.setup_worker else "normal")
        self.install_button.configure(state="disabled" if self.setup_worker or not find_spec("rife_dependency")
                                      or any(m["id"] == "v426" and m["available"] for m in self.tool_state["models"])
                                      else "normal")
        self.stop_install.configure(state="normal" if self.installing else "disabled")
        self.update_button.configure(state="disabled" if self.setup_worker or not find_spec(self.update_helper) else "normal")
        if self.standalone:
            self.cuda_button.configure(state="disabled" if self.setup_worker else "normal")
        self.setup_note.configure(text=self.notice.get())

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
    filters = ["setpts=PTS-STARTPTS"]
    if info["interlaced"]:
        filters.append("bwdif=mode=send_frame:parity=auto:deint=all")
    filters.extend([f"fps=fps={job.sourceRate}:start_time=0:round=near", scale])
    source, target = Fraction(job.sourceRate), Fraction(job.targetRate)
    # Never retain more source frames than playback could reference.
    needed = int((job.frames - 1) * source / target) + 1
    seek = job.preview_start + info["video_offset"]
    counts = []
    for path, stream, start, vf, count, name in (
            (job.input, info["video_index"], seek, ",".join(filters), needed, "source"),
            (job.output, 0, None, scale, job.frames, "render")):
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
        w.title("RiftDesk · Compare motion")
        w.transient(owner.root)
        w.configure(bg=PANEL, padx=16, pady=12)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.bind("<Escape>", lambda e: self.close())
        w.bind("<Left>", lambda e: self.step(-1))
        w.bind("<Right>", lambda e: self.step(1))
        owner.label(w, "Compare motion", ("Segoe UI Semibold", 16)).pack(anchor="w")
        owner.label(w, self.path.name[:65] + "  ·  " + owner.preset.get() + "  ·  Silent preview",
                    tone=MUTED).pack(anchor="w", pady=(2, 10))
        top = tk.Frame(w, bg=PANEL)
        top.pack(fill="x")
        self.start_label = owner.label(top, "Start  0.00 s", font=MONO, width=18)
        self.start_label.pack(side="left")
        self.render = owner.action(top, "Render preview", self.start, True)
        self.render.pack(side="right")
        self.limit = max(0., clip.duration - 3)
        self.seek = ttk.Scale(top, from_=0, to=max(.01, self.limit),
                              command=lambda x: self.start_label.configure(text=f"Start  {float(x):.2f} s"))
        self.seek.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.seek.configure(state="normal" if self.limit else "disabled")
        self.views = []
        self.headings = []
        pair = tk.Frame(w, bg=PANEL)
        pair.pack(pady=(12, 8))
        for title, color in (("Source", TEXT), ("Interpolated", ACCENT)):
            panel = tk.Frame(pair, bg=PANEL)
            panel.pack(side="left", padx=3)
            heading = owner.label(panel, title, ("Segoe UI Semibold", 11), color)
            heading.pack(anchor="w", pady=(0, 5))
            view = tk.Canvas(panel, bg=BG, width=400, height=225, highlightthickness=0)
            view.pack()
            self.views.append(view)
            self.headings.append(heading)
        self.note = owner.label(w, "Choose a start point to render up to 3 seconds at full resolution.",
                                tone=MUTED, wraplength=795, justify="left")
        self.note.pack(fill="x", pady=(2, 7))
        controls = tk.Frame(w, bg=PANEL)
        controls.pack(fill="x")
        self.play = owner.action(controls, "Play loop", self.toggle)
        self.buttons = [self.play, owner.action(controls, "Previous", lambda: self.step(-1)),
                        owner.action(controls, "Next", lambda: self.step(1))]
        for button in self.buttons:
            button.configure(state="disabled")
            button.pack(side="left", padx=(0, 7))
        self.exit = owner.action(controls, "Close", self.close)
        self.exit.pack(side="right")
        self.position = owner.label(controls, "", tone=LIVE)
        self.position.pack(side="left", padx=6)
        w.grab_set()
        w.focus_set()

    def start(self):
        if self.worker or self.closing:
            return
        self.release()
        self.offset = float(self.seek.get())
        self.seek.configure(state="disabled")
        self.render.configure(state="disabled")
        self.exit.configure(text="Cancel")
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
                job.target_fps, job.protect_cuts = self.options[5:]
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
                for name, rate, title, heading in zip(("source", "render"), (self.source, self.target),
                                                       ("Source", "Interpolated"), self.headings):
                    self.files.append((Path(self.cache.name) / (name + ".rgb")).open("rb"))
                    heading.configure(text=f"{title}  ·  {fps(float(rate))} FPS")
            except OSError as exc:
                self.error = clean_error(exc)
        if self.error:
            self.release()
            self.note.configure(text=self.error, fg=BAD)
            return
        self.note.configure(text="Scaled for display. Use ← and → to inspect every output frame.", fg=MUTED)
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
                view.image = tk.PhotoImage(master=view, data=header + handle.read(size), format="PPM")
                view.delete("all")
                view.create_image(200, 112, image=view.image)
        except (OSError, tk.TclError):
            self.release()
            self.note.configure(text="Preview is no longer readable. Render it again.", fg=BAD)
            return
        instant = self.offset + index / float(self.target)
        self.position.configure(text=f"{instant:.3f} s   ·   Frame {index + 1} / {self.count}")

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
