"""Native studio theme, vector icons and Windows file drops. Only Tk is required."""

from __future__ import annotations

from functools import lru_cache
import math
import os
from pathlib import Path
import struct
import tkinter as tk
from tkinter import ttk
import zlib

BG, PANEL, CARD, BORDER = "#101114", "#181a1f", "#22252c", "#30343d"
TEXT, MUTED, ACCENT, INK = "#f4f5f7", "#a2a8b5", "#b9f36a", "#11190b"
LIVE, FOCUS = "#b9f36a", "#b9f36a"
GOOD, WARN, BAD = ACCENT, "#ffcb7b", "#ff928f"
CONTROL_EDGE, STAGE = "#3a3e48", "#101316"
FONT, MONO = ("Segoe UI", -14), ("Consolas", -16)
SMALL, STRONG, TITLE = ("Segoe UI", -13), ("Segoe UI Semibold", -14), ("Segoe UI Semibold", -17)


def _image(root, w, h, sample):
    """Encode tiny procedural UI sprites with a one-pixel alpha edge."""
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            color, alpha = sample(x + 0.5, y + 0.5)
            rows.extend(bytes.fromhex(color[1:]))
            rows.append(min(255, max(0, round(255 * alpha))))
    return _photo(root, w, h, rows)


def _photo(root, w, h, rows):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">2I5B", w, h, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )
    return tk.PhotoImage(master=root, data=png, format="png")


def _blend(start, end, amount):
    if amount <= 0 or start == end:
        return start
    if amount >= 1:
        return end
    channels = zip(bytes.fromhex(start[1:]), bytes.fromhex(end[1:]))
    return "#" + bytes(round(a + (b - a) * amount) for a, b in channels).hex()


def _surface(root, bg, border, base, radius):
    """Build mirrored rows. A wide centre avoids thousands of tiny blits in Tk."""
    side = radius + 1
    middle = 128 if radius >= 14 else 24
    size = 2 * side + middle

    def corner(x, y):
        coverage = radius + 0.5 - math.hypot(max(0, radius - x - 0.5), max(0, radius - y - 0.5))
        if coverage < 1:
            color = _blend(base, border, coverage)
        else:
            color = _blend(border, bg, coverage - 1)
        return bytes.fromhex(color[1:]) + b"\xff"

    rows = []
    for y in range(side):
        pixels = [corner(x, y) for x in range(side)]
        rows.append(b"\0" + b"".join(pixels) + pixels[-1] * middle + b"".join(reversed(pixels)))
    return _photo(root, size, size, b"".join(rows) + rows[-1] * middle + b"".join(reversed(rows)))


def _toggle(root, on):
    def sample(x, y):
        dot = 6.5 - math.hypot(x - (23 if on else 9), y - 9)
        color = _blend(ACCENT if on else "#505664", INK if on else TEXT, dot)
        return color, 9.5 - math.hypot(max(0, abs(x - 16) - 7), y - 9)

    return _image(root, 32, 18, sample)


# Polyline coordinates use a 24-unit design grid.
_PATHS = {
    "add": [(5, 12, 19, 12), (12, 5, 12, 19)],
    "remove": [(6, 6, 18, 18), (6, 18, 18, 6)],
    "play": [(6, 4, 20, 12, 6, 20, 6, 4)],
    "folder": [(2, 6, 3, 4, 10, 4, 12, 7, 21, 7, 22, 9, 22, 18, 20, 20, 4, 20, 2, 18, 2, 6)],
    "movie": [
        (3, 4, 21, 4, 21, 20, 3, 20, 3, 4),
        (7, 4, 7, 20),
        (17, 4, 17, 20),
        (3, 9, 7, 9),
        (17, 9, 21, 9),
        (3, 15, 7, 15),
        (17, 15, 21, 15),
    ],
    "queue": [
        (8, 6, 21, 6),
        (8, 12, 21, 12),
        (8, 18, 21, 18),
        (3, 6, 4, 6),
        (3, 12, 4, 12),
        (3, 18, 4, 18),
    ],
    "sliders": [
        (3, 7, 7, 7),
        (11, 7, 21, 7),
        (7, 4, 11, 4, 11, 10, 7, 10, 7, 4),
        (3, 17, 13, 17),
        (17, 17, 21, 17),
        (13, 14, 17, 14, 17, 20, 13, 20, 13, 14),
    ],
    "setup": [
        (3, 7, 12, 2, 21, 7, 21, 17, 12, 22, 3, 17, 3, 7, 12, 12, 21, 7),
        (12, 12, 12, 22),
        (8, 5, 16, 9),
    ],
    "arrow": [(3, 12, 20, 12), (14, 6, 20, 12, 14, 18)],
    "open": [(6, 18, 18, 6), (7, 6, 18, 6, 18, 17)],
    "down": [(6, 9, 12, 15, 18, 9)],
    "stop": [(5, 5, 19, 5, 19, 19, 5, 19, 5)],
    "stack": [(2, 7, 12, 2, 22, 7, 12, 12, 2, 7), (2, 12, 12, 17, 22, 12), (2, 17, 12, 22, 22, 17)],
    "cpu": [(5, 5, 19, 5, 19, 19, 5, 19, 5), (9, 9, 15, 9, 15, 15, 9, 15, 9)]
    + [(n, a, n, b) for n in (9, 15) for a, b in ((2, 5), (19, 22))]
    + [(a, n, b, n) for n in (9, 15) for a, b in ((2, 5), (19, 22))],
}


def _icon(root, name, color, size):
    segs = []
    for seq in _PATHS[name]:
        points = list(zip(seq[::2], seq[1::2]))
        for (x, y), (a, b) in zip(points, points[1:]):
            segs.append((x, y, a - x, b - y, (a - x) ** 2 + (b - y) ** 2))

    def sample(x, y):
        near = 24
        for a, b, u, v, length in segs:
            dx, dy = x * 24 / size - a, y * 24 / size - b
            t = max(0, min(1, (dx * u + dy * v) / length))
            near = min(near, math.hypot(dx - t * u, dy - t * v))
        return color, 0.5 + (1.05 - near) * size / 24

    return _image(root, size, size, sample)


