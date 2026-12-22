"""Bounded RGB stream from a persistent, hash-pinned RIFE 4.26 Vulkan process."""
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import threading
import time
from contextlib import suppress

from pipeline import RawFrameStream, system_resources
from engine import _sequence, _reuse_plan
import vulkan_profile

PARAM = "a08a2bbe1cff44baad19a3ba9cef2a7b5db47b02300386de2422e5fc9f8459f2"
WEIGHTS = "94d58e30b75d7c7609cfa6f3bdad524deddd14f5f75e85c36d2f827ef5c64731"
_HEADER = struct.Struct("<6i")
_STATUS = struct.Struct("<II")


class WorkerFailure(RuntimeError):
    """A failed attempt can be re-run with the original CLI."""


def _digest(path):
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def _prediction_reuse(slots, factor, frame_bytes):
    """Map repeated predictions to their first output slot, both 1-based.

    _reuse_plan compares full PNGs and assigns distinct IDs to ordered pairs.
    Only binary multipliers have the same exact timestep at every occurrence.
    Keep the classic packed-file path if the unique predictions won't fit.
    """
    first, replay = {}, {}
    for index, pair in enumerate(slots):
        if pair is None:
            continue  # static image, cut or final hold
        base = index * factor + 1
        original = first.setdefault(pair, base)
        if original != base:
            for step in range(1, factor):
                replay[base + step] = original + step
    if replay:
        available = system_resources()[1] or 0
        budget_mib = min(256, available // 16, max(0, available - 2560))
        if len(set(replay.values())) * frame_bytes > budget_mib * 1024**2:
            return None
    return replay


def prediction_budget(n, count, skip=()):
    """Potential non-source, non-final-hold predictions on the output grid.
    The worker may generate fewer for identical source pairs; only its
    validated footer represents actual predictions.
    """
    skipped = set(skip)
    return sum(1 for j in range(count)
               if (j + 1) not in skipped and (j * n) % count
               and j * n // count < n - 1)


def request(path, width, height, n, count, workers, holds, *, smooth=False, cadence=False):
    folder = str(path.resolve()).encode("utf-16le")
    if not (2 <= n <= count <= min(n * 16, 60000) and workers in (1, 2)
            and 0 < len(folder) <= 65534 and 0 < width <= 16384 and 0 < height <= 16384
            and width * height <= 4096**2):
        raise ValueError("Unsupported frame stream dimensions or count.")
    flags = bytearray(count)
    for index in holds:
        if not 1 <= index <= count:
            raise ValueError("Invalid cut index.")
        flags[index - 1] = 1
    # Frame zero is always a source frame. Its unused second bit opts this
    # job into quarter-step correction. Old workers still emit frame zero.
    if smooth and count == 4 * n:
        flags[0] |= 2
    if cadence and count in (2*n, 4*n):
        flags[0] |= 4
    return _HEADER.pack(width, height, n, count, workers, len(folder)//2) + folder + flags


class VulkanWorker:
    def __init__(self, root):
        self.exe = Path(root) / "bin/vulkan426/rift-vulkan.exe"
        self.proc = self.timer = self.key = None
        self.queues = 0  # Zero until _render reads this child's startup message.
        self.lock = threading.Lock()
        self.disabled = False

    def _close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        proc, self.proc = self.proc, None
        self.key = None
        self.queues = 0
        if proc:
            with suppress(OSError):
                proc.kill()
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=4)
            for pipe in (proc.stdin, proc.stdout):
                with suppress(OSError):
                    pipe.close()

    def close(self):
        with self.lock:
            self._close()

    def _expire(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self._close()

    def _eligible(self, model, gpu):
        return (os.name == "nt" and gpu != -1 and not self.disabled and self.exe.is_file()
                and model is not None and len(str(model)) <= 229 and os.environ.get("RIFTDESK_CLASSIC") != "1"
                and _digest(model / "flownet.param") == PARAM and _digest(model / "flownet.bin") == WEIGHTS)

    def _launch(self, model, gpu):
        self._close()
        self.proc = subprocess.Popen([self.exe, model, str(-1 if gpu is None else gpu)],
            cwd=self.exe.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.key = (str(model), gpu)

    def prestart(self, model, gpu):
        """Overlap cold device/model initialization with decoding, without sending a job."""
        with self.lock:
            if self.proc and self.key == (str(model), gpu) and self.proc.poll() is None:
                return
            # This is speculative. If launch fails, prepare and _render still
            # perform the normal checks and allow recovery via the classic CLI.
            with suppress(OSError, MemoryError):
                if self._eligible(model, gpu):
                    self._launch(model, gpu)

    def discard_pending(self):
        """Discard an unused speculative child, preserving initialized idle workers."""
        with self.lock:
            if self.proc and not self.queues:
                self._close()

    def prepare(self, model, source, width, height, n, count, gpu, threads, holds, cuts,
                progress, cancelled, selected, *, guard=None, cadence=False):
        if not self._eligible(model, gpu):
            return None
        sizes = [0] * n
        _sequence(source, n, cancelled, dimensions=(width, height), sizes=sizes)
        cadence = bool(cadence and count in (2*n, 4*n))
        replay = {}
        plan = (_reuse_plan(source, sizes, cuts, count, cancelled)
                if not cadence and count % n == 0 and count // n in (2, 4, 8, 16) else None)
        if plan is not None:
            packed, slots = plan
            if not packed:
                return None
            replay = _prediction_reuse(slots, count // n, width * height * 3)
            if replay is None:
                return None

        changed_slots = set()
        def frames(finished):
            changed_slots.clear()
            with self.lock:
                if cancelled() or finished.is_set():
                    raise InterruptedError
                try:
                    sequence = self._render(model, source, width, height, n, count, gpu,
                                            threads, holds, progress, cancelled, selected, finished, replay,
                                            smooth=guard is not None and guard.factor == 4,
                                            cadence=cadence, changed_slots=changed_slots,
                                            antiwarp=guard.factor if guard is not None and
                                            count == guard.factor * n else 0)
                    if guard is not None and count == guard.factor * n:
                        if cadence:
                            yield from guard.frames(sequence, holds, cadence_skips=changed_slots)
                        else:
                            yield from guard.frames(sequence, holds)
                    else:
                        yield from sequence
                except InterruptedError:
                    raise
                except MemoryError:
                    raise WorkerFailure("Insufficient memory for RGB streaming. Retrying with classic RIFE.") from None
                except (OSError, WorkerFailure, struct.error) as exc:
                    if cancelled():
                        raise InterruptedError from None
                    if not finished.is_set():
                        self.disabled = True
                        raise WorkerFailure("Vulkan streaming failed. Retrying with classic RIFE.") from exc

        raw = RawFrameStream(frames, width, height, count)
        raw.cadence_changed = changed_slots
        return raw

    def _render(self, model, source, width, height, n, count, gpu, threads, holds,
                progress, cancelled, selected, finished, replay=None, *, smooth=False, antiwarp=0, cadence=False, changed_slots=None):
        key = (str(model), gpu)
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if not self.proc or self.key != key or (self.queues and self.proc.poll() is not None):
            self._launch(model, gpu)
        proc = self.proc
        done = threading.Event()
        start = last = last_report = time.monotonic()
        success = False

        def watch():
            while not done.wait(.1):
                now = time.monotonic()
                if finished.is_set() or cancelled() or now - last > 180 or now - start > 7200:
                    with suppress(OSError):
                        proc.kill()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            if not self.queues:
                magic, self.queues = _STATUS.unpack(proc.stdout.read(_STATUS.size))
                if magic != 0x52444630 or not self.queues:
                    raise WorkerFailure("Worker initialization failed.")
            # Ask the worker for inexpensive placeholders instead of re-running
            # the network. Consume every placeholder to keep the pipe aligned.
            replay = replay or {}
            originals, cached = set(replay.values()), {}
            skip = set(holds).union(replay) if replay else holds
            nominal = prediction_budget(n, count)
            expected = prediction_budget(n, count, skip)
            cpus, available_mib = system_resources()
            limit = int(threads.split(":")[1])
            cap = vulkan_profile.native_limit(limit, self.queues, width, height,
                                               cpus, available_mib)
            profile = vulkan_profile.native_key(model, gpu, width, height, n, count,
                                                self.queues, available_mib, antiwarp=antiwarp,
                                                smooth=smooth, predictions=expected)
            calibratable = not cadence and not replay and expected >= max(8, nominal * .85)
            # Replayed/cut-heavy jobs cannot provide comparable measurements.
            # They honor the live safety cap without consuming calibration probes.
            workers = (vulkan_profile.select_threads(profile, cap, self.queues,
                                                       frames=expected, sustained=True)
                       if calibratable else cap)
            selected(workers)
            proc.stdin.write(request(source, width, height, n, count, workers, skip, smooth=smooth, cadence=cadence))
            proc.stdin.flush()
            progress(0, count, 0)
            begin = time.monotonic()
            read_wait = 0.0
            buf = bytearray(width * height * 3)
            for i in range(1, count+1):
                read_start = time.monotonic()
                if cadence:
                    tag = proc.stdout.read(1)
                    if tag not in (b"\x00", b"\x01"):
                        raise WorkerFailure("Invalid cadence frame tag.")
                    if tag == b"\x01":
                        changed_slots.add(i)
                if proc.stdout.readinto(buf) != len(buf):
                    raise WorkerFailure("Incomplete RGB frame.")
                last = time.monotonic()
                read_wait += last - read_start
                if last - last_report >= .25:
                    progress(i, count, round(i / max(.001, last - start), 2))
                    last_report = last
                if i in originals:
                    cached[i] = bytes(buf)  # next readinto overwrites the buffer
                yield cached[replay[i]] if i in replay else buf
            read_start = time.monotonic()
            magic, generated = _STATUS.unpack(proc.stdout.read(_STATUS.size))
            completed_at = time.monotonic()
            read_wait += completed_at - read_start
            if magic != 0x52444631 or generated > count or proc.poll() is not None:
                raise WorkerFailure("Invalid worker response.")
            if cancelled():
                raise InterruptedError
            if cap >= 2 and calibratable and not finished.is_set():
                end_mib = system_resources()[1]
                elapsed = completed_at - begin
                # Learn only with stable memory class. Producer read wait
                # rejects consumer-limited runs; wall throughput remains the
                # compared metric, not a claim of GPU-only inference speed.
                if vulkan_profile.memory_band(end_mib) == vulkan_profile.memory_band(available_mib):
                    vulkan_profile.record_run(profile, workers, generated, elapsed, self.queues,
                                              sustained=True, expected=expected,
                                              wait_ratio=read_wait/max(.001, elapsed))
            progress(count, count, round(count / max(.001, time.monotonic()-start), 2))
            success = True
        finally:
            done.set()
            watcher.join()
            if success:
                self.timer = threading.Timer(120, self._expire)
                self.timer.daemon = True
                self.timer.start()
            else:
                self._close()
