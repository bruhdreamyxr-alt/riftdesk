"""Native studio theme, vector icons and Windows file drops. Only Tk is required."""

from __future__ import annotations

from functools import lru_cache
from contextlib import suppress
import json
import re
import sys
import tempfile
import math
import os
from pathlib import Path
import struct
import tkinter as tk
from tkinter import ttk, colorchooser
import zlib

BG, PANEL, CARD, BORDER = "#101114", "#181a1f", "#22252c", "#30343d"
TEXT, MUTED, ACCENT, INK = "#f4f5f7", "#a2a8b5", "#b9f36a", "#11190b"
LIVE, FOCUS = "#b9f36a", "#b9f36a"
GOOD, WARN, BAD = ACCENT, "#ffcb7b", "#ff928f"
CONTROL_EDGE, STAGE = "#3a3e48", "#101316"
_PALETTE_KEYS = ("BG", "PANEL", "CARD", "BORDER", "TEXT", "MUTED", "ACCENT", "INK",
                 "LIVE", "FOCUS", "GOOD", "WARN", "BAD", "CONTROL_EDGE", "STAGE")
_DEFAULT_PALETTE = {key: globals()[key] for key in _PALETTE_KEYS}
_THEMES = {
    "Obsidian": ("#101114", "#181a1f", "#22252c", "#30343d", "#f4f5f7", "#a2a8b5", "#3a3e48", "#101316"),
    "Midnight": ("#091321", "#14273d", "#203751", "#304963", "#eaf3ff", "#b0c4da", "#4b6886", "#0a1829"),
    "Paper": ("#f1f2f5", "#ffffff", "#e9edf2", "#cbd3dd", "#171f2d", "#4f606e", "#a2acb9", "#e1e5eb"),
}
_ACCENTS = {"Lime": "#b9f36a", "Sky": "#72bbff", "Violet": "#b8a1ff", "Rose": "#ff97ba",
            "Amber": "#f9bd65", "Teal": "#5fd7bb"}
_APPEARANCE_DEFAULT = {"theme": "Obsidian", "accent": _ACCENTS["Lime"]}


def appearance_path():
    return Path(os.environ.get("RIFTDESK_PREFERENCES_FILE") or
                (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RiftDesk" / "appearance.json"))


def presence_preference_path():
    # Keep consent independent of appearance: a theme reset must not change
    # Discord sharing and an appearance save must never enable it.
    return appearance_path().with_name("discord-presence-preference.json")


def read_presence_preference(path=None):
    try:
        data=json.loads((path or presence_preference_path()).read_text(encoding="utf-8"))
        return isinstance(data,dict) and data.get("enabled") is True
    except (OSError, ValueError, UnicodeError):
        return False


def save_presence_preference(enabled,path=None):
    path=path or presence_preference_path()
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",prefix=".presence-",dir=path.parent,
                                         delete=False,encoding="utf-8") as out:
            tmp=Path(out.name)
            json.dump({"enabled":enabled is True},out)
        os.replace(tmp,path)
    except OSError:
        if enabled is not True:
            # An absent consent file is definitively off; if an atomic
            # replacement fails, removing only this opt-in file is fail-safe.
            path.unlink(missing_ok=True)
        else:
            raise
    finally:
        if tmp:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)


def normalize_appearance(value):
    if not isinstance(value, dict):
        return dict(_APPEARANCE_DEFAULT)
    theme, accent = value.get("theme"), value.get("accent")
    return {"theme": theme if isinstance(theme, str) and theme in _THEMES else _APPEARANCE_DEFAULT["theme"],
            "accent": accent.lower() if isinstance(accent, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", accent)
            else _APPEARANCE_DEFAULT["accent"]}


def read_appearance(path=None):
    try:
        return normalize_appearance(json.loads((path or appearance_path()).read_text(encoding="utf-8")))
    except (OSError, ValueError, UnicodeError):
        return dict(_APPEARANCE_DEFAULT)


def save_appearance(value, path=None):
    path = path or appearance_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", prefix=".appearance-", dir=path.parent,
                                         delete=False, encoding="utf-8") as out:
            tmp = Path(out.name)
            json.dump(normalize_appearance(value), out)
        os.replace(tmp, path)
    finally:
        if tmp:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)


def _luminance(color):
    rgb = [c / 255 for c in bytes.fromhex(color[1:])]
    rgb = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in rgb]
    return sum(a * b for a, b in zip(rgb, (.2126, .7152, .0722)))


def _contrast(a, b):
    x, y = sorted((_luminance(a), _luminance(b)))
    return (y + .05) / (x + .05)


def palette_for(value):
    value = normalize_appearance(value)
    bg, panel, card, border, text, muted, edge, stage = _THEMES[value["theme"]]
    accent = value["accent"]
    # Keep user-selected hue, but adjust text/control accent for legibility.
    if _contrast(accent, panel) < 4.5 or _contrast(accent, card) < 4.5:
        for i in range(1, 21):
            candidate = _blend(accent, text, i / 20)
            if min(_contrast(candidate, panel), _contrast(candidate, card)) >= 4.5:
                accent = candidate
                break
    ink = max(("#111318", "#ffffff"), key=lambda color: _contrast(accent, color))
    light = value["theme"] == "Paper"
    return dict(zip(_PALETTE_KEYS, (bg, panel, card, border, text, muted, accent, ink,
                accent, accent, accent, "#8d4800" if light else "#ffcb7b",
                "#aa2338" if light else "#ff928f", edge, stage)))


def set_palette(value):
    new = palette_for(value)
    globals().update(new)
    # Desktop imports palette names for its status/monitor drawing. Update only
    # modules that imported Studio, keeping a single palette across all views.
    for module in tuple(sys.modules.values()):
        if module is not None and getattr(module, "__dict__", {}).get("Studio") is globals().get("Studio"):
            for key, color in new.items():
                if key in module.__dict__:
                    module.__dict__[key] = color
    return new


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


