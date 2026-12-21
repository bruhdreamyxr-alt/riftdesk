"""Offline acceptance check invoked by RiftDesk.exe --verify-bundle NEW_DIRECTORY."""
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def check(folder):
    import desktop
    from anti_warp import AdaptiveAntiWarp
    assert AdaptiveAntiWarp(1920, 1080).local is not None
    import tkinter as tk
    from latest import _SHA256
    import hashlib
    assert Path(sys.executable).is_relative_to(ROOT)
    assert all(Path(x).resolve().is_relative_to(ROOT) for x in sys.path)
    assert hashlib.sha256((ROOT / "Practical-RIFE/train_log/flownet.pkl").read_bytes()).hexdigest() == _SHA256
    root = tk.Tk()
    root.withdraw()
    args = desktop.parse_args(["--output", str(folder / "exports"), "--scratch", str(folder / "tmp")])
    app = desktop.App(args)
    try:
        gui = desktop.Desktop(root, args, app)
        root.update_idletasks()
        gui.advanced()
        gui.setup()
        root.update_idletasks()
        gui.setup_window.destroy()
        gui.advanced_window.destroy()
        for tool in (app.ffmpeg, app.ffprobe, app.rife426, app.dain, app.vspipe):
            assert tool and Path(tool).resolve().is_relative_to(ROOT) and Path(tool).is_file(), tool
        assert app.native.exe.is_file()
        assert len(app.vulkan_choices) == 7 and "v46" not in app.vulkan_choices
        order = [model["id"] for model in app.config()["models"]]
        assert order[:5] == ["v426", "rife-v4.26-large", "v426cuda", "v426trt", "rifevs"], order
        assert not any(key.startswith("rife-v4.22") for key in order)
        assert gui.preset.get() == "Match source"
        assert app.vs_ready and app.dain_ready
        sample = ROOT / "Samples/RiftDesk Demo 12fps.mp4"
        source = folder / "short clip.mp4"
        subprocess.run([app.ffmpeg, "-nostdin", "-v", "error", "-n", "-i", str(sample), "-frames:v", "3",
                        "-vf", "scale=160:96", "-an", "-c:v", "libx264", str(source)], check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=20)
        with (folder / "checks.jsonl").open("x", encoding="utf-8") as log:
            for key in ["v426", "rifevs", "dain", *app.variants]:
                clip = sample if key == "v426" else source
                job = app.register(clip.name, key, 2, "match source", None, True, 0)
                job.input = clip
                job.anti_warp = key == "v426"
                job.protect_cuts = False
                app.perform(job)
                result = {"model": key, "status": job.status, "message": job.message, "frames": job.frames}
                result["streaming"] = "interpolate_and_encode" in job.stageSeconds
                result["warnings"] = job.warnings
                if job.output:
                    props = desktop.probe(app.ffprobe, job.output)
                    result["fps"] = props["fps"]
                    result["audio"] = props["has_audio"]
                print(json.dumps(result), file=log, flush=True)
                assert job.status == "done" and job.frames == (48 if key == "v426" else 6), result
                assert Fraction(props["fps"]) == 24
                assert props["pix_fmt"] == desktop.probe(app.ffprobe, clip)["pix_fmt"]
                if key == "v426":
                    assert props["has_audio"]
                    if result["streaming"]:
                        assert job.antiWarpChecked > 0
        assert not any(app.scratch.iterdir())
    finally:
        app.shutdown()
        root.destroy()


if __name__ == "__main__":
    folder = Path(sys.argv[1]).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    try:
        check(folder)
    except Exception:
        (folder / "failure.txt").write_text(traceback.format_exc(), encoding="utf-8")
        sys.exit(1)
    (folder / "passed.txt").write_text("OK\n", encoding="ascii")
