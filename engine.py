"""One local RIFE NCNN Vulkan process per clip, no external Python packages.

Both nihui 20221029 and TNTwise 20250112 main.cpp use t(i) = i * input_count / output_count
and clamps t at the final image. Requesting N * factor thus preserves the
source duration. Each verbose 'done' follows a successful image write.
"""
from __future__ import annotations

from collections import Counter, deque
from contextlib import suppress
from collections.abc import Callable
from hashlib import sha256
import math
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time

from pipeline import FACTORS, MAX_OUTPUT_FRAMES
import vulkan_profile


_FRAME = re.compile(r"([0-9]{8})\.png")
_DONE = re.compile(rb"->\s+(?:.*[/\\])?([0-9]{8})\.png\s+done(?:\s+\(q\s*-\s*\d+(?:\.\d+)?%?\))?\s*$", re.IGNORECASE)
_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
_MAX_OUTPUT = MAX_OUTPUT_FRAMES
_MAX_BYTES = 512 * 1024 * 1024
_MAX_PAUSE = 180.0



def vulkan_threads(
    width: int, height: int, gpu: int | None = None, *,
    cpus: int | None = None, available_bytes: int | None = None,
) -> str:
    """Conservative NCNN -j selection, not a speed or VRAM estimate.

    The CLI always has two 8-task image queues; changing -j only changes
    the number of workers that fill/drain them. On a GPU, the middle
    field is concurrent inference, which can multiply Vulkan allocation.
    On CPU (-g -1), it instead caps native compute threads for one task.
    Available_bytes is current system RAM (including pressure from an iGPU),
    never a claim about the GPU memory budget.
    """
    if any(type(x) is not int or not 0 < x <= 16384 for x in (width, height)):
        raise ValueError("Use valid positive frame dimensions.")
    if gpu is not None and (type(gpu) is not int or not -1 <= gpu <= 15):
        raise ValueError("Select Auto, CPU, or a valid GPU index.")
    if cpus is None:
        cpus = os.cpu_count() or 1
    if type(cpus) is not int or cpus < 1:
        raise ValueError("Use a positive logical CPU count.")
    if available_bytes is not None and (type(available_bytes) is not int or available_bytes < 0):
        raise ValueError("Use a nonnegative available memory estimate.")
    pixels = width * height
    low_memory = available_bytes is not None and available_bytes < 2 * 1024**3
    memory_for_two = available_bytes is not None and available_bytes >= 4 * 1024**3
    if cpus <= 2 or low_memory:
        return "1:1:1"
    if gpu == -1:
        return f"1:{min(cpus - 1, 4 if memory_for_two and pixels <= 1920 * 1080 else 2)}:1"
    # Small frames need less working memory. Keep two Vulkan tasks in
    # flight on iGPUs even when free system RAM is between 2 and 4 GiB.
    small_frames = available_bytes is not None and pixels <= 1280 * 720
    if cpus >= 6 and (memory_for_two or small_frames) and pixels <= 1920 * 1080:
        return "2:2:2"
    return "1:1:2"


def _regular(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _path(value: Path, label: str, *, folder: bool) -> Path:
    p = Path(value).absolute()
    if os.name == "nt" and (p.drive.startswith("\\\\") or ":" in str(p)[2:]):
        raise ValueError(f"Choose a local {label}, not a network or device path.")
    try:
        s = p.lstat()
    except OSError:
        raise ValueError(f"Could not find the {label}. Check setup and try again.") from None
    if (getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(s.st_mode) if folder else _regular(s))):
        raise ValueError(f"The {label} must be a regular local {'folder' if folder else 'file'}.")
    return p.resolve()


def _frame_header(path: Path) -> tuple[int, int]:
    """Fast integrity guard. FFmpeg still fully decodes every frame when exporting."""
    with path.open("rb", buffering=0) as image:
        head = image.read(24)
        if len(head) != 24 or not head.startswith(_PNG):
            raise ValueError("RIFE produced an unreadable PNG frame.")
        width, height = struct.unpack(">II", head[16:])
        if not (0 < width <= 16384 and 0 < height <= 16384 and width * height <= 67108864):
            raise ValueError("Frame dimensions are invalid or too large for this backend.")
        image.seek(-len(_END), os.SEEK_END)
        if image.read(len(_END)) != _END:
            raise ValueError("A frame was not fully written. Check free disk space.")
        return width, height


