"""Live preview must be read-only and never queue frames behind a slow scaler."""
import io
import shutil
import threading
import unittest
from unittest.mock import patch

from live_preview import LivePreview
from pipeline import RawFrameStream


class PreviewTests(unittest.TestCase):
    def test_disabled_or_busy_preview_leaves_reused_encoder_buffer_untouched(self):
        feed = LivePreview()
        stream = RawFrameStream(lambda _: iter(()), 2, 2, 2)
        buffer = bytearray(b"abc" * 4)
        def frames(_):
            yield buffer
            buffer[:] = b"xyz" * 4
            yield buffer
        stream.factory = frames
        info = dict(width=2, height=2)
        stream.preview = lambda n, frame, fmt: feed.sample("a", "ffmpeg", info, n, frame, fmt)
        stream.preview(0, buffer, "rgb24")
        self.assertIsNone(feed._worker)
        feed.viewport = (2, 2)
        gate = threading.Event()
        sink = io.BytesIO()
        def scale(command, **kwargs):
            gate.wait(3)
            return kwargs["input"]
        with patch("live_preview.subprocess.check_output", side_effect=scale) as calls:
            stream.write_to(sink, threading.Event())
            gate.set()
            feed._worker.join(5)
            self.assertEqual(calls.call_count, 1)
        self.assertEqual(sink.getvalue(), b"abc" * 4 + b"xyz" * 4)
        self.assertEqual(feed.latest, ("a", 1, b"P6\n2 2\n255\n" + b"abc" * 4))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_full_range_rgb_and_planar_gbr_have_identical_colors(self):
        for fmt, frame in (("rgb24", bytes([243, 144, 90]) * 64),
                           ("gbrp", bytes([144])*64 + bytes([90])*64 + bytes([243])*64)):
            feed = LivePreview()
            feed.viewport = (8, 8)
            feed.sample("b", shutil.which("ffmpeg"), dict(width=8, height=8), 3, frame, fmt)
            feed._worker.join(5)
            self.assertEqual(feed.latest, ("b", 3, b"P6\n8 8\n255\n" + bytes([243, 144, 90])*64))