def _toggle(root, on, focused=False):
    def sample(x, y):
        dot = 6.5 - math.hypot(x - (23 if on else 9), y - 9)
        track = 9.5 - math.hypot(max(0, abs(x - 16) - 7), y - 9)
        color = _blend(ACCENT if on else "#505664", INK if on else TEXT, dot)
        if focused:
            color = _blend(color, "#d8e3f0" if on else "#b9c7dc", max(0.0, min(1.0, 1.8-track)))
        return color, track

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
    "presence": [(3,5,21,5,21,17,10,17,5,21,5,17,3,17,3,5),
                 (7,11,8,11),(12,11,13,11),(17,11,18,11)],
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
    # Re-use the same themed sprites when switching back to a previous palette.
    import hashlib
    theme_name = "RiftDesk" + hashlib.sha256("".join(globals()[k] for k in _PALETTE_KEYS).encode()).hexdigest()[:12]
    cache = getattr(root, "studio_theme_cache", None)
    if cache is None:
        cache = root.studio_theme_cache = {}
    old_icons = getattr(root, "studio_icon_lookup", {})
    if theme_name not in s.theme_names():
        s.theme_create(theme_name, parent="clam")
    s.theme_use(theme_name)
    root.studio_icon_lookup = old_icons
    if theme_name not in cache:
        @lru_cache(maxsize=128)
        def icons(name, color, size):
            img = _icon(root, name, color, size)
            old_icons[str(img)] = (name, color, size)
            return img
        cache[theme_name] = ([], icons)
    images, icons = cache[theme_name]
    root.studio_tiles = images
    root.studio_icons = lambda name, color=None, size=18: icons(name, color or MUTED, size)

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

    s.configure("Workspace.TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 3))
    s.configure("Workspace.TNotebook.Tab", background=BG, foreground=MUTED, font=STRONG,
                padding=(20, 9), borderwidth=0, focuscolor=FOCUS)
    s.map("Workspace.TNotebook.Tab", background=[("selected", PANEL), ("active", CARD)],
          foreground=[("selected", ACCENT), ("active", TEXT)])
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
        ("", CARD, _blend(CARD, TEXT, .10), TEXT, CONTROL_EDGE, (13, 8), CARD),
        ("Accent.", ACCENT, _blend(ACCENT, INK, .13), INK, None, (16, 10), _blend(CARD, ACCENT, .22)),
        ("Primary.", ACCENT, _blend(ACCENT, INK, .13), INK, None, (16, 10), _blend(CARD, ACCENT, .22)),
        ("Stop.", _blend(PANEL, BAD, .16), _blend(PANEL, BAD, .28), BAD, None, (10, 6), CARD),
        ("Soft.", CARD, _blend(CARD, TEXT, .1), TEXT, None, (11, 6), PANEL),
        ("Quiet.", PANEL, _blend(PANEL, TEXT, .08), MUTED, None, (8, 5), PANEL),
        ("Header.", PANEL, _blend(PANEL, TEXT, .1), TEXT, BORDER, (12, 7), BG),
        ("Nav.", PANEL, _blend(PANEL, TEXT, .08), MUTED, None, (6, 7), PANEL),
        ("NavActive.", _blend(PANEL, ACCENT, .14), _blend(PANEL, ACCENT, .20), ACCENT,
         _blend(PANEL, ACCENT, .32), (6, 7), PANEL),
        ("Stage.", STAGE, _blend(STAGE, TEXT, .09), TEXT, None, (10, 6), STAGE),
        ("StageSoft.", CARD, _blend(CARD, TEXT, .10), TEXT, None, (10, 6), STAGE),
        ("Mini.", CARD, _blend(CARD, TEXT, .11), TEXT, None, (8, 5), CARD),
    ):
        style = variant + "TButton"
        element = "Studio" + style + ".surface"
        base = {"Header.": BG, "Stage.": STAGE, "StageSoft.": STAGE}.get(variant, PANEL)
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
                ("disabled", MUTED),
                ("active", INK if bg == ACCENT else BAD if fg == BAD else TEXT),
            ],
        )
    s.map("Nav.TButton", foreground=[("active", TEXT), ("disabled", MUTED)])
    s.map("NavActive.TButton", foreground=[("active", ACCENT), ("disabled", MUTED)])
    surface("Studio.segment", CARD, _blend(CARD, TEXT, .1), selected=_blend(CARD, ACCENT, .23), base=CARD)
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
        off, on, off_focus, on_focus = (_toggle(root, False), _toggle(root, True),
                                         _toggle(root, False, True), _toggle(root, True, True))
        images.extend([off, on, off_focus, on_focus])
        s.element_create("Studio.switch", "image", off, ("disabled", off),
                         ("selected", "focus", on_focus), ("focus", off_focus), ("selected", on))
    s.layout(
        "Switch.TCheckbutton",
        [
            (
                "Checkbutton.padding",
                {
                    "sticky": "nswe",
                    "children": [
                        ("Studio.switch", {"side": "right", "sticky": "e"}),
                        ("Checkbutton.label", {"sticky": "nswe"}),
                    ],
                },
            )
        ],
    )
    s.configure("Switch.TCheckbutton", padding=(0, 3), font=FONT, background=PANEL, foreground=TEXT)
    s.map("Switch.TCheckbutton", foreground=[("disabled", MUTED)])
    s.configure("Motion.Switch.TCheckbutton", padding=(0, 1), font=SMALL)
    s.map("Motion.Switch.TCheckbutton", foreground=[("disabled", MUTED)])
    s.configure("TCheckbutton", background=PANEL, foreground=TEXT, indicatorcolor=BG, focuscolor=FOCUS)
    s.map("TCheckbutton", background=[("active", PANEL)], indicatorcolor=[("selected", ACCENT)])
    if "Studio.field" not in s.element_names():
        s.element_create(
            "Studio.field", "image", tile(PANEL, CARD, CONTROL_EDGE),
            ("focus", tile(PANEL, CARD, FOCUS)), ("active", tile(PANEL, CARD, _blend(CONTROL_EDGE, TEXT, .35))),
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
        ("selectBackground", _blend(CARD, ACCENT, .19)),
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
        background=[("selected", _blend(PANEL, ACCENT, .18))],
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


class WorkspaceNav(tk.Frame):
    """RiftDesk navigation; no platform notebook border, tab chrome or fake tabs."""
    _info = {
        "Interpolation": ("movie", "Interpolate", "01  /  MOTION", "Choose a source and shape its motion."),
        "Render queue": ("queue", "Render queue", "02  /  JOBS", "Track, manage and open finished renders."),
        "Encoding": ("sliders", "Encoding", "03  /  EXPORT", "Set the format, audio and export destination."),
        "Settings": ("setup", "Settings", "04  /  WORKSPACE", "Make RiftDesk yours and manage its tools."),
        "Diagnostics": ("cpu", "Diagnostics", "05  /  HEALTH", "Review local tools, graphics and recent activity."),
    }

    def __init__(self, master, owner):
        super().__init__(master, bg=BG, highlightthickness=0, bd=0)
        self.owner = owner
        self.active = None
        self.pages, self.buttons, self.names = {}, {}, {}
        self.nav_rows, self.nav_markers = {}, {}
        self.narrow = None
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        # The plain fixed-size slot owns sizing; themed content cannot
        # renegotiate the workspace width when badge text or theme changes.
        self.rail_slot = tk.Frame(self,bg=BG,width=176,height=269)
        self.rail_slot.pack_propagate(False)
        self.rail_slot.grid_propagate(False)
        self.rail = owner.box(self.rail_slot)
        self.rail.pack(fill="both",expand=True)
        self.rail.grid_propagate(False)
        self.rail.columnconfigure(0, weight=1)
        self.rail_brand = tk.Frame(self.rail, bg=PANEL)
        self.rail_logo = tk.Canvas(self.rail_brand, width=30, height=29, bg=PANEL, highlightthickness=0)
        for x in (0,11):
            self.rail_logo.create_polygon(x,5,x+7,5,x+15,14,x+7,24,x,24,x+8,14,
                                          fill=ACCENT, outline="")
        self.rail_logo.pack(side="left")
        self.rail_wordmark = tk.Label(self.rail_brand, text="RiftDesk", bg=PANEL, fg=TEXT,
                                       anchor="w", font=("Segoe UI Semibold",-21))
        self.rail_wordmark.pack(side="left", padx=(5,0))
        self.content = tk.Frame(self, bg=BG)
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.stack = tk.Frame(self.content, bg=BG)
        self.stack.grid(row=0, column=0, sticky="nsew")
        self.stack.columnconfigure(0, weight=1)
        self.stack.rowconfigure(0, weight=1)

    def add(self, page, text):
        name = text
        self.pages[str(page)] = page
        self.names[str(page)] = name
        icon, label, _code, _desc = self._info[name]
        row = self.nav_rows[name] = tk.Frame(self.rail, bg=PANEL)
        marker = self.nav_markers[name] = tk.Frame(row, width=3, height=24, bg=PANEL)
        marker.grid(row=0, column=0, sticky="w", padx=(0,3))
        row.columnconfigure(1,weight=1)
        row.rowconfigure(0,weight=1)
        row.grid_propagate(False)
        row.configure(width=148,height=34)
        btn = ttk.Button(row, style="Nav.TButton", width=1, takefocus=True, compound="left", cursor="hand2",
                         command=lambda pg=page: self.select(pg))
        btn.grid(row=0, column=1, sticky="ew")
        self.buttons[name] = btn
        btn.bind("<Enter>", lambda _, t=name: self.paint_button(t, True))
        btn.bind("<Leave>", lambda _, t=name: self.paint_button(t))
        btn.bind("<Return>", lambda _: (btn.invoke(), "break")[1])
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_remove()
        if self.active is None:
            self.select(page)
        self.paint_button(name)

    def select(self, page=None):
        if page is None:
            return self.active
        key = str(page)
        if key not in self.pages:
            raise tk.TclError("Unknown workspace")
        if self.active != key:
            if self.active:
                self.pages[self.active].grid_remove()
            self.active = key
            self.pages[key].grid()
            self.update_colors()
            self.event_generate("<<WorkspaceChanged>>", when="tail")
        return key

    def tab(self, page, **kwargs):
        # Queue badge updates don't rebuild any widget or steal keyboard focus.
        name = self.names[str(page)]
        label = kwargs.get("text", name)
        b = self.buttons[name]
        base = self._info[name][1]
        badge = label[len(name):] if label.startswith(name) else ""
        b._display = base + badge
        self.paint_button(name)

    def cycle(self, direction=1):
        keys = list(self.pages)
        self.select(keys[(keys.index(self.active)+direction) % len(keys)])
        return "break"

    def paint_button(self, name, hover=False):
        b = self.buttons[name]
        selected = bool(self.active and self.names[self.active] == name)
        text = ACCENT if selected else TEXT if hover else MUTED
        display = getattr(b, "_display", self._info[name][1])
        icon = self.owner.icon(self._info[name][0], text, 18)
        b.configure(text="  " + display, image=icon,
                    style="NavActive.TButton" if selected else "Nav.TButton")
        b._nav_image = icon
        self.nav_markers[name].configure(bg=ACCENT if selected else PANEL)

    def update_colors(self):
        self.configure(bg=BG)
        self.rail_slot.configure(bg=BG)
        self.content.configure(bg=BG)
        self.stack.configure(bg=BG)
        self.rail_brand.configure(bg=PANEL)
        self.rail_logo.configure(bg=PANEL)
        for item in self.rail_logo.find_all():
            self.rail_logo.itemconfigure(item,fill=ACCENT)
        self.rail_wordmark.configure(bg=PANEL,fg=TEXT)
        style = ttk.Style(self)
        for name in ("Nav.TButton","NavActive.TButton"):
            style.configure(name, anchor="center" if self.narrow else "w", font=("Segoe UI Semibold",-13))
        for name in self.buttons:
            self.nav_rows[name].configure(bg=PANEL)
            self.paint_button(name)

    def reflow(self, narrow, compact):
        if self.narrow != narrow:
            self.narrow = narrow
            self.rail_slot.grid_forget()
            self.content.grid_forget()
            self.rail_brand.grid_forget()
            for row in self.nav_rows.values():
                row.grid_forget()
            for i in range(7):
                self.rail.columnconfigure(i, weight=0, uniform="")
                self.rail.rowconfigure(i, weight=0)
            self.rowconfigure(0, weight=0 if narrow else 1)
            self.rowconfigure(1, weight=1 if narrow else 0)
            self.columnconfigure(0, weight=1 if narrow else 0)
            self.columnconfigure(1, weight=0 if narrow else 1)
            if narrow:
                self.rail_slot.configure(height=46)
                self.rail_slot.grid(row=0,column=0,sticky="ew",pady=(0,8))
                for i,(name,row) in enumerate(self.nav_rows.items()):
                    self.nav_markers[name].grid_remove()
                    row.configure(width=1,height=34)
                    self.rail.columnconfigure(i,weight=1,uniform="navigation")
                    row.grid(row=0,column=i,sticky="nsew",padx=(6 if i==0 else 2,6 if i==len(self.nav_rows)-1 else 2),pady=5)
                self.rail.rowconfigure(0,weight=1)
                self.content.grid(row=1,column=0,sticky="nsew")
            else:
                self.rail_slot.configure(width=176,height=269)
                self.rail_slot.grid(row=0,column=0,sticky="new",padx=(0,16))
                self.rail.columnconfigure(0,weight=1)
                self.rail_brand.grid(row=0,column=0,sticky="ew",padx=12,pady=(12,9))
                for i,(name,row) in enumerate(self.nav_rows.items(),1):
                    self.nav_markers[name].grid()
                    row.configure(width=148,height=34)
                    row.grid(row=i,column=0,sticky="ew",padx=(7,8),pady=3)
                self.content.grid(row=0,column=1,sticky="nsew")
            self.update_colors()


class Studio:
    """Window layout and view state. Desktop owns rendering, media and job controls."""

    def label(self, parent, text="", font=FONT, tone=None, **kwargs):
        return tk.Label(
            parent,
            text=text,
            font=font,
            fg=TEXT if tone is None else tone,
            bg=(ttk.Style(parent).lookup(parent.cget("style"), "background")
                if isinstance(parent, ttk.Frame) else parent.cget("bg")),
            anchor="w",
            padx=0,
            pady=0,
            **kwargs,
        )

    def box(self, parent, bg=None):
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
        self.appearance = read_appearance() if isinstance(root, tk.Tk) else dict(_APPEARANCE_DEFAULT)
        set_palette(self.appearance)
        root.configure(bg=BG)
        install_theme(root)
        self.icon = root.studio_icons
        self.poster = self.poster_view = None
        self.live_items = self.displayed_live_image = None
        self.stage_redraw = None
        self._fit_job = None
        self.drop_enabled = False
        self.compact = None
        self.monitor_visible = False
        self.showing_media = None
        head = self.header = tk.Frame(root, bg=BG, height=66)
        head.pack(fill="x", padx=21)
        head.pack_propagate(False)
        logo = self.logo = tk.Canvas(head, width=38, height=36, bg=BG, highlightthickness=0)
        for x in (0, 14):
            logo.create_polygon(
                x, 6, x + 9, 6, x + 18, 18, x + 9, 30, x, 30, x + 9, 18, fill=ACCENT, outline=""
            )
        logo.pack(side="left")
        self.label(head, "RiftDesk", ("Segoe UI Semibold", -24)).pack(side="left", padx=(4, 12))
        # Dependency readiness is reported contextually. Keep this unmounted
        # label for existing refresh hooks rather than a permanent status badge.
        self.ready_label = self.label(head, "", SMALL, GOOD)


        footer = tk.Frame(root, bg=BG, height=34)
        footer.pack(side="bottom", fill="x", padx=20)
        footer.pack_propagate(False)
        self.resources = self.label(footer, "", ("Segoe UI", -12), MUTED)
        self.resources.pack(side="right")
        self.status_text = self.label(footer, "", ("Segoe UI", -12), MUTED)
        self.status_text.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.workspace = WorkspaceNav(root, self)
        self.workspace.pack(fill="both", expand=True, padx=18)
        self.tabs = {}
        for title in ("Interpolation", "Render queue", "Encoding", "Settings", "Diagnostics"):
            page = tk.Frame(self.workspace.stack, bg=BG, highlightthickness=0, bd=0)
            self.workspace.add(page, text=title)
            self.tabs[title] = page
        self.workspace.bind("<<WorkspaceChanged>>", lambda _e: self.workspace_changed())
        self.body = body = self.tabs["Interpolation"]
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.inspector = self.box(body)
        self.inspector.grid(row=0, column=0, sticky="new", padx=(0, 14))
        body.bind("<Configure>", lambda e: self.fit_inspector(), add="+")
        self.inspector.grid_propagate(False)
        self.inspector.configure(width=330, height=370)
        self.preview_area = tk.Frame(body, bg=BG)
        self.preview_area.grid(row=0, column=1, sticky="nsew")
        self.preview_area.columnconfigure(0, weight=1)
        self.preview_area.rowconfigure(0, weight=1)
        self.build_stage(self.preview_area)
        self.build_inspector(self.inspector)
        self.build_output_dashboard(self.preview_area)
        queue_page = self.tabs["Render queue"]
        queue_page.columnconfigure(0, weight=1)
        queue_page.rowconfigure(1, weight=1)
        self.build_queue(queue_page)
        self.build_encoding(self.tabs["Encoding"])
        self.build_preferences(self.tabs["Settings"])
        self.build_diagnostics(self.tabs["Diagnostics"])
        # Visible shortcuts show which workspace is active (Ctrl+Tab cycles).
        if isinstance(root, tk.Tk):
            for index, title in enumerate(self.tabs, 1):
                root.bind(f"<Alt-Key-{index}>", lambda _e, name=title: self.show_workspace(name), add="+")
            root.bind("<Control-Tab>", lambda _e: self.workspace.cycle(1), add="+")
            root.bind("<Control-Shift-Tab>", lambda _e: self.workspace.cycle(-1), add="+")
        self.resize_view()
        root.bind("<Configure>", self.resize_view, add="+")
        root.bind("<Destroy>", self.cancel_inspector_fit, add="+")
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
            dark = ctypes.c_int(int(self.appearance["theme"] != "Paper"))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), 20, ctypes.byref(dark), ctypes.sizeof(dark)
            )
        except (OSError, AttributeError):
            pass

    def build_stage(self, parent):
        shell = self.stage_shell = self.box(parent, STAGE)
        shell.grid(row=0, column=0, sticky="nsew")
        shell.configure(width=350, height=150)
        shell.grid_propagate(False)
        shell.columnconfigure(0, weight=1)
        shell.rowconfigure(1, weight=1)
        bar = self.stage_bar = tk.Frame(shell, bg=STAGE)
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
        self.compare = self.button(self.transport, "Compare / test", self.open_comparison, "play", "StageSoft")
        self.compare.pack(side="right", padx=(4, 12))
        self.metadata = self.label(self.transport, "", SMALL, MUTED)
        self.metadata.pack(side="left", padx=(14, 0), expand=True, fill="x")

    def build_inspector(self, side):
        side.columnconfigure(0, weight=1)
        side.rowconfigure(0, weight=1)
        inner = self.options = tk.Frame(side, bg=PANEL)
        inner.grid(row=0, column=0, sticky="nsew", padx=15, pady=12)
        inner.columnconfigure(0, weight=1)
        self.section(inner, "Motion controls", "sliders").grid(row=0, column=0, sticky="w")
        self.device_label = self.label(inner, "", SMALL, MUTED)
        self.device_label.grid(row=0, column=0, sticky="e")
        model_row = tk.Frame(inner, bg=PANEL)
        model_row.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        self.label(model_row, "AI MODEL", ("Segoe UI Semibold", -11), MUTED).pack(side="left")
        self.inline_model = ttk.Combobox(
            inner, textvariable=self.model, width=1, height=14, state="readonly", font=("Segoe UI", -12)
        )
        self.inline_model.grid(row=2, column=0, sticky="ew", pady=(5, 0))
        self.inline_model.bind("<<ComboboxSelected>>", lambda e: self.control_state())
        self.label(inner, "TARGET RATE", ("Segoe UI Semibold", -11), MUTED).grid(row=3, column=0, sticky="sw", pady=(9, 4))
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
        self.factorbox = ttk.Combobox(segments, textvariable=self.factor, width=1,
            state="readonly", style="More.TCombobox", font=("Segoe UI", -1))
        self.factorbox.grid(row=0, column=5, sticky="nsew", padx=(0, 3), pady=3, ipadx=5)
        self.rate_keys = None
        self.rates = rates = tk.Frame(inner, bg=PANEL)
        rates.grid(row=5, column=0, sticky="ew", pady=(7, 0))
        self.label(rates, "Custom target FPS", SMALL, MUTED).pack(side="left")
        self.targetbox = ttk.Combobox(rates, textvariable=self.target, width=7, style="Small.TCombobox",
            values=("24", "30", "48", "50", "60", "90", "120", "144", "165", "240", "480"))
        self.targetbox.pack(side="right")
        rates.grid_remove()
        self.rule = _rule(inner)
        self.rule.grid(row=6, column=0, sticky="ew", pady=8)
        self.label(inner, "MOTION INTEGRITY", ("Segoe UI Semibold", -11), MUTED).grid(row=7, column=0, sticky="w")
        self.toggles = tk.Frame(inner, bg=PANEL)
        self.toggles.grid(row=8, column=0, sticky="ew", pady=(5, 0))
        self.toggles.columnconfigure(0, weight=1)
        self.anti_warp = tk.BooleanVar(inner, True)
        self.anti_warp_off = tk.BooleanVar(inner, False)
        self.anti_warp_toggle = ttk.Checkbutton(self.toggles, variable=self.anti_warp,
                         style="Switch.TCheckbutton", cursor="hand2", takefocus=True)
        self.set_anti_warp_available(False)
        self.anti_warp_toggle.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.cadence = tk.BooleanVar(inner, False)
        self.cadence_off = tk.BooleanVar(inner, False)
        self.cadence_toggle = ttk.Checkbutton(self.toggles, text="Smooth holds",
                        variable=self.cadence, style="Switch.TCheckbutton", cursor="hand2", takefocus=True)
        self.set_cadence_available(False)
        self.cuts_toggle = ttk.Checkbutton(self.toggles, text="Protect scene cuts", variable=self.protect_cuts,
                        style="Switch.TCheckbutton", cursor="hand2", takefocus=True, command=lambda: self.control_state())
        self.cuts_toggle.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        self.cadence_toggle.grid(row=2, column=0, sticky="ew")
        _rule(inner).grid(row=9, column=0, sticky="ew", pady=(9, 5))
        export_line = tk.Frame(inner, bg=PANEL)
        export_line.grid(row=10, column=0, sticky="ew")
        self.encoding_summary = self.label(export_line, "", SMALL, MUTED, wraplength=174, justify="left")
        self.encoding_summary.pack(side="left", fill="x", expand=True)
        self.button(export_line, "Export", lambda: self.show_workspace("Encoding"),
                    "arrow", "Quiet").pack(side="right", padx=(4, 0))
        self.presets_button=self.button(inner,"Saved presets",lambda:getattr(self,"saved_presets",lambda:None)(),
                                        "stack","Soft")
        self.presets_button.grid(row=11,column=0,sticky="ew",pady=(5,0))
        inner.bind("<Configure>", lambda e: self.encoding_summary.configure(wraplength=max(100, e.width-86)))

    def schedule_inspector_fit(self):
        if self._fit_job is None:
            self._fit_job = self.root.after_idle(self._finish_inspector_fit)

    def _finish_inspector_fit(self):
        self._fit_job = None
        self.fit_inspector()

    def cancel_inspector_fit(self, event):
        if event.widget == self.root and self._fit_job is not None:
            with suppress(tk.TclError):
                self.root.after_cancel(self._fit_job)
            self._fit_job = None

    def fit_inspector(self):
        if not hasattr(self, "options"):
            return
        # Match actual content rather than stretching the controls beside a tall preview.
        padding = 14 if self.compact else 28
        available = self.body.winfo_height()
        required = self.options.winfo_reqheight() + padding
        if available > 100:
            height = min(available, max(270, required))
            if int(str(self.inspector.cget("height"))) != height:
                self.inspector.configure(height=height)

    def build_output_dashboard(self, parent):
        dashboard = self.output_dashboard = self.box(parent)
        dashboard.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        dashboard.columnconfigure(0, weight=1)
        inner = self.dashboard_inner = tk.Frame(dashboard, bg=PANEL)
        inner.pack(fill="x", padx=12, pady=9)
        title = self.dashboard_title = tk.Frame(inner, bg=PANEL)
        title.pack(fill="x")
        self.label(title, "Render estimate", ("Segoe UI Semibold", -15)).pack(side="left")
        self.estimate_state = self.label(title, "Add a clip", SMALL, MUTED)
        self.estimate_state.pack(side="right")
        metrics = self.metrics = tk.Frame(inner, bg=PANEL)
        metrics.pack(fill="x", pady=(8, 5))
        metric_frames = []
        for i, caption in enumerate(("Resolution", "Source → output FPS", "Est. frames", "Est. duration")):
            metrics.columnconfigure(i, weight=1, uniform="estimate")
            tile = tk.Frame(metrics, bg=PANEL)
            tile.grid(row=0, column=i, sticky="nsew", padx=(5 if i else 0, 4))
            self.label(tile, caption, ("Segoe UI", -11), MUTED).pack(anchor="w")
            metric_frames.append(tile)
        self.estimate_resolution = self.label(metric_frames[0], "—", ("Segoe UI Semibold", -16))
        self.estimate_resolution.pack(anchor="w", pady=(2, 0))
        rate_pair = tk.Frame(metric_frames[1], bg=PANEL)
        rate_pair.pack(anchor="w", pady=(2, 0))
        self.rate_source = self.label(rate_pair, "—", ("Segoe UI Semibold", -16))
        self.rate_source.pack(side="left")
        self.label(rate_pair, " → ", SMALL, MUTED).pack(side="left")
        self.rate_output = self.label(rate_pair, "—", ("Segoe UI Semibold", -16), ACCENT)
        self.rate_output.pack(side="left")
        self.estimate_frames = self.label(metric_frames[2], "—", ("Segoe UI Semibold", -16), ACCENT)
        self.estimate_frames.pack(anchor="w", pady=(2, 0))
        self.estimate_duration = self.label(metric_frames[3], "—", ("Segoe UI Semibold", -16))
        self.estimate_duration.pack(anchor="w", pady=(2, 0))
        self.dashboard_divider = _rule(inner)
        self.dashboard_divider.pack(fill="x", pady=(3, 7))
        self.dashboard_action = action = tk.Frame(inner, bg=PANEL)
        action.pack(fill="x")
        action.columnconfigure(0, weight=1)
        self.rate_note = self.label(action, "", ("Segoe UI", -12), MUTED, justify="left", wraplength=340)
        self.rate_note.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.go = self.button(action, "Start render", self.submit, "play", "Accent", takefocus=True)
        self.go.grid(row=0, column=1, sticky="e", ipadx=10)
        action.bind("<Configure>", lambda e: self.rate_note.configure(
                    wraplength=max(95,e.width-self.go.winfo_reqwidth()-34)))
        # Separate live card below the complete estimate and Start render row.
        self.inline_render_panel = self.box(parent)
        self.inline_render_panel.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        active = tk.Frame(self.inline_render_panel, bg=PANEL)
        active.pack(fill="x", padx=12, pady=8)
        self.inline_render_panel.grid_remove()
        active.columnconfigure(0, weight=1)
        self.inline_render_phase = self.label(active, "", STRONG, LIVE)
        self.inline_render_phase.grid(row=0, column=0, sticky="w")
        self.inline_render_cancel = self.button(active, "Cancel render", self.cancel_active,
                                                 style="Stop", takefocus=True)
        self.inline_render_cancel.grid(row=0, column=1, rowspan=2, sticky="e", padx=(8, 0))
        self.inline_render_bar = ttk.Progressbar(active, maximum=100,
                                                style="Render.Horizontal.TProgressbar")
        self.inline_render_bar.grid(row=1, column=0, sticky="ew", pady=(4, 4))
        self.inline_render_detail = self.label(active, "", SMALL, MUTED, justify="left")
        self.inline_render_detail.grid(row=2, column=0, columnspan=2, sticky="ew")
        active.bind("<Configure>", lambda e: self.inline_render_detail.configure(
                    wraplength=max(100, e.width)))


    def show_inline_render(self, title=None, detail="", progress=0, *, cancelling=False):
        # The render controls mirror the queue's active job, not the selected clip.
        # Hide the card entirely when idle so the source preview retains its space.
        panel = self.inline_render_panel
        if title is None:
            panel.grid_remove()
            self.inline_render_cancel.configure(state="disabled")
            return
        if not panel.winfo_manager():
            panel.grid()
        self.inline_render_phase.configure(text=title, fg=WARN if cancelling else LIVE)
        self.inline_render_detail.configure(text=detail)
        self.inline_render_bar["value"] = progress
        self.inline_render_cancel.configure(text="Cancelling..." if cancelling else "Cancel render",
                                            state="disabled" if cancelling else "normal")

    def workspace_changed(self):
        self.schedule_redraw()
        if self.workspace.select() == str(self.tabs.get("Diagnostics")):
            getattr(self, "request_diagnostics", lambda: None)()

    def build_diagnostics(self, page):
        self.diagnostics_layout = layout = self._workspace_columns(page)
        health = self._card(layout, 0, 0, "System health", "cpu")
        self.diag_tools = self.label(health, "Open to check tools", STRONG, wraplength=310, justify="left")
        self.diag_tools.pack(anchor="w", fill="x", pady=(0, 7))
        _rule(health).pack(fill="x", pady=(0, 8))
        self.label(health, "DISPLAY ADAPTERS", SMALL, MUTED).pack(anchor="w")
        self.diag_gpu = self.label(health, "Not checked yet", STRONG, wraplength=310, justify="left")
        self.diag_gpu.pack(anchor="w", fill="x", pady=(5, 7))
        self._note(health, "GPU detection lists OS display adapters. Vulkan suitability is validated when rendering starts.", 300)
        self.button(health, "Refresh diagnostics", lambda: getattr(self,"request_diagnostics",lambda:None)(force=True), "cpu", "Soft").pack(fill="x")
        self.diag_status = self.label(health,"Local check only",SMALL,MUTED)
        self.diag_status.pack(anchor="w",fill="x",pady=(5,0))
        activity=self._card(layout,0,1,"Recent activity", "queue")
        self.diag_recent=self.label(activity,"No events captured",SMALL,wraplength=235,justify="left")
        self.diag_recent.pack(fill="x",anchor="w")
        self.diag_error=self.label(activity,"No failed jobs recorded",SMALL,MUTED,wraplength=235,justify="left")
        self.diag_error.pack(fill="x",pady=(9,4))
        self.button(activity,"Review render queue",lambda:self.show_workspace("Render queue"),"arrow","Soft").pack(fill="x")
        _rule(activity).pack(fill="x",pady=(9,5))
        self.label(activity,"LOCAL EXPORT",SMALL,MUTED).pack(anchor="w")
        self._note(activity,"JSON: tools, GPU and safe event codes. No filenames, paths, media or uploads.",235)
        self.diag_export=self.button(activity,"Save report...",lambda:getattr(self,"export_diagnostics",lambda:None)(),style="Soft")
        self.diag_export.configure(state="disabled")
        self.diag_export.pack(fill="x")

    def show_workspace(self, name):
        self.workspace.select(self.tabs[name])
        self.schedule_redraw()
        return "break"

    def _workspace_columns(self, page):
        """Content has a deliberate max-width; unused canvas stays neutral."""
        layout = tk.Frame(page, bg=BG, width=790, height=380)
        layout.pack(anchor="nw", fill="y", expand=True)
        layout.grid_propagate(False)
        layout.columnconfigure(0, weight=3, uniform="content")
        layout.columnconfigure(1, weight=2, uniform="content")
        # Independently stacked columns avoid forcing unrelated cards to share a row.
        left = tk.Frame(layout, bg=BG)
        right = tk.Frame(layout, bg=BG)
        left.grid(row=0, column=0, sticky="new", padx=(0, 12))
        right.grid(row=0, column=1, sticky="new")
        left.columnconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        layout.columns = (left, right)
        return layout

    def _card(self, parent, row, column, heading, icon, *, span=1, padding=(0, 12), tight=False):
        target = parent.columns[column] if hasattr(parent, "columns") else parent
        card = self.box(target)
        card.grid(row=row, column=0, sticky="new", pady=(padding[0],min(8,padding[1])) if tight else padding)
        inside = tk.Frame(card, bg=PANEL)
        inside.pack(fill="both", expand=True, padx=16, pady=8 if tight else 14)
        self.section(inside, heading, icon).pack(anchor="w", pady=(0, 5 if tight else 10))
        return inside

    def _note(self, parent, text, wrap=320):
        label = self.label(parent, text, ("Segoe UI", -13), MUTED, wraplength=wrap, justify="left")
        label.pack(anchor="w", fill="x", pady=(4, 8))
        parent.bind("<Configure>", lambda e, l=label: l.configure(wraplength=max(100, e.width)), add="+")
        return label

    def build_encoding(self, page):
        self.encoding_layout = layout = self._workspace_columns(page)
        inner = self._card(layout, 0, 0, "Video output", "movie")
        top = tk.Frame(inner, bg=PANEL)
        top.pack(fill="x")
        top.columnconfigure(0, weight=1)
        self.label(top, "Encoding preset", STRONG).grid(row=0, column=0, sticky="w")
        self.export_format = self.label(top, "Auto", STRONG, ACCENT)
        self.export_format.grid(row=0, column=1, sticky="e")
        self.quality = ttk.Combobox(top, textvariable=self.preset, font=FONT, width=22,
            values=("Match source", "Compatible MP4", "RGB AVI", "Fast", "Balanced", "High", "Lossless RGB"),
            state="readonly")
        self.quality.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(7, 6))
        self.quality.bind("<<ComboboxSelected>>", lambda _e: self.control_state())
        self._note(inner, "Match source retains the source format when supported. Lossless RGB and RGB AVI use more disk space.")
        _rule(inner).pack(fill="x", pady=(0, 8))
        self.audio_toggle = ttk.Checkbutton(inner, text="Keep audio", variable=self.audio,
                         style="Switch.TCheckbutton", cursor="hand2", takefocus=True, command=lambda: self.control_state())
        self.audio_toggle.pack(fill="x")
        folder_card = self._card(layout, 1, 0, "Destination", "folder")
        self.label(folder_card, "Export folder", STRONG).pack(anchor="w")
        folder = tk.Frame(folder_card, bg=PANEL)
        folder.pack(fill="x", pady=(7, 0))
        folder.columnconfigure(0, weight=1)
        self.dest = self.button(folder, "", self.pick_output, style="Soft", width=1)
        self.dest.configure(image=self.icon("folder", MUTED, 17), compound="left")
        self.dest.grid(row=0, column=0, sticky="ew")
        self.open_folder = self.button(folder, "Open", self.open_output, style="Soft")
        self.open_folder.grid(row=0, column=1, sticky="ns", padx=(6, 0))
        if hasattr(self, "path_label"):
            tk.Entry(folder_card, textvariable=self.path_label, state="readonly", readonlybackground=PANEL,
                     fg=MUTED, relief="flat", highlightthickness=0, font=SMALL).pack(fill="x", pady=(6, 0))
        summary = self._card(layout, 0, 1, "Export summary", "stack")
        self.label(summary, "PRESET", ("Segoe UI Semibold", -11), MUTED).pack(anchor="w")
        self.encoding_preset_label = self.label(summary, "Balanced", TITLE)
        self.encoding_preset_label.pack(anchor="w", pady=(3, 12))
        self.label(summary, "AUDIO", ("Segoe UI Semibold", -11), MUTED).pack(anchor="w")
        self.encoding_audio_label = self.label(summary, "Preserve audio", STRONG)
        self.encoding_audio_label.pack(anchor="w", pady=(3, 8))
        _rule(summary).pack(fill="x", pady=(4, 6))
        self._note(summary, "These options apply to the next render. Jobs already queued keep their own settings.", 230)
        self.button(summary, "Back to interpolation", lambda: self.show_workspace("Interpolation"),
                    "arrow", "Soft").pack(fill="x", pady=(4, 0))

    def build_preferences(self, page):
        self.settings_layout = layout = self._workspace_columns(page)
        inner = self._card(layout, 0, 0, "Appearance", "sliders", tight=getattr(self,"public_setup",False))
        self.label(inner, "Color theme", STRONG).pack(anchor="w")
        self.theme_choice = tk.StringVar(inner, self.appearance["theme"])
        theme_bar = ttk.Frame(inner, style="Segments.TFrame", padding=(3, 2))
        theme_bar.pack(fill="x", pady=(6, 9))
        for i, theme in enumerate(_THEMES):
            theme_bar.columnconfigure(i, weight=1, uniform="theme")
            b = ttk.Radiobutton(theme_bar, text=theme, value=theme, variable=self.theme_choice,
                        style="Segment.TRadiobutton", cursor="hand2", takefocus=True,
                        command=self.apply_appearance)
            b.grid(row=0, column=i, sticky="nsew", padx=2, pady=2)
        self.label(inner, "Accent color", STRONG).pack(anchor="w", pady=(4, 6))
        self.accent_choice = tk.StringVar(inner, self.appearance["accent"])
        swatches = tk.Frame(inner, bg=PANEL)
        swatches.pack(fill="x")
        self.swatch_buttons = {}
        for i, (name, color) in enumerate(_ACCENTS.items()):
            swatches.columnconfigure(i % 3, weight=1, uniform="swatch")
            b = tk.Button(swatches, text=name, bg=CARD, fg=TEXT, relief="flat",
                          highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                          bd=0, font=("Segoe UI Semibold", -13), compound="left",
                          activebackground=_blend(CARD, TEXT,.07), activeforeground=TEXT, padx=4, pady=5,
                          command=lambda hex=color: self.choose_accent(hex, apply=True), cursor="hand2", takefocus=True)
            b._accent_swatch = True
            b._swatch_name = name
            b._dot = _image(self.root, 16, 16, lambda x,y,c=color: (c,6.6-math.hypot(x-8,y-8)))
            b.configure(image=b._dot)
            b.bind("<Enter>", lambda _e, hex=color.lower(), button=b:self.paint_swatch(hex,button,True))
            b.bind("<Leave>", lambda _e, hex=color.lower(), button=b:self.paint_swatch(hex,button))
            b.bind("<Return>", lambda _e, button=b:(button.invoke(),"break")[1])
            self.swatch_buttons[color.lower()] = b
            b.grid(row=i//3, column=i%3, sticky="ew", padx=(0, 6), pady=(0, 6))
        actions = tk.Frame(inner, bg=PANEL)
        actions.pack(fill="x", pady=(5, 0))
        self.custom_color_button = self.button(actions, "Custom color…", self.choose_custom_accent, style="Soft")
        self.custom_color_button.pack(side="left")
        self.button(actions, "Reset", self.reset_appearance, style="Quiet").pack(side="right")
        self.appearance_status = self.label(inner, "", SMALL, MUTED)
        self.appearance_status.pack(anchor="w", pady=(7, 0))
        self.choose_accent(self.appearance["accent"])
        self.appearance_status.configure(text="Changes apply immediately and are saved.")
        # Signed public updates have their own prominent control, independent of local tools.
        if getattr(self,"public_setup",False):
            updates = self._card(layout, 0, 1, "App updates", "setup",tight=True)
            self.signed_status_label=self.label(updates,self.signed_status,SMALL,MUTED,justify="left",wraplength=245)
            self.signed_status_label.pack(fill="x",pady=(0,6))
            def fit_update_status(e):
                width=max(100,e.width)
                if int(self.signed_status_label.cget("wraplength"))!=width:
                    self.signed_status_label.configure(wraplength=width)
            updates.bind("<Configure>",fit_update_status,add="+")
            self.signed_progressbar=ttk.Progressbar(updates,maximum=100,style="Render.Horizontal.TProgressbar")
            self.signed_actions=tk.Frame(updates,bg=PANEL)
            self.signed_actions.pack(fill="x")
            self.signed_check_button=self.button(self.signed_actions,"Check for updates",self.check_signed_release,style="Accent")
            self.signed_check_button.pack(fill="x")
            self.signed_update_button=self.button(self.signed_actions,"Download & update",self.signed_update_action,style="Accent")
            self.signed_cancel_button=self.button(self.signed_actions,"Cancel download",self.cancel_signed_download,style="Soft")
            self.signed_manual_button=self.button(self.signed_actions,"Official releases",self.official_release_page,style="Quiet")
        right_offset=1 if getattr(self,"public_setup",False) else 0
        devices = self._card(layout, right_offset, 1, "Performance", "cpu",tight=bool(right_offset))
        self.label(devices, "Graphics processor", STRONG).pack(anchor="w")
        if not hasattr(self, "gpu"):
            self.gpu = tk.StringVar(devices, "Auto")
        self.gpu_box = ttk.Combobox(devices, textvariable=self.gpu, state="readonly",
                 values=("Auto",) + tuple(str(i) for i in range(16)), width=13)
        self.gpu_box.pack(fill="x", pady=(7, 0))
        self.gpu_box.bind("<<ComboboxSelected>>", lambda _e: self.control_state())
        self._note(devices, "Use Auto for your default GPU. Changes apply to new jobs.", 225)
        # Independent columns preserve a compact view at 850x580.
        tools = self._card(layout, 2, 1, "Local tools", "setup", padding=(0,0),tight=True) if getattr(self,"public_setup",False) else self._card(layout, 1, 0, "Tools & updates", "setup", padding=(0,0))
        self.setup_button = self.button(tools, "Manage tools" if getattr(self,"public_setup",False) else "Manage tools & updates", self.setup, "setup", "Soft")
        self.setup_button.pack(fill="x")
        discord = self._card(layout, 1, 0, "Discord Rich Presence", "presence", padding=(0,0),tight=True) if getattr(self,"public_setup",False) else self._card(layout, 1, 1, "Discord Rich Presence", "presence", padding=(0,0))
        backend=getattr(self,"presence",None)
        available=bool(backend is not None and backend.available)
        selected=bool(available and getattr(self,"presence_preference",False))
        self.presence_toggle_value=tk.BooleanVar(discord,selected)
        self.presence_toggle=ttk.Checkbutton(discord,text="Show activity on Discord",
            variable=self.presence_toggle_value,style="Switch.TCheckbutton",
            cursor="hand2" if available else "",takefocus=True,
            command=lambda:self.change_presence_preference())
        self.presence_toggle.state(["!disabled"] if available else ["disabled"])
        self.presence_toggle.pack(fill="x")
        self.presence_privacy_note=self.label(discord,
            "Shows rendering status, model and target FPS on your Discord profile. Never shares filenames or paths. Requires Discord desktop.",
            SMALL,MUTED,wraplength=245,justify="left")
        self.presence_privacy_note.pack(fill="x",pady=(6,5))
        if getattr(self,"public_setup",False):
            def fit_discord_note(e):
                width=max(100,e.width)
                if int(self.presence_privacy_note.cget("wraplength"))!=width:
                    self.presence_privacy_note.configure(wraplength=width)
            discord.bind("<Configure>",fit_discord_note,add="+")
        self.presence_status=self.label(discord,
            "Off" if available else "Unavailable — app identity not configured.",
            SMALL,MUTED,wraplength=245,justify="left")
        self.presence_status.pack(fill="x")


    def paint_swatch(self, hexcode, button, hover=False):
        selected = self.accent_choice.get() == hexcode
        bg = _blend(CARD, hexcode, .12) if selected else _blend(CARD, TEXT,.07) if hover else CARD
        button.configure(bg=bg, fg=TEXT, activebackground=_blend(CARD, hexcode,.18),
                         activeforeground=TEXT, highlightbackground=ACCENT if selected else BORDER,
                         highlightcolor=ACCENT, text="  "+button._swatch_name+("  ✓" if selected else ""))

    def choose_accent(self, color, apply=False):
        self.accent_choice.set(color.lower())
        for hexcode, button in getattr(self,"swatch_buttons",{}).items():
            self.paint_swatch(hexcode,button)
        custom = color.lower() not in self.swatch_buttons
        self.custom_color_button.configure(text=("Custom " + color.upper() + " ✓") if custom else "Custom color…",
                                           style="Accent.TButton" if custom else "Soft.TButton")
        self.appearance_status.configure(text="Accent · " + color.upper())
        if apply:
            self.apply_appearance()

    def choose_custom_accent(self):
        _, color = colorchooser.askcolor(color=self.accent_choice.get(), parent=self.root,
                                         title="Choose your RiftDesk accent")
        if color:
            self.choose_accent(color, apply=True)

    def reset_appearance(self):
        self.theme_choice.set(_APPEARANCE_DEFAULT["theme"])
        self.choose_accent(_APPEARANCE_DEFAULT["accent"])
        self.apply_appearance()

    def apply_appearance(self):
        value = normalize_appearance({"theme": self.theme_choice.get(), "accent": self.accent_choice.get()})
        try:
            save_appearance(value)
        except OSError:
            self.appearance_status.configure(text="Couldn't save appearance; no settings changed.")
            return
        if value == self.appearance:
            self.appearance_status.configure(text="Appearance saved.")
            return
        old = {key: globals()[key] for key in _PALETTE_KEYS}
        previous_icons = dict(getattr(self.root, "studio_icon_lookup", {}))
        self.appearance = value
        new = set_palette(value)
        mapping = {old[key]: new[key] for key in old}
        install_theme(self.root)
        self.icon = self.root.studio_icons
        def role_for(color, option):
            if option in ("fg", "activeforeground", "selectforeground"):
                preferred = ("TEXT", "MUTED", "ACCENT", "INK", "GOOD", "WARN", "BAD", "LIVE", "FOCUS")
            else:
                preferred = ("BG", "PANEL", "CARD", "BORDER", "CONTROL_EDGE", "STAGE", "ACCENT", "TEXT", "INK")
            return next((key for key in preferred if old[key] == color), None)

        def recolor(widget):
            if not getattr(widget, "_accent_swatch", False):
                roles = getattr(widget, "_palette_roles", {})
                for option in ("bg", "fg", "activebackground", "activeforeground",
                               "readonlybackground", "selectbackground", "selectforeground",
                               "highlightbackground", "highlightcolor"):
                    with suppress(tk.TclError):
                        color = widget.cget(option)
                        if option not in roles:
                            roles[option] = role_for(color, option)
                        role = roles[option]
                        if role:
                            widget.configure(**{option: new[role]})
                widget._palette_roles = roles
                with suppress(tk.TclError, IndexError):
                    images = widget.tk.splitlist(widget.cget("image"))
                    image = str(images[0]) if images else ""
                    if image in previous_icons:
                        name, color, size = previous_icons[image]
                        # Preserve the role across light and dark instead of
                        # interpreting duplicate HEX values after each switch.
                        record = getattr(widget, "_palette_icon", (name, role_for(color,"fg"), color,size))
                        if record[0] != name:
                            record = (name, role_for(color, "fg"), color, size)
                        widget._palette_icon = record
                        name, role, fallback, size = record
                        icon = self.icon(name, new[role] if role else fallback, size)
                        widget.configure(image=icon)
                        widget._palette_image = icon
            for child in widget.winfo_children():
                recolor(child)
        recolor(self.root)
        self.workspace.update_colors()
        self.choose_accent(value["accent"])
        self.tree.tag_configure("done", foreground=GOOD)
        self.tree.tag_configure("failed", foreground=BAD)
        self.tree.tag_configure("cancelled", foreground=MUTED)
        # Repaint empty artwork, logo and chart; live video pixels stay intact.
        for item in self.logo.find_all():
            self.logo.itemconfigure(item, fill=ACCENT)
        self.appearance_status.configure(text="Saved · " + value["theme"] + " · " + value["accent"].upper())
        self.window_mapped(type("Event", (), {"widget": self.root})())
        self.schedule_redraw()
        with suppress(tk.TclError, AttributeError):
            self.paint_chart()
            self.control_state()

    def set_anti_warp_available(self, available):
        self.anti_warp_toggle.configure(
            text="Adaptive anti-warp  " if available else "Anti-warp · unavailable  ",
            variable=self.anti_warp if available else self.anti_warp_off,
            state="normal" if available else "disabled",
            cursor="hand2" if available else "",
        )

    def set_cadence_available(self, available):
        self.cadence_toggle.configure(variable=self.cadence if available else self.cadence_off,
                                      state="normal" if available else "disabled",
                                      cursor="hand2" if available else "")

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
            self.rates.grid()
        else:
            self.rates.grid_remove()
        self.schedule_inspector_fit()

    def build_queue(self, parent):
        self.recovery_banner = self.box(parent)
        self.recovery_banner.grid(row=3,column=0,sticky="ew",pady=(8,0))
        self.recovery_status=self.label(self.recovery_banner,"",SMALL,WARN,wraplength=480,justify="left")
        self.recovery_status.pack(side="left",fill="x",expand=True,padx=12,pady=8)
        self.recovery_review=self.button(self.recovery_banner,"Review saved queue",lambda:getattr(self,"review_recovery",lambda:None)(),style="Soft")
        self.recovery_review.pack(side="right",padx=10,pady=6)
        self.recovery_banner.grid_remove()
        self.queue_metrics = tk.Frame(parent, bg=BG)
        self.queue_metrics.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.queue_numbers = {}
        for i, (key, caption, icon) in enumerate((("active", "In progress", "play"),
                         ("done", "Completed", "stack"), ("failed", "Needs review", "queue"))):
            self.queue_metrics.columnconfigure(i, weight=1, uniform="Metric")
            card = self.box(self.queue_metrics)
            card.grid(row=0, column=i, sticky="ew", padx=(0, 8 if i != 2 else 0))
            row = tk.Frame(card, bg=PANEL, padx=5, pady=2)
            row.pack(fill="x", padx=8, pady=6)
            self.label(row, caption, SMALL, MUTED).pack(side="left", anchor="w")
            val = self.label(row, "0", ("Segoe UI Semibold", -22), ACCENT if key=="active" else TEXT)
            val.pack(side="right")
            self.queue_numbers[key] = val
        queue = self.queue_panel = self.box(parent)
        queue.grid(row=1, column=0, sticky="nsew")
        queue.configure(width=350)
        queue.grid_propagate(False)
        queue.columnconfigure(0, weight=1)
        queue.rowconfigure(2, weight=1)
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
        self.queue_actions=tk.Frame(queue,bg=PANEL)
        self.queue_actions.grid(row=1,column=0,sticky="ew",padx=14,pady=(0,7))
        self.pause_queue_button=self.button(self.queue_actions,"Pause queue",
            lambda:getattr(self,"toggle_queue_pause",lambda:None)(),style="Soft")
        self.queue_add_more=self.button(self.queue_actions,"Add videos",self.pick_clips,"add","Soft")
        self.up_button=self.button(self.queue_actions,"Move up",lambda:getattr(self,"move_pending",lambda _d:None)(-1),style="Quiet")
        self.down_button=self.button(self.queue_actions,"Move down",lambda:getattr(self,"move_pending",lambda _d:None)(1),style="Quiet")
        self.retry_button=self.button(self.queue_actions,"Retry",lambda:getattr(self,"retry_selected",lambda:None)(),style="Soft")
        for widget in (self.pause_queue_button,self.queue_add_more,self.up_button,self.down_button,self.retry_button):
            widget.configure(state="disabled")
            widget.pack(side="left",padx=(0,5))
        listing = self.listing = tk.Frame(queue, bg=PANEL)
        listing.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 9))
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
            listing, "No renders yet", TITLE, TEXT, image=self.icon("stack", MUTED, 27),
            compound="top", justify="center"
        )
        self.queue_help = self.label(listing, "Add a video to choose its model and start rendering.",
                                     SMALL, MUTED, justify="center")
        self.queue_add = self.button(listing, "Add video", self.pick_clips, "add", "Accent")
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
        self.count.pack(side="left", padx=8)
        self.queue_filter.pack(side="right")
        self.listing.grid()
        if collapsed:self.queue_actions.grid_remove()
        else:self.queue_actions.grid()
        self.queue_empty.pack_forget()
        parent = self.queue_panel.master
        parent.rowconfigure(1, weight=0 if collapsed else 1)
        self.queue_panel.configure(height=236 if collapsed else 140)

    def resize_view(self, event=None):
        if event and event.widget != self.root:
            return
        w, h = (event.width, event.height) if event else (1200, 780)
        tight, narrow = h < 700, w < 1060
        self.header.configure(height=46)
        if narrow:
            if not self.header.winfo_manager():
                self.header.pack(fill="x",padx=21,before=self.workspace)
            self.workspace.pack_configure(padx=12,pady=(0,0))
        else:
            self.header.pack_forget()
            self.workspace.pack_configure(padx=16,pady=(12,0))
        self.workspace.reflow(narrow, tight)
        content_width = w - (30 if narrow else 208)
        for layout in (self.settings_layout, self.encoding_layout, self.diagnostics_layout):
            layout.configure(width=min(820, max(620, content_width-6)))
        self.inspector.configure(width=318 if narrow else 330)
        self.inspector.grid_configure(padx=(0, 10 if narrow else 14))
        self.options.grid_configure(padx=12 if narrow else 15, pady=6 if tight else 13)
        if self.compact != tight:
            self.compact = tight
            self.rule.grid_configure(pady=4 if tight else 8)
            self.toggles.grid_configure(pady=(3 if tight else 5, 0))
            self.anti_warp_toggle.grid_configure(pady=(0, 2 if tight else 5))
            self.cuts_toggle.grid_configure(pady=(0, 2 if tight else 5))
            self.inline_model.grid_configure(pady=(3 if tight else 5, 0))
            self.dashboard_inner.pack_configure(padx=9 if tight else 12, pady=6 if tight else 9)
            self.stage_shell.configure(padding=(1,1,1,5 if tight else 14))
            self.stage_bar.grid_configure(pady=(4,3) if tight else (9,6))
            self.transport.configure(height=34 if tight else 40)
            if tight:
                self.dashboard_title.pack_forget()
            else:
                self.dashboard_title.pack(fill="x", before=self.metrics)
            self.metrics.pack_configure(pady=(3,3) if tight else (8,5))
            self.dashboard_divider.pack_configure(pady=(2,4) if tight else (3,7))
        self.schedule_inspector_fit()
        self.tree.column("stage", width=144 if narrow else 174)
        self.tree.column("source", width=100)
        self.tree.column("out", width=100)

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
                text="  Change videos", style="StageSoft.TButton", image=self.icon("add", TEXT, 16)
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
                bg = c.create_line(0, 23, 1, 23, capstyle="round", fill=STAGE)
                badge = c.create_text(22, 23, text=label, anchor="w", font=SMALL, fill=ACCENT)
                self.live_items = picture, bg, badge
            else:
                picture, bg, badge = self.live_items
                c.itemconfigure(picture, image=image)
                c.coords(picture, w // 2, h // 2)
                c.itemconfigure(badge, text=label, fill=ACCENT)
                c.itemconfigure(bg, fill=STAGE)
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
                        color = _blend(STAGE, ACCENT, v * .66)
                        c.create_line(*points[k * 2 : k * 2 + 10], fill=color, width=1)
        if h > 255:
            for offset, color in ((-10, _blend(STAGE, ACCENT, .3)), (-5, _blend(STAGE, ACCENT, .62)), (0, ACCENT)):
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

    def queue_view(self, jobs, visible, working, can_open, can_cancel, *, can_stop_queue=True, queue_paused=False):
        self.queue_layout(not jobs and not working)
        self.count.configure(text=str(len(jobs)))
        active = sum(1 for job in jobs if isinstance(job, dict) and job.get("status") not in {"done", "failed", "cancelled"})
        self.workspace.tab(self.tabs["Render queue"], text=f"Render queue · {active}" if active else "Render queue")
        self.queue_numbers["active"].configure(text=str(active))
        for key in ("done", "failed"):
            self.queue_numbers[key].configure(text=str(sum(1 for j in jobs if isinstance(j,dict) and j.get("status")==key)))
        if visible:
            self.filter_empty.place_forget()
            self.queue_help.place_forget()
            self.queue_add.place_forget()
            if not self.tree.winfo_manager():
                self.scroll.pack(side="right", fill="y")
                self.tree.pack(side="left", fill="both", expand=True)
        else:
            self.scroll.pack_forget()
            self.tree.pack_forget()
            self.filter_empty.configure(text="No renders match this filter" if jobs else "Your queue is empty")
            self.filter_empty.place(relx=.5, rely=.27, anchor="center")
            self.queue_help.configure(text="Choose another filter to see more jobs." if jobs else
                                      "Import a clip to start your first render.")
            self.queue_help.place(relx=.5, rely=.48, anchor="center")
            if not jobs:
                self.queue_add.place(relx=.5, rely=.72, anchor="center")
            else:
                self.queue_add.place_forget()
        if self.monitor_visible != bool(working):
            self.monitor_visible = bool(working)
            if working:
                self.monitor.grid(row=2, column=0, sticky="ew", pady=(9, 0))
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
        if queue_paused:
            status = "Queue paused"
        elif working:
            status = "Rendering"
        elif self.preview_pending:
            status = "Reading video…"
        elif self.selected and self.go.instate(["disabled"]):
            status = "Check render settings" if not self.comparison else "Preview open"
        elif jobs:
            status = self.message.cget("text").splitlines()[0]
        else:
            status = ""  # Idle needs no redundant footer text.
        self.status_text.configure(text=self.notice.get() or status)
