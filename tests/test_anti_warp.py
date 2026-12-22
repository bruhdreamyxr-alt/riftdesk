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
    def test_foreground_tracking_uses_shared_displacement_without_mutating_sources(self):
        width, height = 448, 240
        guard = AdaptiveAntiWarp(width, height, 4)
        if not guard.motion:
            self.skipTest("0.8.6 native foreground matcher is not staged")
        # Stationary texture rules out a pan. A distinctive moving pattern
        # crosses the background by 120 pixels, with a missing central patch.
        rng = random.Random(210)
        bg = bytes(rng.randrange(100, 145) for _ in range(3 * width * height))
        tile = [b"".join(bytes([rng.choice([4, 250])]) * 18 for _ in range(20))
                for _ in range(20)]
        def frame(x):
            image = bytearray(bg)
            for y in range(120):
                start = 3 * ((y + 60) * width + x)
                image[start:start+360] = tile[y // 6]
            return bytes(image)
        originals = [frame(60 + i * 30) for i in range(5)]
        def damage(image, x):
            rgb = bytearray(image)
            for y in range(84, 156):
                offset = 3 * (y * width + x + 24)
                rgb[offset:offset+216] = bytes([127]) * 216
            return rgb
        predicted = [damage(originals[i], 60 + 30 * i) for i in range(1, 4)]
        copies = list(map(bytes, predicted))
        fixed = guard._interval(originals[0], predicted, originals[4])
        self.assertEqual(predicted, copies)
        for i, (before, after) in enumerate(zip(copies, fixed), 1):
            target = originals[i]
            self.assertNotEqual(before, after)
            self.assertEqual(after[:60*width*3], bg[:60*width*3])
            self.assertTrue(all(min(a,b) <= c <= max(a,b)
                                for a,b,c in zip(before, target, after)))

    def test_four_steps_keep_the_grid_and_displaced_endpoints_exact(self):
        guard = AdaptiveAntiWarp(W, H, 4)
        a, b = drawing(), drawing(104)
        wrong = drawing(71)
        source = [a, wrong, wrong, wrong, b, b, b, b]
        def stream():
            buf = bytearray()
            for frame in source:
                buf[:] = frame
                yield buf
        result = list(guard.frames(stream(), {}))
        self.assertEqual(result, [a, drawing(80), drawing(88), drawing(96), b, b, b, b])
        self.assertEqual((guard.checked, guard.repaired), (3, 3))
        self.assertEqual(list(guard.frames(stream(), {2: 1, 3: 1, 4: 1})), source)
        self.assertEqual((guard.checked, guard.repaired), (0, 0))
        # No rounding a non-integer translation to the nearest pixel.
        self.assertEqual(list(guard.frames([a, wrong, wrong, wrong, drawing(102)], {}))[1], wrong)
        with self.assertRaises(ValueError):
            AdaptiveAntiWarp(W, H, 1)

    def test_four_steps_do_not_edit_cuts_or_identical_intervals(self):
        guard = AdaptiveAntiWarp(W, H, 4)
        a, b, c = drawing(), drawing(104), drawing(80)
        source = [a, c, c, c, a, a, a, a, b, c, c, c, a, a, a, a]
        result = list(guard.frames(source, {6: 5, 7: 5, 8: 5}))
        self.assertEqual(result[:9], source[:9])
        self.assertEqual(result[9:], [drawing(96), drawing(88), drawing(80), a, a, a, a])
        self.assertEqual((guard.checked, guard.repaired), (3, 2))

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

class TimedAntiWarpTest(unittest.TestCase):
    def test_integer_and_fractional_grid_keep_anchors_cuts_and_final_hold(self):
        originals = [drawing(72), drawing(92), drawing(112)]
        for count in (9, 10, 18, 24, 48):
            with self.subTest(count=count):
                guard = AdaptiveAntiWarp(W, H, 3)
                predicted = [drawing(71)] * count
                fixed = list(guard.grid_frames(predicted, originals, 3, count, {}))
                self.assertEqual(len(fixed), count)
                for i, frame in enumerate(fixed):
                    pair, step = divmod(i*3, count)
                    if step == 0 or pair >= 2:
                        self.assertEqual(frame, originals[pair])
                    elif 20*step % count == 0:
                        self.assertEqual(frame, drawing(72+pair*20+20*step//count))
                self.assertGreater(guard.checked, 0)
        cut = {i+1:1 for i in range(1,4)}
        guard = AdaptiveAntiWarp(W, H, 4)
        fixed = list(guard.grid_frames([drawing(71)]*12, originals, 3, 12, cut))
        self.assertEqual(fixed[:4], [originals[0]]*4)
        self.assertEqual(fixed[8:], [originals[2]]*4)

    def test_timed_native_repairs_static_edges_at_non_midpoint_timestamps(self):
        guard = AdaptiveAntiWarp(W, H, 3)
        self.assertIsNotNone(guard.timed)
        left = random.Random(41).randbytes(W*H*3)
        right = bytearray(left)
        right[:W*20*3] = bytes(W*20*3)
        p = (W*50+68)*3
        damaged = bytearray(left)
        damaged[p] ^= 16
        before = bytes(damaged)
        fixed = guard._timed_interval(left, [damaged]*3, bytes(right), [1,2,5], 7)
        self.assertEqual(fixed, [left]*3)
        self.assertEqual(damaged, before)
        self.assertEqual(guard.repaired,3)

    def test_truncated_and_extra_streams_fail_closed_at_eight_times(self):
        from anti_warp import AntiWarpFrameError
        a,b,c=drawing(),drawing(88),drawing(104)
        guard=AdaptiveAntiWarp(W,H,8)
        for frames,originals in (([a]*23,[a,b,c]),([a]*25,[a,b,c]),
                                 ([a]*24,[a,b]),([a]*24,[a,b,c,a])):
            with self.subTest(frames=len(frames),source=len(originals)):
                with self.assertRaises(AntiWarpFrameError):
                    list(guard.grid_frames(frames,originals,3,24,{}))

    def test_planar_stream_and_originals_exact(self):
        n, count = 3, 9
        original = [drawing(72),drawing(96),drawing(120)]
        def make_planar(rgb):
            return rgb[1::3]+rgb[2::3]+rgb[::3]
        guard=AdaptiveAntiWarp(W,H,3)
        out=list(guard.grid_frames([make_planar(drawing(71))]*count, original, n,count,{},planar=True))
        self.assertEqual(out[::3],original)
        self.assertEqual(out[1:3], [drawing(80),drawing(88)])
