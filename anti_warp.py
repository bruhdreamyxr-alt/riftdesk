"""Motion correction for generated RGB24 frames between two unmodified originals."""

import ctypes
import subprocess
from contextlib import suppress
from itertools import chain
from pathlib import Path


class AntiWarpFrameError(ValueError):
    """A corrected stream lost frame data; no partial render may publish."""


def _local_repair():
    path = Path(__file__).resolve().parent / "bin/vulkan426/rift-anti-warp.dll"
    if not path.is_file():
        return None, None  # Source checkouts can still use the exact pan detector.
    dll = ctypes.CDLL(str(path))
    func = dll.repair_rgb
    func.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.c_char_p,
                     ctypes.c_int, ctypes.c_int)
    func.restype = ctypes.c_int
    # Older 0.8.5 source installations have only the original midpoint helper.
    motion = getattr(dll, "repair_foreground", None)
    if motion is not None:
        motion.argtypes = (ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p,
                           ctypes.c_int, ctypes.c_int, ctypes.c_int)
        motion.restype = ctypes.c_int
    return func, motion


def _anchor(rgb, stride, margin, rows):
    """Find a contrasting 16-pixel strip visible under every allowed shift."""
    for y in rows:
        start = y * stride + margin * 3
        line = rgb[start:(y + 1) * stride - margin * 3]
        if line == line[:3] * (len(line) // 3):
            continue
        for channel in range(3):
            values = line[channel::3]
            lo, hi = min(values), max(values)
            if hi - lo < 16:
                continue
            x = values.index(lo if values[0] - lo > hi - values[0] else hi)
            offset = start + 3 * max(0, min(x - 8, len(values) - 16))
            return offset, rgb[offset:offset + 48]


def _matches(left, right, stride, top, bottom, dx, dy):
    """The entire shared region must match, including edges and low-detail areas."""
    # Include rows that move into or out of the active area. Otherwise a
    # rectangle moving sideways could appear to have many vertical matches.
    height = len(left) // stride
    first = max(top - max(dy, 0), 0, -dy)
    end = min(bottom - min(dy, 0), height, height - dy)
    length = stride - abs(dx) * 3
    shift = dy * stride + dx * 3
    # Test boundary rows first to reject spurious matches on long straight lines.
    for y in chain((first, end - 1), range(first + 1, end - 1)):
        start = y * stride + max(0, -dx) * 3
        if not right.startswith(left[start:start + length], start + shift):
            return False
    return True


def _translation(left, right, width, height, factor=2):
    stride = width * 3
    # Fixed title bars and letterboxing are excluded from motion estimation.
    top, bottom = 0, height
    while top < bottom and right.startswith(left[top*stride:(top+1)*stride], top*stride):
        top += 1
    while bottom > top and right.startswith(left[(bottom-1)*stride:bottom*stride], (bottom-1)*stride):
        bottom -= 1
    if width < 48 or bottom - top < 16:
        return None
    mx, my = min(width // 4, 384), min((bottom - top) // 4, 216)
    center = (top + bottom) // 2
    first = _anchor(left, stride, mx, range(top + my, center))
    last = _anchor(left, stride, mx, range(bottom - my - 1, center - 1, -1))
    if not first or not last or last[0] - first[0] < 4 * stride:
        return None
    start, pattern = first
    found = None
    probes = 0
    for dy in range(-my, my + 1):
        origin = start + dy * stride
        at = origin - mx * 3
        stop = origin + mx * 3 + len(pattern)
        while (at := right.find(pattern, at, stop)) != -1:
            probes += 1
            if probes > 1024:
                return None  # repetitive texture
            delta = at - origin
            at += 1
            if delta % 3 or not right.startswith(last[1], last[0] + dy * stride + delta):
                continue
            dx = delta // 3
            if not _matches(left, right, stride, top, bottom, dx, dy):
                continue
            if found or dx % factor or dy % factor:
                return None  # ambiguous displacement or fractional step
            found = top, bottom, dx // factor, dy // factor
    return found


def _timed_repair():
    path = Path(__file__).resolve().parent / "bin/vulkan426/rift-anti-warp-timed.dll"
    if not path.is_file():
        return None
    dll = ctypes.CDLL(str(path))
    func = dll.repair_timed
    func.argtypes = (ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p,
                     ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                     ctypes.c_int, ctypes.c_int)
    func.restype = ctypes.c_int
    return func


def png_rgb_frames(ffmpeg, folder, size, count, cancelled):
    # One decoder for a complete numbered sequence; no additional temporary files.
    args = [str(ffmpeg), "-nostdin", "-v", "error", "-threads", "2", "-f", "image2",
            "-start_number", "1", "-i", str(folder / "%08d.png"), "-frames:v", str(count),
            "-an", "-sn", "-dn", "-f", "rawvideo", "-pix_fmt", "rgb24", "-threads:v", "1", "pipe:1"]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            for _ in range(count):
                if cancelled():
                    raise InterruptedError
                rgb = proc.stdout.read(size)
                if len(rgb) != size:
                    raise AntiWarpFrameError("Anti-warp could not decode a complete RGB frame.")
                yield rgb
            if proc.wait(timeout=15):
                raise AntiWarpFrameError("Anti-warp RGB decoder failed.")
        finally:
            if proc.poll() is None:
                proc.kill()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)


def planar_rgb(frame, pixels):
    if len(frame) != pixels * 3:
        raise AntiWarpFrameError("Incomplete planar RGB frame.")
    result = bytearray(len(frame))
    result[0::3], result[1::3], result[2::3] = frame[2*pixels:], frame[:pixels], frame[pixels:2*pixels]
    return result


class AdaptiveAntiWarp:
    """Inspect one source interval at a time, only at exact 2Ã— or 4Ã— rates."""

    def __init__(self, width, height, factor=2):
        if type(factor) is not int or not 2 <= factor <= 16:
            raise ValueError("Adaptive anti-warp requires a supported 2x-16x rate.")
        self.factor = factor
        self.width, self.height = width, height
        self.checked = self.repaired = 0
        self.local, self.motion = _local_repair()
        self.timed = _timed_repair()

    def repair(self, left, mid, right):
        return self._interval(bytes(left), [mid], bytes(right))[0]

    def _interval(self, left, images, right):
        factor = len(images) + 1
        if factor not in (2, 4):
            return self._timed_interval(left, images, right, list(range(1, factor)), factor)
        size = self.width * self.height * 3
        if len(left) != size or len(right) != size or any(len(x) != size for x in images):
            raise ValueError("Incomplete RGB24 frame.")
        if left == right:
            return images
        self.checked += len(images)
        shift = _translation(left, right, self.width, self.height, factor)
        if shift:
            return [self._pan(left, image, right, shift, step, factor)
                    for step, image in enumerate(images, 1)]
        if not self.local or self.width * self.height > 2560 * 1440:
            return images
        # The worker and repeated-prediction cache own the incoming frames.
        # Keep independent, writable storage alive across both native calls.
        work = [bytearray(image) for image in images]
        ptrs = (ctypes.c_void_p * len(work))(
            *(ctypes.addressof(ctypes.c_char.from_buffer(image)) for image in work))
        center = len(images) // 2
        self.local(left, ptrs[center], right, self.width, self.height)
        if self.motion:
            self.motion(left, ptrs, right, self.width, self.height, factor)
        result = []
        for before, after in zip(images, work):
            if before != after:
                self.repaired += 1
                result.append(after)
            else:
                result.append(before)
        return result

    def _timed_interval(self, left, images, right, steps, denominator):
        size = self.width * self.height * 3
        if len(left) != size or len(right) != size or any(len(x) != size for x in images):
            raise ValueError("Incomplete RGB24 frame.")
        if left == right or not images:
            return images
        self.checked += len(images)
        shift = _translation(left, right, self.width, self.height, 1)
        result = list(images)
        pending = []
        for i, step in enumerate(steps):
            # An exact pan is safe only if the displacement at this specific
            # rational timestamp lands on whole pixels, never rounded.
            if shift and shift[2] * step % denominator == 0 and shift[3] * step % denominator == 0:
                top, bottom, dx, dy = shift
                result[i] = self._pan(left, images[i], right,
                    (top, bottom, dx*step//denominator, dy*step//denominator), 1, 1, dx=dx, dy=dy)
            else:
                pending.append(i)
        if not pending or self.width * self.height > 2560 * 1440:
            return result
        if not self.timed:
            raise ValueError("The timed anti-warp dependency is missing. Repair or reinstall RiftDesk.")
        work = [bytearray(images[i]) for i in pending]
        ptrs = (ctypes.c_void_p * len(work))(
            *(ctypes.addressof(ctypes.c_char.from_buffer(image)) for image in work))
        times = (ctypes.c_int * len(work))(*(steps[i] for i in pending))
        self.timed(left, ptrs, right, self.width, self.height, times, denominator, len(work))
        for i, after in zip(pending, work):
            if images[i] != after:
                self.repaired += 1
                result[i] = after
        return result

    def grid_frames(self, rendered, originals, n, count, holds, *, planar=False):
        # RIFE uses index*n/count; the Match source encoder uses this same grid.
        # Keep only the bounding originals and at most four synthesized frames.
        # Original endpoints, cuts, duplicate inputs and the final hold bypass all correction.
        self.checked = self.repaired = 0
        raw, source = iter(rendered), iter(originals)
        pixels = self.width * self.height
        left = right = None
        interval = -1
        pending = []
        steps = []
        def read_original():
            frame = next(source, None)
            if frame is None or len(frame) != pixels * 3:
                raise AntiWarpFrameError("Anti-warp source ended early or returned incomplete frames.")
            return bytes(frame)

        def flush():
            nonlocal pending, steps
            outputs = self._timed_interval(left, pending, right, steps, count)
            pending, steps = [], []
            return outputs
        try:
            for index in range(count):
                frame = next(raw, None)
                if frame is None:
                    raise AntiWarpFrameError("Anti-warp renderer ended early.")
                if planar:
                    frame = planar_rgb(frame, pixels)
                if len(frame) != pixels * 3:
                    raise AntiWarpFrameError("Incomplete RGB24 frame.")
                i, step = divmod(index*n, count)
                if i != interval:
                    if pending:
                        yield from flush()
                    if interval == -1:
                        left = read_original()
                        interval = 0
                        right = read_original()
                    while interval < i:
                        left = right
                        interval += 1
                        right = read_original() if interval + 1 < n else left
                if step == 0 or index + 1 in holds or i >= n - 1 or left == right:
                    if pending:
                        yield from flush()
                    # The renderer may have lossy conversions on these slots;
                    # the normalized originals are exact and safe to return.
                    yield left
                else:
                    pending.append(bytes(frame))
                    steps.append(step)
                    if len(pending) == 4:
                        yield from flush()
            if pending:
                yield from flush()
            if next(source,None) is not None:
                raise AntiWarpFrameError("Anti-warp source emitted extra frames.")
            if next(raw,None) is not None:
                raise AntiWarpFrameError("Anti-warp renderer emitted extra frames.")
        finally:
            for stream in (raw, source):
                close = getattr(stream, "close", None)
                if close:
                    close()

    def _pan(self, left, mid, right, shift, step, factor, *, dx=None, dy=None):
        top, bottom, sx, sy = shift
        stride = self.width * 3
        # Both mappings agree wherever they overlap. Keep RIFE in diagonal
        # corners outside both views. Restore fixed bars from the source.
        result = bytearray(mid)
        result[:top*stride] = left[:top*stride]
        result[bottom*stride:] = left[bottom*stride:]
        for image, x, y in ((left, sx * step, sy * step),
                            (right, sx * (step - factor) if dx is None else sx-dx,
                             sy * (step - factor) if dy is None else sy-dy)):
            length = stride - abs(x) * 3
            for line in range(max(0, top - y), min(self.height, bottom - y)):
                src = line * stride + max(0, -x) * 3
                dst = src + y * stride + x * 3
                result[dst:dst + length] = image[src:src + length]
        if result == mid:
            return mid
        self.repaired += 1
        return result

    def frames(self, source, holds, cadence_skips=None):
        """Keep one pair and its generated frames. The worker reuses one RGB buffer."""
        # An encoder fallback replays the stream with the same guard.
        self.checked = self.repaired = 0
        stream = iter(source)
        try:
            first = next(stream, None)
            if first is None:
                return
            left = bytes(first)
            yield left
            start = 1  # one-based index of this interval's left original
            while True:
                images = []
                for step in range(1, self.factor):
                    raw = next(stream, None)
                    if raw is None:
                        yield from images
                        return
                    images.append(bytes(raw))
                raw = next(stream, None)
                if raw is None:
                    yield from images  # final hold
                    return
                right = bytes(raw)
                if (any(start + step in holds for step in range(1, self.factor))
                    or (cadence_skips is not None and any(start + step in cadence_skips for step in range(self.factor + 1)))):
                    yield from images
                else:
                    yield from self._interval(left, images, right)
                yield right
                left = right
                start += self.factor
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()