def _check_cancel(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise InterruptedError("Interpolation cancelled.")


def _sequence(directory: Path, count: int, cancelled, *, dimensions=None, sizes=None) -> tuple[int, int]:
    """Require exact names, no links or sidecars: the backend enumerates the whole folder."""
    total = 0
    with os.scandir(directory) as entries:
        for item in entries:
            if total % 64 == 0:
                _check_cancel(cancelled)
            m = _FRAME.fullmatch(item.name)
            info = item.stat(follow_symlinks=False)
            if (not m or not 1 <= int(m[1]) <= count or not _regular(info)
                    or not 45 <= info.st_size <= _MAX_BYTES):
                raise ValueError("The frame sequence contains an unexpected, invalid or incomplete file.")
            total += 1
            if sizes is not None:
                sizes[int(m[1]) - 1] = info.st_size
            if dimensions is not None and _frame_header(Path(item.path)) != dimensions:
                raise ValueError("RIFE returned a different frame size. Check the model and video.")
    if total != count:
        raise ValueError(f"Expected {count:,} PNG frames but found {total:,}. Check RIFE and free disk space.")
    return dimensions if dimensions is not None else _frame_header(directory / "00000001.png")


class _Meter:
    def __init__(self, count: int):
        self._seen = bytearray(count + 1)
        self.count = 0
        self._lock = threading.Lock()
        self._next = 1
        self.error = ""
        self.queues = {}

    def mark(self, idx: int) -> None:
        if not 0 < idx < len(self._seen):
            return
        with self._lock:
            if not self._seen[idx]:
                self._seen[idx] = 1
                self.count += 1

    def contiguous(self, prefix):
        """Verbose completions can arrive out of order with concurrent inference."""
        with self._lock:
            while prefix + 1 < len(self._seen) and self._seen[prefix + 1]:
                prefix += 1
        return prefix

    def consume(self, pipe) -> None:
        """A drain thread prevents verbose output from blocking GPU work."""
        try:
            for line in iter(lambda: pipe.readline(16384), b""):
                # Wide-character console output can be UTF-16 on Windows.
                line = line.replace(b"\x00", b"")
                match = _DONE.search(line)
                if match:
                    self.mark(int(match[1]))
                    continue
                device = vulkan_profile.parse_queue(line)
                if device:
                    self.queues[device[0]] = device[1]
                    continue
                low = line.lower()
                if b"invalid gpu device" in low:
                    self.error = "RIFE couldn't use that GPU. Try Auto or update your Vulkan driver."
                elif b"unknown model dir" in low or b"only rife-v4" in low or b"failed to load" in low:
                    self.error = "RIFE could not load this model. Choose a compatible RIFE v4 NCNN model."
                elif b"out of memory" in low or b"vk_error_out_of_device_memory" in low:
                    self.error = "GPU memory exhausted. Lower processing threads or use a smaller clip."
                elif b"failed to write" in low or b"no space left" in low:
                    self.error = "RIFE could not save a frame. Check free disk space and file permissions."
        except (OSError, ValueError):
            # The process may close its pipes on cancellation; files are checked separately.
            pass

    def from_files(self, directory: Path, dimensions: tuple[int, int]) -> None:
        """For builds that omit verbose lines, inspect only the next completed files."""
        for _ in range(256):
            if self._next >= len(self._seen):
                break
            if not self._seen[self._next]:
                p = directory / f"{self._next:08d}.png"
                try:
                    info = p.lstat()
                    if not _regular(info) or not 45 <= info.st_size <= _MAX_BYTES or _frame_header(p) != dimensions:
                        break
                except (OSError, ValueError):
                    break  # not produced yet, or the file is currently being saved
                self.mark(self._next)
            self._next += 1


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        if proc.poll() is None:
            with suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)


def _png(directory, index):
    return directory / f"{index + 1:08d}.png"


