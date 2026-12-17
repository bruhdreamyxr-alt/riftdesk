"""CUDA-independent regression checks. These do not test real model inference."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import latest
from pipeline import FACTORS, MAX_OUTPUT_FRAMES


class LatestTest(unittest.TestCase):
    def test_grid(self):
        for factor in FACTORS:
            with self.subTest(factor=factor), tempfile.TemporaryDirectory() as folder:
                a = Path(folder) / "a"
                b = Path(folder) / "b"
                a.mkdir()
                b.mkdir()
                for i in range(1, 4):
                    latest._path(a, i).write_text(str(i - 1))
                completed = []
                latest._render(a, b, 3, factor, lambda p: float(p.read_text()),
                               lambda left, right, t: left * (1-t) + right * t,
                               lambda img, path: path.write_text(str(img)),
                               lambda n, total: completed.append((n, total)))
                self.assertEqual(completed, [(i, 3 * factor) for i in range(1, 3 * factor + 1)])
                for i in range(3 * factor):
                    self.assertAlmostEqual(float(latest._path(b, i + 1).read_text()), min(i / factor, 2))

    def test_high_grid_bounds_match_public_caps(self):
        self.assertEqual(latest._FACTORS, FACTORS)
        self.assertEqual(latest._MAX_OUTPUT_FRAMES, MAX_OUTPUT_FRAMES)
        for factor in FACTORS:
            n = MAX_OUTPUT_FRAMES // factor
            self.assertTrue(latest._valid_grid(n, factor))
            self.assertFalse(latest._valid_grid(n + 1, factor))
        self.assertFalse(latest._valid_grid(2, 7))

    def test_missing_and_spoofed_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertFalse(latest.usable(path))
            for file in latest._FILES:
                target = path / file
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(b"not real model files")
            self.assertIn("checkpoint", latest.unavailable_reason(path))

    def test_cancel_before_start(self):
        with self.assertRaises(InterruptedError):
            latest.interpolate_latest(None, None, None, 3, 2, None, None, lambda: True)

    def test_worker_missing_cuda(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(latest, "unavailable_reason", return_value=""):
            root = Path(tmp)
            src = root / "images"
            src.mkdir()
            latest._path(src, 1).write_bytes(b"Image")
            with self.assertRaisesRegex(RuntimeError, "setup|checkout"):
                latest.interpolate_latest(root, src, root / "out", 3, 2, None, None, lambda: False, timeout=10)

    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(latest, "unavailable_reason", return_value=""):
            root = Path(tmp)
            a, b = root / "in", root / "out"
            a.mkdir()
            b.mkdir()
            latest._path(a, 1).write_bytes(b"image")
            latest._path(b, 1).write_bytes(b"keep")
            with self.assertRaises(ValueError):
                latest.interpolate_latest(root, a, b, 3, 2, None, None, lambda: False)
            self.assertEqual(latest._path(b, 1).read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
