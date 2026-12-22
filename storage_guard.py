"""Conservative, testable disk planning for source staging and render work.

All sizes are bytes. Output size is exact only for the RGB AVI video payload;
container/audio and compressed output have conservative allowances. Runtime
free-space checks remain necessary even after a successful preflight.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math
import os
from pathlib import Path
import shutil
from typing import Iterable, Mapping

MIB = 1024 ** 2
GIB = 1024 ** 3
MIN_FREE = 1 * GIB
MAX_FRAMES = 60_000


class StorageError(ValueError):
    """The requested operation cannot preserve the free-space reserve."""


def human_bytes(value: int) -> str:
    if value >= GIB:
        return f"{value / GIB:.2f} GiB"
    if value >= MIB:
        return f"{value / MIB:.1f} MiB"
    return f"{value / 1024:.1f} KiB"


def _nonnegative(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"Invalid {label}.")
    return value


def _positive_fraction(value, label):
    try:
        result = Fraction(str(value))
    except (ValueError, ZeroDivisionError, TypeError, OverflowError):
        raise ValueError(f"Invalid {label}.") from None
    if result <= 0:
        raise ValueError(f"Invalid {label}.")
    return result


def rgb_avi_frame_bytes(width: int, height: int) -> int:
    """BI_RGB rows are padded to a 4-byte boundary."""
    if type(width) is not int or type(height) is not int or min(width, height) < 1:
        raise ValueError("Invalid video dimensions.")
    return ((width * 3 + 3) & ~3) * height


def png_frame_upper_bound(width: int, height: int) -> int:
    """RGB scanlines plus conservative deflate, IDAT and allocation overhead."""
    rgb_avi_frame_bytes(width, height)  # validate dimensions
    raw = (width * 3 + 1) * height
    # zlib compressBound plus PNG chunk framing. Count one IDAT chunk per
    # scanline *and* 4KiB block to avoid assuming efficient encoder chunking.
    deflate = raw + (raw >> 12) + (raw >> 14) + (raw >> 25) + 13
    framing = (height + (deflate + 4095) // 4096 + 16) * 12
    # Allow metadata and filesystem allocation slack for each individual PNG.
    return ((deflate + framing + 4095) // 4096) * 4096 + 64 * 1024


def _avi_output(info, quality):
    return quality == "rgb avi" or (
        quality == "match source" and info.get("container") == "avi"
        and info.get("video_codec") == "rawvideo" and info.get("pix_fmt") == "bgr24"
        and info.get("color_range") in (None, "unknown", "unspecified", "pc")
        and info.get("color_space") in (None, "unknown", "unspecified", "gbr")
        and all(info.get(k) in (None, "unknown", "unspecified") for k in
                ("color_primaries", "color_transfer")))


def _audio_allowance(info, duration, *, enabled, avi):
    if not enabled or not info.get("has_audio"):
        return 0
    if not avi:
        # AAC, or a copied AAC track: allow up to 1 Mbit/s plus padding.
        return math.ceil(duration * 125_000) + MIB
    sample_bytes = {"pcm_s16le": 2, "pcm_s24le": 3, "pcm_s32le": 4,
                    "pcm_u8": 1, "pcm_f32le": 4}.get(info.get("audio_codec"), 2)
    def parsed(*keys, default):
        for key in keys:
            try:
                value = int(info.get(key) or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if value > 0:
                return value
        return default
    # Missing stream metadata is deliberately not assumed stereo/48 kHz.
    samples = parsed("audio_sample_rate", "sample_rate", default=192_000)
    channels = parsed("audio_channels", "channels", default=8)
    return math.ceil(duration * samples) * channels * sample_bytes + 64 * 1024


@dataclass(frozen=True)
class StorageEstimate:
    source_frames: int
    output_frames: int
    source_rate: Fraction
    target_rate: Fraction
    source_bytes: int
    decoded_bytes: int
    rendered_bytes: int
    output_bytes: int
    output_estimate_bytes: int
    output_kind: str
    output_exact_video_bytes: int | None
    audio_bytes: int
    source_count_exact: bool
    output_count_exact: bool

    @property
    def native_scratch_bytes(self):
        """Native streaming peak scratch, excluding file-render fallback."""
        return self.source_bytes + self.decoded_bytes

    @property
    def total_scratch_bytes(self):
        """Peak scratch reserve, including the staged input and PNG fallback."""
        return self.source_bytes + self.decoded_bytes + self.rendered_bytes

    @property
    def total_bytes(self):
        return self.total_scratch_bytes + self.output_bytes

    def requirements(self, scratch, output, *, include_source=True,
                     include_decoded=True, include_rendered=True, include_output=True):
        """Per-path requirements; check_space merges paths on the same volume."""
        scratch_bytes = ((self.source_bytes if include_source else 0)
                         + (self.decoded_bytes if include_decoded else 0)
                         + (self.rendered_bytes if include_rendered else 0))
        return ((Path(scratch), scratch_bytes),
                (Path(output), self.output_bytes if include_output else 0))


def estimate_storage(info: Mapping, factor: int, quality: str, *, source_bytes=0,
                     target_fps=None, preview_seconds=None, audio=True,
                     output_count=None, source_count=None, output_suffix=None):
    """Plan a peak render budget before decode, or reconcile with exact counts.

    The classic fallback's numbered PNGs are estimated separately. Native
    streaming and VapourSynth may pass include_rendered=False in requirements(),
    but must reserve the fallback before switching to it. A compressed estimate is not an
    exact bound; output_bytes reserves a deliberately larger allowance.
    """
    if type(factor) is not int or factor < 2 or factor > 16:
        raise ValueError("Invalid interpolation multiplier.")
    quality = quality.strip().lower()
    width, height = int(info["width"]), int(info["height"])
    source_rate = _positive_fraction(info["fps"], "source FPS")
    target_rate = (_positive_fraction(target_fps, "target FPS")
                   if target_fps is not None else source_rate * factor)
    if not source_rate < target_rate <= min(source_rate * 16, 480):
        raise ValueError("Invalid target FPS.")
    duration = _positive_fraction(info["duration"], "duration")
    if preview_seconds is not None:
        preview = _positive_fraction(preview_seconds, "preview duration")
        duration = min(duration, preview)
    if source_count is None:
        # Duration from a container is not a guaranteed normalized frame count;
        # use the larger estimate, plus one frame of rounding allowance.
        estimate = math.ceil(duration * source_rate) + 1
        if preview_seconds is None:
            raw_estimate = int(info.get("estimated_frames", 0) or 0)
            estimate = max(estimate, raw_estimate + 1)
        else:
            # Decoder's preview frame cap is rounded, not the full video count.
            estimate = min(estimate, max(2, round(Fraction(str(preview_seconds)) * source_rate)))
        n = max(2, estimate)
    else:
        n = _nonnegative(source_count, "source count")
        if n < 2:
            raise ValueError("At least two source frames are required.")
    ratio = target_rate / source_rate
    # Round exactly as pipeline.output_frames does (nearest, ties up).
    count = math.floor(n * ratio + Fraction(1, 2)) if output_count is None else _nonnegative(output_count, "output count")
    if count < 2:
        raise ValueError("At least two output frames are required.")
    # Do not clamp estimates: a caller must see that a huge proposed export
    # needs huge space even if a separate frame-limit check will reject it.
    frame_bound = png_frame_upper_bound(width, height)
    raw = rgb_avi_frame_bytes(width, height) * count
    output_duration = Fraction(count, 1) / target_rate
    suffix = output_suffix or (".avi" if _avi_output(info, quality) else ".mp4")
    if suffix not in {".avi", ".mp4"}:
        raise ValueError("Unknown output format.")
    is_avi = suffix == ".avi"
    audio_bytes = _audio_allowance(info, output_duration, enabled=audio and preview_seconds is None, avi=is_avi)
    if is_avi:
        exact_video = raw
        # RIFF/OpenDML headers, per-frame/audio indexes and packet alignment:
        # the video payload is exact; the container reserve is intentionally not.
        overhead = max(2 * MIB, (raw + audio_bytes + 99) // 100, count * 128)
        estimate_bytes = raw + audio_bytes + overhead
        reserve = estimate_bytes
        kind = "RGB AVI (video payload exact; audio/container estimated)"
    elif quality in {"match source", "lossless rgb"}:
        exact_video = None
        # Lossless H.264 can approach or exceed the raw payload for noise.
        estimate_bytes = raw * 3 // 4 + audio_bytes + 2 * MIB
        reserve = raw * 5 // 4 + audio_bytes + 2 * MIB
        kind = "Lossless MP4 (estimated; variable compression)"
    else:
        exact_video = None
        # A planning bitrate estimate, not a guaranteed encoded size. A large
        # separate allowance plus live floor checks protects hard-to-code clips.
        bits_per_pixel = {"fast": Fraction(9, 100), "balanced": Fraction(14, 100),
                          "high": Fraction(20, 100), "compatible mp4": Fraction(28, 100)}.get(
                              quality, Fraction(20, 100))
        video_estimate = math.ceil(width * height * count * bits_per_pixel / 8)
        estimate_bytes = video_estimate + audio_bytes + 2 * MIB
        reserve = max(estimate_bytes * 3, raw * 15 // 100 + audio_bytes + 2 * MIB)
        kind = "Compressed MP4 (estimated; variable compression)"
    return StorageEstimate(n, count, source_rate, target_rate,
                           _nonnegative(source_bytes, "source bytes"),
                           n * frame_bound, count * frame_bound, reserve,
                           estimate_bytes, kind, exact_video, audio_bytes,
                           source_count is not None, output_count is not None or source_count is not None)


def _volume_id(path):
    # st_dev distinguishes mounted volumes, unlike path-string/drive-letter
    # comparisons; resolve first so links and aliases address the real volume.
    return os.stat(Path(path).resolve(strict=True)).st_dev


@dataclass(frozen=True)
class VolumeBudget:
    volume: object
    path: Path
    free: int
    required: int
    floor: int

    @property
    def remaining(self):
        """Free space after the requested additional writes."""
        return self.free - self.required

    @property
    def available_above_floor(self):
        return max(0, self.free - self.floor)

    @property
    def deficit(self):
        return max(0, self.required + self.floor - self.free)


def check_space(requirements: Mapping | Iterable[tuple], *, floor=MIN_FREE,
                disk_usage=shutil.disk_usage, volume_id=_volume_id):
    """Validate additional bytes, merging same-volume paths, floor once/volume.

    No filesystem changes are performed. The caller serializes checks with
    admission/reservations, and rechecks while copying or rendering.
    """
    floor = _nonnegative(floor, "free-space floor")
    items = requirements.items() if isinstance(requirements, Mapping) else requirements
    grouped = {}
    for path, additional in items:
        path = Path(path)
        additional = _nonnegative(additional, "storage requirement")
        try:
            volume = volume_id(path)
            free = int(disk_usage(path).free)
            if free < 0:
                raise OSError("Invalid free space")
        except (OSError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise StorageError("Could not verify free space on a required drive. Choose an accessible local folder.") from exc
        old = grouped.get(volume)
        if old is None:
            grouped[volume] = (path, free, additional)
        else:
            representative, old_free, old_required = old
            grouped[volume] = (representative if old_free <= free else path,
                               min(old_free, free), old_required + additional)
    budgets = tuple(VolumeBudget(volume, path, free, required, floor)
                    for volume, (path, free, required) in grouped.items())
    for budget in budgets:
        if budget.deficit:
            drive = budget.path.resolve().anchor or str(budget.path)
            raise StorageError(
                f"Not enough free space on {drive}: requires {human_bytes(budget.required)} "
                f"plus a {human_bytes(budget.floor)} safety reserve, but only "
                f"{human_bytes(budget.free)} is free. Free {human_bytes(budget.deficit)} "
                "or choose a different drive or shorter clip.")
    return budgets


def check_free_floor(*paths, floor=MIN_FREE, disk_usage=shutil.disk_usage, volume_id=_volume_id):
    """Use during source copy, decoding, synthesis and encoding; no new reservation."""
    return check_space(((path, 0) for path in paths), floor=floor,
                       disk_usage=disk_usage, volume_id=volume_id)
