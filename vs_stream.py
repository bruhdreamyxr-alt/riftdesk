"""Stream the bundled VSPipe's planar 8-bit GBR output into FFmpeg."""
from __future__ import annotations

import subprocess
import threading
import time

from engine import _backend_env, _check_cancel, _MAX_PAUSE, _stop, _vs_script
from pipeline import RawFrameStream


class VapourSynthStreamFailure(RuntimeError):
    """A streaming VSPipe failure may be retried using numbered files."""


def vapoursynth_stream(vspipe, plugin, model, source, dest, count, factor, fps, gpu, threads,
                       progress, cancelled, timeout=7200, *, cuts=frozenset()):
    """Prepare one script, reusable if FFmpeg retries with a software encoder."""
    args, cwd, _, dims, target = _vs_script(vspipe, plugin, model, source, dest, count,
                                           factor, fps, gpu, threads, cancelled, raw=True, cuts=cuts)
    width, height = dims

    def frames(finished):
        return _read_frames(args, cwd, width * height * 3, target, progress, cancelled, timeout, finished)

    # VSPipe R80 emits vs.RGB24 in G, B, R plane order, without row padding.
    return RawFrameStream(frames, width, height, target, pixel_format="gbrp")


def _read_frames(args, cwd, size, target, progress, cancelled, timeout, finished):
    _check_cancel(cancelled)
    progress(0, target, 0.0)
    start = last_frame = last_report = time.monotonic()
    done = threading.Event()
    failures = []
    # stdout carries only binary image data. Never merge diagnostics into it.
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=_backend_env(cwd), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        raise VapourSynthStreamFailure("VSPipe failed to start. Verify its executable and runtime files.") from None

    def watch():
        # An encoder failure or cancellation must interrupt a blocked pipe read,
        # including when VSPipe has not produced its first frame yet.
        try:
            while not done.wait(.1):
                if finished.is_set():
                    break
                _check_cancel(cancelled)
                now = time.monotonic()
                if now - start > timeout:
                    raise TimeoutError("RIFE VapourSynth exceeded the job time limit.")
                if now - last_frame > _MAX_PAUSE:
                    raise TimeoutError("VapourSynth stopped producing frames. Check the GPU driver.")
            else:
                return
        except Exception as exc:
            failures.append(exc)
        _stop(proc)

    with proc:
        watchdog = threading.Thread(target=watch, name="RiftDesk VSPipe monitor", daemon=True)
        watchdog.start()
        try:
            # Reuse one frame. RawFrameStream finishes writing it before requesting another.
            buffer = bytearray(size)
            for index in range(1, target + 1):
                if proc.stdout.readinto(buffer) != size:
                    break
                last_frame = time.monotonic()
                if last_frame - last_report >= .25:
                    last_report = last_frame
                    progress(index, target, round(index / (last_frame - start), 2))
                yield buffer
            else:
                if proc.stdout.read(1):
                    raise ValueError("VapourSynth produced extra frame data.")
                if proc.wait() == 0:
                    _check_cancel(cancelled)
                    progress(target, target, round(target / max(time.monotonic() - start, 1e-6), 2))
                    return
            if failures:
                raise failures[0]
            if not finished.is_set():
                raise VapourSynthStreamFailure("VapourSynth failed or returned incomplete frames. Check the model and Vulkan driver.")
        finally:
            done.set()
            watchdog.join()
            _stop(proc)
