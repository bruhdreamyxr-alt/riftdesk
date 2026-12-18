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
