import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine
import vulkan_profile as vp


class ProfileTests(unittest.TestCase):
    def test_ncNN_queue_family_and_count_are_distinct(self):
        meter = engine._Meter(3)
        meter.consume(io.BytesIO(b"[0 AMD Radeon (TM) Graphics]  queueC=1[2]  queueG=0[1]  queueT=2[1]\n"
                                 b"[1 Discrete GPU] queueC=5[1] queueG=0[4]\n"))
        self.assertEqual(meter.queues, {0: 2, 1: 1})
        with patch.dict(vp._devices, clear=True):
            vp.observe_queues(meter.queues)
            self.assertEqual(vp.known_queues(None), 1)
            self.assertEqual(vp.known_queues(0), 2)
            self.assertEqual(vp.known_queues(1), 1)
            self.assertIsNone(vp.known_queues(2))

    def test_calibration_stays_bounded_and_prefers_clear_winner(self):
        for single_rate, preferred in ((13, 1), (10.4, 2), (8, 2)):
            key = object()
            for workers in (2, 1, 2, 1):
                self.assertEqual(vp.select_threads(key, 2, 2, frames=16), workers)
                self.assertEqual(vp.select_threads(key, 2, 2, frames=5000), 2)
                rate = single_rate if workers == 1 else 10
                vp.record_run(key, workers, 16, 16 / rate, 2)
            self.assertEqual(vp.select_threads(key, 2, 2, frames=5000), preferred)
            self.assertEqual(vp.select_threads(key, 2, 1), 1)
            self.assertEqual(vp.select_threads(key, 1, 2), 1)

    def test_exclude_tiny_static_or_unusable_measurements(self):
        key = object()
        for frames, seconds in ((0, 1), (2, 10), (12, .01), (100, 10), (12, float("inf"))):
            vp.record_run(key, 2, frames, seconds, 2)
        self.assertEqual(vp.select_threads(key, 2, 2, frames=12), 2)


if __name__ == "__main__":
    unittest.main()