def _reuse_plan(source, sizes, cuts, target, cancelled):
    """Build a shorter sequence containing each needed ordered pair once.

    IDs are zero-based source indices. A None slot holds its original image,
    otherwise the slot points to an interval in the packed input. An unused
    bridge may be needed where one pair's end isn't the next pair's start.
    """
    count = len(sizes)
    if target == count:  # a short clip can round to its source count
        return [], [None] * count
    counts = Counter(sizes)
    if len(counts) == count and not cuts:
        return None
    identities = {}
    ids = []
    for i, size in enumerate(sizes):
        if counts[size] == 1:
            ids.append(i)
            continue
        _check_cancel(cancelled)
        # Compare complete lossless PNGs. Never use perceptual similarity,
        # thumbnails or motion thresholds to discard genuine motion.
        digest = sha256()
        with _png(source, i).open("rb") as frame:
            for block in iter(lambda: frame.read(1024 * 1024), b""):
                digest.update(block)
        ids.append(identities.setdefault(digest.digest(), i))

    packed, slots, pairs = [], [], {}
    for i, (left, right) in enumerate(zip(ids, ids[1:])):
        if left == right or i + 2 in cuts:
            slots.append(None)
            continue
        pair = (left, right)
        if pair not in pairs:
            if not packed or packed[-1] != left:
                packed.append(left)
            pairs[pair] = len(packed) - 1
            packed.append(right)
        slots.append(pairs[pair])
    slots.append(None)  # hold last frame to the end of the clip
    # Only reindex moving pairs at exactly representable binary time steps.
    # Avoid extra links and validation when there is little work to save.
    if packed and (target % count or target // count not in (2, 4, 8, 16)
                   or len(packed) * 20 > count * 19):
        return None
    return packed, slots


def _publish_frame(original, output, staging):
    try:
        os.link(original, output)
    except FileExistsError:
        raise
    except OSError:
        # FAT/exFAT, different drives, or the NTFS per-file link limit.
        # Copy away from the stream reader, then publish a complete file.
        temp = staging / "copy.part"
        shutil.copyfile(original, temp)
        os.rename(temp, output)


def _run_packed(plan, source, dest, dimensions, target, run, progress, cancelled):
    packed, slots = plan
    factor = target // len(slots)
    start = last_report = time.monotonic()
    done = 0
    progress(0, target, 0.0)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix="rift-pairs-") as tmp:
        scratch = Path(tmp)
        inputs, outputs = scratch / "in", scratch / "out"

        def publish(available):
            nonlocal done, last_report
            while done < target:
                index = done * len(slots) // target
                slot = slots[index]
                if slot is None:
                    frame = _png(source, index)
                else:
                    pos = slot * factor + done % factor
                    if pos >= available:
                        break
                    frame = _png(outputs, pos)
                _check_cancel(cancelled)
                _publish_frame(frame, _png(dest, done), scratch)
                done += 1
                now = time.monotonic()
                if now - last_report >= .25 and done < target:
                    progress(done, target, round(done / (now - start), 2))
                    last_report = now

        if packed:
            inputs.mkdir()
            outputs.mkdir()
            for i, original in enumerate(packed):
                _check_cancel(cancelled)
                _publish_frame(_png(source, original), _png(inputs, i), scratch)
            run(inputs, outputs, len(packed) * factor, publish)
        publish(len(packed) * factor)
    _sequence(dest, target, cancelled, dimensions=dimensions)
    _check_cancel(cancelled)
    progress(target, target, round(target / max(1e-6, time.monotonic() - start), 2))
    return target


