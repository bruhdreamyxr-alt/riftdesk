"""Demand-driven desktop thumbnails. No preview data travels back to the encoder."""
from fractions import Fraction
import subprocess
import threading
import time


class LivePreview:
    def __init__(self):
        self.viewport = None
        self.latest = None
        self._worker = None
        self._next = 0.
        self._job = None

    def sample(self, job_id, ffmpeg, info, index, image, fmt):
        """One active render feeds this slot. Drop samples while the scaler is busy."""
        bounds = self.viewport
        if not bounds or (self._job == job_id and time.monotonic() < self._next):
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._job = job_id
        self._next = time.monotonic() + .4
        try:
            width, height = info["width"], info["height"]
            ratio = float(Fraction(info.get("sar") or "1")) * width / height
            mw, mh = bounds
            w = max(1, min(mw, round(mh * ratio)))
            h = max(1, min(mh, round(mw / ratio)))
            # Raw backends overwrite the same buffer on their next read.
            # PNG paths are read by the worker and can disappear on cancel.
            frame = image if fmt == "png" else bytes(image)
            worker = threading.Thread(target=self._scale, daemon=True, name="RiftDesk live preview",
                                      args=(job_id, index, ffmpeg, fmt, frame, width, height, w, h))
            worker.start()
            self._worker = worker
        except (ValueError, OverflowError, ZeroDivisionError, RuntimeError, OSError, MemoryError):
            return

    def _scale(self, job_id, index, ffmpeg, fmt, frame, width, height, w, h):
        try:
            if fmt == "png":
                if frame.stat().st_size > 64 * 1024**2:
                    return
                frame = frame.read_bytes()
                options = ["-f", "image2pipe", "-c:v", "png", "-max_pixels", str(width * height)]
            else:
                options = ["-f", "rawvideo", "-pix_fmt", fmt, "-s", f"{width}x{height}"]
            # All three inputs are full-range RGB. Resizing is display-only.
            command = [str(ffmpeg), "-nostdin", "-loglevel", "error", "-filter_threads", "1",
                       "-threads", "1", *options, "-i", "pipe:0", "-frames:v", "1", "-vf",
                       f"scale={w}:{h}:flags=bicubic,format=rgb24", "-threads", "1", "-f", "rawvideo", "pipe:1"]
            rgb = subprocess.check_output(command, input=frame, timeout=3, stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if len(rgb) == w * h * 3 and self.viewport and self._job == job_id:
                self.latest = job_id, index, f"P6\n{w} {h}\n255\n".encode() + rgb
        except (OSError, ValueError, MemoryError, subprocess.SubprocessError):
            # Never fail a job because its thumbnail could not be read.
            return
