"""RiftDesk: local RIFE interpolation with measured processing throughput."""
from __future__ import annotations

import argparse
import base64
from contextlib import suppress
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

from engine import interpolate, vulkan_threads, _frame_header, _regular
from latest import interpolate_latest, usable, unavailable_reason, tensorrt_unavailable_reason
from vulkan_stream import VulkanWorker, WorkerFailure
from vs_stream import vapoursynth_stream
from pipeline import (FACTORS, MAX_OUTPUT_FPS, MAX_OUTPUT_FRAMES, probe, decode,
                      encode, system_resources, video_workers, FrameStream, output_frames, cut_holds,
                      export_suffix, avi_frame_bytes)

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 2 * 1024 ** 3
MAX_ACTIVE, MAX_HISTORY = 6, 40
ALLOWED_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mpg", ".mpeg",
               ".ts", ".m2ts", ".wmv", ".3gp", ".flv"}
TERMINAL = {"done", "failed", "cancelled"}
COLORS = {"match source", "compatible mp4", "rgb avi", "lossless rgb", "fast", "balanced", "high"}
_FACTOR_TEXT = frozenset(map(str, FACTORS))
ROUTE = re.compile(r"/api/jobs/([a-f0-9]{20})/(file|cancel)\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*]')
MIN_FREE = 512 * 1024 ** 2


def clean(s: str) -> str:
    s = UNSAFE_NAME.sub(" ", CONTROL.sub("", s))
    s = re.sub(r"\s+", " ", s).strip(" .")[:90].strip(" .")
    if re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", s, re.I):
        return "Video"
    return s or "Video"


def locate(name: str, override: Path | None = None) -> str | None:
    if override is not None:
        return str(override.resolve()) if override.is_file() else None
    n = name + (".exe" if os.name == "nt" else "")
    local = ROOT / "bin" / n
    return str(local) if local.is_file() else shutil.which(n)


def model_path(rife: str | None, override: Path | None, label: str = "rife-v4.6") -> Path | None:
    if override:
        options = [override]
    else:
        options = [ROOT / "models" / label, ROOT / "bin" / label]
        if rife:
            options.append(Path(rife).parent / label)
    for p in options:
        if (p.is_dir() and p.name == label
                and (p / "flownet.param").is_file() and (p / "flownet.bin").is_file()):
            return p.resolve()
    return None


def rate(v) -> Fraction:
    f = Fraction(str(v))
    if not (0 < f <= MAX_OUTPUT_FPS):
        raise ValueError("This source frame rate is unsupported.")
    return f


def clean_error(e) -> str:
    return CONTROL.sub(" ", str(e)).strip()[:350] or "The job could not be completed."


def extra_models(root):
    """Discover supported 4.23+ variants. The default 4.26 has its own slot."""
    folder = root / "models"
    if not folder.is_dir():
        return {}
    models = {}
    for path in folder.iterdir():
        match = re.fullmatch(r"rife-v4\.([1-9][0-9]?)(?:-(?:lite|large|heavy))?", path.name)
        if (not match or int(match[1]) < 23 or path.name == "rife-v4.26"
                or not path.is_dir() or path.is_symlink()):
            continue
        if all((path / f).is_file() and (path / f).stat().st_size for f in ("flownet.param", "flownet.bin")):
            models[path.name] = path
    def order(item):
        number, _, variant = item[0].removeprefix("rife-v4").partition("-")
        return -int(number.lstrip(".") or "0"), variant
    return dict(sorted(models.items(), key=order))


def model_label(key):
    if key.startswith("rife-v4"):
        return "RIFE " + key[5:].replace("-", " ").replace("lite", "Lite").replace(
            "heavy", "Heavy").replace("large", "Large")
    return {"v46": "RIFE v4.6", "v426": "RIFE v4.26"}[key]


def model_order(model):
    """Keep backends for the same RIFE release together, including optional ones."""
    version = re.match(r"RIFE v(\d+)\.(\d+)\b", model["label"])
    if not version:
        return (0, 0)
    return (-int(version[1]), -int(version[2]))


class QueueFull(ValueError):
    pass


class Job:
    def __init__(self, filename: str, model: str, factor: int, quality: str, gpu: int | None,
                 audio: bool, scratch: Path) -> None:
        self.id = secrets.token_hex(10)
        self.name = clean(Path(filename).stem)
        self.model_key = model
        if model in {"v426cuda", "v426trt", "rifevs", "dain"}:
            self.model = {"v426trt": "RIFE v4.26 · TensorRT", "v426cuda": "RIFE v4.26 · CUDA", "rifevs": "RIFE v4.26 (NCNN/VS)",
                          "dain": "DAIN (NCNN)"}[model]
        else:
            self.model = model_label(model) + " · Vulkan"
        self.factor, self.quality, self.gpu, self.audio = factor, quality, gpu, audio
        self.target_fps: Fraction | None = None
        self.protect_cuts = True
        self.anti_warp = False
        self.antiWarpChecked = self.antiWarpRepaired = 0
        self.preview_start: float | None = None
        self.sceneCuts = 0
        self.overlap = False
        self.tmp = tempfile.TemporaryDirectory(prefix="riftdesk-", dir=scratch)
        self.folder = Path(self.tmp.name)
        self.input = self.folder / ("source" + Path(filename).suffix.lower())
        self.cancel = threading.Event()
        self.status, self.progress, self.message = "queued", 0, "Receiving local video"
        self.sourceFps = self.targetFps = self.processingFps = self.eta = None
        self.sourceRate = self.targetRate = None
        self.frames = self.totalFrames = 0
        self.warnings: list[str] = []
        self.output: Path | None = None
        self.encoder: str | None = None
        self.cpuThreads: dict[str, int] = {}
        self.availableRamMiB: int | None = None
        self.stageSeconds: dict[str, float] = {}
        self.vulkanThreads: str | None = None
        self.scratchEstimateBytes: int | None = None
        self.started: float | None = None
        self.ended: float | None = None

    def public(self) -> dict:
        keys = ("id", "name", "status", "progress", "message", "sourceFps", "targetFps",
                "processingFps", "eta", "frames", "totalFrames", "model", "quality",
                "factor", "sourceRate", "targetRate", "warnings", "encoder", "cpuThreads",
                "availableRamMiB", "stageSeconds", "vulkanThreads", "scratchEstimateBytes", "sceneCuts", "overlap",
                "antiWarpChecked", "antiWarpRepaired")
        result = {k: getattr(self, k) for k in keys}
        result["output"] = self.output.name if self.output else None
        result["elapsed"] = round((self.ended or time.monotonic()) - self.started, 1) if self.started else 0
        return result


class App:
    def __init__(self, args):
        self.output, self.scratch = args.output.resolve(), args.scratch.resolve()
        self.preview_feed = None
        self.logical_cpu_count, _ = system_resources()
        self.output.mkdir(parents=True, exist_ok=True)
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.ffmpeg = locate("ffmpeg", args.ffmpeg)
        self.ffprobe = locate("ffprobe", args.ffprobe)
        if args.ffmpeg and not args.ffprobe:
            near = Path(self.ffmpeg or "").with_name("ffprobe.exe" if os.name == "nt" else "ffprobe") if self.ffmpeg else None
            if near and near.is_file():
                self.ffprobe = str(near)
        # Only explicit source-checkout overrides enable the legacy backend.
        self.rife = locate("rife-ncnn-vulkan", args.rife) if args.rife else None
        self.model = model_path(self.rife, args.model_dir) if self.rife else None
        known_fork = ROOT / "bin" / "vulkan426" / ("rife-ncnn-vulkan.exe" if os.name == "nt" else "rife-ncnn-vulkan")
        self.rife426 = locate("rife-ncnn-vulkan", args.rife426 or known_fork)
        self.model426 = model_path(self.rife426, args.model_dir426, "rife-v4.26")
        self.vulkan426 = bool(self.rife426 and self.model426)
        self.variants = extra_models(ROOT) if self.rife426 else {}
        self.vulkan_choices = {"v426": (self.rife426, self.model426)}
        if self.rife and self.model:
            self.vulkan_choices["v46"] = (self.rife, self.model)
        self.vulkan_choices.update({key: (self.rife426, path) for key, path in self.variants.items()})
        self.practical = args.practical.resolve()
        self.cuda426 = bool(usable(self.practical))
        self.trt_reason = tensorrt_unavailable_reason(self.practical)
        self.native = VulkanWorker(ROOT)
        ncnn = ROOT / "bin" / "dain" / ("dain-ncnn-vulkan.exe" if os.name == "nt" else "dain-ncnn-vulkan")
        if not ncnn.is_file():
            for folder in ("dain-ncnn-vulkan-20210210-windows", "dain-ncnn-vulkan-20220728-windows"):
                portable = ncnn.parent / folder / ncnn.name
                if portable.is_file():
                    ncnn = portable
                    break
        self.dain = locate("dain-ncnn-vulkan", getattr(args, "dain", None) or (ncnn if ncnn.is_file() else None))
        self.dain_model = getattr(args, "dain_model", None) or (
            (Path(self.dain).parent / "best") if self.dain else ncnn.parent / "best")
        self.dain_ready = bool(self.dain and self.dain_model.name == "best" and all(
            (self.dain_model / (stem + ext)).is_file()
            for stem in ("depthnet", "flownet", "ctxnet", "interpolation") for ext in (".param", ".bin")))
        vs_root = ROOT / "bin" / "vapoursynth"
        vs_local = vs_root / ("vspipe.exe" if os.name == "nt" else "vspipe")
        if os.name == "nt" and not vs_local.is_file():
            bundled = vs_root / "runtime" / "Scripts" / "vspipe.exe"
            if bundled.is_file():
                vs_local = bundled
        self.vspipe = locate("vspipe", getattr(args, "vspipe", None) or (vs_local if vs_local.is_file() else None))
        self.vs_plugin = getattr(args, "vs_rife_plugin", None) or vs_root / (
            "librife_windows_x86-64.dll" if os.name == "nt" else "librife.so")
        self.vs_model = getattr(args, "vs_rife_model", None) or vs_root / "rife-v4.26_ensembleFalse"
        self.vs_ready = bool(self.vspipe and self.vs_plugin.is_file() and all(
            (self.vs_model / name).is_file() for name in ("flownet.param", "flownet.bin")))
        self.latest = self.vulkan426 or self.cuda426
        self.latest_reason = unavailable_reason(self.practical) if not self.cuda426 else (
            "Local files and packages found; CUDA and the model are checked at runtime."
        )
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.jobs: dict[str, Job] = {}
        self.ready: queue.Queue[Job | None] = queue.Queue()
        self.worker = threading.Thread(target=self.loop, daemon=True, name="RiftDesk worker")
        self.worker.start()

    def config(self):
        vulkan = bool(self.rife and self.model)
        return {"token": self.token, "outDir": str(self.output),
                "ffmpeg": bool(self.ffmpeg and self.ffprobe), "rife": vulkan or self.vulkan426, "latest": self.latest,
                "maxBytes": MAX_BYTES, "logicalCpuCount": self.logical_cpu_count,
                "factors": list(FACTORS), "maxOutputFps": MAX_OUTPUT_FPS, "maxOutputFrames": MAX_OUTPUT_FRAMES, "defaultModel": ("v426" if self.vulkan426 else "v426cuda" if self.cuda426 else "v46" if vulkan else "rifevs" if self.vs_ready else "dain" if self.dain_ready else "v426"),
                "models": sorted([
                    *([{"id": "v46", "label": "RIFE v4.6", "backend": "NCNN / Vulkan", "factors": list(FACTORS),
                        "available": True, "detail": "External legacy renderer."}] if vulkan else []),
                    {"id": "v426", "label": "RIFE v4.26", "backend": "NCNN / Vulkan", "factors": list(FACTORS),
                     "available": self.vulkan426, "detail": ("Compatible Vulkan files found; GPU checked when a job starts."
                     if self.vulkan426 else "Use the TNTwise 20250112 Vulkan build with its matching RIFE v4.26 models.")},
                    *({"id": key, "label": model_label(key), "backend": "NCNN / Vulkan",
                       "factors": list(FACTORS), "available": True, "detail": "TNTwise Vulkan model."}
                      for key in self.variants),
                    {"id": "v426cuda", "label": "RIFE v4.26", "backend": "CUDA / Practical-RIFE", "factors": list(FACTORS),
                     "available": self.cuda426, "detail": self.latest_reason},
                    {"id": "v426trt", "label": "RIFE v4.26", "backend": "NVIDIA / TensorRT",
                     "available": not self.trt_reason, "factors": list(FACTORS), "gpuOnly": True,
                     "detail": self.trt_reason or "Checks model precision, with PyTorch fallback."},
                    {"id": "rifevs", "label": "RIFE v4.26", "backend": "NCNN / VapourSynth",
                     "factors": list(FACTORS), "available": self.vs_ready, "gpuOnly": True,
                     "detail": "Requires native VSPipe, IMWRI and the RIFE Vulkan plugin with model 72. See START-HERE.md."},
                    {"id": "dain", "label": "DAIN (legacy)", "backend": "NCNN / Vulkan",
                     "factors": list(FACTORS), "available": self.dain_ready, "gpuOnly": True,
                     "detail": "Requires the upstream DAIN executable and its best model folder. See START-HERE.md."},
                ], key=model_order)}

    def register(self, filename: str, model: str, factor: int, quality: str,
                 gpu: int | None, audio: bool, length: int) -> Job:
        if type(factor) is not int or factor not in FACTORS:
            raise QueueFull("Choose one of the supported 2× to 16× multipliers.")
        if not self.ffmpeg or not self.ffprobe:
            raise QueueFull("FFmpeg and ffprobe are required. Follow START-HERE.md, then restart.")
        if model not in self.vulkan_choices and model not in {"v426cuda", "v426trt", "rifevs", "dain"}:
            raise QueueFull("Choose an available interpolation model.")
        if model == "v46" and not (self.rife and self.model):
            raise QueueFull("RIFE v4.6 Vulkan isn't set up. See START-HERE.md.")
        if model == "v426" and not self.vulkan426:
            raise QueueFull("RIFE v4.26 Vulkan needs the matching TNTwise binary and model folder. See START-HERE.md.")
        if model == "v426cuda" and not self.cuda426:
            raise QueueFull(self.latest_reason)
        if model == "v426trt" and self.trt_reason:
            raise QueueFull(self.trt_reason)
        if model in {"v426cuda", "v426trt"} and gpu == -1:
            raise QueueFull("This backend requires an NVIDIA GPU.")
        if model in {"rifevs", "dain"} and gpu == -1:
            raise QueueFull("This backend requires a Vulkan GPU. Choose Auto or a GPU index.")
        if model == "rifevs" and not self.vs_ready:
            raise QueueFull("Set up the RIFE VapourSynth tools in START-HERE.md first.")
        if model == "dain" and not self.dain_ready:
            raise QueueFull("Set up the DAIN NCNN executable and its model in START-HERE.md first.")
        if shutil.disk_usage(self.scratch).free < length + MIN_FREE:
            raise QueueFull("The temporary drive is low on space. Set --scratch to a drive with room.")
        with self.lock:
            if sum(j.status not in TERMINAL for j in self.jobs.values()) >= MAX_ACTIVE:
                raise QueueFull("Six items are active. Wait for one to finish or cancel one.")
            while len(self.jobs) >= MAX_HISTORY:
                key = next((k for k, j in self.jobs.items() if j.status in TERMINAL), None)
                if key is None:
                    break
                del self.jobs[key]
            job = Job(filename, model, factor, quality, gpu, audio, self.scratch)
            self.jobs[job.id] = job
            return job

    def change(self, job, **state):
        with self.lock:
            for k, v in state.items():
                setattr(job, k, v)

    def abandon(self, job):
        with self.lock:
            self.jobs.pop(job.id, None)
        with suppress(OSError):
            job.tmp.cleanup()

    def loop(self):
        while True:
            job = self.ready.get()
            if job is None:
                return
            try:
                self.perform(job)
            finally:
                self.ready.task_done()

    def stage(self, job, stage, offset, span, message):
        self.change(job, status=stage, progress=offset, message=message, eta=None)
        def update(percent):
            if isinstance(percent, (int, float)) and math.isfinite(percent):
                value = round(offset + min(100, max(0, percent)) * span / 100, 1)
                self.change(job, progress=value)
        return update

    def perform(self, job):
        cancelled = job.cancel.is_set
        low_space = False
        next_disk = 0.0
        phases: dict[str, float] = {}
        check_output_drive = False
        prestart = False
        def stage_done(name, started):
            phases[name] = round(time.monotonic() - started, 3)
            self.change(job, stageSeconds=dict(phases))

        def stop():
            nonlocal low_space, next_disk
            if cancelled():
                return True
            now = time.monotonic()
            if now >= next_disk:
                next_disk = now + 2
                try:
                    low_space = shutil.disk_usage(job.folder).free < MIN_FREE or (
                        check_output_drive and shutil.disk_usage(self.output).free < MIN_FREE)
                except OSError:
                    low_space = False
            return low_space

        try:
            if cancelled():
                raise InterruptedError
            self.change(job, status="probing", progress=1, message="Reading source video", started=time.monotonic())
            phase_started = time.monotonic()
            info = dict(probe(self.ffprobe, job.input, cancelled=stop))
            stage_done("probe", phase_started)
            fps = rate(info["fps"])
            final_fps = job.target_fps if job.target_fps is not None else fps * job.factor
            multiplier = final_fps / fps
            if not 1 < multiplier <= 16:
                raise ValueError("Choose an output rate above source FPS and at most 16× source FPS.")
            if job.target_fps is not None and job.model_key not in self.vulkan_choices:
                raise ValueError("Custom FPS requires RIFE NCNN / Vulkan. Select a multiplier for this model.")
            if final_fps > MAX_OUTPUT_FPS:
                raise ValueError(f"Output would exceed {MAX_OUTPUT_FPS} FPS. Choose a lower multiplier.")
            info.update(audio_enabled=job.audio and job.preview_start is None,
                        max_frames=MAX_OUTPUT_FRAMES // multiplier, output_rate=final_fps,
                        preview_start=job.preview_start, protect_cuts=job.protect_cuts)
            width, height = int(info["width"]), int(info["height"])
            suffix = export_suffix(info, job.quality)
            container = suffix[1:].upper()
            if width * height > 4096 * 4096:
                raise ValueError("This build supports up to 16.7 megapixels per frame.")
            cpus, avail_mib = system_resources()
            workers = video_workers(width, height, cpus, avail_mib)
            info["cpu_threads"] = workers
            available_bytes = None if avail_mib is None else avail_mib * 1024 ** 2
            threads = (None if job.model_key in {"v426cuda", "v426trt"} else
                       vulkan_threads(width, height, job.gpu, cpus=cpus, available_bytes=available_bytes))
            self.change(job, sourceFps=round(float(fps), 3), targetFps=round(float(final_fps), 3),
                        sourceRate=str(fps), targetRate=str(final_fps), vulkanThreads=threads,
                        cpuThreads=workers, availableRamMiB=avail_mib,
                        warnings=[str(x)[:180] for x in info.get("warnings", [])[:4]])
            decoded, rendered = job.folder / "decoded", job.folder / "rendered"
            decoded.mkdir(); rendered.mkdir()
            decode_progress = self.stage(job, "decoding", 3, 13, "Preparing source frames")
            phase_started = time.monotonic()
            native = job.model_key == "v426" and (avail_mib or 0) >= 2048 and width * height <= 2560 * 1440
            # Keep an extra GiB of headroom when FFmpeg and Vulkan initialize together.
            prestart = native and cpus >= 4 and avail_mib >= 3072 and not info.get("hdr")
            if prestart and not cancelled():
                self.native.prestart(self.model426, job.gpu)
            n = decode(self.ffmpeg, job.input, decoded, info, job.quality, decode_progress, stop)
            stage_done("decode", phase_started)
            if stop():
                raise InterruptedError
            count = output_frames(n, fps, final_fps)
            info["source_frames"] = n
            if n < 2 or count > MAX_OUTPUT_FRAMES:
                raise ValueError(f"Use a clip with at least two frames and at most {MAX_OUTPUT_FRAMES:,} output frames. Split longer clips.")
            cuts = info.get("cuts", frozenset())
            holds = cut_holds(cuts, n, count)
            self.change(job, sceneCuts=len(cuts))
            png_bytes = info.get("decoded_png_bytes", 0)
            scratch_estimate = round(png_bytes * (multiplier + 1)) if png_bytes else None
            warnings = list(job.warnings)
            if suffix == ".avi":
                size = avi_frame_bytes(width, height) * count
                if shutil.disk_usage(self.output).free < size + MIN_FREE:
                    raise ValueError(f"RGB AVI needs at least {size / 1024**3:.2f} GiB plus free working space. Choose Compatible MP4 or a larger drive.")
            if job.quality in {"lossless rgb", "match source", "rgb avi"}:
                warnings = [w for w in warnings if not w.startswith("Odd dimensions")]
            if multiplier > 4:
                warnings.append(f"{float(multiplier):.2f}× increases synthesis time and scratch disk usage without slowing the exported clip.")
            if final_fps > 120 and job.quality == "fast" and os.name == "nt":
                warnings.append("Software H.264 is used above 120 FPS; playback support varies by device.")
            with suppress(OSError):
                if scratch_estimate is not None and png_bytes * multiplier + MIN_FREE > shutil.disk_usage(job.folder).free:
                    warnings.append("Temporary images may need more free space. Output PNG sizes vary with the frames.")
            self.change(job, status="interpolating", progress=16, message=f"Interpolating with {job.model}",
                        frames=0, totalFrames=count, scratchEstimateBytes=scratch_estimate, warnings=warnings)
            phase_started = time.monotonic()

            feed = getattr(self, "preview_feed", None) if job.preview_start is None else None
            geometry = {"width": width, "height": height, "sar": info.get("sar")}

            def sample(index, frame, fmt):
                if feed and not cancelled():
                    feed.sample(job.id, self.ffmpeg, geometry, index, frame, fmt)

            def processed(done, total, throughput):
                done = max(0, min(count, int(done)))
                if feed and done and info.get("stream") is None:
                    original = holds.get(done)
                    path = (decoded / f"{original:08d}.png" if original else rendered / f"{done:08d}.png")
                    sample(done, path, "png")
                measured = (round(float(throughput), 2) if isinstance(throughput, (int, float))
                            and math.isfinite(throughput) and throughput > 0 else None)
                eta = round((count - done) / measured, 1) if measured else None
                if done == count and info.get("stream") is not None:
                    self.change(job, status="encoding", message=f"Finishing the {container}")
                self.change(job, frames=done, totalFrames=count, processingFps=measured, eta=eta,
                            progress=round(16 + done * 68 / count, 1))

            def warning(reason):
                self.change(job, warnings=job.warnings + [str(reason)[:200]])

            def synthesize(encoder=None):
                def stop_render():
                    # End GPU work immediately if the parallel encoder failed.
                    if encoder is not None and encoder.done():
                        encoder.result()
                    return stop()

                if job.model_key in {"v426cuda", "v426trt"}:
                    actual = interpolate_latest(self.practical, decoded, rendered, n, job.factor, job.gpu,
                                                processed, stop, timeout=7200, quality=job.quality,
                                                backend="tensorrt" if job.model_key == "v426trt" else "cuda",
                                                on_warning=warning)
                elif job.model_key == "dain":
                    dain_threads = threads.split(":")
                    dain_threads[1] = "1"
                    actual = interpolate(Path(self.dain), self.dain_model, decoded, rendered, n,
                                         job.factor, job.gpu, ":".join(dain_threads), processed, stop,
                                         timeout=7200, dain=True)
                else:
                    rife_exe, model_dir = self.vulkan_choices[job.model_key]
                    actual = interpolate(Path(rife_exe), model_dir, decoded, rendered, n, job.factor,
                                         job.gpu, threads, processed, stop_render, timeout=7200,
                                         reuse=True, cuts=cuts, output_count=count)
                if actual != count:
                    raise ValueError(f"The backend produced {actual} frames; expected {count}. No partial export was saved.")
                stage_done("interpolate", phase_started)
                if stop():
                    raise InterruptedError
                self.change(job, frames=actual)

            target = self.output / f"{job.name} - {float(final_fps):.3f}".rstrip("0").rstrip(".")
            target = target.with_name(target.name + f"fps [{job.id[:10]}]{suffix}")
            message = f"Writing {container}" + (" with source audio" if info["audio_enabled"] and info["has_audio"] else " without audio")
            # Avoid a second full processing pass on capable systems. Retain the
            # numbered files until validation and any AMF fallback are complete.
            overlap = (job.model_key in self.vulkan_choices and cpus >= 4 and
                       (avail_mib or 0) >= max(2048, width * height * 160 // 2**20))
            self.change(job, overlap=overlap)
            check_output_drive = True
            next_disk = 0.0
            raw = None
            guard = None
            if native:
                if job.anti_warp and final_fps == 2 * fps and count == 2 * n:
                    from anti_warp import AdaptiveAntiWarp
                    guard = AdaptiveAntiWarp(width, height)
                raw = self.native.prepare(self.model426, decoded, width, height, n, count, job.gpu,
                    threads, holds, cuts, processed, stop,
                    lambda workers: self.change(job, vulkanThreads=f"1:{workers}:1"), guard=guard)
                if raw is None and prestart:
                    self.native.discard_pending()
            elif job.model_key == "rifevs":
                raw = vapoursynth_stream(self.vspipe, self.vs_plugin, self.vs_model, decoded,
                    rendered, n, job.factor, fps, job.gpu, threads, processed, stop, cuts=cuts)
            if raw is not None:
                info["stream"] = raw
                if feed:
                    raw.preview = sample
                self.change(job, overlap=True, scratchEstimateBytes=png_bytes,
                            warnings=[w for w in job.warnings if not w.startswith("Temporary images")])
                try:
                    encode(self.ffmpeg, job.input, rendered, target, info, job.factor, job.quality,
                           count, lambda _: None, stop)
                except WorkerFailure as exc:
                    if stop():
                        raise InterruptedError
                    warning(exc)
                    info.pop("stream", None)
                    self.change(job, overlap=overlap, scratchEstimateBytes=scratch_estimate,
                                vulkanThreads=threads)
                    raw = None
                else:
                    stage_done("interpolate_and_encode", phase_started)
                    if guard is not None:
                        self.change(job, antiWarpChecked=guard.checked, antiWarpRepaired=guard.repaired)
                    self.change(job, frames=count)
            if raw is None and overlap:
                def check_frame(path):
                    st = path.lstat()
                    if not _regular(st) or st.st_size > 512 * 1024**2 or _frame_header(path) != (width, height):
                        raise ValueError("Invalid frame in interpolation stream.")

                stream = info["stream"] = FrameStream(rendered, decoded, count, holds, check_frame)
                if feed:
                    stream.preview = sample

                def encoding_progress(percent):
                    if stream.ready.is_set() and percent is not None:
                        self.change(job, progress=round(84 + .15 * percent, 1))

                with ThreadPoolExecutor(max_workers=1, thread_name_prefix="RiftDesk encode") as pool:
                    future = pool.submit(encode, self.ffmpeg, job.input, rendered, target, info, job.factor,
                                         job.quality, count, encoding_progress, lambda: stream.abort.is_set() or stop())
                    try:
                        synthesize(future)
                        self.stage(job, "encoding", 84, 15, message)
                        phase_started = time.monotonic()
                        stream.ready.set()  # only a validated, successful backend can publish
                        future.result()
                    finally:
                        stream.abort.set()
            elif raw is None:
                synthesize()
                for index, original in holds.items():
                    if stop():
                        raise InterruptedError
                    src = decoded / f"{original:08d}.png"
                    dest = rendered / f"{index:08d}.png"
                    dest.unlink()
                    try:
                        os.link(src, dest)
                    except OSError:
                        shutil.copyfile(src, dest)
                with suppress(OSError):
                    shutil.rmtree(decoded)
                enc_progress = self.stage(job, "encoding", 84, 15, message)
                phase_started = time.monotonic()
                encode(self.ffmpeg, job.input, rendered, target, info, job.factor, job.quality,
                       count, enc_progress, stop)
            # With overlap this is the final encoder drain after interpolation.
            if raw is None:
                stage_done("encode", phase_started)
            enc = info.get("encoder_used")
            message = ("Export complete · AMD AMF" if enc == "h264_amf" else
                       "Export complete · software H.264 fallback" if info.get("encoder_fallback") else "Export complete")
            if enc == "rawvideo":
                message = "Export complete · RGB AVI"
            elif job.quality == "compatible mp4":
                message = "Export complete · Compatible MP4"
            elif enc == "libx264rgb":
                message = "Export complete · Lossless RGB"
            elif job.quality == "match source":
                message = "Export complete · Match source"
            if cuts:
                message += f" · {len(cuts)} protected cut{'s' if len(cuts) != 1 else ''}"
            if guard is not None and raw is not None and guard.repaired:
                message += f" · Anti-warp corrected {guard.repaired} frame{'s' if guard.repaired != 1 else ''}"
            elif job.anti_warp and (guard is None or raw is None):
                message += " · Anti-warp inactive"
            self.change(job, status="done", progress=100, message=message, eta=None, output=target, encoder=enc)
        except InterruptedError:
            if low_space and not cancelled():
                self.change(job, status="failed", progress=None, eta=None,
                            message="The temporary or export drive ran low on space. Try a shorter clip or another drive.")
            else:
                self.change(job, status="cancelled", progress=None, eta=None, message="Cancelled")
        except (ValueError, RuntimeError, TimeoutError) as e:
            self.change(job, status="failed", progress=None, eta=None, message=clean_error(e))
        except OSError:
            self.change(job, status="failed", progress=None, eta=None,
                        message="Could not read or save the files. Check drive space, paths, and write permissions.")
        except Exception as e:
            print(f"RiftDesk {job.id} failed with {type(e).__name__}", file=sys.stderr)
            self.change(job, status="failed", progress=None, eta=None,
                        message="The job stopped unexpectedly. Check the video and installed tools.")
        finally:
            if prestart:
                self.native.discard_pending()
            self.change(job, ended=time.monotonic())
            with suppress(OSError):
                job.tmp.cleanup()

    def shutdown(self):
        with self.lock:
            for job in self.jobs.values():
                if job.status not in TERMINAL:
                    job.cancel.set()
        self.ready.put(None)
        self.worker.join(6)
        self.native.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    def __init__(self, port, app):
        self.app = app
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        self.page = page.encode("utf-8")
        def hashes(tag):
            chunks = re.findall(r"<" + tag + r"(?:\s[^>]*)?>([\s\S]*?)</" + tag + ">", page, re.I)
            return " ".join("'sha256-" + base64.b64encode(hashlib.sha256(c.encode()).digest()).decode() + "'" for c in chunks)
        self.csp = ("default-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                    "form-action 'self'; connect-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                    f"script-src 'self' {hashes('script')}; style-src 'self' {hashes('style')};")
        super().__init__(("127.0.0.1", port), Handler)
        self.host_port = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.host_port

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(30)
        return conn, addr


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "RiftDesk/1"
    sys_version = ""

    def log_message(self, *args):
        pass

    def safe(self, write=False):
        origin = self.headers.get("Origin")
        if self.headers.get_all("Host") != [self.server.host_port] or (
                origin and origin != self.server.origin) or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.json(403, {"error": "Open RiftDesk at its local address."})
            return False
        if write and not secrets.compare_digest(self.headers.get("X-App-Token", "").encode(),
                                                 self.server.app.token.encode()):
            self.json(403, {"error": "Refresh RiftDesk before adding or cancelling a job."})
            return False
        return True

    def headers_for(self, status, kind, n, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(n))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", self.server.csp)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()

    def send_bytes(self, status, kind, data):
        with suppress(OSError):
            self.headers_for(status, kind, len(data))
            self.wfile.write(data)

    def json(self, status, payload):
        self.send_bytes(status, "application/json; charset=utf-8", json.dumps(payload, allow_nan=False).encode())

    def do_GET(self):
        if not self.safe():
            return
        app = self.server.app
        path = self.path.partition("?")[0]
        if path in {"/", "/index.html"}:
            self.send_bytes(200, "text/html; charset=utf-8", self.server.page)
        elif path == "/api/config":
            self.json(200, app.config())
        elif path == "/api/jobs":
            with app.lock:
                jobs = [j.public() for j in reversed(app.jobs.values())]
            self.json(200, {"jobs": jobs})
        elif (r := ROUTE.fullmatch(path)) and r[2] == "file":
            with app.lock:
                job = app.jobs.get(r[1])
                output = job.output if job and job.status == "done" else None
            try:
                f = output.open("rb") if output else None
            except OSError:
                f = None
            if not f:
                self.json(404, {"error": "No finished output was found."})
                return
            with f, suppress(OSError):
                self.headers_for(200, "video/x-msvideo" if str(f.name).lower().endswith(".avi") else "video/mp4", os.fstat(f.fileno()).st_size,
                                 {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(output.name, safe="")})
                shutil.copyfileobj(f, self.wfile, 256 * 1024)
        else:
            self.json(404, {"error": "Not found."})

    def length(self):
        values = self.headers.get_all("Content-Length")
        if self.headers.get("Transfer-Encoding") or not values or len(values) != 1 or not re.fullmatch(r"\d{1,10}", values[0]):
            raise ValueError("The input must have a known size.")
        n = int(values[0])
        if not 0 < n <= MAX_BYTES:
            raise ValueError("Choose a nonempty video up to 2 GiB.")
        return n

    def do_POST(self):
        if not self.safe(write=True):
            return
        app = self.server.app
        try:
            loc = urlsplit(self.path)
            if (r := ROUTE.fullmatch(loc.path)) and r[2] == "cancel":
                with app.lock:
                    j = app.jobs.get(r[1])
                    if not j:
                        self.json(404, {"error": "Job not found."}); return
                    if j.status not in TERMINAL:
                        j.cancel.set()
                        j.message = "Cancelling…"
                self.json(200, {"id": r[1]})
                return
            if loc.path != "/api/upload":
                self.json(404, {"error": "Not found."}); return
            q = parse_qs(loc.query, max_num_fields=12, keep_blank_values=True)
            def get(name, default): return q.get(name, [default])[0]
            filename = Path(get("name", "").replace("\\", "/")).name
            if Path(filename).suffix.lower() not in ALLOWED_EXT or CONTROL.search(filename):
                raise ValueError("Choose a supported video file such as MP4, MOV, or MKV.")
            model, quality, gpu, factor, audio = (get("model", "v426"), get("quality", "match source"), get("gpu", "auto"),
                                                get("factor", "2"), get("audio", "1"))
            if (model not in app.vulkan_choices and model not in {"v426cuda", "v426trt", "rifevs", "dain"}) or quality not in COLORS or factor not in _FACTOR_TEXT or audio not in {"0", "1"}:
                raise ValueError("Choose a valid model, multiplier, and encoding preset.")
            if gpu != "auto" and not re.fullmatch(r"[0-9]|1[0-5]", gpu):
                raise ValueError("GPU must be Auto or a device index from 0 to 15.")
            length = self.length()
            job = app.register(filename, model, int(factor), quality, None if gpu == "auto" else int(gpu), audio == "1", length)
            try:
                remaining = length
                with job.input.open("xb") as dest:
                    while remaining:
                        if job.cancel.is_set():
                            raise InterruptedError
                        chunk = self.rfile.read(min(remaining, 256 * 1024))
                        if not chunk:
                            raise ValueError("The local transfer ended early. Try the file again.")
                        dest.write(chunk)
                        remaining -= len(chunk)
            except (OSError, ValueError, InterruptedError):
                app.abandon(job)
                raise
            app.change(job, message="Waiting in queue")
            app.ready.put(job)
            self.json(201, {"id": job.id})
        except QueueFull as e:
            self.json(409, {"error": clean_error(e)})
        except InterruptedError:
            self.json(409, {"error": "Import cancelled."})
        except ValueError as e:
            self.json(400, {"error": clean_error(e)})
        except OSError:
            self.json(400, {"error": "The import stopped. Check the file and free disk space."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--output", type=Path, default=Path.home() / "Downloads" / "RiftDesk")
    parser.add_argument("--scratch", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--rife", type=Path)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--rife426", type=Path)
    parser.add_argument("--model-dir426", type=Path)
    parser.add_argument("--ffmpeg", type=Path)
    parser.add_argument("--ffprobe", type=Path)
    for name in ("dain", "dain-model", "vspipe", "vs-rife-plugin", "vs-rife-model"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--practical", type=Path, default=ROOT / "Practical-RIFE")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    app = App(args)
    try:
        with Server(args.port, app) as server:
            print(server.origin, flush=True)
            if not args.no_browser:
                threading.Thread(target=webbrowser.open, args=(server.origin,), daemon=True).start()
            try:
                server.serve_forever(0.25)
            except KeyboardInterrupt:
                pass
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
