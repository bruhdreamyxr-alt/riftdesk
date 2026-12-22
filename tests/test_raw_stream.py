"""Byte-accurate raw streaming checks, including real FFmpeg and a GPU-free VSPipe stub."""
from fractions import Fraction
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as p
import vs_stream as vs


def noop(*args):
    pass


class RawTests(unittest.TestCase):
    def test_vs_marks_last_source_before_each_scene_and_omits_output_pngs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src, dst = base / "source", base / "dest"
            src.mkdir()
            dst.mkdir()
            for filename in ("vspipe.exe", "rife.dll", "flownet.param", "flownet.bin"):
                (base / filename).write_bytes(b"fixture")
            with patch("engine._sequence", return_value=(32, 16)):
                stream = vs.vapoursynth_stream(base / "vspipe.exe", base / "rife.dll", base, src,
                                                dst, 12, 4, Fraction(12), None, "2:2:2", noop,
                                                lambda: False, cuts={2, 7, 12})
            script = (base / "riftdesk-raw.vpy").read_text(encoding="utf-8")
            self.assertEqual((stream.pixel_format, stream.count), ("gbrp", 48))
            self.assertIn("before_cuts = frozenset([0, 5, 10])", script)
            self.assertIn("prop='_SceneChangeNext'", script)
            self.assertIn("sc=True", script)
            self.assertNotIn("imwri.Write", script)

    def test_frames_validated_and_retry_starts_over(self):
        frames = [bytes(range(12)), bytes(12)]
        stream = p.RawFrameStream(lambda stop: iter(frames), 2, 2, 2)
        for _ in range(2):
            out = io.BytesIO()
            stream.write_to(out, threading.Event())
            self.assertTrue(stream.ready.is_set())
            self.assertEqual(out.getvalue(), b"".join(frames))
        for invalid in (frames[:1], frames * 2, [bytes(11), bytes(13)]):
            stream.factory = lambda stop: iter(invalid)
            with self.assertRaises(ValueError):
                stream.write_to(io.BytesIO(), threading.Event())
            self.assertFalse(stream.ready.is_set())

    def test_vs_watchdog_stops_stalled_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            for cancel in (True, False):
                stop = threading.Event()
                if cancel:
                    stop.set()
                with self.subTest(cancel=cancel):
                    args = [sys.executable, "-c", "import time; time.sleep(30)"]
                    frames = vs._read_frames(args, Path(tmp), 24, 2, noop, lambda: False, .2, stop)
                    if cancel:
                        self.assertEqual(list(frames), [])
                    else:
                        with self.assertRaises(TimeoutError):
                            list(frames)

    def test_vs_rejects_truncation_extra_bytes_and_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            for size, code in ((47, 0), (49, 0), (48, 1)):
                args = [sys.executable, "-c", f"import sys;sys.stdout.buffer.write(bytes({size}));sys.exit({code})"]
                with self.subTest(size=size, code=code), self.assertRaises((ValueError, RuntimeError)):
                    list(vs._read_frames(args, Path(tmp), 24, 2, noop, lambda: False, 5, threading.Event()))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class RawExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Rift RGB ")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.source, self.target = self.path / "in.mp4", self.path / "out.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=32x16:r=2:d=1",
                        "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-c:a", "aac",
                        str(self.source)], timeout=10, check=True)
        self.info = p.probe("ffprobe", self.source)
        self.info["source_frames"] = 2

    def export(self, stream):
        self.info["stream"] = stream
        p.encode("ffmpeg", self.source, self.path, self.target, self.info, 2,
                 "lossless rgb", 4, noop, lambda: False)

    def test_rgb_and_planar_gbr_stream_keep_audio_and_exact_colors(self):
        rgb = bytes(range(256)) * 6
        for fmt in ("rgb24", "gbrp"):
            with self.subTest(fmt=fmt):
                if fmt == "rgb24":
                    stream = p.RawFrameStream(lambda stop: [rgb] * 4, 32, 16, 4)
                else:
                    args = [sys.executable, "-c",
                            "import sys; r=bytes(range(256))*6; sys.stdout.buffer.write((r[1::3]+r[2::3]+r[::3])*4)"]
                    with patch("vs_stream._vs_script", return_value=(args, self.path, self.path, (32, 16), 4)):
                        stream = vs.vapoursynth_stream(None, None, None, None, None, 2, 2,
                                                       Fraction(2), None, "1:1:1", noop, lambda: False)
                self.export(stream)
                meta = p.probe("ffprobe", self.target)
                self.assertTrue(meta["has_audio"])
                self.assertEqual(meta["fps"], "4/1")
                self.assertAlmostEqual(meta["duration"], 1)
                actual = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(self.target),
                                                  "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], timeout=10)
                self.assertEqual(actual, rgb * 4)
                self.target.unlink()

    def test_producer_failure_after_last_frame_prevents_publication(self):
        def fail(stop):
            yield from [bytes(32 * 16 * 3)] * 4
            raise RuntimeError("producer exit error")

        with self.assertRaisesRegex(RuntimeError, "producer exit error"):
            self.export(p.RawFrameStream(fail, 32, 16, 4))
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.path.glob(".rift-*")))

    def test_raw_amf_failure_regenerates_frames_for_software_encoder(self):
        attempts = []
        def factory(stop):
            attempts.append(stop)
            return [bytes(32 * 16 * 3)] * 4

        run = p._run
        def try_encoder(executable, args, *params):
            if "h264_amf" in args:
                self.info["stream"].write_to(io.BytesIO(), threading.Event())
                raise p._ProcessFailure("unsupported hardware")
            return run(executable, args, *params)

        self.info["stream"] = p.RawFrameStream(factory, 32, 16, 4)
        with patch("pipeline._try_amf", return_value=True), patch("pipeline._run", side_effect=try_encoder):
            p.encode("ffmpeg", self.source, self.path, self.target, self.info, 2,
                     "fast", 4, noop, lambda: False)
        self.assertEqual(len(attempts), 2)
        self.assertTrue(self.info["encoder_fallback"])
        self.assertEqual(self.info["encoder_used"], "libx264")
        self.assertTrue(self.target.is_file())

    def test_abort_unblocks_producer_and_does_not_publish(self):
        started, stopped = threading.Event(), threading.Event()

        def blocked(stop):
            started.set()
            if stop.wait(5):
                stopped.set()
            return []

        self.info["stream"] = p.RawFrameStream(blocked, 32, 16, 4)
        with self.assertRaises(InterruptedError):
            p.encode("ffmpeg", self.source, self.path, self.target, self.info, 2,
                     "lossless rgb", 4, noop, started.is_set)
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.path.glob(".rift-*")))


if __name__ == "__main__":
    unittest.main()
