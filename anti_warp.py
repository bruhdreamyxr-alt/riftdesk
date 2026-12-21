"""Conservative RGB24 midpoint repair for rigid pans and moving line art."""

import ctypes
from itertools import chain
from pathlib import Path


def _local_repair():
    path = Path(__file__).resolve().parent / "bin/vulkan426/rift-anti-warp.dll"
    if not path.is_file():
        return None  # Source checkouts can still use the exact pan detector.
    func = ctypes.CDLL(str(path)).repair_rgb
    func.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.c_char_p,
                     ctypes.c_int, ctypes.c_int)
    func.restype = ctypes.c_int
    return func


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


def _translation(left, right, width, height):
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
            if found or dx % 2 or dy % 2:
                return None  # ambiguous displacement or fractional midpoint
            found = top, bottom, dx // 2, dy // 2
    return found


class AdaptiveAntiWarp:
    """One instance per 2× render. Never resample, blend or recolor a pixel."""

    def __init__(self, width, height):
        self.width, self.height = width, height
        self.checked = self.repaired = 0
        self.local = _local_repair()

    def repair(self, left, mid, right):
        stride = self.width * 3
        if not len(left) == len(mid) == len(right) == stride * self.height:
            raise ValueError("Incomplete RGB24 frame.")
        if left == right:
            return mid
        self.checked += 1
        shift = _translation(left, right, self.width, self.height)
        if not shift:
            if self.local:
                result = bytearray(mid)
                address = ctypes.addressof(ctypes.c_char.from_buffer(result))
                if self.local(bytes(left), address, bytes(right), self.width, self.height):
                    self.repaired += 1
                    return result
            return mid
        top, bottom, sx, sy = shift
        # Both mappings agree wherever they overlap. Keep RIFE in diagonal
        # corners outside both views. Restore fixed bars from the source.
        result = bytearray(mid)
        result[:top*stride] = left[:top*stride]
        result[bottom*stride:] = left[bottom*stride:]
        for image, x, y in ((left, sx, sy), (right, -sx, -sy)):
            length = stride - abs(x) * 3
            for line in range(max(0, top - y), min(self.height, bottom - y)):
                src = line * stride + max(0, -x) * 3
                dst = src + y * stride + x * 3
                result[dst:dst + length] = image[src:src + length]
        if result == mid:
            return mid
        self.repaired += 1
        return result

    def frames(self, source, holds):
        """Keep one pair plus its midpoint. The worker reuses one RGB buffer."""
        # An encoder fallback replays the stream with the same guard.
        self.checked = self.repaired = 0
        stream = iter(source)
        try:
            first = next(stream, None)
            if first is None:
                return
            left = bytes(first)
            yield left
            for pair, image in enumerate(stream, 1):
                mid = bytes(image)
                raw = next(stream, None)
                if raw is None:
                    yield mid  # final hold
                    return
                right = bytes(raw)
                yield mid if pair * 2 in holds else self.repair(left, mid, right)
                yield right
                left = right
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()
