"""Exercise real FFmpeg streaming, scene detection and lossless publication on Windows."""
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import desktop
import engine
import pipeline as p


class RateTests(unittest.TestCase):
    def test_target_grid_and_cut_slots(self):
        self.assertEqual(p.output_frames(24, Fraction(24), Fraction(60)), 60)
        self.assertEqual(p.output_frames(24, Fraction(24000, 1001), Fraction(60)), 60)
        self.assertEqual(p.output_frames(3, 24, 60), 8)
        self.assertEqual(p.cut_holds({7}, 12, 48), {22: 6, 23: 6, 24: 6})
        self.assertEqual(p.cut_holds({2}, 4, 10), {2: 1, 3: 1})

    def test_windows_worker_budgets(self):
        gb = 1024**3
        self.assertEqual(engine.vulkan_threads(1280, 720, cpus=8, available_bytes=3*gb), "2:2:2")
        self.assertEqual(engine.vulkan_threads(1920, 1080, cpus=8, available_bytes=3*gb), "1:1:2")
        self.assertEqual(engine.vulkan_threads(640, 360, cpus=8, available_bytes=gb), "1:1:1")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class StreamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rift stream ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        model = self.root / "rife-v4.26"
        model.mkdir()
        for name in ("flownet.param", "flownet.bin"):
            (model / name).write_bytes(b"test")
        cli = self.root / "mock.exe"
        cli.touch()
        args = desktop.parse_args(["--output", str(self.root/"out"), "--scratch", str(self.root/"scratch"),
                                  "--rife426", str(cli), "--model-dir426", str(model)])
        self.app = app.App(args)
        self.addCleanup(self.app.shutdown)
        self.src = self.root / "source.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "color=black:s=160x90:r=12:d=1,drawbox=c=white:t=fill:enable='gte(t,0.5)'",
                        "-c:v", "libx264", str(self.src)], check=True, timeout=10)

    def job(self):
        job = self.app.register("source.mp4", "v426", 2, "lossless rgb", None, False, 0)
        job.input = self.src
        job.target_fps = Fraction(30)
        return job

    def run_job(self, job, parallel=True):
        with patch("app.system_resources", return_value=(8, 6000 if parallel else 1024)):
            self.app.perform(job)
        self.assertEqual(job.overlap, parallel)
        self.assertFalse(job.folder.exists())

    def test_protected_cut_lossless_rgb_and_serial_equivalence(self):
        raw = []
        for parallel in (True, False):
            job = self.job()
            self.run_job(job, parallel)
            self.assertEqual(job.status, "done", job.message)
            self.assertEqual((job.frames, job.targetRate, job.sceneCuts, job.encoder), (30, "30", 1, "libx264rgb"))
            rgb = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", str(job.output),
                                           "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], timeout=10)
            half = 160 * 90 * 3 * 15
            self.assertEqual(len(rgb), 2 * half)
            self.assertTrue(rgb == bytes(half) + bytes([255]) * half)
            raw.append(rgb)
        self.assertTrue(raw[0] == raw[1])

    def test_color_pixels_survive_lossless_rgb_stream(self):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=160x90:r=12:d=1", "-c:v", "libx264", str(self.src)],
                       check=True, timeout=10)
        job = self.job()
        job.protect_cuts = False
        def fill(*args, **kwargs):
            source, dest = args[2:4]
            count = kwargs["output_count"]
            for i in range(count):
                shutil.copyfile(source / f"{i*12//count + 1:08d}.png", dest / f"{i+1:08d}.png")
            return count
        def rgb(path):
            return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
                                            "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], timeout=10)
        with patch("app.interpolate", side_effect=fill):
            self.run_job(job)
        self.assertEqual(job.status, "done", job.message)
        images = rgb(self.src)
        size = 160 * 90 * 3
        expected = b"".join(images[n*size:(n+1)*size] for n in (i*12//30 for i in range(30)))
        self.assertTrue(rgb(job.output) == expected)

    def test_no_publication_if_backend_fails_after_writing(self):
        job = self.job()
        def fail(*args, **kwargs):
            engine.interpolate(*args, **kwargs)
            raise ValueError("post-write validation failed")
        with patch("app.interpolate", side_effect=fail):
            self.run_job(job)
        self.assertEqual(job.status, "failed")
        self.assertIn("post-write validation", job.message)
        self.assertFalse(list(self.app.output.iterdir()))

    def test_interrupted_producer_releases_waiting_encoder(self):
        job = self.job()
        entered = threading.Event()
        write = p.FrameStream.write_to
        def feed(*args):
            entered.set()
            return write(*args)
        def cancel(*args, **kwargs):
            self.assertTrue(entered.wait(5))
            job.cancel.set()
            raise InterruptedError
        with patch("pipeline.FrameStream.write_to", feed), patch("app.interpolate", side_effect=cancel):
            self.run_job(job)
        self.assertEqual(job.status, "cancelled")
        self.assertFalse(list(self.app.output.iterdir()))

    def test_explicit_cut_opt_out(self):
        job = self.job()
        job.protect_cuts = False
        with patch("app.interpolate", side_effect=ValueError("expected")) as backend:
            self.run_job(job)
        self.assertFalse(backend.call_args.kwargs["cuts"])
        self.assertEqual(job.sceneCuts, 0)


if __name__ == "__main__":
    unittest.main()
