from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
import unittest

from storage_guard import (GIB, MIB, StorageError, check_space, check_free_floor,
                           estimate_storage, png_frame_upper_bound, rgb_avi_frame_bytes)


class StorageGuardTests(unittest.TestCase):
    def info(self, **values):
        data = dict(width=1920, height=1080, fps="24", duration=1.125,
                    estimated_frames=27, has_audio=True, container="avi",
                    video_codec="rawvideo", pix_fmt="bgr24",
                    audio_codec="pcm_s16le", audio_sample_rate=48000, audio_channels=2)
        data.update(values)
        return data

    def test_avi_payload_exact_padding_and_audio(self):
        info = self.info(width=3, height=2)
        plan = estimate_storage(info, 2, "match source", source_count=27, output_count=54,
                                source_bytes=168_186_524)
        self.assertEqual(rgb_avi_frame_bytes(3, 2), 24)
        self.assertEqual(plan.output_exact_video_bytes, 24*54)
        self.assertGreaterEqual(plan.audio_bytes, 216_000)
        self.assertGreater(plan.output_bytes, plan.output_exact_video_bytes + plan.audio_bytes)
        self.assertTrue(plan.output_count_exact)
        self.assertEqual(plan.total_scratch_bytes, plan.source_bytes+plan.decoded_bytes+plan.rendered_bytes)
        self.assertEqual(plan.total_bytes, plan.total_scratch_bytes+plan.output_bytes)

    def test_compressed_estimates_labeled_and_reserve_larger(self):
        info = self.info(container="mp4", video_codec="h264")
        lossy = estimate_storage(info, 4, "balanced", source_count=27)
        lossless = estimate_storage(info, 4, "lossless rgb", source_count=27)
        self.assertIsNone(lossy.output_exact_video_bytes)
        self.assertIn("estimated", lossy.output_kind)
        self.assertGreater(lossy.output_bytes, lossy.output_estimate_bytes)
        self.assertGreater(lossless.output_bytes, lossy.output_bytes)
        self.assertGreater(lossless.output_bytes, 1920*1080*3*108)

    def test_fractional_rate_exact_rounding_and_preview_cap(self):
        plan = estimate_storage(self.info(), 2, "rgb avi", target_fps=65, source_count=6)
        self.assertEqual(plan.target_rate, Fraction(65))
        self.assertEqual(plan.output_frames, 16)
        self.assertTrue(plan.output_count_exact)
        preview = estimate_storage(self.info(duration=3600, estimated_frames=86400), 8,
                                   "rgb avi", preview_seconds=.25)
        self.assertEqual((preview.source_frames, preview.output_frames), (6, 48))
        self.assertEqual(preview.audio_bytes, 0)

    def test_fallback_reserved_even_before_decode(self):
        plan = estimate_storage(self.info(), 8, "balanced")
        self.assertGreaterEqual(plan.source_frames, 27)
        self.assertFalse(plan.source_count_exact)
        self.assertGreater(plan.rendered_bytes, plan.decoded_bytes)
        self.assertGreater(png_frame_upper_bound(1920,1080), 1920*1080*3)
        requirements = plan.requirements("scratch", "output", include_source=False, include_decoded=False)
        self.assertEqual(requirements[0][1], plan.rendered_bytes)

    def test_same_volume_does_not_double_count_floor_but_combines_requirements(self):
        disk = lambda _: SimpleNamespace(free=10*GIB)
        vol = lambda _: "C"
        budgets = check_space([("scratch",2*GIB), ("output",3*GIB)],
                              floor=5*GIB,disk_usage=disk,volume_id=vol)
        self.assertEqual(len(budgets),1)
        self.assertEqual(budgets[0].remaining,5*GIB)
        with self.assertRaisesRegex(StorageError,"Not enough free space"):
            check_space([("scratch",3*GIB),("output",3*GIB)], floor=5*GIB,
                        disk_usage=disk,volume_id=vol)

    def test_separate_volumes_each_keep_floor(self):
        disk = lambda _: SimpleNamespace(free=9*GIB)
        vol = lambda p: str(p)
        budgets = check_space([("scratch",3*GIB), ("output",3*GIB)],
                              floor=5*GIB,disk_usage=disk,volume_id=vol)
        self.assertEqual(len(budgets),2)
        self.assertTrue(all(b.remaining==6*GIB for b in budgets))

    def test_free_space_check_fail_closed_and_periodic_floor(self):
        def bad(_):
            raise OSError("offline drive")
        with self.assertRaisesRegex(StorageError,"Could not verify"):
            check_space([("scratch",0)],disk_usage=bad,volume_id=lambda _:1)
        with self.assertRaises(StorageError):
            check_free_floor("scratch",floor=GIB,
                             disk_usage=lambda _:SimpleNamespace(free=GIB-1),
                             volume_id=lambda _:1)
        self.assertEqual(check_free_floor("scratch",floor=GIB,
                         disk_usage=lambda _:SimpleNamespace(free=GIB),
                         volume_id=lambda _:1)[0].remaining,GIB)

    def test_lowest_reported_same_volume_free_wins(self):
        def disk(path):
            return SimpleNamespace(free=9*GIB if path.name=="scratch" else 8*GIB)
        with self.assertRaises(StorageError):
            check_space([("scratch",2*GIB),("output",2*GIB)],floor=5*GIB,
                        disk_usage=disk,volume_id=lambda _:1)

    def test_unknown_audio_reserve_and_audio_disabled(self):
        info=self.info(audio_sample_rate=None,audio_channels=None)
        plan=estimate_storage(info,2,"rgb avi",source_count=27)
        muted=estimate_storage(info,2,"rgb avi",source_count=27,audio=False)
        self.assertGreater(plan.audio_bytes,216_000)
        self.assertEqual(muted.audio_bytes,0)

    def test_invalid_or_negative_requirements(self):
        with self.assertRaises(ValueError):
            check_space([("scratch",-1)],disk_usage=lambda _:SimpleNamespace(free=10*GIB),
                        volume_id=lambda _:1)
        with self.assertRaises(ValueError):
            estimate_storage(self.info(),2,"rgb avi",target_fps=12)