def install_theme(root):
    s = ttk.Style(root)
    s.theme_use("clam")
    # Keep Tcl image references with this window, including when dialogs close.
    root.studio_icons = lru_cache(maxsize=96)(
        lambda name, color=MUTED, size=18: _icon(root, name, color, size)
    )
    images = root.studio_tiles = []

    @lru_cache(maxsize=None)
    def tile(base, color, edge=None, radius=9):
        images.append(_surface(root, color, edge or color, base, radius))
        return images[-1]

    def surface(name, bg, hover, edge=None, disabled=CARD, selected=None, base=PANEL):
        if name in s.element_names():
            return
        choices = [("disabled", tile(base, disabled)), ("focus", tile(base, bg, FOCUS))]
        if selected:
            choices.insert(1, ("selected", "focus", tile(base, selected, FOCUS)))
            choices.insert(2, ("selected", tile(base, selected)))
        choices.extend([("pressed", tile(base, hover)), ("active", tile(base, hover))])
        s.element_create(name, "image", tile(base, bg, edge), *choices, border=10, padding=0,
                         width=1, height=1, sticky="nsew")

    # Tk stretches the centre and edges natively, so resizing has no Python drawing work.
    for style, base, bg, edge, radius in (
        ("Panel.TFrame", BG, PANEL, BORDER, 14),
        ("Stage.TFrame", BG, STAGE, BORDER, 14),
        ("Segments.TFrame", PANEL, CARD, CARD, 10),
    ):
        element = "Studio" + style + ".surface"
        if element not in s.element_names():
            s.element_create(element, "image", tile(base, bg, edge, radius), border=radius + 1,
                             width=1, height=1, padding=0, sticky="nsew")
        s.layout(style, [(element, {"sticky": "nsew"})])
        s.configure(style, background=bg)

    for variant, bg, over, fg, edge, padding, disabled in (
        ("", CARD, "#333842", TEXT, CONTROL_EDGE, (13, 8), CARD),
        ("Accent.", ACCENT, "#ceff8c", INK, None, (16, 10), "#33402b"),
        ("Primary.", ACCENT, "#ceff8c", INK, None, (16, 10), "#33402b"),
        ("Stop.", "#362328", "#543036", BAD, None, (10, 6), CARD),
        ("Soft.", CARD, "#343842", TEXT, None, (11, 6), PANEL),
        ("Quiet.", PANEL, "#292c34", MUTED, None, (8, 5), PANEL),
        ("Header.", PANEL, "#2b3039", TEXT, BORDER, (12, 7), BG),
        ("Stage.", STAGE, "#272c2d", TEXT, None, (10, 6), STAGE),
        ("Mini.", CARD, "#353a43", TEXT, None, (8, 5), CARD),
    ):
        style = variant + "TButton"
        element = "Studio" + style + ".surface"
        base = {"Header.": BG, "Stage.": STAGE}.get(variant, PANEL)
        surface(element, bg, over, edge, disabled, base=base)
        s.layout(
            style,
            [
                (
                    element,
                    {
                        "sticky": "nswe",
                        "children": [
                            (
                                "Button.padding",
                                {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]},
                            )
                        ],
                    },
                )
            ],
        )
        s.configure(
            style,
            foreground=fg,
            background=bg,
            font=STRONG if padding[1] >= 7 else ("Segoe UI Semibold", -13),
            padding=padding,
            width=0,
            anchor="center",
            relief="flat",
            borderwidth=0,
        )
        s.map(
            style,
            foreground=[
                ("disabled", "#9eae8c" if bg == ACCENT else "#858c98"),
                ("active", INK if bg == ACCENT else BAD if fg == BAD else TEXT),
            ],
        )
    surface("Studio.segment", CARD, "#343a43", selected="#394c2a", base=CARD)
    s.layout(
        "Segment.TRadiobutton",
        [
            (
                "Studio.segment",
                {
                    "sticky": "nswe",
                    "children": [
                        (
                            "Radiobutton.padding",
                            {"sticky": "nswe", "children": [("Radiobutton.label", {"sticky": "nswe"})]},
                        )
                    ],
                },
            )
        ],
    )
    s.configure("Segment.TRadiobutton", padding=(2, 6), anchor="center", font=STRONG, foreground=MUTED)
    s.map("Segment.TRadiobutton", foreground=[("selected", ACCENT), ("active", TEXT)])
    if "Studio.switch" not in s.element_names():
        images.extend([_toggle(root, False), _toggle(root, True)])
        s.element_create("Studio.switch", "image", images[-2], ("selected", images[-1]))
    s.layout(
        "Switch.TCheckbutton",
        [
            (
                "Checkbutton.padding",
                {
                    "sticky": "nswe",
                    "children": [
                        ("Studio.switch", {"side": "right", "sticky": "e"}),
                        (
                            "Checkbutton.focus",
                            {"sticky": "nswe", "children": [("Checkbutton.label", {"sticky": "w"})]},
                        ),
                    ],
                },
            )
        ],
    )
    s.configure("Switch.TCheckbutton", padding=(0, 3), font=FONT, background=PANEL, foreground=TEXT)
    s.configure("Motion.Switch.TCheckbutton", padding=(0, 1), font=SMALL)
    s.map("Motion.Switch.TCheckbutton", foreground=[("disabled", MUTED)])
    s.configure("TCheckbutton", background=PANEL, foreground=TEXT, indicatorcolor=BG, focuscolor=FOCUS)
    s.map("TCheckbutton", background=[("active", PANEL)], indicatorcolor=[("selected", ACCENT)])
    if "Studio.field" not in s.element_names():
        s.element_create(
            "Studio.field", "image", tile(PANEL, CARD, CONTROL_EDGE),
            ("focus", tile(PANEL, CARD, FOCUS)), ("active", tile(PANEL, CARD, "#606979")),
            border=10, width=1, height=1, padding=1, sticky="nsew",
        )
        s.element_create(
            "Studio.downarrow", "image", root.studio_icons("down", MUTED, 15),
            ("active", root.studio_icons("down", ACCENT, 15)), sticky="",
        )
    s.layout("TCombobox", [
        ("Studio.field", {"sticky": "nsew", "children": [
            ("Combobox.padding", {"sticky": "nsew", "children": [
                ("Studio.downarrow", {"side": "right", "sticky": ""}),
                ("Combobox.textarea", {"sticky": "nsew"}),
            ]}),
        ]}),
    ])
    s.configure(
        "TCombobox",
        fieldbackground=CARD,
        background=CARD,
        foreground=TEXT,
        padding=(10, 8, 8, 8),
    )
    s.map(
        "TCombobox",
        background=[("active", CARD), ("pressed", CARD)],
        fieldbackground=[("readonly", CARD)],
        foreground=[("readonly", TEXT)],
        selectbackground=[("readonly", CARD)],
        selectforeground=[("readonly", TEXT)],
    )
    s.configure("Small.TCombobox", padding=(7, 5, 6, 5))
    s.layout(
        "More.TCombobox",
        [("Studio.downarrow", {"sticky": ""})],
    )
    s.configure("More.TCombobox", arrowsize=11, padding=0, bordercolor=CARD, postoffset=(-90, 0, 90, 0))
    s.map(
        "More.TCombobox",
        background=[("readonly", CARD)],
        foreground=[("readonly", CARD)],
        selectforeground=[("readonly", CARD)],
        fieldbackground=[("readonly", CARD)],
        selectbackground=[("readonly", CARD)],
    )
    for key, value in (
        ("background", CARD),
        ("foreground", TEXT),
        ("selectBackground", "#354133"),
        ("selectForeground", TEXT),
    ):
        root.option_add("*TCombobox*Listbox." + key, value)
    s.configure(
        "Treeview",
        background=PANEL,
        fieldbackground=PANEL,
        foreground=TEXT,
        bordercolor=PANEL,
        darkcolor=PANEL,
        lightcolor=PANEL,
        rowheight=31,
        font=SMALL,
        borderwidth=0,
    )
    s.map(
        "Treeview",
        background=[("selected", "#303b2c")],
        foreground=[("selected", TEXT)],
        bordercolor=[("focus", FOCUS)],
    )
    s.configure(
        "Treeview.Heading",
        background=CARD,
        foreground=MUTED,
        bordercolor=CARD,
        darkcolor=CARD,
        lightcolor=CARD,
        padding=(7, 4),
        font=("Segoe UI Semibold", -12),
    )
    s.configure(
        "Vertical.TScrollbar",
        background=CARD,
        troughcolor=BG,
        bordercolor=BORDER,
        darkcolor=CARD,
        lightcolor=CARD,
        arrowcolor=MUTED,
    )
    s.layout(
        "Queue.Vertical.TScrollbar",
        [
            (
                "Vertical.Scrollbar.trough",
                {"sticky": "ns", "children": [("Vertical.Scrollbar.thumb", {"sticky": "nswe", "unit": 1})]},
            )
        ],
    )
    s.configure(
        "Queue.Vertical.TScrollbar",
        background=CONTROL_EDGE,
        troughcolor=PANEL,
        bordercolor=PANEL,
        darkcolor=CONTROL_EDGE,
        lightcolor=CONTROL_EDGE,
        relief="flat",
        gripcount=0,
        width=9,
    )
    for prop in ("background", "darkcolor", "lightcolor"):
        s.map("Queue.Vertical.TScrollbar", **{prop: [("pressed", FOCUS), ("active", MUTED)]})
    s.layout(
        "Render.Horizontal.TProgressbar",
        [
            (
                "Horizontal.Progressbar.trough",
                {
                    "sticky": "nswe",
                    "children": [("Horizontal.Progressbar.pbar", {"side": "left", "sticky": "ns"})],
                },
            )
        ],
    )
    s.configure(
        "Render.Horizontal.TProgressbar",
        background=ACCENT,
        lightcolor=ACCENT,
        darkcolor=ACCENT,
        troughcolor=BORDER,
        bordercolor=BORDER,
        thickness=4,
    )


