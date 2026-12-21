"""Worker/telemetry and cancellable probe tests; no real GPU/media access."""
from __future__ import annotations
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as p


class ResourcePolicy(unittest.TestCase):
    def test_caps_scale_with_pixels_and_ram(self):
        normal = p.video_workers(1920, 1080, 12, 8000)
        large = p.video_workers(3840, 2160, 12, 8000)
        scarce = p.video_workers(3840, 2160, 12, 1600)
        self.assertEqual(normal["decodeWrite"], 10)
        self.assertGreater(normal["decodeWrite"], large["decodeWrite"])
        self.assertGreater(large["decodeWrite"], scarce["decodeWrite"])
        self.assertEqual(scarce["decodeRead"], 1)
        self.assertEqual(scarce["decodeWrite"], 1)
        self.assertTrue(all(1 <= c <= 8 for k, c in normal.items() if k != "decodeWrite"))

    def test_extra_png_threads_require_hd_and_headroom(self):
        for w, h, cpus, ram in ((1920, 1080, 11, 8000), (1920, 1080, 12, None),
                               (1920, 1080, 12, 3800), (640, 480, 12, 8000)):
            self.assertLessEqual(p.video_workers(w, h, cpus, ram)["decodeWrite"], 8)
        self.assertEqual(p.video_workers(1920, 1080, 12, 5600)["decodeWrite"], 10)

    def test_single_cpu_and_unknown_memory(self):
        lite = p.video_workers(640, 360, 1, None)
        self.assertEqual(set(lite.values()), {1})
        unknown = p.video_workers(3840, 2160, 64, None)
        self.assertLessEqual(unknown["decodeWrite"], 2)
        self.assertLessEqual(unknown["encodeWrite"], 2)
        cpus, ram = p.system_resources()
        self.assertGreaterEqual(cpus, 1)
        self.assertTrue(ram is None or ram >= 0)

    def test_probe_cancels_child_after_start(self):
        real_popen = subprocess.Popen
        spawned = []
        def launch(_args, **kwargs):
            child = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            spawned.append(child)
            return child
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "dummy.mp4"
            src.write_bytes(b"fixture")
            start = time.monotonic()
            with patch.object(p.subprocess, "Popen", side_effect=launch):
                with self.assertRaises(InterruptedError):
                    p.probe("unused", src, lambda: time.monotonic() - start > .2)
            self.assertLess(time.monotonic() - start, 3)
            self.assertEqual(len(spawned), 1)
            self.assertIsNotNone(spawned[0].poll())


if __name__ == "__main__":
    unittest.main()
