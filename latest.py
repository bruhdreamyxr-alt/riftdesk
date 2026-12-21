"""Optional 4.26 CUDA adapter. No Torch or model imports in the web process.

The checkout is configured by the local app operator, never by a web upload.
The model wrapper is Python code: install only the upstream trusted release.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import lru_cache
from hashlib import sha256
from importlib.util import find_spec
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import tempfile
from zipfile import ZipFile

# The 4.26 archive's wrapper may report an earlier API version. Check the actual
# weights rather than trusting that field, the folder name or the file suffix.
# See CUDA-SETUP.md for public digest references and trust limitations.
_SHA256 = "45c7f74156704769dc9f85cfcaf8552e1e926f9399dcfa3a553dee88fac6f53f"
_SIZE = 24_636_301
# Keep this isolated worker runnable with python -I.
# A regression test checks these bounds against the public pipeline constants.
_FACTORS = (2, 3, 4, 5, 6, 8, 10, 12, 16)
_MAX_OUTPUT_FRAMES = 60_000
_QUALITY = ("fast", "balanced", "high", "lossless rgb", "match source", "compatible mp4", "rgb avi")
_BACKENDS = ("cuda", "tensorrt")


def _valid_grid(count: int, factor: int) -> bool:
    return (type(factor) is int and factor in _FACTORS and type(count) is int
            and 2 <= count <= _MAX_OUTPUT_FRAMES // factor)
_FILES = ("inference_video.py", "model/loss.py", "model/warplayer.py",
          "train_log/RIFE_HDv3.py", "train_log/IFNet_HDv3.py", "train_log/flownet.pkl")
_ERRORS = {
    "setup": "Check the 4.26 checkout, Python and dependencies in CUDA-SETUP.md.",
    "cuda": "CUDA is unavailable. Check your NVIDIA driver, CUDA build of PyTorch and GPU selection.",
    "model": "The Practical-RIFE wrapper or weights did not load correctly. Recheck the official 4.26 files.",
    "oom": "Not enough GPU memory. Close other GPU apps, use Fast, or try a smaller frame size.",
    "frames": "A PNG frame could not be read or saved. Check your working folder and free space.",
    "runtime": "CUDA inference failed. Check your GPU, CUDA installation and model package. If using Fast, try Balanced.",
}


@lru_cache(maxsize=4)
def _digest(path: Path, mtime_ns: int, ctime_ns: int, size: int) -> str:
    if size != _SIZE:
        return ""
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


CUDA_RELEASE = "RiftDesk-CUDA-runtime.zip"
CUDA_SHA256 = "a62161263a33252e8f6f62e92ba2277132a0330247f464807b925751b78207ad"


def portable_runtime():
    return Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "RiftDesk" / "CUDA" / CUDA_SHA256[:16]


def trt_packages():
    return portable_runtime().parents[1] / "TensorRT" / "py311-cu13"


def tensorrt_unavailable_reason(checkout: Path) -> str:
    """Static check only. Test imports, driver, engine and parity in the child."""
    reason = unavailable_reason(checkout)
    if reason:
        return reason
    if packaged(checkout):
        missing = [p for p in ("onnx", "tensorrt") if not (trt_packages() / p / "__init__.py").is_file()]
    else:
        missing = [p for p in ("onnx", "tensorrt") if find_spec(p) is None]
    if missing:
        return "Optional NVIDIA TensorRT 10 and ONNX packages needed. See CUDA-SETUP.md."
    return ""


def _nvidia_module():
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("nvidia_rife", Path(__file__).resolve().with_name("nvidia_rife.py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def portable_install(path, progress, cancelled):
    """Use only the fixed release archive, verified before extracting any executable code."""
    root = portable_runtime()
    if (root / "python.exe").is_file():
        return
    root.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root.parent).free < 3_500_000_000:
        raise ValueError("Free at least 3.5 GB for the NVIDIA runtime.")
    with Path(path).open("rb") as handle:
        h = sha256()
        while block := handle.read(2**20):
            if cancelled():
                raise InterruptedError
            h.update(block)
        if h.hexdigest() != CUDA_SHA256:
            raise ValueError("Wrong CUDA archive. Download RiftDesk-CUDA-runtime.zip from the matching RiftDesk release.")
        with ZipFile(handle) as archive, tempfile.TemporaryDirectory(dir=root.parent) as tmp:
            dest = Path(tmp) / "runtime"
            entries = archive.infolist()
            for i, entry in enumerate(entries):
                if cancelled():
                    raise InterruptedError
                archive.extract(entry, dest)
                if i % 100 == 0:
                    progress(i, len(entries))
            if not (dest / "python.exe").is_file():
                raise ValueError("Incomplete CUDA package.")
            dest.rename(root)


def packaged(checkout):
    return (Path(checkout).parent / "standalone.json").is_file()


def unavailable_reason(checkout: Path) -> str:
    """Static preflight only: an empty string does NOT prove that CUDA works."""
    try:
        root = Path(checkout).resolve()
        for rel in _FILES:
            p = root / rel
            if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(root):
                return "Install the official Practical-RIFE checkout and 4.26 model. See CUDA-SETUP.md."
        model = root / "train_log" / "flownet.pkl"
        st = model.stat()
        if _digest(model, st.st_mtime_ns, st.st_ctime_ns, st.st_size) != _SHA256:
            return "The model does not match the expected 4.26 checkpoint. See CUDA-SETUP.md."
        if packaged(root) and sys.version_info[:2] != (3, 11):
            if not (portable_runtime() / "python.exe").is_file():
                return "Optional NVIDIA backend. Import the CUDA runtime ZIP in Setup or use Vulkan."
            if not (Path(os.environ["SystemRoot"]) / "System32/nvcuda.dll").is_file():
                return "This backend needs an NVIDIA CUDA driver. Use RIFE Vulkan on this PC."
            return ""
        if sys.version_info[:2] not in {(3, 10), (3, 11)}:
            return "Use a Python 3.10 or 3.11 environment for the Practical-RIFE backend."
        missing = [p for p in ("torch", "torchvision", "numpy", "cv2") if find_spec(p) is None]
        if missing:
            return "Missing CUDA dependencies: " + ", ".join(missing) + ". See CUDA-SETUP.md."
    except (OSError, ValueError, ImportError, RuntimeError):
        return _ERRORS["setup"]
    return ""


def usable(checkout: Path) -> bool:
    """Whether a CUDA job may be attempted. Driver and GPU checked at run time."""
    return not unavailable_reason(checkout)


def _path(folder: Path, i: int) -> Path:
    return folder / f"{i:08d}.png"


def _link(source: Path, target: Path) -> None:
    # Work files are immutable; an original does not need a second PNG encode.
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError:
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst, 512 * 1024)


def _render(source: Path, output: Path, count: int, factor: int, read, predict, write, notify):
    """One frame of CPU read-ahead; bounded output writes overlap GPU inference."""
    total = count * factor
    pending = deque()
    complete = 0

    def finish():
        nonlocal complete
        pending.popleft().result()
        complete += 1
        notify(complete, total)

    def submit(fn, *args):
        if len(pending) >= 3:
            finish()
        pending.append(writes.submit(fn, *args))

    with (ThreadPoolExecutor(max_workers=1) as reads,
          ThreadPoolExecutor(max_workers=2) as writes):
        left = read(_path(source, 1))
        future = reads.submit(read, _path(source, 2)) if count >= 2 else None
        for i in range(1, count):
            right = future.result()
            if i + 1 < count:
                future = reads.submit(read, _path(source, i + 2))
            base = 1 + (i - 1) * factor
            submit(_link, _path(source, i), _path(output, base))
            for k in range(1, factor):
                image = predict(left, right, k / factor)
                submit(write, image, _path(output, base + k))
            left = right
        # N samples at F fps occupy N/F seconds, not (N-1)/F. Hold the last
        # original until the end rather than stretching the previous intervals.
        for k in range(factor):
            submit(_link, _path(source, count), _path(output, 1 + (count - 1) * factor + k))
        while pending:
            finish()


def _worker(checkout: Path, source: Path, output: Path, count: int, factor: int,
            gpu: int, quality: str, backend: str = "cuda") -> int:
    if (not _valid_grid(count, factor) or not 0 <= gpu <= 63 or quality not in _QUALITY
            or backend not in _BACKENDS):
        print("RD_ERROR setup", flush=True)
        return 2
    stage = "setup"
    try:
        # Recheck the digest in this fresh process before importing model code.
        if unavailable_reason(checkout):
            raise ValueError
        import cv2
        import numpy as np
        import torch
        from torch.nn import functional as F

        cv2.setNumThreads(1)
        stage = "cuda"
        if not torch.cuda.is_available() or gpu >= torch.cuda.device_count():
            raise ValueError
        torch.cuda.set_device(gpu)
        device = torch.device("cuda", gpu)
        torch.set_grad_enabled(False)
        torch.backends.cudnn.enabled = True
        torch.backends.cudnn.benchmark = count >= 90
        stage = "model"
        sys.path.insert(0, str(checkout))
        from train_log import RIFE_HDv3
        if Path(RIFE_HDv3.__file__).resolve() != checkout / "train_log" / "RIFE_HDv3.py":
            raise ValueError
        model = RIFE_HDv3.Model()
        if float(getattr(model, "version", 0)) < 3.9:
            raise ValueError
        # Upstream's loader uses strict=False. Confirm it actually populated
        # every inference parameter, tolerating surplus training-only tensors.
        checked = []
        def after_load(module, incompatible):
            keys = set(dict(module.named_parameters()))
            checked.append(bool(keys) and not keys.intersection(incompatible.missing_keys))
        hook = model.flownet.register_load_state_dict_post_hook(after_load)
        try:
            model.load_model(str(checkout / "train_log"), -1)
        finally:
            hook.remove()
        if checked != [True]:
            raise ValueError
        model.eval()
        model.device()
        stage = "runtime"
        fast = quality == "fast" and backend == "cuda"
        mixed = fast and torch.cuda.get_device_capability(gpu)[0] >= 7
        spec = {}

        def warning(reason):
            print(f"RD_FALLBACK {reason}", flush=True)

        if backend == "tensorrt":
            if packaged(checkout):
                sys.path.append(str(trt_packages()))
            torch.backends.cudnn.allow_tf32 = False
            torch.backends.cuda.matmul.allow_tf32 = False
        try:
            from model.warplayer import warp
            inference = _nvidia_module().GuardedInference(
                torch, model, warp, spec, backend, quality, _SHA256,
                trt_packages().parent / "engines", warning)
        except (ImportError, OSError, AttributeError):
            warning("runtime")
            inference = None

        def read(path):
            # Decode via a Python file read so Windows Unicode paths work even
            # on OpenCV builds whose native imread uses the active ANSI page.
            img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise OSError
            h, w = img.shape[:2]
            if not spec:
                scale = 0.5 if fast and max(h, w) >= 2560 else 1.0
                step = int(128 / scale)
                spec.update(h=h, w=w, scale=scale, pad=(0, -w % step, 0, -h % step))
            if (h, w) != (spec["h"], spec["w"]):
                raise OSError
            return [cv2.cvtColor(img, cv2.COLOR_BGR2RGB), None]

        def tensor(frame):
            if frame[1] is None:
                raw = torch.from_numpy(frame[0]).permute(2, 0, 1).unsqueeze(0)
                raw = raw.to(device=device, dtype=torch.float32).mul_(1 / 255)
                frame[1] = F.pad(raw, spec["pad"])
                frame[0] = None
            return frame[1]

        def predict(left, right, t):
            if inference is None:
                result = model.inference(tensor(left), tensor(right), t, spec["scale"])
                result = result[0, :, :spec["h"], :spec["w"]].clamp(0, 1).mul(255).round()
            else:
                result = inference(tensor(left), tensor(right), t)
            return result.byte().permute(1, 2, 0).contiguous().cpu().numpy()

        def write(img, path):
            ok, png = cv2.imencode(".png", cv2.cvtColor(img, cv2.COLOR_RGB2BGR),
                                  [cv2.IMWRITE_PNG_COMPRESSION, 1])
            if not ok:
                raise OSError
            with path.open("xb") as dst:
                dst.write(png)

        last = 0.0
        def notify(n, total):
            nonlocal last
            now = time.monotonic()
            if now - last >= 0.16 or n == total:
                print(f"RD_FRAME {n}", flush=True)
                last = now

        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16, enabled=mixed):
            _render(source, output, count, factor, read, predict, write, notify)
        return 0
    except Exception as exc:
        if "out of memory" in str(exc).lower():
            stage = "oom"
        elif isinstance(exc, ImportError):
            stage = "setup"
        elif isinstance(exc, OSError) and stage == "runtime":
            stage = "frames"
        print(f"RD_ERROR {stage}", flush=True)
        return 1


def interpolate_latest(checkout: Path, source_dir: Path, output_dir: Path, frame_count: int,
                       factor: int, gpu: int | None, progress, cancelled, *,
                       timeout: float = 7200, quality: str = "balanced",
                       backend: str = "cuda", on_warning=None) -> int:
    """Run one isolated CUDA worker, returning the number of completed frames.

    progress(completed, total, measured_output_fps) counts all delivered frames,
    including originals. Live rate uses recent completed writes; the last rate
    includes worker startup, inference and PNG writes for the whole operation.
    The caller owns cleanup of the entire temporary job directory.
    """
    if cancelled():
        raise InterruptedError("Cancelled.")
    if gpu is None:
        gpu = 0
    if (not _valid_grid(frame_count, factor) or type(gpu) is not int or not 0 <= gpu <= 63
            or quality not in _QUALITY or backend not in _BACKENDS or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("Invalid CUDA interpolation settings.")
    checkout = Path(checkout).resolve()
    source, output = Path(source_dir).resolve(), Path(output_dir).resolve()
    reason = (tensorrt_unavailable_reason if backend == "tensorrt" else unavailable_reason)(checkout)
    if reason:
        raise ValueError(reason)
    if not source.is_dir() or source == output or not _path(source, 1).is_file():
        raise ValueError("Expected a numbered PNG input sequence.")
    output.mkdir(exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Choose a fresh, empty temporary output folder.")
    env = dict(os.environ)
    env.pop("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", None)
    env["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
    python = str(portable_runtime() / "python.exe") if packaged(checkout) else sys.executable
    args = [python, "-I", "-B", "-u", str(Path(__file__).resolve()), "--worker",
            str(checkout), str(source), str(output), str(frame_count), str(factor), str(gpu), quality, backend]
    total = frame_count * factor
    state = {"frames": 0, "error": "runtime", "building": False, "warning": ""}

    def consume(pipe):
        with pipe:
            for line in iter(lambda: pipe.readline(512), b""):
                words = line.strip().split()
                if words == [b"RD_BUILD"]:
                    state["building"] = True
                    continue
                if len(words) != 2:
                    continue
                if words[0] == b"RD_FRAME" and words[1].isdigit():
                    state["frames"] = max(state["frames"], min(total, int(words[1])))
                elif words[0] == b"RD_FALLBACK":
                    name = "TensorRT" if backend == "tensorrt" else "CUDA feature cache"
                    reason = "failed its pixel check" if words[1] == b"parity" else "was unavailable"
                    state["warning"] = f"{name} {reason}. Using original PyTorch inference."
                elif words[0] == b"RD_ERROR":
                    key = words[1].decode("ascii", "ignore")
                    if key in _ERRORS:
                        state["error"] = key

    started = time.monotonic()
    recent = deque([(started, 0)])
    proc = subprocess.Popen(args, cwd=checkout, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env, shell=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    reader = threading.Thread(target=consume, args=(proc.stdout,), daemon=True)
    reader.start()
    try:
        last = 0
        while proc.poll() is None:
            if cancelled():
                raise InterruptedError("Cancelled.")
            now = time.monotonic()
            if now - started > timeout:
                raise RuntimeError("CUDA interpolation exceeded the time limit.")
            n = state["frames"]
            if n > last:
                recent.append((now, n))
                while len(recent) > 2 and now - recent[1][0] > 3.0:
                    recent.popleft()
                if n < total:
                    elapsed = max(0.001, now - recent[0][0])
                    progress(n, total, (n - recent[0][1]) / elapsed)
                last = n
            elif state["building"] and n <= 1:
                if now - recent[-1][0] > 900:
                    raise RuntimeError("TensorRT engine setup exceeded 15 minutes. Try the CUDA backend.")
            elif now - recent[-1][0] > 180:
                raise RuntimeError("CUDA stopped producing frames for 3 minutes. Check the GPU and free disk space.")
            try:
                proc.wait(timeout=0.12)
            except subprocess.TimeoutExpired:
                pass
    finally:
        if proc.poll() is None:
            with suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)
        reader.join(timeout=2)
    if cancelled():
        raise InterruptedError("Cancelled.")
    if proc.returncode or state["frames"] != total:
        raise RuntimeError(_ERRORS[state["error"]])
    if state["warning"] and on_warning:
        on_warning(state["warning"])
    for i in range(1, total + 1):
        if i % 128 == 0 and cancelled():
            raise InterruptedError("Cancelled.")
        p = _path(output, i)
        if p.is_symlink() or not p.is_file() or p.stat().st_size < 32:
            raise RuntimeError(_ERRORS["frames"])
    progress(total, total, total / max(0.001, time.monotonic() - started))
    return total


if __name__ == "__main__":
    if len(sys.argv) != 10 or sys.argv[1] != "--worker":
        raise SystemExit("Launch RiftDesk using its normal launcher.")
    raise SystemExit(_worker(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]),
                             int(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7]), sys.argv[8], sys.argv[9]))
