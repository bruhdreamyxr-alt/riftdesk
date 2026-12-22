"""Local, CFR-normalized video stages for RiftDesk. Python 3.10+, FFmpeg 6+."""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

# Never let FFmpeg follow network URLs, image lists, playlists or concat manifests.
_VIDEO_INPUT = [
    "-protocol_whitelist", "file", "-format_whitelist",
    "asf,avi,flv,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,mpeg,mpegts,mpegvideo,mxf,ogg",
    "-max_streams", "64",
]
# Public job controls. Native and web entry points share exactly these caps.
FACTORS = (2, 3, 4, 5, 6, 8, 10, 12, 16)
MAX_OUTPUT_FPS = 480
MAX_OUTPUT_FRAMES = 60_000
_PIXELS = 4096 * 4096
_PROFILES = {"fast": ("superfast", "20"), "balanced": ("veryfast", "18"), "high": ("medium", "16"),
             "compatible mp4": ("veryfast", "12"), "rgb avi": (None, None),
             "lossless rgb": ("ultrafast", "0"), "match source": ("ultrafast", "0")}
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_FILE = re.compile(r"([0-9]{8})\.png\Z", re.ASCII)
_MIB = 1024 ** 2


def system_resources() -> tuple[int, int | None]:
    """Current process CPU availability and available physical system RAM, not VRAM."""
    count = (getattr(os, "process_cpu_count", lambda: None)() or os.cpu_count() or 2)
    if hasattr(os, "sched_getaffinity"):
        try:
            count = len(os.sched_getaffinity(0)) or count
        except OSError:
            pass
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Status(ctypes.Structure):
            _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
                (name, ctypes.c_uint64) for name in ("physical", "available_physical",
                    "page", "available_page", "virtual", "available_virtual", "extended")]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            kernel.GetCurrentProcess.argtypes = ()
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
            kernel.GetProcessAffinityMask.argtypes = (wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t))
            kernel.GetProcessAffinityMask.restype = wintypes.BOOL
            if kernel.GetProcessAffinityMask(kernel.GetCurrentProcess(),
                                               ctypes.byref(mask), ctypes.byref(system_mask)) and mask.value:
                count = min(count, mask.value.bit_count())
        except (OSError, AttributeError):
            pass
        stat = Status()
        stat.length = ctypes.sizeof(stat)
        try:
            kernel.GlobalMemoryStatusEx.argtypes = (ctypes.POINTER(Status),)
            kernel.GlobalMemoryStatusEx.restype = wintypes.BOOL
            if kernel.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return count, stat.available_physical // _MIB
        except (OSError, AttributeError):
            pass
        return count, None

    try:
        with Path("/proc/meminfo").open() as f:
            raw = f.read(8192)
        found = re.search(r"^MemAvailable:\s+([0-9]+) kB", raw, re.MULTILINE)
        available = int(found[1]) // 1024 if found else None
        try:
            group = Path("/sys/fs/cgroup")
            maximum = (group / "memory.max").read_text().strip()
            if maximum != "max":
                current = int((group / "memory.current").read_text())
                effective = max(0, int(maximum) - current) // _MIB
                available = min(available, effective) if available is not None else effective
        except (OSError, ValueError):
            pass
        return count, available
    except OSError:
        return count, None


