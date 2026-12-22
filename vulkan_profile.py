"""Bounded, process-local measurements. No calibration renders or files."""
from __future__ import annotations

from functools import lru_cache
from math import gcd, isfinite
import re
from statistics import median
from threading import Lock


_guard = Lock()
_devices = {}
_queue = re.compile(rb"^\[(\d{1,2}) [^\r\n]+\]\s+queueC=\d+\[(\d{1,4})\]")
_NATIVE_WINDOW = 5
_LEGACY_WINDOW = 2


def parse_queue(line: bytes):
    """NCNN prints e.g. [0 AMD Radeon ...] queueC=1[2]. The count is 2."""
    match = _queue.match(line)
    if match and int(match[2]) > 0:
        return int(match[1]), int(match[2])
    return None


def observe_queues(devices):
    if devices:
        with _guard:
            _devices.clear()
            _devices.update(devices)


def known_queues(gpu):
    with _guard:
        # NCNN owns the automatic device choice. Don't assume it is adapter 0.
        return _devices.get(gpu) if gpu is not None else min(_devices.values(), default=None)


def memory_band(available_mib):
    """Current available physical RAM only; never a VRAM estimate."""
    if available_mib is None:
        return "unknown"
    if available_mib < 3072:
        return "tight"
    if available_mib < 4096:
        return "limited"
    if available_mib < 8192:
        return "normal"
    return "roomy"


def job_band(frames):
    if frames <= 64:
        return "short"
    if frames <= 512:
        return "medium"
    return "sustained"


def native_key(model, gpu, width, height, n, count, queue_count, available_mib,
               *, antiwarp=0, smooth=False, predictions=None):
    """Never share throughput across model, GPU, dimensions, rational rate,
    correction mode, memory/queue environment, or materially different lengths.
    Auto (None) is separate from explicit enumeration, not assumed adapter 0.
    """
    divisor = gcd(n, count)
    frames = count - n if predictions is None else predictions
    return ("native", str(model), gpu, width, height, count // divisor, n // divisor,
            queue_count, int(antiwarp), bool(smooth and count == 4*n),
            memory_band(available_mib), job_band(frames))


def native_limit(limit, queue_count, width, height, cpus, available_mib):
    """Recheck host budget at submission, *after* decode has allocated resources.
    This can only reduce the caller's cap; never claims available VRAM.
    """
    cap = min(max(1, int(limit)), queue_count if queue_count is not None else 2, 2)
    if cap < 2 or cpus < 6:
        return 1
    if available_mib is None:
        return 1  # no reliable current memory observation
    pixels = width * height
    minimum = 3072 if pixels <= 1280 * 720 else 4096
    if pixels > 1920 * 1080 or available_mib < minimum:
        return 1
    return 2


@lru_cache(maxsize=128)
def _samples(key):
    # State is always accessed under _guard; bounded across GPU/workload classes.
    return {1: [], 2: [], "completed": 0, "last": {1: 0, 2: 0},
            "next_probe": 0}


def _winner(one, two):
    if len(one) < 2 or len(two) < 2:
        return 2
    fast = median(one)
    baseline = sorted(two)[len(two) // 2]  # upper median protects against slow warm-up outlier
    # A single high outlier must never make one lane the apparent winner.
    # Require a clear median advantage and a majority of individual runs
    # at least slightly faster than typical two-lane throughput.
    wins = sum(speed > baseline * 1.02 for speed in one)
    return 1 if fast > baseline * 1.08 and wins > len(one) // 2 else 2


def select_threads(key, limit, queue_count=None, *, frames=None, sustained=False):
    """Never exceed caller RAM/CPU budget or known GPU queues.

    Legacy CLI callers keep short-only exploration. Native streaming callers
    may learn from real medium/sustained jobs, after two baseline completions
    for a sustained workload. Periodically re-sample the stale alternative.
    No synthetic GPU jobs, mid-stream worker-count changes, or disk writes.
    """
    cap = min(limit, queue_count if queue_count is not None else 2, 2)
    if cap < 2:
        return 1
    with _guard:
        samples = _samples(key)
        one, two = samples[1], samples[2]
        if not sustained:
            if len(one) < 2 or len(two) < 2:
                if frames is not None and 8 <= frames <= 64 and len(one) < len(two):
                    return 1
                return 2
            return _winner(one, two)
        if frames is None or frames < 8:
            return 2
        seq = samples["completed"]
        probe_allowed = seq >= samples["next_probe"]
        if len(one) < 2 or len(two) < 2:
            # No long-job A/B trial before genuine baseline samples exist;
            # failed/cancelled probes cannot cause repeated trials forever.
            required = 2 if frames > 512 else 1
            if len(two) >= required and len(one) < len(two) and probe_allowed:
                samples["next_probe"] = seq + 1
                return 1
            return 2
        preferred = _winner(one, two)
        alternative = 3 - preferred
        interval = 8 if frames > 512 else 6
        if probe_allowed and seq - samples["last"][alternative] >= interval:
            samples["next_probe"] = seq + 2
            return alternative
        return preferred


def record_run(key, workers, frames, elapsed, queue_count=None, *,
               sustained=False, expected=None, wait_ratio=None):
    """Only learn from complete validated renders with real inference.

    A native measurement uses actual prediction count, not total RGB frames.
    Reject static/cut-dominated workloads and encode-dominated runs; read wait
    is only a proxy for producer relevance, not GPU utilization or timing.
    """
    if (workers not in (1, 2) or frames < 8 or (not sustained and frames > 64)
            or not isfinite(elapsed) or elapsed < .25
            or (queue_count is not None and queue_count < 2)):
        return
    if sustained:
        if (expected is None or expected < 8 or frames < expected * .70
                or frames > expected + max(2, expected * .05)):
            return
        if (wait_ratio is None or not isfinite(wait_ratio)
                or not .15 <= wait_ratio <= 1.01):
            return
    rate = frames / elapsed
    if not isfinite(rate) or rate <= 0:
        return
    with _guard:
        samples = _samples(key)
        rates = samples[workers]
        if sustained:
            rates.append(rate)
            del rates[:-_NATIVE_WINDOW]
            samples["completed"] += 1
            samples["last"][workers] = samples["completed"]
        elif len(rates) < _LEGACY_WINDOW:
            rates.append(rate)
