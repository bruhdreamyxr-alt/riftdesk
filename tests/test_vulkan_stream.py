import io
from pathlib import Path
import struct
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vulkan_stream as stream
from pipeline import cut_holds


class Process:
    def __init__(self, replies):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(replies)
        self.killed = False

    def kill(self):
        self.killed = True

    def poll(self):
        return 1 if self.killed else None

    def wait(self, timeout):
        return 0


class VulkanStreamTests(unittest.TestCase):
    def test_protocol_uses_utf16_units_and_one_based_cut_holds(self):
        folder = Path('video-🎬')
        data = stream.request(folder, 1920, 1080, 5000, 10417, 2, cut_holds({3754}, 5000, 10417))
        size = struct.unpack_from('<6i', data)[5]
        self.assertEqual(data[24:24+size*2].decode('utf-16le'), str(folder.resolve()))
        self.assertEqual(data[24+size*2+7819], 1)

    def test_reject_bad_fields(self):
        for n, total, workers, holds in [(0,4,1,{}),(2,33,1,{}),(2,4,3,{}),(2,4,1,{0:1})]:
            with self.assertRaises(ValueError):
                stream.request(Path('.'), 40, 40, n, total, workers, holds)

    def run_frames(self, worker):
        return list(map(bytes, worker._render(Path('m'),Path('test'),2,2,2,4,0,'2:2:2',{},
                   lambda *_:None,lambda:False,lambda *_:None,threading.Event())))

    def test_retains_one_worker_for_two_jobs(self):
        reply = bytes(range(48)) + struct.pack('<II', 0x52444631, 1)
        proc = Process(struct.pack('<II', 0x52444630, 2) + reply*2)
        worker = stream.VulkanWorker('.')
        with patch.object(stream.subprocess, 'Popen', return_value=proc) as launch:
            try:
                for _ in range(2):
                    self.assertEqual(b''.join(self.run_frames(worker)), bytes(range(48)))
                launch.assert_called_once()
            finally:
                worker.close()
        self.assertTrue(proc.killed)

    def test_prediction_reuse_budget_counts_unique_frames(self):
        size = 1920 * 1080 * 3
        with patch.object(stream, "system_resources", return_value=(12, 8192)):
            aliases = stream._prediction_reuse([0] * 1000, 4, size)
            self.assertEqual(len(aliases), 999 * 3)
            self.assertEqual(set(aliases.values()), {2, 3, 4})
            self.assertIsNone(stream._prediction_reuse(list(range(20)) * 2, 4, size))
        for available in (None, 2048, 2561):
            with patch.object(stream, "system_resources", return_value=(12, available)):
                self.assertIsNone(stream._prediction_reuse([0, 1, 0], 2, size))

    def test_loop_replays_only_exact_ordered_predictions_without_crossing_cut(self):
        # AB BA AB B|A AB B at 4x. Worker returns distinguishable placeholders
        # so dropping a frame, replaying a cut or reusing the mutable buffer fails.
        frames = [bytes([i]) * 12 for i in range(1, 25)]
        holds = cut_holds({5}, 6, 24)
        with patch.object(stream, "system_resources", return_value=(12, 8192)):
            replay = stream._prediction_reuse([0, 1, 0, None, 0, None], 4, 12)
        self.assertEqual(replay, {10:2, 11:3, 12:4, 18:2, 19:3, 20:4})
        reply = b''.join(frames) + struct.pack('<II', 0x52444631, 6)
        proc = Process(struct.pack('<II', 0x52444630, 2) + reply * 2)
        worker = stream.VulkanWorker('.')
        self.addCleanup(worker.close)
        with patch.object(stream.subprocess, 'Popen', return_value=proc):
            for _ in range(2):
                actual = list(map(bytes, worker._render(Path('m'), Path('test'), 2, 2, 6, 24, 0,
                    '2:2:2', holds, lambda *_: None, lambda: False, lambda *_: None, threading.Event(), replay)))
                self.assertEqual(actual, [frames[replay.get(i, i)-1] for i in range(1,25)])
                flags = proc.stdin.getvalue()[-24:]
                self.assertEqual({i for i, skip in enumerate(flags, 1) if skip}, set(holds) | set(replay))

    def test_missing_ack_invalidates_worker(self):
        proc = Process(struct.pack('<II', 0x52444630, 2) + bytes(56))
        worker = stream.VulkanWorker('.')
        with patch.object(stream.subprocess, 'Popen', return_value=proc):
            with self.assertRaises(stream.WorkerFailure):
                self.run_frames(worker)
        self.assertIsNone(worker.proc)
        self.assertTrue(proc.killed)

    def test_reference_graph_only(self):
        from native.fuse import fuse
        with self.assertRaises(ValueError):
            fuse(b'not the pinned RIFE graph')
