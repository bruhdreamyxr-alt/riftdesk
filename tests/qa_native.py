"""RiftDesk native widget and cancellation acceptance tests.

Run under a normal Tk display (or private Xorg/Xvfb), from any directory:
    python3 -B tests/qa_native.py
    python3 -B tests/qa_native.py --layout-only  # baseline geometry only
    python3 -B tests/qa_native.py --case queued    # run one case while UI is iterating
    python3 -B tests/qa_native.py --without-layout  # control semantics only
    py -3 -B tests/qa_native.py --installed-vulkan  # real installed RIFE 4.26 on Windows

The synthetic tests use real FFmpeg/ffprobe, native Tk widgets and the app's actual
queues. The default RIFE fixture is a slow frame-copying child. The optional
installed-Vulkan run tests real inference, but is not a throughput benchmark.
No user media, install, browser, or network is used.
"""
from __future__ import annotations

import contextlib
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import tkinter as tk

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app as backend
import desktop
from qa_integrated import FAKE_CLI, synthetic, verify_output


class DisplayTests:
    def __init__(self, base, model, executable, source):
        self.root = tk.Tk()
        if "--offscreen" in sys.argv:
            self.root.attributes("-alpha", 0.0)
        if "--scale" in sys.argv:
            self.root.tk.call("tk", "scaling", float(sys.argv[sys.argv.index("--scale")+1]))
        self.args = desktop.parse_args([
            "--rife426", str(executable), "--model-dir426", str(model),
            "--practical", str(base / "disabled"), "--output", str(base / "out"),
            "--scratch", str(base / "scratch"),
        ])
        self.args.smoke_ui = True  # no user journal, notifications, Discord or scheduled update checks in QA
        self.source, self.exe = source, executable
        self.app = backend.App(self.args)
        self.ui = desktop.Desktop(self.root, self.args, self.app)
        # These legacy fixtures verify broad-player-compatible YUV420 output.
        self.ui.preset.set("Fast")
        self.root.update()

    def fail(self, description):
        raise AssertionError(f"{description}; visible={self.ui.current_jobs()}, notice={self.ui.notice.get()!r}")

    def active(self, **criteria):
        if "importing" in criteria and criteria.pop("importing") != self.ui.is_importing():
            return None
        with self.app.lock:
            for job in self.app.jobs.values():
                if all(getattr(job, field) == value for field, value in criteria.items()):
                    return job
        return None

    def spin(self, predicate, description, *, timeout=18):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            result = predicate()
            if result:
                return result
            time.sleep(.015)
        self.fail(description)

    def submit(self, names=None):
        names = [self.source] if names is None else names
        self.spin(lambda: self.ui.pick.instate(["!disabled"]), "Clip picker disabled")
        with patch.object(desktop.filedialog, "askopenfilenames", return_value=tuple(map(str, names))):
            self.ui.pick.invoke()
        self.spin(lambda: self.ui.go.instate(["!disabled"]), "Start button disabled")
        self.ui.go.invoke()

    def inside(self, button):
        # Identify clipping by root window and all nested frame boundaries.
        x, y, w, h = button.winfo_rootx(), button.winfo_rooty(), button.winfo_width(), button.winfo_height()
        assert button.winfo_ismapped() and w >= 82 and h >= 21, (str(button), x, y, w, h)
        parent = button.master
        while parent is not None:
            bx, by = parent.winfo_rootx(), parent.winfo_rooty()
            bw, bh = parent.winfo_width(), parent.winfo_height()
            assert x >= bx-1 and y >= by-1 and x+w <= bx+bw+1 and y+h <= by+bh+1, (
                str(button), (x,y,w,h), str(parent), (bx,by,bw,bh))
            if parent is self.root:
                break
            parent = parent.master

    def button(self, attribute, *, click=True):
        button = getattr(self.ui, attribute, None)
        if button is None:
            self.fail(f"No {attribute} control")
        ancestor = button
        while ancestor is not None:
            match = next((key for key, page in self.ui.tabs.items() if ancestor is page), None)
            if match:
                self.ui.show_workspace(match)
                break
            ancestor = ancestor.master
        self.spin(lambda: button.winfo_ismapped() and button.instate(["!disabled"]),
                  f"{attribute} never visible and enabled")
        self.inside(button)
        return button.invoke() if click else button

    def verify_cancelled(self, job):
        self.spin(lambda: job.status == "cancelled", f"Job {job.name} never reached cancelled")
        self.spin(lambda: not job.folder.exists(), f"Scratch directory for {job.name} wasn't removed")
        assert job.output is None
        assert not list(self.app.output.iterdir()), list(self.app.output.iterdir())

    def deselect(self):
        for row in self.ui.tree.selection():
            self.ui.tree.selection_remove(row)
        self.root.update()
        assert not self.ui.tree.selection()

    def new_job_at(self, status):
        with self.app.lock:
            old = set(self.app.jobs)
        return self.spin(lambda: next((j for j in tuple(self.app.jobs.values())
                                      if j.id not in old and j.status == status), None),
                         f"No new job at stage {status}")

    def layout(self, legacy_only=False):
        targets = ("pick", "go") if legacy_only else ("pick", "go", "inline_model", "anti_warp_toggle")
        previous = self.root.tk.call("tk", "scaling")
        for scale in (1.25, 1.75):  # minimal vs larger font layout pressure; not Windows DPI certification.
            self.root.tk.call("tk", "scaling", scale)
            for width, height in ((1060, 720), (860, 590)):
                self.root.geometry(f"{width}x{height}+0+0")
                self.root.update_idletasks()
                self.root.update()
                if not legacy_only:
                    assert self.root.winfo_width() <= width + 1, (width, self.root.winfo_width())
                    assert self.root.winfo_height() <= height + 1, (height, self.root.winfo_height())
                self.ui.show_workspace("Interpolation")
                self.root.update()
                for target in targets:
                    control = getattr(self.ui, target)
                    self.inside(control)
                if not legacy_only:
                    for name in ("cancel_active_button","cancel_queue_button","cancel_button","result_button"):
                        action = getattr(self.ui, name)
                        assert action.instate(["disabled"]) and not action.winfo_ismapped(), name
                    assert self.ui.viewport.winfo_height() >= 160
                    self.ui.show_workspace("Render queue")
                    self.root.update()
                    assert self.ui.filter_empty.winfo_ismapped()
                    self.ui.show_workspace("Encoding")
                    self.root.update()
                    self.inside(self.ui.dest)
                    self.ui.show_workspace("Settings")
                    self.root.update()
                    self.inside(self.ui.gpu_box)
        self.root.tk.call("tk", "scaling", previous)
        print("Native geometry: key controls fully visible across window sizes and Tk scales")

    def settings_workflow(self):
        ui = self.ui
        ui.advanced()
        ui.setup_button.invoke()
        if "--offscreen" in sys.argv:
            ui.setup_window.attributes("-alpha", 0.0)
        self.root.update()
        assert ui.tabs["Settings"].winfo_ismapped() and ui.setup_window.winfo_ismapped()
        assert ui.gpu_box.winfo_ismapped() and ui.update_button.winfo_ismapped()

        def controls(parent):
            for child in parent.winfo_children():
                yield child
                yield from controls(child)

        widgets = list(controls(self.root))
        for variable in (ui.model, ui.preset, ui.audio, ui.protect_cuts, ui.gpu, ui.anti_warp):
            bound = [w for w in widgets if w.winfo_class() in ("TCombobox", "TCheckbutton")
                     and str(w.cget("variable" if w.winfo_class() == "TCheckbutton" else "textvariable"))
                     == str(variable)]
            assert len(bound) == 1, bound
        assert ui.demo.winfo_manager()
        assert not any(w.winfo_class() == "TButton" and w.cget("text").strip() in
                       ("Sample clip", "Tools and setup", "Change") for w in widgets)
        ui.gpu_box.set("3")
        ui.gpu_box.event_generate("<<ComboboxSelected>>")
        assert ui.render_options()[3] == 3 and "3" in ui.device_label.cget("text")
        ui.gpu_box.set("Auto")
        assert ui.render_options()[3] is None
        folder = (self.app.output / "new export folder").resolve()
        folder.mkdir()
        ui.show_workspace("Encoding")
        with patch.object(desktop.filedialog, "askdirectory", return_value=str(folder)) as choose:
            ui.dest.invoke()
            choose.assert_called_once()
        assert self.app.output == folder and ui.path_label.get() == str(folder)
        with patch.object(desktop, "open_path") as open_folder:
            ui.open_folder.invoke()
            open_folder.assert_called_once_with(folder)
        ui.setup_window.destroy()
        ui.show_workspace("Interpolation")
        print("One control per render setting, GPU selection, setup and output folder passed")

    def preview_and_export(self):
        assert self.ui.go.instate(["disabled"])
        choices = tuple(self.ui.inline_model.cget("values"))
        assert any("VapourSynth" in name for name in choices), choices
        assert not any("DAIN" in name or "4.23" in name or "4.24" in name for name in choices), choices
        assert choices[0].startswith("RIFE 4.26 · NCNN / Vulkan"), choices
        with patch.object(desktop.filedialog, "askopenfilenames", return_value=(str(self.source),)):
            self.button("pick")
        self.spin(lambda: not self.ui.preview_pending and self.ui.preview_results,
                  "Source FPS preview did not return")
        assert self.ui.rate_source.cget("text") == "24"
        for f in (2, 3, 4, 8, 16, 2):
            self.ui.factorbox.current(self.ui.factors().index(f))
            self.ui.factorbox.event_generate("<<ComboboxSelected>>")
            self.root.update()
            assert self.ui.rate_summary()[1] == [Fraction(24 * f)]
            assert self.ui.rate_output.cget("text") == str(24 * f), f
            assert self.ui.render_options()[7] == (f == 2)
        self.ui.factor.set("FPS")
        self.ui.target.set("60")
        assert not self.ui.render_options()[7]
        self.root.update()
        assert self.ui.rate_summary()[1] == [Fraction(60)]
        assert self.ui.compare.instate(["!disabled"])
        self.ui.target.set("23")
        assert self.ui.go.instate(["disabled"])
        self.ui.factor.set("2×")
        self.button("go")
        job = self.spin(lambda: self.active(status="done") or self.active(status="failed"),
                        "Export did not finish", timeout=35)
        assert job.status == "done", self.ui.current_jobs()
        assert verify_output(job.output, self.source, 2, True) == (96, Fraction(48))
        self.button("result_button", click=False)
        self.inside(self.ui.pick)
        assert self.ui.selected == [self.source], "The single source should stay available after export"
        print("Native backend list, 24 FPS source, multiplier preview and 48 FPS export passed")

    def studio_controls(self):
        """Exercise the visible source, rate selector and inspector as one workflow."""
        ui = self.ui
        self.root.geometry("850x580+0+0")
        self.root.update()
        ui.drop_videos([self.source.with_suffix(".txt")], 1)
        assert not ui.selected and ui.go.instate(["disabled"])
        ui.drop_videos([self.source], 1)
        self.spin(lambda: ui.poster is not None, "No thumbnail after import")
        assert 0 < ui.poster.width() <= 960 and 0 < ui.poster.height() <= 540
        self.inside(ui.pick)
        self.inside(ui.compare)
        ui.rate_buttons[2].invoke()
        self.root.update()
        assert ui.factor.get() == "4×" and ui.rate_output.cget("text") == "96"
        ui.rate_buttons[-1].invoke()
        ui.target.set("500")
        self.root.update()
        assert ui.targetbox.winfo_ismapped() and ui.go.instate(["disabled"])
        self.inside(ui.go)
        ui.target.set("60")
        self.root.update()
        assert ui.go.instate(["!disabled"])
        ui.inline_model.current(tuple(ui.models).index(ui.model.get()))
        ui.inline_model.event_generate("<<ComboboxSelected>>")
        ui.rate_details_button.invoke()
        self.root.update()
        assert len(ui.preview_tree.get_children()) == 1
        ui.preview_window.destroy()
        ui.clear.invoke()
        self.spin(lambda: not ui.transport.winfo_ismapped() and ui.pick.winfo_ismapped(),
                  "Source controls did not reset")
        assert not ui.selected and ui.poster is None and ui.go.instate(["disabled"])
        self.inside(ui.pick)
        assert not ui.current_jobs()
        print("Studio import, poster, compact controls, rate details and removal passed")

    def preview_feedback(self):
        """Thumbnail failures must not block a render or leak into the next selection."""
        ui = self.ui
        ui.preset.set("Match source")
        ui.control_state()
        assert "2×" in ui.rate_note.cget("text")
        ui.factor.set("4×")
        assert "2×" not in ui.rate_note.cget("text")
        ui.factor.set("2×")

        def stage_text():
            return [ui.viewport.itemcget(item, "text") for item in ui.viewport.find_all()
                    if ui.viewport.type(item) == "text"]

        gate = threading.Event()
        entered = threading.Event()

        def fail_poster(*args):
            entered.set()
            gate.wait(10)
            raise ValueError("Simulated thumbnail failure")

        with patch("pipeline._run", side_effect=fail_poster):
            ui.set_input_files([self.source])
            try:
                self.spin(lambda: entered.is_set() and "Loading preview…" in stage_text(),
                          "Thumbnail failure shown before decoding finished")
                assert ui.go.instate(["!disabled"])
                assert "color levels" in ui.rate_note.cget("text")
                stale = ui.poster_cancel
            finally:
                gate.set()
            self.spin(lambda: "No preview available" in stage_text(), "Failure left thumbnail loading")
            assert ui.go.instate(["!disabled"])

        rgb = self.source.with_name("rgb.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-n", "-i", str(self.source),
                        "-frames:v", "4", "-an", "-c:v", "libx264rgb", str(rgb)], check=True, timeout=15)
        ui.set_input_files([rgb])
        self.spin(lambda: ui.poster is not None, "RGB thumbnail was unavailable")
        assert "Lossless RGB" in ui.rate_note.cget("text")
        assert ui.go.instate(["!disabled"])
        current = ui.poster
        ui.events.put(("poster", (stale, b"P6\n1 1\n255\n\0\0\0")))
        self.spin(ui.events.empty, "Stale poster event was not processed")
        assert ui.poster is current
        ui.set_input_files([self.source, rgb])
        self.spin(lambda: not ui.preview_pending, "Batch preview stalled")
        assert "1 of 2" in ui.rate_note.cget("text") and "Lossless RGB" in ui.rate_note.cget("text")
        ui.factor.set("FPS")
        ui.target.set("500")
        assert "480" in ui.rate_note.cget("text") and ui.go.instate(["disabled"])
        assert not ui.current_jobs()
        print("Native preview loading, failure recovery, stale events and color fallback passed")

    def cancel_interpolating(self):
        # Check a real child is killed and partial frames aren't published, not just status labels.
        processes = []
        spawn = subprocess.Popen

        def wrap(*args, **kwargs):
            process = spawn(*args, **kwargs)
            if args and isinstance(args[0], (list, tuple)) and Path(args[0][0]) in (self.exe, self.app.native.exe):
                processes.append(process)
            return process

        self.deselect()
        with patch.object(subprocess, "Popen", wrap):
            self.submit()
            job = self.spin(lambda: self.active(status="interpolating") if processes else None,
                            "RIFE child did not start")
            assert not self.ui.tree.selection()
            assert self.ui.monitor_job == job.id or self.ui.follow
            self.button("cancel_active_button")
            assert job.cancel.is_set(), "Active cancel did not signal the current render"
            self.verify_cancelled(job)
            assert len(processes) == 1 and processes[0].poll() is not None, processes
        print("Native active Cancel: no selection, RIFE child stopped, scratch removed")

    def cancel_stage(self, phase, symbol):
        entered = threading.Event()
        release = threading.Event()

        def gate(*args, **kwargs):
            entered.set()
            cancellable = kwargs.get("cancelled")
            if cancellable is None and phase != "probing":
                cancellable = args[-1]
            until = time.monotonic() + 18
            while not release.is_set():
                if callable(cancellable) and cancellable():
                    raise InterruptedError()
                if time.monotonic() > until:
                    raise AssertionError(f"{phase} gate stuck")
                time.sleep(.015)
            if phase == "probing":
                # Probing is finite but may not itself be interruptible; returning lets the worker
                # observe cancellation before output. The probe below has no file/GPU workload.
                return {"width": 160, "height": 96, "fps": "24", "duration": 2.0}
            raise InterruptedError()

        self.deselect()
        # Streaming runs encode() while the job is still interpolating. Exercise
        # the separate encoding stage via the application's low-memory path.
        resources = (patch.object(backend, "system_resources", return_value=(4, 1536))
                     if phase == "encoding" else contextlib.nullcontext())
        with resources, patch.object(backend, symbol, gate):
            try:
                self.submit()
                job = self.spin(lambda: self.active(status=phase) if entered.is_set() else None,
                                f"No job stopped in {phase} gate")
                self.button("cancel_active_button")
                assert job.cancel.is_set(), phase
                release.set()
                self.verify_cancelled(job)
            finally:
                release.set()
        print(f"Native cancel from {phase}: no published output; scratch cleaned")

    def wait_idle(self):
        self.spin(lambda: not self.ui.is_importing() and
                  all(j["status"] in backend.TERMINAL for j in self.ui.current_jobs()),
                  "App never returned to idle")

    def cancel_selected_queued(self, base, *, entire_queue=False):
        first, second = (base / "active demo.mp4", base / "queued demo.mp4")
        for destination in (first, second):
            shutil.copyfile(self.source, destination)
        active_gate = threading.Event()

        def halt(*args, **kwargs):
            active_gate.set()
            cancelled = kwargs.get("cancelled") or args[-1]
            limit = time.monotonic() + 18
            while not cancelled():
                if time.monotonic() > limit:
                    raise AssertionError("Testing decode did not receive cancellation")
                time.sleep(.015)
            raise InterruptedError()

        self.deselect()
        with patch.object(backend, "decode", halt):
            self.submit([first, second])
            running = self.spin(lambda: self.active(status="decoding", name=first.stem) if active_gate.is_set() else None,
                                "First item never started")
            queued = self.spin(lambda: self.active(status="queued", name=second.stem), "Second item never queued")
            self.spin(lambda: not self.ui.is_importing() and self.ui.tree.exists(queued.id), "Second item wasn't visible")
            if entire_queue:
                with patch.object(desktop.messagebox, "askyesno", return_value=False) as confirm:
                    self.button("cancel_queue_button")
                    assert confirm.call_count == 1 and not running.cancel.is_set() and not queued.cancel.is_set()
                with patch.object(desktop.messagebox, "askyesno", return_value=True) as confirm:
                    self.button("cancel_queue_button")
                    assert confirm.call_count == 1 and running.cancel.is_set() and queued.cancel.is_set()
            else:
                self.ui.tree.selection_set(queued.id)
                self.ui.tree.event_generate("<<TreeviewSelect>>")
                self.root.update()
                self.button("cancel_button")
                assert queued.cancel.is_set(), "Cancel selected did not signal selected queued item"
                assert not running.cancel.is_set(), "Cancel selected affected the active render"
                self.deselect()
                self.button("cancel_active_button")
            self.verify_cancelled(running)
            self.verify_cancelled(queued)
        if entire_queue:
            print("Native Cancel queue: decline leaves both jobs running/queued; confirm stops both")
        else:
            print("Native selected Cancel: queued item cancels independently of active render")

    def cancel_importing(self, base, concurrent=False):
        first, second = (base / "interrupted import.mp4", base / "never enqueued.mp4")
        for destination in (first, second):
            shutil.copyfile(self.source, destination)
        entered = threading.Event()
        release = threading.Event()

        def hold_import(path, job, *_args, **_kwargs):
            # Partially written file in scratch proves cleanup, no private source modified.
            job.input.write_bytes(b"partial import test")
            entered.set()
            wait = time.monotonic() + 18
            while not (job.cancel.is_set() or release.is_set()):
                if time.monotonic() > wait:
                    raise AssertionError("Import test did not receive cancellation")
                time.sleep(.015)
            raise InterruptedError("Import cancelled.")

        self.deselect()
        active = None
        with contextlib.ExitStack() as patches:
            if concurrent:
                def block_decode(*args, **kwargs):
                    cancelled = kwargs.get("cancelled") or args[-1]
                    end = time.monotonic() + 18
                    while not cancelled() and time.monotonic() < end:
                        time.sleep(.015)
                    raise InterruptedError()
                patches.enter_context(patch.object(backend, "decode", block_decode))
                self.submit()
                active = self.spin(lambda: self.active(status="decoding"),
                                   "No render active when starting subsequent import")
                self.spin(lambda: not self.ui.is_importing(), "First import still busy")
            patches.enter_context(patch.object(desktop, "stage_local", hold_import))
            try:
                self.submit([first, second])
                job = self.spin(lambda: self.active(name=first.stem) if entered.is_set() else None,
                                "No current import detected")
                assert self.ui.is_importing() and not self.ui.tree.selection()
                self.button("cancel_import_button" if concurrent else "cancel_active_button")
                assert self.ui.stop_import.is_set() and job.cancel.is_set(), "Import cancel did not signal import and batch"
                release.set()
                self.verify_cancelled(job)
                if active:
                    assert not active.cancel.is_set(), "Stopping import affected otherwise active render"
                    self.button("cancel_active_button")
                    self.verify_cancelled(active)
                self.wait_idle()
                assert not self.active(name=second.stem), "Remaining item queued after cancelling batch import"
                assert first.read_bytes() == second.read_bytes() == self.source.read_bytes()
            finally:
                release.set()
        description = "separate concurrent import" if concurrent else "prominent import-only control"
        print(f"Native cancel import ({description}): copy stopped, untouched source, remainder not queued")

    def close(self):
        with contextlib.suppress(tk.TclError):
            self.ui.stop_import.set()
            self.ui.poster_cancel.set()
            self.ui.preview_cancel.set()
            self.app.shutdown()
            if self.ui.importer:
                self.ui.importer.join(timeout=3)
            for handle in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(handle)
            self.root.destroy()