def enable_drop(root, receive):
    """Register a native Explorer drop target, cleaned up with its owning HWND."""
    if os.name != "nt":
        return False
    import ctypes as c
    from ctypes import wintypes as w

    shell, controls, user = c.windll.shell32, c.windll.comctl32, c.windll.user32
    callback = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM, c.c_size_t, c.c_size_t)
    user.GetParent.argtypes = [w.HWND]
    user.GetParent.restype = w.HWND
    hwnd = user.GetParent(root.winfo_id())
    shell.DragAcceptFiles.argtypes = [w.HWND, w.BOOL]
    shell.DragQueryFileW.argtypes = [w.HANDLE, w.UINT, w.LPWSTR, w.UINT]
    shell.DragFinish.argtypes = [w.HANDLE]
    controls.SetWindowSubclass.argtypes = [w.HWND, callback, c.c_size_t, c.c_size_t]
    controls.RemoveWindowSubclass.argtypes = [w.HWND, callback, c.c_size_t]
    controls.DefSubclassProc.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    controls.DefSubclassProc.restype = c.c_ssize_t

    @callback
    def on_message(handle, message, wp, lp, key, ref):
        if message == 0x0233:  # WM_DROPFILES
            try:
                count = shell.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)
                paths = []
                # Bound input even when dropping a whole media library.
                for i in range(min(count, 64)):
                    length = shell.DragQueryFileW(wp, i, None, 0)
                    name = c.create_unicode_buffer(length + 1)
                    if shell.DragQueryFileW(wp, i, name, length + 1):
                        paths.append(Path(name.value))
                root.after_idle(receive, paths, count)
            finally:
                shell.DragFinish(wp)
            return 0
        if message == 0x0082:  # WM_NCDESTROY
            controls.RemoveWindowSubclass(handle, on_message, key)
        return controls.DefSubclassProc(handle, message, wp, lp)

    if not hwnd or not controls.SetWindowSubclass(hwnd, on_message, 1, 0):
        return False
    root.drop_callback = on_message
    shell.DragAcceptFiles(hwnd, True)
    return True


