"""Windows-compatible checks of the Vulkan input and output grids without a GPU."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine


def image(value):
    def chunk(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
    # Uncompressed DEFLATE produces the same PNG size for every value.
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress((b"\0" + bytes([value]) * 6) * 2, 0)) + chunk(b"IEND", b""))


class FrameReuse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.model = self.base / "rife-v4.26"
        self.src = self.base / "decoded"
        self.out = self.base / "rendered"
        for path in self.model, self.src, self.out:
            path.mkdir()
        self.exe = self.base / "rife.exe"
        self.exe.touch()
        for name in ("flownet.param", "flownet.bin"):
            (self.model / name).write_bytes(b"fixture")
        self.progress = []

    def render(self, values, factor=2, cancelled=lambda: False, **kwargs):
        for i, value in enumerate(values):
            engine._png(self.src, i).write_bytes(image(value))
        return engine.interpolate(self.exe, self.model, self.src, self.out, len(values), factor,
                                  None, "2:2:2", lambda *args: self.progress.append(args),
                                  cancelled, reuse=True, **kwargs)

    def verify(self, expected):
        self.assertEqual([p.read_bytes() for p in sorted(self.out.iterdir())],
                         [image(v) for v in expected])
        self.assertEqual(self.progress[-1][:2], (len(expected), len(expected)))
        self.assertEqual(sorted(self.progress), self.progress)
        self.assertFalse(list(self.base.glob("rift-pairs-*")))

    def test_static_cut_and_copy_fallback(self):
        with (patch.object(engine, "_run_backend") as worker,
              patch("engine.os.link", side_effect=OSError("Unsupported file system"))):
            self.assertEqual(self.render([0, 0, 255, 255], 4, cuts={3}), 16)
            worker.assert_not_called()
        self.verify([0] * 8 + [255] * 8)

    def test_static_fractional_grid(self):
        with patch.object(engine, "_run_backend") as worker:
            self.assertEqual(self.render([0, 255, 255], cuts={2}, output_count=8), 8)
            worker.assert_not_called()
        self.verify([0] * 3 + [255] * 5)

    def test_ordered_pairs_preserve_motion(self):
        def fake(args, cwd, dest, dims, total, progress, cancelled, timeout, label, *, publish):
            inputs = sorted(Path(args[args.index("-i") + 1]).iterdir())
            self.assertEqual([p.read_bytes() for p in inputs], [image(v) for v in (1, 2, 1, 3)])
            self.assertEqual(total, 8)
            # Unique labels for each synthesized midpoint.
            for i, v in enumerate((1, 12, 2, 21, 1, 13, 3, 3)):
                engine._png(dest, i).write_bytes(image(v))
                publish(i + 1)
                if i == 1:
                    self.assertTrue(engine._png(self.out, 3).is_file())
            return total
        with patch.object(engine, "_run_backend", side_effect=fake) as worker:
            self.assertEqual(self.render([1, 1, 2, 1, 2, 1, 3, 4], cuts={8}), 16)
            self.assertEqual(worker.call_count, 1)
        self.verify([1, 1, 1, 12, 2, 21, 1, 12, 2, 21, 1, 13, 3, 3, 4, 4])

    def test_fractional_motion_uses_direct_count(self):
        with patch.object(engine, "_run_backend", return_value=10) as worker:
            self.assertEqual(self.render([1, 1, 2, 2], output_count=10), 10)
        args = worker.call_args.args[0]
        self.assertEqual(Path(args[args.index("-i") + 1]), self.src)
        self.assertEqual(args[args.index("-n") + 1], "10")

    def test_rounded_count_has_only_originals(self):
        with patch.object(engine, "_run_backend") as worker:
            self.assertEqual(self.render([1, 2, 3], output_count=3), 3)
            worker.assert_not_called()
        self.verify([1, 2, 3])

    def test_reject_invalid_output_count(self):
        for value in (True, 1, 33, 2.5, 60_001):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.render([1, 2], output_count=value)

    def test_cancel_while_publishing(self):
        with self.assertRaises(InterruptedError):
            self.render([1, 1, 1], cancelled=lambda: engine._png(self.out, 0).exists())
        self.assertEqual(len(list(self.out.iterdir())), 1)
        self.assertFalse(list(self.base.glob("rift-pairs-*")))

    def test_ordered_progress(self):
        meter = engine._Meter(4)
        for i in (3, 2, 2):
            meter.mark(i)
        self.assertEqual(meter.contiguous(0), 0)
        meter.mark(1)
        self.assertEqual(meter.contiguous(0), 3)
        meter.mark(4)
        self.assertEqual(meter.contiguous(3), 4)


if __name__ == "__main__":
    unittest.main()
