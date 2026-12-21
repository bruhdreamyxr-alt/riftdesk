import random
import unittest

from anti_warp import AdaptiveAntiWarp


W, H = 192, 112


def drawing(x=72, y=38):
    background = bytes((217, 202, 200))
    ink = bytes((42, 35, 125))
    row = background * x + ink * 42 + background * (W - x - 42)
    return background * (W * y) + row * 36 + background * (W * (H - y - 36))


class AntiWarpTest(unittest.TestCase):
    def test_textured_background_requires_local_agreement(self):
        guard = AdaptiveAntiWarp(W, H)
        if not guard.local:
            self.skipTest("Native anti-warp helper is not staged")
        left = random.Random(41).randbytes(W * H * 3)
        right = bytearray(left)
        right[:W * 20 * 3] = bytes(W * 20 * 3)
        p = (W * 50 + 68) * 3
        damaged = bytearray(left)
        damaged[p] ^= 16
        self.assertEqual(guard.repair(left, damaged, right), left)
        # Even if the center agrees, nearby motion rules out a static edge.
        for offset in (9, -9, W * 9, -W * 9):
            right[p + offset] ^= 64
        self.assertIs(guard.repair(left, damaged, right), damaged)

    def test_local_motion_repairs_only_agreed_pixels_on_a_static_background(self):
        width, height = 416, 224
        guard = AdaptiveAntiWarp(width, height)
        if not guard.local:
            self.skipTest("Native anti-warp helper is not staged")
        rng = random.Random(45)
        # A moving tile with distinctive internal corners. Stationary bands
        # and a fixed mark rule out interpreting this as a whole-frame pan.
        colors = [bytes((rng.randrange(250), rng.choice((15, 240)), rng.randrange(250)))
                  for _ in range(16*16)]
        def art(x):
            rows = []
            for y in range(height):
                row = bytearray(b"\x23\x64\xa0"*width)
                row[24:60] = bytes((y, 35, 194))*12
                if 48 <= y < 176:
                    start = (y-48)//8*16
                    row[3*x:3*(x+128)] = b"".join(c*8 for c in colors[start:start+16])
                rows.append(row)
            return b"".join(rows)
        left, expected, right = art(64), art(136), art(208)
        damaged = bytearray(expected)
        for y in range(80,144):
            damaged[(y*width+168)*3:(y*width+232)*3] = b"\xff\xff\xff"*64
        original = bytes(damaged)
        restored = guard.repair(left, damaged, right)
        self.assertNotEqual(restored, original)
        self.assertEqual(damaged, original)
        self.assertTrue(all(x in (y,z) for x,y,z in zip(restored, expected, original)))
        self.assertIs(guard.repair(left, expected, right), expected)

    def test_translated_drawing_exactly_restored_in_both_directions(self):
        for dx, dy in ((32, 0), (-32, 0), (0, 8), (0, -8), (-18, 6), (26, -6)):
            with self.subTest(dx=dx, dy=dy):
                guard = AdaptiveAntiWarp(W, H)
                left, right = drawing(), drawing(72 + dx, 38 + dy)
                expected = drawing(72 + dx // 2, 38 + dy // 2)
                warped = drawing(70, 35)
                self.assertEqual(guard.repair(left, warped, right), expected)
                self.assertIs(guard.repair(left, expected, right), expected)
                self.assertEqual((guard.checked, guard.repaired), (2, 1))

    def test_pan_with_stationary_bars_and_exposed_borders(self):
        data = random.Random(102).randbytes((W + 32) * H * 3)
        def view(x):
            bars = bytes((220, 100, 60)) * (W * 9)
            return bars + b"".join(data[i:i + 3 * W] for i in
                                  ((y * (W + 32) + x) * 3 for y in range(9, H - 9))) + bars
        guard = AdaptiveAntiWarp(W, H)
        self.assertEqual(guard.repair(view(0), view(3), view(32)), view(16))
        self.assertEqual(guard.repair(view(32), view(29), view(0)), view(16))

    def test_abstains_for_fractional_ambiguous_or_nonrigid_motion(self):
        guard = AdaptiveAntiWarp(W, H)
        mid = drawing(75)
        changed = bytearray(drawing(88))
        changed[(45 * W + 100) * 3] ^= 1
        stripe = (bytes((0, 0, 0)) * 8 + bytes((255, 255, 255)) * 8) * 12
        for left, right in ((drawing(), drawing()), (drawing(), drawing(89)),
                            (drawing(), changed), (stripe * H, stripe[::-1] * H),
                            (drawing(), bytes((255, 120, 0)) * W * H)):
            self.assertIs(guard.repair(left, mid, right), mid)
        self.assertEqual(guard.repaired, 0)

    def test_reused_stream_buffer_preserves_sources_and_holds(self):
        guard = AdaptiveAntiWarp(W, H)
        a, b, c = drawing(), drawing(88), drawing(104)
        def source():
            buf = bytearray()
            for frame in (a, a, b, b, c, c):
                buf[:] = frame
                yield buf
        self.assertEqual(list(guard.frames(source(), {4: 2})), [a, drawing(80), b, b, c, c])
        self.assertEqual((guard.checked, guard.repaired), (1, 1))
        list(guard.frames(source(), {4: 2}))  # software fallback replays the stream
        self.assertEqual((guard.checked, guard.repaired), (1, 1))

    def test_close_stops_worker_and_truncation_is_not_padded(self):
        closed = []
        def source():
            try:
                yield drawing()
                yield drawing()
            finally:
                closed.append(True)
        guard = AdaptiveAntiWarp(W, H)
        stream = guard.frames(source(), {})
        next(stream)
        stream.close()
        self.assertTrue(closed)
        self.assertEqual(len(list(guard.frames([drawing()] * 3, {}))), 3)
        with self.assertRaises(ValueError):
            guard.repair(drawing(), b"", drawing(88))