def _rule(parent):
    return tk.Frame(parent, bg=BORDER, height=1, width=1)


class Studio:
    """Window layout and view state. Desktop owns rendering, media and job controls."""

    def label(self, parent, text="", font=FONT, tone=TEXT, **kwargs):
        return tk.Label(
            parent,
            text=text,
            font=font,
            fg=tone,
            bg=(ttk.Style(parent).lookup(parent.cget("style"), "background")
                if isinstance(parent, ttk.Frame) else parent.cget("bg")),
            anchor="w",
            padx=0,
            pady=0,
            **kwargs,
        )

    def box(self, parent, bg=PANEL):
        if bg == STAGE:
            return ttk.Frame(parent, style="Stage.TFrame", padding=(1, 1, 1, 14))
        return ttk.Frame(parent, style="Panel.TFrame", padding=1)

    def action(self, parent, text, command, primary=False):
        return ttk.Button(
            parent,
            text=text,
            command=command,
            cursor="hand2",
            style="Accent.TButton" if primary else "TButton",
        )

    def button(self, parent, text, command, icon=None, style="Soft", **kwargs):
        b = ttk.Button(
            parent, text=text, command=command, cursor="hand2", style=style + ".TButton", **kwargs
        )
        if icon:
            b.configure(
                image=self.icon(icon, INK if style == "Accent" else TEXT, 17),
                compound="left",
                text="  " + text,
            )
        return b

    def section(self, parent, name, icon):
        return self.label(parent, "  " + name, TITLE, image=self.icon(icon, MUTED, 19), compound="left")

    def build(self):
        root = self.root
        install_theme(root)
        self.icon = root.studio_icons
        self.poster = self.poster_view = None
        self.live_items = self.displayed_live_image = None
        self.stage_redraw = None
        self.drop_enabled = False
        self.compact = None
        self.monitor_visible = False
        self.showing_media = None
        head = self.header = tk.Frame(root, bg=BG, height=66)
        head.pack(fill="x", padx=21)
        head.pack_propagate(False)
        logo = tk.Canvas(head, width=38, height=36, bg=BG, highlightthickness=0)
        for x in (0, 14):
            logo.create_polygon(
                x, 6, x + 9, 6, x + 18, 18, x + 9, 30, x, 30, x + 9, 18, fill=ACCENT, outline=""
            )
        logo.pack(side="left")
        self.label(head, "RiftDesk", ("Segoe UI Semibold", -24)).pack(side="left", padx=(4, 12))
        self.tagline = self.label(head, "Frame interpolation", SMALL, MUTED)
        self.tagline.pack(side="left", pady=(5, 0))
        self.setup_button = self.button(head, "Setup", self.setup, "setup", "Header")
        self.setup_button.pack(side="right")
        self.settings_button = self.button(head, "Settings", self.advanced, "sliders", "Header")
        self.settings_button.pack(side="right", padx=3)
        _rule(head).pack(side="right", fill="y", pady=21, padx=(16, 10))
        self.ready_label = self.label(head, "", SMALL, GOOD)
        self.ready_label.pack(side="right")

        footer = tk.Frame(root, bg=BG, height=34)
        footer.pack(side="bottom", fill="x", padx=20)
        footer.pack_propagate(False)
        self.resources = self.label(footer, "", ("Segoe UI", -12), MUTED)
        self.resources.pack(side="right")
        self.status_text = self.label(footer, "", ("Segoe UI", -12), MUTED)
        self.status_text.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.body = body = tk.Frame(root, bg=BG)
        body.pack(fill="both", expand=True, padx=18)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.inspector = self.box(body)
        self.inspector.grid(row=0, column=1, sticky="nsew", padx=(14, 0))
        self.inspector.grid_propagate(False)
        self.inspector.configure(width=346)
        left = self.left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self.build_stage(left)
        self.build_inspector(self.inspector)
        self.build_queue(left)
        self.resize_view()
        root.bind("<Configure>", self.resize_view, add="+")
        root.bind("<Map>", self.window_mapped, add="+")
        root.bind_class("Toplevel", "<Map>", self.window_mapped, add="+")

    def window_mapped(self, event):
        w = event.widget
        if not isinstance(w, (tk.Tk, tk.Toplevel)) or os.name != "nt":
            return
        if w is self.root and not self.drop_enabled:
            self.drop_enabled = enable_drop(self.root, self.drop_videos)
            self.schedule_redraw()
        # Request a dark native caption where the Windows compositor supports it.
        import ctypes

        try:
            hwnd = ctypes.windll.user32.GetParent(w.winfo_id())
            dark = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), 20, ctypes.byref(dark), ctypes.sizeof(dark)
            )
        except (OSError, AttributeError):
            pass

    def build_stage(self, parent):
        shell = self.box(parent, STAGE)
        shell.grid(row=0, column=0, sticky="nsew")
        shell.configure(width=350, height=150)
        shell.grid_propagate(False)
        shell.columnconfigure(0, weight=1)
        shell.rowconfigure(1, weight=1)
        bar = tk.Frame(shell, bg=STAGE)
        bar.grid(row=0, column=0, sticky="ew", padx=15, pady=(9, 6))
        self.section(bar, "Source", "movie").pack(side="left")
        self.demo = self.button(bar, "Try sample", self.sample_video, "play", "Stage")
        self.demo.pack(side="right")
        self.clear = self.button(bar, "Remove", lambda: self.set_input_files([]), "remove", "Stage")
        self.clip_label = self.label(bar, "", SMALL, MUTED)
        self.clip_label.pack(side="left", fill="x", expand=True, padx=16)
        self.viewport = tk.Canvas(shell, width=1, height=1, bg=STAGE, highlightthickness=0)
        self.viewport.grid(row=1, column=0, sticky="nsew")
        self.viewport.bind("<Configure>", self.schedule_redraw)
        self.viewport.bind("<Button-1>", lambda e: self.pick_clips() if not self.selected else None)
        self.pick = self.button(shell, "Add videos", self.pick_clips, "add", "Accent")
        self.transport = tk.Frame(shell, bg=STAGE, height=40)
        self.transport.grid_propagate(False)
        self.transport.pack_propagate(False)
        self.compare = self.button(self.transport, "Preview 3 s", self.open_comparison, "play", "Soft")
        self.compare.pack(side="right", padx=(4, 12))
        self.metadata = self.label(self.transport, "", SMALL, MUTED)
        self.metadata.pack(side="left", padx=(14, 0), expand=True, fill="x")

    def build_inspector(self, side):
        side.columnconfigure(0, weight=1)
        side.rowconfigure(0, weight=1)
        inner = self.options = tk.Frame(side, bg=PANEL)
        inner.grid(row=0, column=0, sticky="nsew", padx=20, pady=18)
        inner.columnconfigure(0, weight=1)
        self.section(inner, "Render settings", "sliders").grid(row=0, column=0, sticky="w")
        self.device_label = self.label(inner, "", SMALL, MUTED)
        self.device_label.grid(row=0, column=0, sticky="e")
        model_row = tk.Frame(inner, bg=PANEL)
        model_row.grid(row=1, column=0, sticky="sew")
        self.label(model_row, "AI model", STRONG).pack(side="left")
        self.anti_warp = tk.BooleanVar(inner, True)
        # Keep the user's preference when a different model or rate temporarily
        # disables the feature, but always draw the inactive switch as off.
        self.anti_warp_off = tk.BooleanVar(inner, False)
        self.anti_warp_toggle = ttk.Checkbutton(
            model_row, variable=self.anti_warp, style="Motion.Switch.TCheckbutton"
        )
        self.anti_warp_toggle.pack(side="right")
        self.set_anti_warp_available(False)
        self.inline_model = ttk.Combobox(
            inner, textvariable=self.model, width=1, height=14, state="readonly", font=FONT
        )
        self.inline_model.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self.inline_model.bind("<<ComboboxSelected>>", lambda e: self.control_state())
        self.label(inner, "Frame rate", STRONG).grid(row=3, column=0, sticky="sw", pady=(0, 4))
        self.rate_details_button = self.button(inner, "Rate details", self.preview_details, style="Quiet")
        self.rate_details_button.grid(row=3, column=0, sticky="se")
        self.segments = segments = ttk.Frame(inner, style="Segments.TFrame", padding=(1, 0))
        segments.grid(row=4, column=0, sticky="ew", pady=(3, 0))
        self.rate_buttons = []
        for n in range(5):
            segments.columnconfigure(n, weight=1, uniform="seg")
            control = ttk.Radiobutton(
                segments, variable=self.factor, style="Segment.TRadiobutton", cursor="hand2", takefocus=True
            )
            control.grid(row=0, column=n, sticky="nsew", padx=2, pady=3)
            self.rate_buttons.append(control)
        self.factorbox = ttk.Combobox(
            segments,
            textvariable=self.factor,
            width=1,
            state="readonly",
            style="More.TCombobox",
            font=("Segoe UI", -1),
        )
        self.factorbox.grid(row=0, column=5, sticky="nsew", padx=(0, 3), pady=3, ipadx=5)
        self.rate_keys = None
        rates = self.rates = tk.Frame(inner, bg=PANEL)
        rates.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        for idx in (0, 2):
            rates.columnconfigure(idx, weight=1, uniform="rate")
        self.label(rates, "Source FPS", SMALL, MUTED).grid(row=0, column=0, sticky="w")
        self.label(rates, "Output FPS", SMALL, MUTED).grid(row=0, column=2, sticky="w")
        self.rate_source = self.label(rates, "—", ("Segoe UI Semibold", -21))
        self.rate_output = self.label(rates, "—", ("Segoe UI Semibold", -21), ACCENT)
        self.rate_source.grid(row=1, column=0, sticky="w")
        self.rate_output.grid(row=1, column=2, sticky="w")
        self.label(rates, image=self.icon("arrow", MUTED, 20)).grid(
            row=0, column=1, rowspan=2, padx=(0, 29)
        )
        self.targetbox = ttk.Combobox(
            rates,
            textvariable=self.target,
            width=6,
            style="Small.TCombobox",
            values=("24", "30", "48", "50", "60", "90", "120", "144", "165", "240", "480"),
        )
        self.rule = _rule(inner)
        self.rule.grid(row=6, column=0, sticky="ew")
        self.label(inner, "Export format", STRONG).grid(row=7, column=0, sticky="sw")
        self.export_format = self.label(inner, "Auto", SMALL, MUTED)
        self.export_format.grid(row=7, column=0, sticky="se")
        quality = ttk.Combobox(
            inner,
            textvariable=self.preset,
            width=2,
            font=FONT,
            values=("Match source", "Compatible MP4", "RGB AVI", "Fast", "Balanced", "High", "Lossless RGB"),
            state="readonly",
        )
        quality.grid(row=8, column=0, sticky="ew", pady=(6, 0))
        quality.bind("<<ComboboxSelected>>", lambda e: self.control_state())
        self.toggles = tk.Frame(inner, bg=PANEL)
        self.toggles.grid(row=9, column=0, sticky="ew", pady=(8, 0))
        for caption, var in (("Keep audio", self.audio), ("Protect scene cuts", self.protect_cuts)):
            ttk.Checkbutton(
                self.toggles, text=caption, variable=var, style="Switch.TCheckbutton", cursor="hand2"
            ).pack(fill="x", pady=3)
        self.label(inner, "Output folder", STRONG).grid(row=10, column=0, sticky="sw")
        folder = tk.Frame(inner, bg=PANEL)
        folder.grid(row=11, column=0, sticky="ew", pady=(6, 0))
        folder.columnconfigure(0, weight=1)
        self.dest = self.button(folder, "", self.pick_output, style="Soft", width=1)
        self.dest.configure(image=self.icon("folder", MUTED, 17), compound="left")
        self.dest.grid(row=0, column=0, sticky="ew")
        self.open_folder = self.button(folder, "Open", self.open_output, style="Soft")
        self.open_folder.grid(row=0, column=1, sticky="ns", padx=(6, 0))
        self.go = self.button(inner, "Start render", self.submit, style="Accent", takefocus=True)
        self.go.grid(row=13, column=0, sticky="ew", ipady=2)
        self.rate_note = self.label(inner, "", ("Segoe UI", -12), MUTED, justify="left", wraplength=296)
        self.rate_note.grid(row=12, column=0, sticky="sw", pady=(5, 9))
        inner.bind("<Configure>", lambda e: self.rate_note.configure(wraplength=max(100, e.width - 2)))

    def set_anti_warp_available(self, available):
        self.anti_warp_toggle.configure(
            text="Adaptive anti-warp  " if available else "Anti-warp · 4.26 Vulkan 2×  ",
            variable=self.anti_warp if available else self.anti_warp_off,
            state="normal" if available else "disabled",
            cursor="hand2" if available else "",
        )

    def rate_controls(self, factors):
        selected = self.factor.get()
        common = list(factors[:3])
        extra = next((n for n in factors[3:] if n == 8), next(iter(factors[3:]), None))
        if selected != "FPS" and self.current_factor() in factors[3:]:
            extra = self.current_factor()
        labels = [f"{n}×" for n in common + ([extra] if extra else [])] + ["FPS"]
        if labels != self.rate_keys:
            self.rate_keys = labels
            for i, button in enumerate(self.rate_buttons):
                if i < len(labels):
                    button.configure(text=labels[i], value=labels[i])
                    button.grid()
                else:
                    button.grid_remove()
                self.segments.columnconfigure(i, weight=int(i < len(labels)))
        if selected == "FPS":
            self.rate_output.grid_remove()
            self.targetbox.grid(row=1, column=2, sticky="ew")
        else:
            self.targetbox.grid_remove()
            self.rate_output.grid()

    def build_queue(self, parent):
        queue = self.queue_panel = self.box(parent)
        queue.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        queue.configure(width=350)
        queue.grid_propagate(False)
        queue.columnconfigure(0, weight=1)
        queue.rowconfigure(1, weight=1)
        toolbar = self.queue_toolbar = tk.Frame(queue, bg=PANEL)
        toolbar.grid(row=0, column=0, sticky="ew", padx=14, pady=(9, 8))
        self.queue_title = self.section(toolbar, "Render queue", "queue")
        self.queue_title.pack(side="left")
        self.count = self.label(toolbar, "0", SMALL, MUTED)
        self.queue_empty = self.label(toolbar, "Your renders will appear here", SMALL, MUTED)
        self.queue_collapsed = None
        filters = self.queue_filter = ttk.Combobox(
            toolbar,
            textvariable=self.filter,
            state="readonly",
            width=11,
            style="Small.TCombobox",
            font=SMALL,
            values=("All jobs", "In progress", "Completed", "Failed", "Cancelled"),
        )
        filters.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.cancel_queue_button = self.button(toolbar, "Cancel queue", self.cancel_all, style="Quiet")
        self.cancel_button = self.button(toolbar, "Cancel selected", self.cancel_selected, style="Stop")
        self.result_button = self.button(toolbar, "Play latest", self.open_result, style="Soft", width=11)
        listing = self.listing = tk.Frame(queue, bg=PANEL)
        listing.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 9))
        self.tree = ttk.Treeview(
            listing,
            columns=("name", "stage", "source", "out"),
            show="headings",
            height=1,
            selectmode="browse",
        )
        self.scroll = ttk.Scrollbar(
            listing, orient="vertical", command=self.tree.yview, style="Queue.Vertical.TScrollbar"
        )
        self.tree.configure(yscrollcommand=self.scroll.set)
        for col, caption, width in (
            ("name", "Video", 130),
            ("stage", "Status", 144),
            ("source", "Source FPS", 90),
            ("out", "Output FPS", 90),
        ):
            anchor = "w" if col in ("name", "stage") else "center"
            self.tree.heading(col, text=caption, anchor=anchor)
            self.tree.column(col, width=width, minwidth=70, stretch=col == "name", anchor=anchor)
        self.tree.bind("<<TreeviewSelect>>", self.tree_selection)
        self.tree.bind("<Double-1>", lambda e: self.open_result())
        self.tree.bind("<Return>", lambda e: self.open_result())
        for key, color in (("done", GOOD), ("failed", BAD), ("cancelled", MUTED)):
            self.tree.tag_configure(key, foreground=color)
        self.filter_empty = self.label(
            listing, "   No renders match this filter", SMALL, MUTED,
            image=self.icon("stack", "#77808e", 23), compound="left"
        )
        self.monitor = mon = self.box(parent)
        mon.columnconfigure(0, weight=1)
        title = tk.Frame(mon, bg=PANEL)
        title.grid(row=0, column=0, sticky="ew", padx=14, pady=(7, 3))
        self.phase = self.label(title, "", STRONG, ACCENT)
        self.phase.pack(side="left")
        self.progress_label = self.label(title, "", SMALL, MUTED)
        self.progress_label.pack(side="left", padx=9)
        self.cancel_active_button = self.button(
            title, "Cancel active", self.cancel_active, style="Stop", takefocus=True
        )
        self.cancel_active_button.pack(side="right")
        self.cancel_import_button = self.button(title, "Cancel file import", self.cancel_import)
        self.progress = ttk.Progressbar(mon, maximum=100, style="Render.Horizontal.TProgressbar")
        self.progress.grid(row=1, column=0, sticky="ew", padx=14, pady=3)
        stats = tk.Frame(mon, bg=PANEL)
        stats.grid(row=2, column=0, sticky="ew", padx=14, pady=(2, 0))
        self.speed_head = self.label(stats, "Processing FPS", SMALL, MUTED)
        self.speed_head.grid(row=0, column=0, sticky="w")
        self.speed = self.label(stats, "—", MONO, ACCENT)
        self.speed.grid(row=1, column=0, sticky="w")
        self.small_stats = {}
        for col, name in enumerate(("Source FPS", "Output FPS", "Elapsed", "RIFE ETA"), 1):
            self.label(stats, name, SMALL, MUTED).grid(row=0, column=col, sticky="w", padx=(13, 0))
            value = self.label(stats, "—", MONO)
            value.grid(row=1, column=col, sticky="w", padx=(13, 0))
            self.small_stats[name] = value
        self.canvas = tk.Canvas(stats, width=1, height=35, bg=PANEL, highlightthickness=0)
        self.canvas.grid(row=0, column=5, rowspan=2, sticky="nsew", padx=(8, 0))
        stats.columnconfigure(5, weight=1)
        self.canvas.bind("<Configure>", lambda e: self.paint_chart())
        self.message = self.label(mon, "", SMALL, MUTED, justify="left")
        self.message.grid(row=3, column=0, sticky="ew", padx=14, pady=(3, 7))
        mon.bind("<Configure>", lambda e: self.message.configure(wraplength=max(200, e.width - 36)))

    def queue_layout(self, collapsed):
        if self.queue_collapsed == collapsed:
            return
        self.queue_collapsed = collapsed
        if collapsed:
            self.count.pack_forget()
            self.queue_filter.pack_forget()
            self.listing.grid_remove()
            self.queue_toolbar.grid_configure(rowspan=2, pady=0)
            self.queue_empty.pack(side="right")
        else:
            self.queue_empty.pack_forget()
            self.queue_toolbar.grid_configure(rowspan=1, pady=(9, 8))
            self.count.pack(side="left", padx=8)
            self.queue_filter.pack(side="right")
            self.listing.grid()
        self.queue_panel.configure(height=52 if collapsed else self.queue_height)

    def resize_view(self, event=None):
        if event and event.widget != self.root:
            return
        w, h = (event.width, event.height) if event else (1200, 780)
        tight, narrow = h < 720, w < 980
        self.header.configure(height=52 if tight else 66)
        self.body.pack_configure(padx=12 if narrow else 18)
        self.inspector.configure(width=298 if narrow else 346)
        self.inspector.grid_configure(padx=(10 if narrow else 14, 0))
        self.options.grid_configure(padx=14 if narrow else 20, pady=6 if tight else 17)
        for index in (1, 3, 6, 7, 10, 12):
            self.options.rowconfigure(index, weight=2 if index == 12 else 1)
        if self.compact != tight:
            self.compact = tight
            self.rule.grid_configure(pady=2 if tight else 10)
            self.rates.grid_configure(pady=(3 if tight else 10, 0))
            self.rate_note.grid_configure(pady=(3, 4) if tight else (5, 9))
            self.toggles.grid_configure(pady=(3 if tight else 8, 0))
            for toggle, side in zip(self.toggles.winfo_children(), ("left", "right")):
                toggle.pack_configure(side=side if tight else "top", fill="none" if tight else "x",
                                      ipadx=2 if tight else 0, pady=0 if tight else 3)
        self.queue_title.configure(text="  Queue" if narrow else "  Render queue")
        self.queue_height = 124 if tight else min(255, round(h * 0.235))
        if self.queue_collapsed is None:
            self.queue_layout(True)
        elif not self.queue_collapsed:
            self.queue_panel.configure(height=self.queue_height)
        self.queue_margin = (8 if tight else 12, 0)
        if self.queue_panel.winfo_manager():
            self.queue_panel.grid_configure(pady=self.queue_margin)
        self.tree.column("stage", width=124 if narrow else 154)
        self.tree.column("source", width=80 if narrow else 100)
        self.tree.column("out", width=82 if narrow else 100)

    def schedule_redraw(self, event=None):
        if self.stage_redraw:
            self.root.after_cancel(self.stage_redraw)
        self.stage_redraw = self.root.after(35, self.draw_stage)

    def sync_stage(self):
        active = bool(self.selected)
        if active == self.showing_media:
            return
        self.showing_media = active
        if active:
            self.demo.pack_forget()
            self.clear.pack(side="right", before=self.clip_label)
            self.transport.grid(row=2, column=0, sticky="ew")
            self.viewport.configure(cursor="", bg="#090a0d")
        else:
            self.transport.grid_remove()
            self.clear.pack_forget()
            self.demo.pack(side="right", before=self.clip_label)
            self.viewport.configure(cursor="hand2", bg=STAGE)
            self.clip_label.configure(text="")
        self.schedule_redraw()

    def draw_stage(self):
        self.stage_redraw = None
        c = self.viewport
        w, h = c.winfo_width(), c.winfo_height()
        if min(w, h) < 5:
            return
        if not self.live_frame or self.live_items is None:
            c.delete("all")
            self.live_items = self.displayed_live_image = None
        if self.selected:
            self.pick.configure(
                text="  Change videos", style="Soft.TButton", image=self.icon("add", TEXT, 16)
            )
            self.pick.lift()
            self.pick.place(in_=self.transport, anchor="w", x=12, y=0, relx=0, rely=0.5)
            self.metadata.pack_configure(padx=(158, 4))
        if self.live_frame:
            image, name, index, total = self.live_frame
            if not self.selected:
                self.pick.place_forget()
            label = f"●  LIVE    {index:,} / {total:,}" + ("    " + name[:25] if w > 410 else "")
            if self.live_items is None:
                picture = c.create_image(w // 2, h // 2, image=image)
                bg = c.create_line(0, 23, 1, 23, capstyle="round", fill="#101316")
                badge = c.create_text(22, 23, text=label, anchor="w", font=SMALL, fill=ACCENT)
                self.live_items = picture, bg, badge
            else:
                picture, bg, badge = self.live_items
                c.itemconfigure(picture, image=image)
                c.coords(picture, w // 2, h // 2)
                c.itemconfigure(badge, text=label)
            # Tk deletes a PhotoImage as soon as its last Python reference
            # goes away. Keep the displayed frame through the redraw delay
            # and release it only after the canvas has the replacement.
            self.displayed_live_image = image
            x1, y1, x2, y2 = c.bbox(badge)
            c.coords(bg, x1-2, 23, x2+2, 23)
            c.itemconfigure(bg, width=y2-y1+10)
            return
        if self.selected:
            self.request_poster()
            if self.poster:
                skip = max(1, math.ceil(max(self.poster.width() / w, self.poster.height() / h)))
                self.poster_view = self.poster if skip == 1 else self.poster.subsample(skip)
                c.create_image(w // 2, h // 2, image=self.poster_view)
            else:
                c.create_text(
                    w / 2,
                    h / 2,
                    fill=MUTED,
                    font=FONT,
                    text="Reading video…" if self.preview_pending else
                         "Loading preview…" if self.poster_pending else "No preview available",
                )
            return
        # An original, static set of motion trails. Keep the area behind the
        # text clear and never animate the idle view during an export.
        cx, cy = w / 2, h * 0.47
        if h > 190:
            for side in (0, 1):
                span = min(w * 0.38, (w - 238) * 0.5)
                for i in range(25):
                    t = i / 24
                    points = []
                    for j in range(41):
                        u = j / 40
                        x = u * span
                        wave = math.sin((u * 0.95 - 0.26 + t * 0.3) * math.pi * 1.65)
                        y = h * (0.53 + 0.195 * wave + 0.43 * (t - 0.5) + 0.12 * u * u)
                        points.extend((w - x, h - y) if side else (x, y))
                    for k in range(0, 40, 4):
                        v = (0.17 + 0.83 * (1 - t) ** 1.45) * (1 - k / 37) ** 1.18
                        color = "#%02x%02x%02x" % (int(16 + 87 * v), int(19 + 136 * v), int(22 + 51 * v))
                        c.create_line(*points[k * 2 : k * 2 + 10], fill=color, width=1)
        if h > 255:
            for offset, color in ((-10, "#435432"), (-5, "#789b4e"), (0, ACCENT)):
                x, y = cx + offset, cy - 71 + offset
                c.create_rectangle(x - 21, y - 15, x + 21, y + 15, outline=color, width=2, fill=STAGE)
            c.create_polygon(cx - 4, cy - 79, cx + 8, cy - 71, cx - 4, cy - 63, fill=ACCENT)
        if h > 150:
            c.create_text(
                cx,
                cy - 16,
                text="Drop your videos here" if self.drop_enabled else "Choose your videos",
                font=("Segoe UI Semibold", -24 if w > 560 else -21),
                fill=TEXT,
            )
            c.create_text(cx, cy + 15, text="MP4, MOV, MKV, WebM and more", font=FONT, fill=MUTED)
        self.pick.configure(text="  Add videos", style="Accent.TButton", image=self.icon("add", INK, 17))
        self.pick.lift()
        self.pick.place(in_=c, anchor="center", x=0, rely=0, relx=0.5, y=int(cy + 61 if h > 150 else h / 2))
        if h > 320:
            c.create_text(cx, cy + 106, text="or press Ctrl + O", font=SMALL, fill="#858d9b")

    def queue_view(self, jobs, visible, working, can_open, can_cancel, *, can_stop_queue=True):
        # With one job the monitor already shows the name, rate, progress and
        # cancel action. Give that area to the preview until there is a queue.
        single = working and len(jobs) == 1 and not can_stop_queue and self.filter.get() == "All jobs"
        if single and self.queue_panel.winfo_manager():
            self.queue_panel.grid_remove()
        elif not single and not self.queue_panel.winfo_manager():
            self.queue_panel.grid(pady=self.queue_margin)
        # A filter with no matches must still be accessible to change it back.
        self.queue_layout(not jobs and not working)
        self.count.configure(text=str(len(jobs)))
        if visible:
            self.filter_empty.place_forget()
            if not self.tree.winfo_manager():
                self.scroll.pack(side="right", fill="y")
                self.tree.pack(side="left", fill="both", expand=True)
        else:
            self.scroll.pack_forget()
            self.tree.pack_forget()
            if jobs:
                self.filter_empty.place(relx=0.5, rely=0.45, anchor="center")
            else:
                self.filter_empty.place_forget()
        if self.monitor_visible != bool(working):
            self.monitor_visible = bool(working)
            if working:
                self.monitor.grid(row=1, column=0, sticky="ew", pady=(9, 0))
            else:
                self.monitor.grid_remove()
        for widget, show in (
            (self.cancel_queue_button, working and can_stop_queue),
            (self.cancel_button, can_cancel),
            (self.result_button, can_open and not can_cancel),
        ):
            if show and not widget.winfo_manager():
                widget.pack(side="right", padx=(0, 6))
            elif not show and widget.winfo_manager():
                widget.pack_forget()
        if working:
            status = "Rendering"
        elif self.preview_pending:
            status = "Reading video…"
        elif self.selected and self.go.instate(["disabled"]):
            status = "Check render settings" if not self.comparison else "Preview open"
        elif jobs:
            status = self.message.cget("text").splitlines()[0]
        else:
            status = "Ready" if self.selected else "Ready to import"
        self.status_text.configure(text=self.notice.get() or status)