def video_workers(width: int, height: int, cpus: int, available_mib: int | None) -> dict[str, int]:
    """Bound each concurrent FFmpeg worker pool; never assume all RAM is ours."""
    cpus = max(1, cpus)
    pixels = max(1, width * height)
    # Encoding is normally the largest CPU stage. Give it most of the worker
    # budget, while capping parallel prefetch/filters and every individual pool.
    # FFmpeg coordinates them in its own threads; this is not an affinity mask.
    filters = max(1, min(3, cpus // 4))
    read = max(1, min(4, cpus // 3))
    write = max(1, min(8, cpus - 1))
    # Estimate buffered frame capacity conservatively; buffers include decoder
    # references, RGB conversion, output packets and an x264 lookahead.
    ram = available_mib if available_mib is not None else 4096
    estimated_pool = max(32 * _MIB, min(720 * _MIB, ram * _MIB // 18))
    frame_cost = max(4 * _MIB, pixels * 12)
    pressure = max(1, estimated_pool // frame_cost)
    if pixels > 1920 * 1080 or ram < 4096:
        filters, read = min(filters, max(1, pressure // 2)), min(read, max(1, pressure // 2))
        write = min(write, max(1, pressure))
    # PNG encoding can use more independent frames before inference begins.
    # Leave two logical processors free for decoding, filters and the UI.
    png_workers = write
    if (1280 * 720 <= pixels <= 1920 * 1080 and cpus >= 12
            and (available_mib or 0) >= 4096 and pressure >= 10):
        png_workers = 10
    return {"decodeRead": read, "decodeWrite": png_workers, "encodeRead": read,
            "encodeWrite": write, "filters": filters}


def _workers(info: dict) -> dict[str, int]:
    if "cpu_threads" not in info:
        cpus, ram = system_resources()
        info["cpu_threads"] = video_workers(info["width"], info["height"], cpus, ram)
    return info["cpu_threads"]


def _number(value, fallback=0.0):
    try:
        n = float(value)
        return n if math.isfinite(n) else fallback
    except (ValueError, TypeError, OverflowError):
        return fallback


def _ratio(value):
    try:
        return Fraction(str(value).replace(":", "/"))
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        return Fraction(0)


def _rate(rate):
    if not 1 <= rate <= MAX_OUTPUT_FPS:
        raise ValueError(f"The video frame rate must be between 1 and {MAX_OUTPUT_FPS} FPS.")
    return rate.limit_denominator(100_000)


def _local(file):
    p = Path(file).absolute()
    if os.name == "nt" and (p.drive.startswith("\\\\") or ":" in str(p)[2:]):
        raise ValueError("Use a local drive instead of a network or device path.")
    if p.is_symlink():
        raise ValueError("Use a regular file or directory, not a symbolic link.")
    return p


def _duration(stream):
    exact = _ratio(stream.get("duration_ts")) * _ratio(stream.get("time_base"))
    return float(exact) if exact > 0 else _number(stream.get("duration"))


def probe(ffprobe: str, source: Path, cancelled=lambda: False) -> dict:
    """Inspect a local source. The decoded PNG count, not probe metadata, is authoritative."""
    _cancel(cancelled)
    src = _local(source)
    if not src.is_file() or not src.stat().st_size:
        raise ValueError("Choose a nonempty local video.")
    columns = ("stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,"
               "time_base,start_time,nb_frames,duration,duration_ts,pix_fmt,sample_aspect_ratio,"
               "color_range,color_space,color_primaries,color_transfer,chroma_location,field_order,sample_rate,channels:stream_disposition=attached_pic:"
               "stream_side_data=rotation:format=format_name,duration,start_time")
    args = [str(ffprobe), "-hide_banner", "-v", "error", *_VIDEO_INPUT,
            "-max_pixels", str(_PIXELS), "-threads", "1", "-show_entries", columns, "-of", "json", str(src)]
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=_FLAGS) as proc:
            deadline = time.monotonic() + 40
            try:
                while True:
                    _cancel(cancelled)
                    if time.monotonic() >= deadline:
                        raise ValueError("Video inspection took too long.")
                    try:
                        raw, _ = proc.communicate(timeout=.15)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if proc.returncode or len(raw) > 256 * 1024:
                raise ValueError("Invalid probe output.")
            meta = json.loads(raw)
    except InterruptedError:
        raise
    except (ValueError, OSError) as exc:
        if isinstance(exc, FileNotFoundError):
            raise ValueError("FFprobe wasn't found. Put it alongside FFmpeg.") from None
        raise ValueError("FFprobe couldn't read this video. Use a complete, self-contained video file.") from None
    _cancel(cancelled)
    streams = meta.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise ValueError("The file contains no video track.")
    width, height = int(video.get("width", 0)), int(video.get("height", 0))
    if min(width, height) < 2 or max(width, height) > 16384 or width * height > _PIXELS:
        raise ValueError("Use a video with up to 16.7 megapixels per frame.")
    sar = _ratio(video.get("sample_aspect_ratio"))
    if not Fraction(1, 100) <= sar <= 100:
        sar = Fraction(1)
    rotation = next((_number(s["rotation"]) for s in video.get("side_data_list", []) if "rotation" in s), 0)
    if round(rotation) % 180 == 90:
        width, height, sar = height, width, 1 / sar
    average, base = _ratio(video.get("avg_frame_rate")), _ratio(video.get("r_frame_rate"))
    rate = _rate(average if 1 <= average <= MAX_OUTPUT_FPS else base)
    # A mismatch is a hint, not a conclusive test. Always use PTS-based sampling.
    irregular = bool(average > 0 and base > 0 and abs(base / average - 1) > Fraction(1, 1000))
    container = meta.get("format", {})
    origin = _number(container.get("start_time"))
    video_start = _number(video.get("start_time"), origin)
    audio_start = _number((audio or {}).get("start_time"), origin)
    duration = _duration(video)
    if duration <= 0:
        duration = _number(container.get("duration")) - max(0, video_start - origin)
    if duration <= 0:
        duration = _number(video.get("nb_frames")) / float(rate)
    if not 0 < duration <= 86400:
        raise ValueError("The video needs a known, finite duration. Try saving it as MP4 first.")
    hdr = video.get("color_transfer") in {"smpte2084", "arib-std-b67"}
    interlaced = video.get("field_order") in {"bb", "bt", "tt", "tb"}
    warnings = []
    if irregular:
        warnings.append("Possible variable frame rate: frames are sampled by their timestamps at a constant rate.")
    if interlaced:
        warnings.append("The interlaced input will be deinterlaced before interpolation.")
    if hdr:
        warnings.append("HDR is not supported. Tone-map to SDR before importing this clip.")
    pix_fmt = str(video.get("pix_fmt", ""))
    if not hdr and (re.search(r"(?:p|gray)(?:9|10|12|14|16)(?:le|be)", pix_fmt)
                    or pix_fmt.startswith(("p010", "p012", "p016", "rgb48", "rgba64", "bgr48", "bgra64"))):
        warnings.append("This RIFE workflow converts the video to 8-bit SDR for interpolation.")
    if pix_fmt.startswith(("yuva", "gbrap", "rgba", "bgra", "argb", "abgr", "ya")):
        warnings.append("The H.264 export does not retain a transparency channel.")
    if width % 2 or height % 2:
        warnings.append("Odd dimensions are padded to even sizes for H.264.")
    return {
        "width": width, "height": height, "fps": f"{rate.numerator}/{rate.denominator}",
        "duration": duration, "estimated_frames": max(1, round(duration * float(rate))),
        "video_index": int(video["index"]), "has_audio": audio is not None,
        "container": container.get("format_name"), "video_codec": video.get("codec_name"),
        "pix_fmt": pix_fmt, "color_range": video.get("color_range"),
        "chroma_location": video.get("chroma_location"),
        "color_space": video.get("color_space"), "color_primaries": video.get("color_primaries"),
        "color_transfer": video.get("color_transfer"),
        "audio_index": int(audio["index"]) if audio else None,
        "audio_codec": (audio or {}).get("codec_name", ""), "audio_duration": _duration(audio or {}),
        "audio_sample_rate": (audio or {}).get("sample_rate",0), "audio_channels": (audio or {}).get("channels",0),
        "video_offset": video_start - origin, "audio_offset": audio_start - video_start,
        "sar": str(sar), "vfr": irregular, "hdr": hdr, "interlaced": interlaced, "warnings": warnings,
    }


def _cancel(cancelled):
    if cancelled():
        raise InterruptedError("Cancelled.")


class _ProcessFailure(ValueError):
    """An FFmpeg codec or input failure, not a cancellation or timeout."""


def _try_amf(quality):
    return quality == "fast" and os.name == "nt"


def _run(ffmpeg, args, estimate, progress, cancelled, cwd, stage, stream=None):
    """Track real completed FFmpeg frames. Bound log memory; never relay raw paths."""
    _cancel(cancelled)
    progress(None)
    command = [str(ffmpeg), "-nostdin", "-hide_banner", "-v", "error", "-xerror",
               "-nostats", "-stats_period", "0.25", "-progress", "pipe:1", "-n", *args]
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE if stream else subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=cwd, creationflags=_FLAGS)
    except OSError:
        raise ValueError("Could not start FFmpeg. Check the executable and its location.") from None
    state = {"frames": 0, "reason": ""}
    def read_progress():
        for line in iter(lambda: proc.stdout.readline(4096), b""):
            if line.startswith(b"frame="):
                number = line[6:].strip()
                if number.isdigit() and len(number) < 12:
                    state["frames"] = int(number)
    def read_errors():
        for line in iter(lambda: proc.stderr.readline(4096), b""):
            if b"No space left" in line:
                state["reason"] = "The drive ran out of space. Try a shorter clip or a larger drive."
            elif b"Unknown encoder" in line or b"Encoder not found" in line:
                state["reason"] = "Use an FFmpeg build with the PNG, libx264 and AAC encoders."
            elif b"out of memory" in line.lower() or b"Cannot allocate memory" in line:
                state["reason"] = "FFmpeg ran out of memory. Try a smaller video."
    finished = threading.Event()
    feed_errors = []

    def feed():
        try:
            with proc.stdin:
                stream.write_to(proc.stdin, finished)
        except BrokenPipeError:
            pass  # FFmpeg will report its own error, e.g. an unavailable encoder.
        except Exception as exc:
            feed_errors.append(exc)

    threads = []
    with proc:
        try:
            for method in ((read_progress, read_errors, feed) if stream else (read_progress, read_errors)):
                t = threading.Thread(target=method, daemon=True)
                t.start()
                threads.append(t)
            last = 0
            last_tick = time.monotonic()
            raw = isinstance(stream, RawFrameStream)
            # A clean FFmpeg exit can precede validation of the producer's exit.
            while proc.poll() is None or (raw and proc.returncode == 0 and threads[-1].is_alive()):
                _cancel(cancelled)
                now = time.monotonic()
                frame = state["frames"]
                if frame > last:
                    last = frame
                    last_tick = now
                    progress(min(99.9, 100.0 * frame / max(1, estimate)))
                # Raw producers may be synthesizing frames behind x264's lookahead.
                if raw:
                    last_tick = max(last_tick, stream.last_write)
                if now - last_tick > 300 and (not stream or raw or stream.ready.is_set()):
                    raise ValueError(f"FFmpeg stopped responding while {stage}. Try a shorter or different clip.")
                if proc.returncode == 0:
                    threads[-1].join(.15)
                    continue
                try:
                    proc.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            finished.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for t in threads:
                t.join()
    _cancel(cancelled)
    if feed_errors and (proc.returncode == 0 or not isinstance(feed_errors[0], OSError)):
        raise feed_errors[0]
    if proc.returncode != 0:
        if state["reason"] and "encoder" not in state["reason"]:
            raise ValueError(state["reason"])
        raise _ProcessFailure(state["reason"] or f"FFmpeg failed while {stage}. Check the file and available disk space.")
    return state["frames"]


def _count(folder, cancelled, *, sizes=False, lengths=None):
    count = high = bytes_used = 0
    with os.scandir(folder) as files:
        for item in files:
            found = _FILE.fullmatch(item.name)
            if not found or not item.is_file(follow_symlinks=False) or int(found[1]) < 1:
                raise ValueError("The frame folder contains unexpected files.")
            if not count % 256:
                _cancel(cancelled)
            count += 1
            high = max(high, int(found[1]))
            if sizes:
                size = item.stat(follow_symlinks=False).st_size
                bytes_used += size
                if lengths is not None:
                    lengths[int(found[1])] = size
    if count != high:
        raise ValueError("Some numbered frames are missing. No partial video was saved.")
    return (count, bytes_used) if sizes else count


_MATRICES = {"bt709", "bt470bg", "smpte170m", "smpte240m", "fcc", "bt2020nc"}
_PRIMARIES = {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "film",
              "bt2020", "smpte428", "smpte431", "smpte432", "jedec-p22", "ebu3213"}
_TRANSFERS = {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "linear",
              "log100", "log316", "iec61966-2-4", "bt1361e", "iec61966-2-1",
              "bt2020-10", "bt2020-12", "smpte428"}


def _matrix(info):
    matrix = info.get("color_space")
    if matrix in _MATRICES:
        return matrix
    return "bt709" if max(info["width"], info["height"]) >= 1280 else "smpte170m"


def _full_range(info):
    return info.get("color_range") == "pc" or info.get("pix_fmt", "").startswith("yuvj")


def _chroma(info):
    location = info.get("chroma_location")
    if (location in {"left", "center", "topleft", "top", "bottomleft", "bottom"}
            and info.get("pix_fmt", "").replace("yuvj", "yuv").startswith("yuv420")):
        return location
    return None


def display_rgb(info):
    return source_rgb(info, matching=bool(_match_format(info)) and not info.get("hdr"))


def source_rgb(info, *, matching=False):
    """Normalize once at source resolution, before inference or preview resizing."""
    if matching:
        # Use the same high-precision converter in both directions. Mixing
        # rounding rules can make flat colors pulse between source frames.
        levels = "full" if _full_range(info) else "limited"
        chroma = f":chromalin={_chroma(info)}" if _chroma(info) else ""
        return (f"zscale=matrixin={_matrix(info)}:rangein={levels}:matrix=gbr:range=full{chroma},"
                "format=gbrp,format=rgb24")
    if not info.get("pix_fmt", "").startswith(("yuv", "nv", "p0", "p2", "p4", "uyvy", "yuyv")):
        return "format=rgb24"
    matrix, levels = info.get("color_space"), info.get("color_range")
    options = []
    if matrix in _MATRICES or matrix in (None, "unknown", "unspecified"):
        options.append("in_color_matrix=" + _matrix(info))
    if levels in {"tv", "pc"}:
        options.append("in_range=" + levels)
    if not options:
        return "format=rgb24"
    return "scale=" + ":".join(options) + ":out_range=pc,format=rgb24"


def export_suffix(info, quality):
    """Keep untagged Windows RGB footage on the same editor import path."""
    if quality == "rgb avi":
        return ".avi"
    if (quality == "match source" and info.get("container") == "avi"
            and info.get("video_codec") == "rawvideo" and info.get("pix_fmt") == "bgr24"
            and info.get("color_range") in (None, "unknown", "unspecified", "pc")
            and info.get("color_space") in (None, "unknown", "unspecified", "gbr")
            and all(info.get(key) in (None, "unknown", "unspecified")
                    for key in ("color_primaries", "color_transfer"))):
        return ".avi"
    return ".mp4"


def avi_frame_bytes(width, height):
    return ((width * 3 + 3) & ~3) * height


def _export_color(info, rgb, pixel_format, matching, *, compatible=False):
    # PNG and raw input can have different or absent tags. Both contain full
    # range RGB. Label the actual encoded representation, preserving the
    # original primaries and transfer without applying a second gamma curve.
    if rgb:
        matrix, levels = "gbr", "pc"
        conversion = "format=rgb24"
    else:
        matrix = _matrix(info)
        levels = "pc" if not compatible and _full_range(info) and info.get("color_space") != "gbr" else "tv"
        if matching or compatible:
            output_range = "full" if levels == "pc" else "limited"
            chroma = ":chromal=left" if compatible else (f":chromal={_chroma(info)}" if _chroma(info) else "")
            conversion = (f"format=gbrp,zscale=rangein=full:matrixin=gbr:matrix={matrix}:"
                          f"range={output_range}{chroma},format={pixel_format}")
        else:
            conversion = (f"scale=in_range=pc:out_range={levels}:out_color_matrix={matrix},"
                          f"format={pixel_format}")
        # Keep untagged YUV untagged so the editor applies the same assumptions
        # to both clips. Only the internal RGB round trip needs a fallback.
        if matching and info.get("color_space") not in _MATRICES:
            matrix = "unknown"
    tags = [f"range={levels}", f"colorspace={matrix}"]
    flags = ["-color_range", levels, "-colorspace", "rgb" if rgb else matrix]
    if compatible:
        flags += ["-chroma_sample_location", "left"]
    elif matching and _chroma(info):
        flags += ["-chroma_sample_location", _chroma(info)]
    for field, option, allowed in (("color_transfer", "color_trc", _TRANSFERS),
                                   ("color_primaries", "color_primaries", _PRIMARIES)):
        value = info.get(field)
        if value in allowed:
            tags.append(f"{option}={value}")
            flags.extend(["-" + option, value])
    return conversion, "setparams=" + ":".join(tags), flags


def _source_filters(info, rate):
    filters = ["setpts=PTS-STARTPTS"]
    if info.get("interlaced"):
        filters.append("bwdif=mode=send_frame:parity=auto:deint=all")
    filters.append(f"fps=fps={rate.numerator}/{rate.denominator}:start_time=0:round=near")
    return filters


def _match_format(info):
    """Preserve common planar SDR formats that x264 encodes losslessly."""
    fmt = info.get("pix_fmt", "").replace("yuvj", "yuv")
    if info.get("color_space") not in _MATRICES | {None, "unknown", "unspecified"}:
        return None
    if not re.fullmatch(r"yuv4(?:20|22|44)p(?:10le)?", fmt):
        return None
    if (info["width"] % 2 and not fmt.startswith("yuv444")) or (
            info["height"] % 2 and fmt.startswith("yuv420")):
        return None
    return fmt


def _repeated_frames(folder, lengths, cancelled):
    """Only read adjacent, equal-size PNGs. A matching size alone is insufficient."""
    previous = None
    for index in range(2, len(lengths) + 1):
        if lengths[index] != lengths[index - 1]:
            previous = None
            continue
        for slot in (index - 1, index) if previous is None else (index,):
            digest = hashlib.sha256()
            with (folder / f"{slot:08d}.png").open("rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    _cancel(cancelled)
                    digest.update(block)
            current = digest.digest()
            if slot == index and current == previous:
                yield index
            previous = current


def _hold_condition(holds):
    """Create a balanced lookup for FFmpeg's zero-based timeline variable n."""
    intervals = []
    for slot in sorted(holds):
        if intervals and slot == intervals[-1][1] + 2:
            intervals[-1][1] += 1
        else:
            intervals.append([slot - 1, slot - 1])

    def condition(lo, hi):
        if hi - lo == 1:
            start, end = intervals[lo]
            return f"between(n,{start},{end})"
        mid = (lo + hi) // 2
        return f"if(lt(n,{intervals[mid][0]}),{condition(lo, mid)},{condition(mid, hi)})"

    return condition(0, len(intervals)) if intervals else "0"


def _match_graph(info, fmt, count, source_rate, rate, conversion, labels, sar, *, midpoints=False):
    """Replace source-aligned slots with original YUV planes, without an RGB round trip.

    The first stream is the interpolation clock. Framesync picks the preceding
    normalized source frame. Opacity zero selects that input exactly on the
    shared grid, and the disabled filter passes generated frames unchanged.
    """
    n = info["source_frames"]
    step = count // math.gcd(n, count)
    last = ((n - 1) * count + n - 1) // n
    holds = set(info.get("cuts", ())) | set(info.get("repeats", ()))
    enable = f"not(mod(n,{step}))+gte(n,{last})+" + _hold_condition(cut_holds(holds, n, count))
    clock = f"settb={rate.denominator}/{rate.numerator}"
    original = _source_filters(info, source_rate)
    # Match tags before framesync. Otherwise FFmpeg can silently insert a
    # color conversion on the original input to reconcile the two streams.
    original += [f"trim=end_frame={n}", labels, f"format={fmt}",
                 clock, f"setpts=ceil(N*{count}/{n})"]
    # For 2x, the RGB stream only needs the second slot of each pair.
    # Duplicate the converted midpoint by reference. The first copy is
    # overwritten with the original YUV frame by the exact same blend below.
    duplicate = f"fps=fps={rate.numerator}/{rate.denominator}:start_time=0:round=near," if midpoints else ""
    return (f"[0:v]{conversion},{labels},{duplicate}{clock},setpts=N[rendered];"
            f"[1:{int(info['video_index'])}]{','.join(original)}[original];"
            f"[rendered][original]blend=all_opacity=0:enable='{enable}',"
            f"setsar={sar.numerator}/{sar.denominator}:max=10000,{labels}[matched]")


def decode(ffmpeg: str, source: Path, frames_dir: Path, info: dict, quality: str, progress, cancelled) -> int:
    """Decode one-based RGB PNGs into the caller's empty, disposable directory."""
    _cancel(cancelled)
    if quality not in _PROFILES:
        raise ValueError("Choose a supported quality preset.")
    if info.get("hdr"):
        raise ValueError("HDR is not supported. Tone-map the video to SDR first.")
    src, folder = _local(source), _local(frames_dir)
    if not src.is_file() or not folder.is_dir() or any(folder.iterdir()):
        raise ValueError("Decoding needs a local source and a new empty frame folder.")
    rate = _rate(_ratio(info["fps"]))
    source_cap = MAX_OUTPUT_FRAMES if info.get("output_rate") else MAX_OUTPUT_FRAMES // min(FACTORS)
    limit = min(source_cap, max(2, int(info.get("max_frames", source_cap))))
    estimate = int(info["estimated_frames"])
    seek = []
    preview = info.get("preview_start")
    if preview is not None:
        if not 0 <= preview < info["duration"]:
            raise ValueError("Choose a preview start within the video.")
        seek = ["-ss", f"{preview + info['video_offset']:.9f}"]
        seconds = info.get("preview_seconds", 3.0)
        if not isinstance(seconds,(int,float)) or not math.isfinite(seconds) or not 0.1 <= seconds <= 3.0:
            raise ValueError("Choose a preview duration from 0.1 to 3 seconds.")
        limit = min(limit, max(2, round(seconds * rate)))
        estimate = min(estimate, limit)
    if estimate > limit + 1:
        raise ValueError(f"This export would exceed the frame limit. Use a clip of about {limit / float(rate):.1f} seconds or less.")
    matching = quality in {"match source", "compatible mp4", "rgb avi"} and bool(_match_format(info))
    filters = [*_source_filters(info, rate), source_rgb(info, matching=matching)]
    workers = _workers(info)
    # Detect scene boundaries on the exact normalized RGB frames in this pass.
    # No lossy proxy, extra decode, or second full-frame read.
    if info.get("protect_cuts"):
        filters.extend(["scdet=threshold=15", "metadata=mode=print:key=lavfi.scd.time:file=cuts.txt"])
    # PNG Up encodes differences between scanlines within the same frame.
    # This reduces HD scratch writes while preserving every RGB byte.
    predictor = "up" if info["width"] * info["height"] >= 1280 * 720 else "none"
    args = ["-filter_threads", str(workers["filters"]), *seek, *_VIDEO_INPUT, "-max_pixels", str(_PIXELS),
            "-threads", str(workers["decodeRead"]), "-i", str(src),
            "-map", f"0:{int(info['video_index'])}", "-an", "-sn", "-dn", "-map_metadata", "-1",
            "-vf", ",".join(filters), "-fps_mode", "passthrough", "-frames:v", str(limit if preview is not None else limit + 1),
            "-c:v", "png", "-threads", str(workers["decodeWrite"]), "-pred", predictor, "-compression_level", "1",
            "-start_number", "1", "-f", "image2", "%08d.png"]
    written = _run(ffmpeg, args, estimate, progress, cancelled, folder, "decoding the video")
    if info.get("protect_cuts"):
        manifest = folder / "cuts.txt"
        with manifest.open(encoding="ascii") as records:
            info["cuts"] = frozenset(int(m[1]) + 1 for line in records
                                     if (m := re.match(r"frame:(\d+)\s", line)) and int(m[1]) > 0)
        manifest.unlink()
    lengths = {} if matching and quality == "match source" else None
    count, info["decoded_png_bytes"] = _count(folder, cancelled, sizes=True, lengths=lengths)
    if count > limit:
        raise ValueError("Too many decoded frames. Split the clip into smaller sections.")
    if count < 2 or count != written:
        raise ValueError("Could not extract at least two consistent video frames.")
    if lengths is not None:
        info["repeats"] = frozenset(_repeated_frames(folder, lengths, cancelled))
    _cancel(cancelled)
    progress(100.0)
    return count


def output_frames(frames, source, target):
    """Nearest whole output frame. Integer multipliers preserve every source timestamp."""
    return math.floor(frames * Fraction(target) / Fraction(source) + Fraction(1, 2))


def cut_holds(cuts, frames, count):
    """Map 1-based output slots inside a cut to the preceding 1-based source image."""
    holds = {}
    for right in cuts:
        if 2 <= right <= frames:
            start = (right - 2) * count // frames + 1
            end = ((right - 1) * count + frames - 1) // frames
            for slot in range(start, end):
                holds[slot + 1] = right - 1
    return holds


class RawFrameStream:
    """A restartable source of complete 8-bit frames, one FFmpeg attempt at a time.

    factory(stop_event) must abort any blocking reads when stop_event is set.
    Exhaustion certifies a clean producer exit. An AMF retry starts a fresh source.
    """

    def __init__(self, factory, width, height, count, pixel_format="rgb24"):
        if (pixel_format not in ("rgb24", "gbrp") or
                any(type(d) is not int or not 1 <= d <= 16384 for d in (width, height)) or
                width * height > _PIXELS or type(count) is not int or not 2 <= count <= MAX_OUTPUT_FRAMES):
            raise ValueError("Invalid raw video stream format, dimensions or length.")
        self.factory, self.pixel_format = factory, pixel_format
        self.preview = None
        self.midpoints = False
        self.width, self.height, self.count = width, height, count
        self.ready = threading.Event()
        self.last_write = 0.0

    def write_to(self, pipe, finished):
        self.ready.clear()
        size = self.width * self.height * 3
        frames = iter(self.factory(finished))
        written = 0
        try:
            for image in frames:
                if finished.is_set():
                    return
                if written >= self.count or memoryview(image).nbytes != size:
                    raise ValueError("Unexpected raw video frame length or count.")
                # Keep consuming and validating the producer's complete stream,
                # even when Match source will replace the original RGB slots.
                if (not self.midpoints or written % 2) and pipe.write(image) != size:
                    raise BrokenPipeError("FFmpeg stopped receiving frames.")
                written += 1
                self.last_write = time.monotonic()
                if self.preview and (not self.midpoints or written % 2 == 0):
                    self.preview(written, image, self.pixel_format)
        finally:
            close = getattr(frames, "close", None)
            if close is not None:
                close()
        if finished.is_set():
            return
        if written != self.count:
            raise ValueError("The raw video stream ended before all frames arrived.")
        self.ready.set()


class FrameStream:
    """Feed completed PNGs in order, with one bounded buffer and no partial publication."""

    def __init__(self, folder, source, count, holds, check_frame):
        self.folder, self.source, self.count = folder, source, count
        self.holds, self.check_frame = holds, check_frame
        self.preview = None
        self.ready = threading.Event()
        self.abort = threading.Event()

    def write_to(self, pipe, finished):
        for index in range(1, self.count + 1):
            original = self.holds.get(index)
            path = (self.source / f"{original:08d}.png" if original else
                    self.folder / f"{index:08d}.png")
            while not finished.is_set() and not self.abort.is_set():
                validated = self.ready.is_set()
                try:
                    self.check_frame(path)
                    image = path.open("rb")
                except (OSError, ValueError):
                    if validated:
                        raise ValueError("A completed frame could not be read.")
                    finished.wait(.012)
                    continue
                with image:
                    shutil.copyfileobj(image, pipe, length=256 * 1024)
                if self.preview:
                    self.preview(index, path, "png")
                break
            else:
                return


def encode(ffmpeg: str, source: Path, output_dir: Path, target: Path, info: dict, factor: int,
           quality: str, frame_count: int, progress, cancelled) -> None:
    """Publish one complete video with optional audio after validating the stream."""
    _cancel(cancelled)
    src, folder, target = _local(source), _local(output_dir), _local(target)
    suffix = export_suffix(info, quality)
    avi = suffix == ".avi"
    compatible = quality == "compatible mp4"
    if target.suffix.lower() != suffix or not target.parent.is_dir():
        raise ValueError(f"Choose a writable local {suffix[1:].upper()} destination.")
    if os.path.lexists(target):
        raise FileExistsError("The destination already exists.")
    if not src.is_file() or not folder.is_dir() or type(factor) is not int or factor not in FACTORS or quality not in _PROFILES:
        raise ValueError("Invalid source, frame folder, multiplier or quality.")
    source_rate = _ratio(info["fps"])
    rate = _rate(info.get("output_rate", source_rate * factor))
    stream = info.get("stream")
    expected = output_frames(info.get("source_frames", frame_count // factor), source_rate, rate)
    match = _match_format(info) if quality == "match source" else None
    if (not source_rate < rate <= 16 * source_rate or not 2 <= frame_count <= MAX_OUTPUT_FRAMES
            or frame_count != expected or (not stream and _count(folder, cancelled) != frame_count)):
        raise ValueError("The generated frames are incomplete or out of sequence. Nothing was exported.")
    length = float(Fraction(frame_count) / rate)
    if avi and shutil.disk_usage(target.parent).free < avi_frame_bytes(info["width"], info["height"]) * frame_count + 64*_MIB:
        raise ValueError("Not enough free space for uncompressed RGB AVI. Choose Compatible MP4 or a larger drive.")
    workers = _workers(info)
    command = ["-filter_threads", str(workers["filters"]),
               "-protocol_whitelist", "file", "-f", "image2", "-pattern_type", "sequence",
               "-framerate", f"{rate.numerator}/{rate.denominator}", "-start_number", "1",
               "-start_number_range", "1", "-threads", str(workers["encodeRead"]), "-max_pixels", str(_PIXELS),
               "-i", "%08d.png"]
    if isinstance(stream, RawFrameStream):
        if (stream.width, stream.height, stream.count) != (info["width"], info["height"], frame_count):
            raise ValueError("Raw stream dimensions or length do not match the video.")
        stream.midpoints = bool(match and rate == 2 * source_rate and frame_count == 2 * info.get("source_frames", 0))
        input_rate = source_rate if stream.midpoints else rate
        command = ["-filter_threads", str(workers["filters"]), "-f", "rawvideo",
                   "-pixel_format", stream.pixel_format, "-video_size", f"{stream.width}x{stream.height}",
                   "-framerate", f"{input_rate.numerator}/{input_rate.denominator}", "-threads", "1",
                   "-max_pixels", str(_PIXELS), "-i", "pipe:0"]
    elif stream:
        command = ["-filter_threads", str(workers["filters"]), "-f", "image2pipe",
                   "-framerate", f"{rate.numerator}/{rate.denominator}", "-codec:v", "png",
                   "-probesize", "32", "-analyzeduration", "1", "-threads", str(workers["encodeRead"]),
                   "-max_pixels", str(_PIXELS), "-i", "pipe:0"]
    use_audio = bool(info.get("audio_enabled", True) and info.get("has_audio"))
    if use_audio or match:
        if match and info.get("preview_start") is not None:
            command += ["-ss", f"{info['preview_start'] + info['video_offset']:.9f}"]
        command += ["-itsoffset", f"{-info['video_offset']:.9f}", *_VIDEO_INPUT,
                    "-max_pixels", str(_PIXELS), "-threads", str(workers["decodeRead"] if match else 1)]
        if not match:
            command.append("-vn")
        command += ["-sn", "-dn", "-i", str(src)]
    command += ["-map", "[matched]" if match else "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]
    if use_audio:
        command += ["-map", f"1:{int(info['audio_index'])}"]
        if avi:
            # Keep the original PCM precision for uncompressed Windows sources.
            codec = info.get("audio_codec")
            if codec not in {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le"}:
                codec = "pcm_s16le"
            command += ["-af", f"aresample=async=1:first_pts=0,atrim=end={length:.9f}", "-c:a", codec]
        elif (info.get("audio_codec") == "aac" and abs(info["audio_offset"]) < .001 and
                0 < info["audio_duration"] <= length + .001):
            command += ["-c:a", "copy"]
        else:
            command += ["-af", f"aresample=async=1:first_pts=0,atrim=end={length:.9f}",
                        "-c:a", "aac", "-b:a", "192k"]
    else:
        command += ["-an"]
    sar = _ratio(info["sar"])
    preset, crf = _PROFILES[quality]
    lossless = avi or quality in ("lossless rgb", "match source")
    rgb = lossless and not match
    pixel_format = match or ("rgb24" if rgb else "yuv420p")
    conversion, labels, tags = _export_color(info, rgb, pixel_format, bool(match), compatible=compatible)
    if match:
        metadata = dict(info, source_frames=info.get("source_frames", frame_count // factor))
        graph = _match_graph(metadata, match, frame_count, source_rate, rate, conversion, labels, sar,
                             midpoints=isinstance(stream, RawFrameStream) and stream.midpoints)
        command += ["-filter_complex_threads", str(workers["filters"])]
    else:
        padding = "" if lossless else "pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0,"
        # Positive-height Windows bitmaps are stored bottom up. The AVI flag
        # changes only the header, so the row flip must accompany it.
        filters = "format=bgr24,vflip" if avi else f"{conversion},{labels}"
        vf = f"{padding}setsar={sar.numerator}/{sar.denominator}:max=10000,{filters}"
        command += ["-vf", vf]
    command += ["-fps_mode", "passthrough"]
    # x264 CRF 0 still quantizes 10-bit video. Constant QP 0 is lossless.
    encoders = [("libx264rgb" if rgb else "libx264",
                 ["-preset", preset, "-qp" if match else "-crf", crf,
                  "-threads:v", str(workers["encodeWrite"])])]
    if compatible:
        encoders[0][1].extend(["-profile:v", "high"])
    if _try_amf(quality) and rate <= 120:
        # Above 120 FPS use software H.264; real device-specific hardware
        # limits are not inferred from support for the encoder itself.
        # Try the real render, not just an encoder-list check. Missing GPUs/drivers,
        # unsupported dimensions or unsupported rates fall back before publication.
        encoders.insert(0, ("h264_amf", ["-quality", "speed", "-rc", "cqp", "-qp_i", "19", "-qp_p", "21"]))
    # Align the MP4 movie edit-list clock with the exact video rate.
    timescale = str(rate.numerator * max(1, 1000 // rate.numerator))
    tail = ["-pix_fmt", pixel_format, *tags,
            "-video_track_timescale", timescale, "-movie_timescale", timescale,
            "-movflags", "+faststart+write_colr", "-t", f"{length:.9f}", "-f", "mp4"]
    if avi:
        encoders = [("rawvideo", ["-threads:v", "1"])]
        tail = ["-pix_fmt", "bgr24", "-flipped_raw_rgb", "1", "-t", f"{length:.9f}", "-f", "avi"]
    with tempfile.TemporaryDirectory(prefix=".rift-", dir=target.parent) as tmp:
        if match:
            # Clips with many cuts can exceed Windows' command-line limit.
            script = Path(tmp) / "match.ffgraph"
            script.write_text(graph, encoding="ascii")
            command += ["-filter_complex_script", str(script)]
        info["encoder_fallback"] = False
        for encoder, options in encoders:
            _cancel(cancelled)
            staged = Path(tmp) / (encoder + suffix)
            args = [*command, "-c:v", encoder, *options, *tail, str(staged)]
            try:
                written = _run(ffmpeg, args, frame_count, progress, cancelled, folder, "encoding " + suffix[1:].upper(),
                               *((stream,) if stream else ()))
                if written != frame_count or not staged.is_file() or not staged.stat().st_size:
                    raise _ProcessFailure("Not all output frames could be encoded. No partial file was published.")
                info["encoder_used"] = encoder
                break
            except _ProcessFailure as exc:
                if avi:
                    raise ValueError("RGB AVI failed. Check available space or choose Compatible MP4.") from exc
                if match:
                    raise ValueError("Match source failed. Check disk space or choose Lossless RGB.") from exc
                if lossless:
                    raise ValueError("Lossless RGB failed. Check disk space and FFmpeg libx264rgb support.") from exc
                if encoder != "h264_amf":
                    raise
                _cancel(cancelled)
                staged.unlink(missing_ok=True)
                info["encoder_fallback"] = True
        if isinstance(stream, RawFrameStream):
            if not stream.ready.is_set():
                raise ValueError("The raw video stream did not finish successfully.")
        elif stream:
            while not stream.ready.wait(.05):
                _cancel(cancelled)
            if _count(folder, cancelled) != frame_count:
                raise ValueError("The generated frame sequence is incomplete.")
        _cancel(cancelled)
        if os.name == "nt":
            os.rename(staged, target)
        else:
            os.link(staged, target)
    progress(100.0)
