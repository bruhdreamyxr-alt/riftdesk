"""Native v0.4 acceptance for before-Start rates, 16× output, focus, and layout.

Run on a Unix host with a display, Tk, real FFmpeg/ffprobe:
    python3 -B tests/qa_v04_rates.py
    python3 -B tests/qa_v04_rates.py exact
    python3 -B tests/qa_v04_rates.py visual /tmp/riftdesk-v04-visual.png

All media are generated test signals, not personal videos. The external RIFE
fixture intentionally duplicates frames, so the tests prove frame count/timing
and native controls, not RIFE image quality or hardware speed.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from qa_native import DisplayTests, backend, desktop
from qa_integrated import FAKE_CLI, synthetic, verify_output

CASES = ("preview", "race", "limits", "exact", "focus", "visual", "visual-active")
FACTORS = (2, 3, 4, 5, 6, 8, 10, 12, 16)
NUMBER = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])")


def widget_text(widget):
    if not hasattr(widget, "cget"):
        return str(widget)
    variable_name = str(widget.cget("textvariable"))
    if variable_name:
        return str(widget.getvar(variable_name))
    return str(widget.cget("text"))


def label_shows(widget, *rates):
    words = widget_text(widget)
    values = tuple(float(n) for n in NUMBER.findall(words))
    for rate in rates:
        want = float(rate)
        assert any(abs(n - want) < .00051 for n in values), (words, want)
    return words


class RatesTests(DisplayTests):
    def pick(self, *files):
        with patch.object(desktop.filedialog, "askopenfilenames", return_value=tuple(str(f) for f in files)):
            self.ui.pick.invoke()
        self.root.update()

    def ready(self, *files):
        self.spin(lambda: not self.ui.preview_pending and
                  all(f in self.ui.preview_results for f in files),
                  f"Input rates not ready for {files!r}")

    def factor(self, n):
        values = tuple(str(item) for item in self.ui.factorbox["values"])
        button_text = next((item for item in values if str(n) == re.sub(r"[^0-9]", "", item)), None)
        assert button_text is not None, (n, values)
        if hasattr(self.ui.factorbox, "current"):
            self.ui.factorbox.current(values.index(button_text))
        else:
            self.ui.factorbox.set(button_text)
        self.ui.factorbox.event_generate("<<ComboboxSelected>>")
        self.root.update()

    def displayed(self, inputs):
        for path, fps in inputs:
            assert self.ui.preview_results[path].source == fps, (self.ui.preview_results[path], fps)
        label_shows(self.ui.rate_source, *(rate for _, rate in inputs))

    def preview(self, alt):
        ntsc = Fraction(30000, 1001)
        film = Fraction(24000, 1001)
        self.pick(self.source)
        self.ready(self.source)
        assert not self.ui.current_jobs(), "Preview created a render job before Start"
        self.displayed(((self.source, ntsc),))
        configured = tuple(int(re.sub(r"[^0-9]", "", str(item))) for item in self.ui.factorbox["values"]
                           if str(item) != "FPS")
        assert configured == FACTORS, configured
        for factor in configured:
            self.factor(factor)
            label_shows(self.ui.rate_output, ntsc * factor)
            assert self.ui.go.instate(["!disabled"]), (factor, widget_text(self.ui.rate_note))
            assert not self.ui.current_jobs()
        self.pick(self.source, alt)
        self.ready(self.source, alt)
        self.displayed(((self.source, ntsc), (alt, film)))
        self.factor(8)
        label_shows(self.ui.rate_output, film * 8, ntsc * 8)
        assert not self.ui.current_jobs()
        print("Live preflight: exact source fractions; all nine multipliers through 16×; mixed clips show source/output ranges before Start")

    def preview_race(self, alt):
        # Replacing a clip while ffprobe is in flight must not publish stale metadata.
        entered = threading.Event()
        release = threading.Event()
        original = desktop.probe

        def gate(binary, path, *args, **kwargs):
            if Path(path) == self.source:
                entered.set()
                if not release.wait(10):
                    raise AssertionError("Simulated old preview was never released")
            return original(binary, path, *args, **kwargs)

        with patch.object(desktop, "probe", gate):
            try:
                self.pick(self.source)
                self.spin(entered.is_set, "First ffprobe was not scheduled in the background")
                assert self.ui.preview_pending
                assert self.ui.go.instate(["disabled"]), "Start enabled before its source rate is known"
                self.factor(16)
                self.pick(alt)
                assert self.ui.preview_pending, "Replacement must not keep stale rate"
                release.set()
                self.ready(alt)
                self.spin(lambda: not self.ui.preview_pending, "Replacement remained pending")
                assert self.source not in self.ui.preview_results, self.ui.preview_results
                self.displayed(((alt, Fraction(24000, 1001)),))
                label_shows(self.ui.rate_output, Fraction(384000, 1001))
            finally:
                release.set()
        assert not self.ui.current_jobs(), "Probes queued a render"
        print("Live preflight race: replacing a clip during ffprobe and changing the factor keep newest values")

    def limits(self, exact, too_high, corrupt):
        self.pick(exact)
        self.ready(exact)
        self.factor(16)
        label_shows(self.ui.rate_output, 480)
        assert self.ui.go.instate(["!disabled"]), widget_text(self.ui.rate_note)
        self.pick(too_high)
        self.ready(too_high)
        self.factor(16)
        assert self.ui.go.instate(["disabled"]), widget_text(self.ui.rate_output)
        note = (widget_text(self.ui.rate_note) + " " + widget_text(self.ui.rate_output)).casefold()
        assert "480" in note, note
        self.factor(2)
        assert self.ui.go.instate(["!disabled"]), widget_text(self.ui.rate_note)
        label_shows(self.ui.rate_output, 120)
        self.pick(corrupt)
        self.spin(lambda: not self.ui.preview_pending, "Corrupt clip left Analyze spinning")
        assert self.ui.go.instate(["disabled"]), "Invalid media was ready to render"
        assert widget_text(self.ui.rate_source) != "60" and not self.ui.current_jobs()
        print("Live preflight limits: inclusive 480 fps, >480 blocked, lowering factor recovers, corrupt input blocked")

    def render_exact(self, video, source_rate, factor):
        self.pick(video)
        self.ready(video)
        self.factor(factor)
        before = source_rate * factor
        label_shows(self.ui.rate_output, before)
        assert self.ui.go.instate(["!disabled"]), widget_text(self.ui.rate_note)
        self.ui.go.invoke()
        job = self.spin(lambda: self.active(name=video.stem, status="done"),
                        f"No successful export for {source_rate} at {factor}×", timeout=20)
        assert job.factor == factor, (job.factor, factor)
        assert Fraction(job.sourceRate) == source_rate and Fraction(job.targetRate) == before
        assert job.processingFps and job.processingFps > 0
        assert self.spin(lambda: not job.folder.exists(), "Completed scratch still present")
        assert job.output is not None
        count, out_fps = verify_output(job.output, video, factor, True)
        assert out_fps == before
        assert job.frames == job.totalFrames == count
        print(f"Exact real FFmpeg export: {source_rate} × {factor} -> {out_fps} fps; {count} CFR frames; duration/AAC/timestamps intact")

    def focus_and_escape(self):
        # Shortcut starts (Ctrl+Enter) using a ready source and cancels from a
        # keyboard-focused render control without first selecting a queue row.
        self.pick(self.source)
        self.ready(self.source)
        self.ui.go.focus_force()
        self.spin(lambda: self.root.focus_get() == self.ui.go, "Start cannot receive keyboard focus")
        self.ui.go.event_generate("<Control-Return>")
        job = self.spin(lambda: self.active(status="interpolating"), "Ctrl+Enter didn't start the focused render")
        assert not self.ui.tree.selection()
        self.button("cancel_active_button", click=False)
        self.ui.factorbox.focus_force()
        self.spin(lambda: self.root.focus_get() == self.ui.factorbox, "Multiplier cannot receive keyboard focus")
        self.ui.factorbox.event_generate("<Escape>")
        self.root.update()
        assert not job.cancel.is_set(), "Escape while adjusting the multiplier cancelled the render"
        current = str(self.ui.go)
        visited = set()
        for _ in range(100):
            current = str(self.root.tk.call("tk_focusNext", current))
            if not current or current in visited:
                break
            visited.add(current)
        assert str(self.ui.cancel_active_button) in visited, ("Keyboard Tab chain cannot reach active Cancel", visited)
        self.ui.cancel_active_button.focus_force()
        self.spin(lambda: self.root.focus_get() == self.ui.cancel_active_button, "Cancel cannot receive keyboard focus")
        self.ui.cancel_active_button.event_generate("<Escape>")
        self.spin(job.cancel.is_set, "Escape did not request active cancellation")
        self.verify_cancelled(job)
        print("Keyboard focus: Ctrl+Enter starts, Tab reaches Cancel, Escape there cancels without a selected row; Escape on multiplier does not cancel")

    def visual_active(self, alt, screenshot=None):
        # Crop-free compact layout with both the render cancel and separate file-import
        # cancel visible. Gate backend work so ordinary OS timing can't race the test.
        def pause(*args, **kwargs):
            cancelled = kwargs.get("cancelled") or args[-1]
            until = time.monotonic() + 18
            while not cancelled() and time.monotonic() < until:
                time.sleep(.020)
            raise InterruptedError()

        def pause_import(path, job, _length, callback, cancelled=None):
            job.input.write_bytes(b"partial synthetic test")
            until = time.monotonic() + 18
            while not (job.cancel.is_set() or (cancelled and cancelled())) and time.monotonic() < until:
                time.sleep(.020)
            raise InterruptedError("File import cancelled")

        self.root.tk.call("tk", "scaling", 1.75)
        self.root.geometry("860x590+0+0")
        with patch.object(backend, "decode", pause):
            self.pick(self.source)
            self.ready(self.source)
            self.ui.go.invoke()
            running = self.spin(lambda: self.active(status="decoding"), "First render did not begin")
            self.spin(lambda: not self.ui.is_importing() and self.ui.pick.instate(["!disabled"]),
                      "First import did not finish")
            with patch.object(desktop, "stage_local", pause_import):
                self.pick(alt)
                self.ready(alt)
                self.ui.go.invoke()
                import_job = self.spin(lambda: self.active(name=alt.stem), "Second file import didn't begin")
                active = self.button("cancel_active_button", click=False)
                import_button = self.button("cancel_import_button", click=False)
                assert import_button.winfo_rootx() + import_button.winfo_width() <= active.winfo_rootx()
                if screenshot:
                    tool = shutil.which("import")
                    if tool:
                        subprocess.run([tool, "-window", hex(self.root.winfo_id()), str(screenshot)],
                                       timeout=10, check=True)
                import_button.invoke()
                self.verify_cancelled(import_job)
                assert not running.cancel.is_set()
                active.invoke()
                self.verify_cancelled(running)
        print("Native compact active layout: both relevant cancel controls visible and independently actionable at 860×590")

    def visual(self, alt, screenshot=None):
        self.root.tk.call("tk", "scaling", 1.75)
        self.root.geometry("860x590+0+0")
        self.pick(self.source, alt)
        self.ready(self.source, alt)
        self.factor(16)
        self.root.update()
        for widget in (self.ui.pick, self.ui.go, self.ui.inline_model, self.ui.dest):
            self.inside(widget)
        assert not self.ui.cancel_active_button.winfo_ismapped()
        for widget in (self.ui.rate_source, self.ui.rate_output, self.ui.rate_note):
            assert widget.winfo_ismapped(), str(widget)
            w, h = widget.winfo_width(), widget.winfo_height()
            assert w > 4 and h > 4, (str(widget), w, h)
            assert w >= widget.winfo_reqwidth() - 3, (widget_text(widget), w, widget.winfo_reqwidth())
            assert widget.winfo_rootx() + w <= self.root.winfo_rootx() + self.root.winfo_width()
            assert widget.winfo_rooty() + h <= self.root.winfo_rooty() + self.root.winfo_height()
        if screenshot:
            import_imagemagick = shutil.which("import")
            if import_imagemagick:
                subprocess.run([import_imagemagick, "-window", hex(self.root.winfo_id()), str(screenshot)],
                               timeout=10, check=True)
        print("Native minimal layout: selected clip rates and key actions are visible at 860×590, Tk scale 1.75")


def run(case, screenshot=None):
    with tempfile.TemporaryDirectory(prefix="riftdesk-v04-qa-") as temp:
        base = Path(temp)
        model = base / "rife-v4.26"
        model.mkdir()
        for name in ("flownet.param", "flownet.bin"):
            (model / name).write_bytes(b"Offline tests only; not a real model.")
        exe = base / "simulated-rife"
        delay = ".055" if case == "focus" else ".002"
        exe.write_text(FAKE_CLI.replace("time.sleep(.023)", "time.sleep(" + delay + ")"), encoding="utf-8")
        exe.chmod(0o755)
        ntsc = synthetic(base, "30000/1001", 12, True)
        film = synthetic(base, "24000/1001", 14, True)
        test = RatesTests(base / "workspace", model, exe, ntsc)
        try:
            if case == "preview":
                test.preview(film)
            elif case == "race":
                test.preview_race(film)
            elif case in ("limits", "exact"):
                thirty = synthetic(base, "30", 12, True)
                if case == "limits":
                    sixty = synthetic(base, "60", 24, True)
                    corrupt = base / "corrupt.mp4"
                    corrupt.write_text("Definitely not an MP4", encoding="utf-8")
                    test.limits(thirty, sixty, corrupt)
                else:
                    test.render_exact(ntsc, Fraction(30000, 1001), 16)
                    test.render_exact(film, Fraction(24000, 1001), 16)
                    test.render_exact(thirty, Fraction(30), 16)
            elif case == "focus":
                test.focus_and_escape()
            elif case == "visual":
                test.visual(film, screenshot)
            elif case == "visual-active":
                test.visual_active(film, screenshot)
        finally:
            test.close()


if __name__ == "__main__":
    if not sys.platform.startswith(("linux", "darwin")):
        raise SystemExit("The simulated RIFE child is a POSIX script, run on a Unix Tk QA host.")
    if len(sys.argv) >= 2:
        if sys.argv[1] not in CASES:
            raise SystemExit("case must be one of " + ", ".join(CASES))
        run(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else None)
    else:
        # Separate Tk processes so jobs cannot collect a prior Tcl interpreter.
        for case in CASES:
            subprocess.run([sys.executable, "-B", "-u", __file__, case], check=True, timeout=42)
        print("RiftDesk v0.4 native rates suite PASS")