def main():
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise SystemExit("FFmpeg and ffprobe are required")
    installed = "--installed-vulkan" in sys.argv
    if not installed and not (sys.platform.startswith("linux") or sys.platform == "darwin"):
        raise SystemExit("Use --installed-vulkan on Windows; the fake CLI requires POSIX.")
    cases = ("studio", "settings", "feedback", "preview-export", "interpolate", "probe", "decode", "encode", "queued", "queue-all",
             "import", "import-parallel")
    selected = sys.argv[sys.argv.index("--case")+1] if "--case" in sys.argv else None
    legacy = "--layout-only" in sys.argv
    changes = "--without-layout" not in sys.argv
    if selected is None:
        # One Tcl interpreter per process: widget teardown while the next process
        # starts job threads must never trigger a different thread's Tk finalizers.
        cases_to_run = (("layout",) if changes else ()) + (() if legacy else cases)
        for case in cases_to_run:
            subprocess.run([sys.executable, "-B", "-u", __file__, "--case", case,
                            *(["--layout-only"] if legacy else []),
                            *(["--offscreen"] if "--offscreen" in sys.argv else []),
                            *(["--installed-vulkan"] if installed else [])], check=True, timeout=60)
        print("Native QA suite PASS (real Tk and FFmpeg; no throughput benchmark)")
        return
    if selected not in cases + ("layout",):
        raise SystemExit("Unknown test case " + selected)
    with tempfile.TemporaryDirectory(prefix="riftdesk-native-qa-") as tmp:
        base = Path(tmp)
        if installed:
            bundle = ROOT / "bin" / "vulkan426"
            model = bundle / "rife-v4.26"
            exe = bundle / ("rife-ncnn-vulkan.exe" if sys.platform == "win32" else "rife-ncnn-vulkan")
            if not exe.is_file() or not model.is_dir():
                raise SystemExit("Set up RIFE 4.26 Vulkan under bin/vulkan426 before running this suite.")
        else:
            model = base / "rife-v4.26"
            model.mkdir()
            for name in ("flownet.param", "flownet.bin"):
                (model / name).write_bytes(b"Offline test fixture, not a real model.")
            exe = base / "simulated-rife"
            exe.write_text(FAKE_CLI.replace("time.sleep(.023)", "time.sleep(.060)"), encoding="utf-8")
            exe.chmod(0o755)
        source = synthetic(base, "24", 48)
        job_dir = base / selected
        tester = DisplayTests(job_dir, model, exe, source)
        try:
            if selected == "layout":
                tester.layout(legacy_only=legacy)
            elif selected == "studio":
                tester.studio_controls()
            elif selected == "settings":
                tester.settings_workflow()
            elif selected == "feedback":
                tester.preview_feedback()
            elif selected == "preview-export":
                tester.preview_and_export()
            elif selected == "interpolate":
                tester.cancel_interpolating()
            elif selected in ("probe", "decode", "encode"):
                phase = {"probe": "probing", "decode": "decoding", "encode": "encoding"}[selected]
                tester.cancel_stage(phase, selected)
            elif selected in ("queued", "queue-all"):
                tester.cancel_selected_queued(job_dir, entire_queue=selected == "queue-all")
            elif selected in ("import", "import-parallel"):
                tester.cancel_importing(job_dir, concurrent=selected == "import-parallel")
        finally:
            tester.close()
    print("Native QA PASS (synthetic video, real Tk/FFmpeg, "
          + ("installed" if installed else "simulated") + " RIFE)")


if __name__ == "__main__":
    main()