def interpolate(
    rife: Path, model: Path, source_dir: Path, output_dir: Path, frame_count: int,
    factor: int, gpu: int | None, threads: str,
    progress: Callable[[int, int, float], None], cancelled: Callable[[], bool],
    *, timeout: float = 7200, dain: bool = False, reuse: bool = False,
    cuts=frozenset(), output_count: int | None = None,
) -> int:
    """Run a compatible v4 Vulkan CLI; return the validated output frame count.

    output_count overrides factor for an explicit playback rate. With reuse
    enabled, identical source frames can share work. cuts holds one-based
    indices of the first frame after a cut. The caller still guards cuts
    during encoding for jobs running directly on the original grid.
    progress(completed, target, fps) reports recently emitted output frames/s.
    On the final callback, fps is the overall rate for the process, including startup.
    Timeout is a wall-clock budget in seconds; no forward progress for 180s
    also stops the child. Caller owns the scratch directories and their cleanup.
    """
    _check_cancel(cancelled)
    if type(factor) is not int or factor not in FACTORS:
        raise ValueError("Choose one of the supported 2× to 16× interpolation multipliers.")
    if type(frame_count) is not int or not 2 <= frame_count <= _MAX_OUTPUT:
        raise ValueError(f"Use at least two source frames and no more than {_MAX_OUTPUT:,} output frames.")
    target = frame_count * factor if output_count is None else output_count
    if type(target) is not int or not frame_count <= target <= min(frame_count * 16, _MAX_OUTPUT):
        raise ValueError(f"Use at most 16× and no more than {_MAX_OUTPUT:,} output frames.")
    if not isinstance(threads, str) or not re.fullmatch(r"[1-8]:[1-8]:[1-8]", threads):
        raise ValueError("Use three thread counts from 1 to 8, e.g. 1:2:2.")
    if gpu is not None and (type(gpu) is not int or not -1 <= gpu <= 15):
        raise ValueError("Select Auto, CPU, or a valid GPU index.")
    if (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 604800):
        raise ValueError("Invalid interpolation time limit.")
    label = "DAIN" if dain else "RIFE"
    if dain and gpu == -1:
        raise ValueError("DAIN needs a Vulkan GPU. Choose Auto or a GPU index.")
    executable = _path(rife, label + " executable", folder=False)
    if os.name == "nt" and executable.suffix.lower() != ".exe":
        raise ValueError("Use a native RIFE .exe, not a batch file or shortcut.")
    model = _path(model, label + " model folder", folder=True)
    if dain:
        if model.name != "best":
            raise ValueError("Use the official DAIN model folder named best.")
        stems = ("depthnet", "flownet", "ctxnet", "interpolation")
    else:
        if not model.name.startswith("rife-v4") or any(k in str(model) for k in ("rife-v2", "rife-v3")):
            raise ValueError("Choose an NCNN model folder named rife-v4 or rife-v4.x.")
        stems = ("flownet",)
    for stem in stems:
        for ext in (".param", ".bin"):
            blob = _path(model / (stem + ext), label + " model file", folder=False)
            if not blob.stat().st_size:
                raise ValueError("A model file is empty. Re-extract the upstream model.")
    source = _path(source_dir, "source frame folder", folder=True)
    dest = _path(output_dir, "output frame folder", folder=True)
    if (source == dest or source in dest.parents or dest in source.parents or
            dest == model or dest in model.parents or model in dest.parents):
        raise ValueError("Use separate temporary input, output and model folders.")
    if next(dest.iterdir(), None) is not None:
        raise ValueError("Use an empty output frame folder to avoid overwriting files.")
    sizes = [0] * frame_count if reuse and not dain else None
    dimensions = _sequence(source, frame_count, cancelled, sizes=sizes)

    def run(inputs, outputs, total, publish=None):
        tuned = threads
        profile = None
        if reuse and not dain and gpu != -1:
            read, limit, write = map(int, threads.split(":"))
            # Repacked and custom grids have different amounts of GPU work.
            # Honor queue limits there too, but don't use them for calibration.
            if publish is None and target == frame_count * factor and limit == 2:
                profile = ("cli", executable, model, gpu, dimensions, factor)
                generated = (frame_count - 1) * (factor - 1)
                workers = vulkan_profile.select_threads(profile, limit, vulkan_profile.known_queues(gpu),
                                                         frames=generated)
            else:
                workers = min(limit, vulkan_profile.known_queues(gpu) or limit)
            tuned = f"{read}:{workers}:{write}"
        args = [str(executable), "-v", "-i", str(inputs), "-o", str(outputs), "-n", str(total),
                "-m", str(model), "-f", "%08d.png", "-j", tuned]
        if gpu is not None:
            args.extend(("-g", str(gpu)))
        if dain:
            args.extend(("-t", "256"))
        started = time.monotonic()
        result = _run_backend(args, executable.parent, outputs, dimensions, total,
                              progress if publish is None else lambda *_: None,
                              cancelled, timeout, label, publish=publish)
        if profile is not None:
            vulkan_profile.record_run(profile, workers, generated, time.monotonic() - started,
                                      vulkan_profile.known_queues(gpu))
        return result

    if sizes is not None:
        plan = _reuse_plan(source, sizes, cuts, target, cancelled)
        if plan is not None:
            return _run_packed(plan, source, dest, dimensions, target, run, progress, cancelled)
    return run(source, dest, target)


