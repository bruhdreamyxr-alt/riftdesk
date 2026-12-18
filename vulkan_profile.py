"""Bounded, process-local measurements. No calibration renders or files."""
from __future__ import annotations

from functools import lru_cache
from math import isfinite
import re
from statistics import median
from threading import Lock


_guard = Lock()
_devices = {}
_queue = re.compile(rb"^\[(\d{1,2}) [^\r\n]+\]\s+queueC=\d+\[(\d{1,4})\]")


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


@lru_cache(maxsize=128)
def _samples(key):
    # Up to two short jobs per candidate, separated by backend/model/size.
    return {1: [], 2: []}


def select_threads(key, limit, queue_count=None, *, frames=None):
    """Never exceed the caller's current RAM/CPU budget or known GPU queues.

    Try alternate worker counts on short jobs only. If measurements are close,
    favor the original two-worker configuration. No synthetic GPU work is run.
    """
    cap = min(limit, queue_count if queue_count is not None else 2, 2)
    if cap < 2:
        return 1
    with _guard:
        samples = _samples(key)
        one, two = samples[1], samples[2]
        if len(one) < 2 or len(two) < 2:
            if frames is not None and 8 <= frames <= 64 and len(one) < len(two):
                return 1
            return 2
        return 1 if median(one) > median(two) * 1.08 else 2


def record_run(key, workers, frames, elapsed, queue_count=None):
    """Only learn from completed, validated, short renders with real inference."""
    if (workers not in (1, 2) or not 8 <= frames <= 64 or not isfinite(elapsed)
            or elapsed < .25 or (queue_count is not None and queue_count < 2)):
        return
    with _guard:
        rates = _samples(key)[workers]
        if len(rates) < 2:
            rates.append(frames / elapsed)
