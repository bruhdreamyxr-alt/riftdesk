import io
from pathlib import Path
import struct
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vulkan_profile as vp
import vulkan_stream as stream


class FakeProcess:
    def __init__(self, payload):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(payload)
        self.killed = False

    def kill(self):
        self.killed = True

    def poll(self):
        return 1 if self.killed else None

    def wait(self, timeout):
        return 0


class AdaptiveNativeTests(unittest.TestCase):
    def key(self, **overrides):
        values = dict(model=Path("model"), gpu=0, width=1920,
                      height=1080, n=601, count=1202, queue_count=2,
                      available_mib=9000, antiwarp=0, smooth=False,
                      predictions=600)
        values.update(overrides)
        return vp.native_key(**values)

    def test_context_does_not_mix_critical_workload_dimensions(self):
        baseline = self.key()
        for changed in (
            dict(model="another-model"), dict(gpu=None), dict(gpu=1),
            dict(width=1080, height=1920), dict(width=1280, height=720),
            dict(n=601, count=2404), dict(antiwarp=2),
            dict(available_mib=3500), dict(queue_count=1),
            dict(predictions=50), dict(predictions=300)
        ):
            with self.subTest(changed=changed):
                self.assertNotEqual(baseline, self.key(**changed))
        self.assertNotEqual(self.key(count=2404, antiwarp=4, smooth=True),
                            self.key(count=2404, antiwarp=4, smooth=False))
        # Ratios are reduced; comparable duration buckets intentionally share.
        self.assertEqual(self.key(n=800, count=1600, predictions=799), baseline)

    def test_memory_and_queue_caps_never_exceed_caller(self):
        def cap(limit=2, queues=2, width=1920, height=1080, cpus=12, mem=8192):
            return vp.native_limit(limit, queues, width, height, cpus, mem)
        for args in (
            dict(limit=1), dict(queues=1), dict(cpus=5), dict(mem=None),
            dict(mem=4095), dict(width=3840, height=2160, mem=32000),
            dict(width=1280, height=720, mem=3071)
        ):
            self.assertEqual(cap(**args), 1, args)
        self.assertEqual(cap(mem=4096), 2)
        self.assertEqual(cap(width=1280, height=720, mem=3072), 2)

    def add(self, key, lanes, rate, frames=600):
        vp.record_run(key, lanes, frames, frames/rate, 2, sustained=True,
                      expected=frames, wait_ratio=.65)

    def select(self, key, frames=600):
        return vp.select_threads(key, 2, 2, frames=frames, sustained=True)

    def test_sustained_requires_two_baselines_and_learns_one_lane(self):
        key = object()
        for _ in range(2):
            self.assertEqual(self.select(key), 2)
            self.add(key, 2, 10)
        for _ in range(2):
            self.assertEqual(self.select(key), 1)
            self.add(key, 1, 13)
        self.assertEqual(self.select(key), 1)
        # The stale alternative gets periodic real-job re-evaluation.
        for _ in range(6):
            self.assertEqual(self.select(key), 1)
            self.add(key, 1, 13)
        self.assertEqual(self.select(key), 2)

    def test_failed_exploration_does_not_repeat_without_new_baseline(self):
        key = object()
        for _ in range(2):
            self.add(key, 2, 10)
        self.assertEqual(self.select(key), 1)
        self.assertEqual(self.select(key), 2)  # abandoned probe, no rate
        self.add(key, 2, 10)
        self.assertEqual(self.select(key), 1)

    def test_outlier_or_small_difference_does_not_switch(self):
        for single in ([1000, 9], [10.4, 10.4]):
            key=object()
            for _ in range(2):
                self.add(key, 2, 10)
            for rate in single:
                self.add(key, 1, rate)
            self.assertEqual(self.select(key), 2)

    def test_two_lane_cold_outlier_does_not_promote_slower_one_lane(self):
        key=object()
        self.add(key,2,1);self.add(key,2,10)
        self.add(key,1,9);self.add(key,1,9)
        self.assertEqual(self.select(key),2)

    def test_invalid_native_measurements_never_promote_probe(self):
        key=object()
        for frames, expected, elapsed, wait in (
            (60,600,10,.8), (600,600,float("nan"),.8),
            (600,600,30,.03), (600,600,.01,.8),
            (900,600,30,.8), (600,600,30,None)
        ):
            vp.record_run(key, 2, frames, elapsed, 2, sustained=True,
                          expected=expected, wait_ratio=wait)
        self.assertEqual(self.select(key), 2)
        self.assertEqual(self.select(key), 2)

    def test_native_frame_budget_respects_sources_final_hold_and_cuts(self):
        self.assertEqual(stream.prediction_budget(2,8),3)
        self.assertEqual(stream.prediction_budget(2,8,{1,3,8}),2)
        self.assertEqual(stream.prediction_budget(10,20),9)
        self.assertEqual(stream.prediction_budget(3,5),3)

    def _render(self, *, memory=8192, end_memory=8192, queues=2, holds=(),
                footer=9, antiwarp=2, cancelled=lambda:False):
        worker=stream.VulkanWorker(".")
        self.addCleanup(worker.close)
        payload = struct.pack("<II",0x52444630,queues)+bytes(20*2*2*3)+struct.pack("<II",0x52444631,footer)
        proc=FakeProcess(payload)
        selected=[]
        with patch.object(stream.subprocess,"Popen",return_value=proc), \
             patch.object(stream,"system_resources",side_effect=[(12,memory),(12,end_memory)]), \
             patch.object(vp,"select_threads",wraps=vp.select_threads) as choose, \
             patch.object(vp,"record_run") as learn:
            result=list(worker._render(Path("model"),Path("clip"),2,2,10,20,0,
                      "2:2:2",holds,lambda *_:None,cancelled,selected.append,
                      threading.Event(),antiwarp=antiwarp))
            self.assertEqual(len(result),20)
            return selected,choose.call_args,learn.call_args

    def test_real_render_entry_uses_profile_and_completed_footer(self):
        chosen,select,record=self._render()
        self.assertEqual(chosen,[2])
        self.assertTrue(select.kwargs["sustained"])
        self.assertEqual(select.kwargs["frames"],9)
        self.assertIsNotNone(record)
        self.assertEqual(record.args[2],9)
        self.assertEqual(record.kwargs["expected"],9)
        self.assertIn(2,record.args[0])  # antiwarp mode separate
        self.assertEqual(record.args[0],select.args[0])

    def test_render_under_pressure_or_changing_memory_never_learns(self):
        chosen,_,learn=self._render(memory=2048)
        self.assertEqual(chosen,[1])
        self.assertIsNone(learn)
        chosen,_,learn=self._render(queues=1)
        self.assertEqual(chosen,[1])
        self.assertIsNone(learn)
        chosen,_,learn=self._render(memory=8192,end_memory=5000)
        self.assertEqual(chosen,[2])
        self.assertIsNone(learn)

    def test_cut_heavy_render_does_not_consume_exploration(self):
        chosen,select,record=self._render(holds={2,4,6})
        self.assertEqual(chosen,[2])
        self.assertIsNone(select)
        self.assertIsNone(record)


if __name__ == "__main__":
    unittest.main()