def _backend_env(cwd):
    env = None
    vs_dlls = cwd / "Lib" / "site-packages" / "vapoursynth"
    if (cwd / "python314._pth").is_file() and (vs_dlls / "vsscript.dll").is_file():
        env = dict(os.environ)
        for key in tuple(env):
            if key.upper().startswith("PYTHON") or key.upper() in ("VAPOURSYNTH_EXTRA_PLUGIN_PATH", "VSSCRIPT_PATH"):
                env.pop(key, None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        system = Path(os.environ["SystemRoot"]) / "System32"
        if cwd.name == "vapoursynth-R80-py3145":
            # Managed provider obtains the protected Windows system directory
            # via the OS API rather than trusting inherited environment paths.
            from rife_dependency import _system32
            system = _system32()
            env["SystemRoot"] = env["WINDIR"] = str(system.parent)
        env["PATH"] = os.pathsep.join(map(str, (vs_dlls, cwd, system)))
    return env


def _run_backend(args, cwd, dest, dimensions, target, progress, cancelled, timeout, label, *, publish=None):
    _check_cancel(cancelled)
    meter = _Meter(target)
    progress(0, target, 0.0)
    start = time.monotonic()
    env = _backend_env(cwd)
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        raise RuntimeError(f"{label} failed to start. Verify that its executable and runtime files are installed.") from None
    with proc:
        reader = threading.Thread(target=meter.consume, args=(proc.stdout,), daemon=True)
        reader.start()
        previous = prefix = 0
        samples = deque([(start, 0)])
        last_change = last_report = last_check = start
        try:
            while proc.poll() is None:
                _check_cancel(cancelled)
                now = time.monotonic()
                if now - start > timeout:
                    raise TimeoutError(f"{label} exceeded the job time limit. Try a shorter clip.")
                if now - last_change >= 1.0 and now - last_check >= 0.4:
                    meter.from_files(dest, dimensions)
                    last_check = now
                count = meter.count
                if count > previous:
                    last_change, previous = now, count
                    if publish is not None:
                        prefix = meter.contiguous(prefix)
                        publish(prefix)
                elif now - last_change > _MAX_PAUSE:
                    raise TimeoutError(f"{label} stopped producing frames. Check Vulkan, model compatibility and disk space.")
                if now - last_report >= 0.25 and 0 < count < target:
                    while len(samples) > 1 and samples[1][0] <= now - 4.0:
                        samples.popleft()
                    last_report = now
                    fps = (count - samples[0][1]) / (now - samples[0][0])
                    samples.append((now, count))
                    progress(count, target, round(fps, 2))
                try:
                    proc.wait(timeout=0.10)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            _stop(proc)
            reader.join(timeout=2.0)
    elapsed = max(time.monotonic() - start, 1e-6)
    _check_cancel(cancelled)
    if label == "DAIN" and proc.returncode in (3221225477, -1073741819):
        raise RuntimeError("The legacy DAIN binary crashed on this Vulkan device (0xC0000005). Choose RIFE NCNN or try a different GPU.")
    if proc.returncode != 0 or meter.error:
        raise RuntimeError(meter.error or f"{label} stopped unexpectedly. Check the backend setup and Vulkan driver.")
    _sequence(dest, target, cancelled, dimensions=dimensions)
    _check_cancel(cancelled)
    if label == "RIFE":
        vulkan_profile.observe_queues(meter.queues)
    progress(target, target, round(target / elapsed, 2))
    return target


def _vs_script(vspipe, plugin, model, source, dest, count, factor, fps, gpu, threads,
               cancelled, *, raw=False, cuts=frozenset()):
    _check_cancel(cancelled)
    if (type(factor) is not int or factor not in FACTORS or type(count) is not int
            or not 2 <= count <= _MAX_OUTPUT // factor):
        raise ValueError("Invalid VapourSynth frame count or multiplier.")
    if gpu is not None and (type(gpu) is not int or not -1 <= gpu <= 15):
        raise ValueError("Select Auto or a valid GPU index.")
    if gpu == -1:
        raise ValueError("RIFE VapourSynth needs a Vulkan GPU. Choose Auto or a GPU index.")
    vspipe = _path(Path(vspipe), "VSPipe executable", folder=False)
    if os.name == "nt" and vspipe.suffix.lower() != ".exe":
        raise ValueError("Configure the native VSPipe.exe, not a batch launcher.")
    plugin = _path(plugin, "VapourSynth RIFE plugin", folder=False)
    model = _path(model, "VapourSynth model folder", folder=True)
    for name in ("flownet.param", "flownet.bin"):
        if not _path(model / name, "VapourSynth model file", folder=False).stat().st_size:
            raise ValueError("A VapourSynth model file is empty.")
    source = _path(source, "source frame folder", folder=True)
    dest = _path(dest, "output frame folder", folder=True)
    if source == dest or next(dest.iterdir(), None) is not None:
        raise ValueError("VapourSynth needs a separate empty output folder.")
    dims = _sequence(source, count, cancelled)
    num, den = fps.numerator, fps.denominator
    target = count * factor
    gpu_opt = f", gpu_id={gpu}" if gpu is not None else ""
    script = dest.parent / ("riftdesk-raw.vpy" if raw else "riftdesk-files.vpy")
    managed = (vspipe.parent.name == "vapoursynth-R80-py3145"
               and plugin.parent == vspipe.parent and model.parent == vspipe.parent)
    lines = [
        "import os, sys",
        "sys.dont_write_bytecode = True",
        "os.environ.pop('VAPOURSYNTH_EXTRA_PLUGIN_PATH', None)",
        "import vapoursynth as vs",
        "core = vs.core",
        "core.num_threads = 2",
        "core.max_cache_size = 256",
    ]
    if managed:
        # R80 autoloads only its package-local plugins directory and the extra
        # environment path. Exact managed inventory excludes the directory;
        # the environment has been scrubbed. Reject a surprise namespace and
        # explicitly load both pinned plugins, never substitute an autoload.
        lines.extend([
            "if hasattr(core, 'imwri') or hasattr(core, 'rife'):",
            "    raise RuntimeError('Unexpected preloaded VapourSynth plugin; refusing managed render.')",
            f"core.std.LoadPlugin(path={ascii(str(plugin.parent / 'imwri.dll'))})",
        ])
    else:
        lines.extend([
            "if not hasattr(core, 'imwri'):",
            f"    core.std.LoadPlugin(path={ascii(str(plugin.parent / 'imwri.dll'))})",
        ])
    lines.extend([
        f"core.std.LoadPlugin(path={ascii(str(plugin))})",
        f"clip = core.imwri.Read({ascii(str(source / '%08d.png'))}, firstnum=1)",
        f"clip = core.std.AssumeFPS(clip, fpsnum={num}, fpsden={den})",
        "clip = core.resize.Point(clip, format=vs.RGBS)",
    ])
    # The bundled RIFE filter tests _SceneChangeNext on the left-hand frame.
    # FFmpeg supplies one-based indices of the first frame of the new shot.
    before_cuts = sorted(right - 2 for right in cuts if type(right) is int and 2 <= right <= count)
    if before_cuts:
        lines.extend([
            f"before_cuts = frozenset({before_cuts!r})",
            "original = clip",
            "marked = core.std.SetFrameProp(original, prop='_SceneChangeNext', intval=1)",
            "clip = core.std.FrameEval(original, lambda n: marked if n in before_cuts else original, "
            "clip_src=[original, marked])",
        ])
    lines.extend([
        f"clip = core.rife.RIFE(clip, model=72, model_path={ascii(str(model))}, "
        f"factor_num={factor}, gpu_thread={min(2, int(threads.split(':')[1]))}, sc={bool(before_cuts)}{gpu_opt})",
        f"assert clip.num_frames == {target}, 'unexpected VapourSynth output frame count'",
        "clip = core.resize.Point(clip, format=vs.RGB24)",
    ])
    if not raw:
        lines.append(f"clip = core.imwri.Write(clip, 'PNG', {ascii(str(dest / '%08d.png'))}, "
                     "firstnum=1, quality=85, dither=False, overwrite=False)")
    lines.append("clip.set_output()")
    with script.open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return [str(vspipe), "--requests", "2", str(script), "-" if raw else "--"], vspipe.parent, dest, dims, target


def interpolate_vs(vspipe, plugin, model, source, dest, count, factor, fps, gpu, threads,
                   progress, cancelled, timeout=7200, *, cuts=frozenset()):
    args, cwd, dest, dims, target = _vs_script(vspipe, plugin, model, source, dest, count,
                                             factor, fps, gpu, threads, cancelled, cuts=cuts)
    return _run_backend(args, cwd,
                        dest, dims, target, progress, cancelled, timeout, "RIFE VapourSynth")
