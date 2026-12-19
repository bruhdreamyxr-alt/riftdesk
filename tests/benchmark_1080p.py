"""Compare RiftDesk to the classic Flowframes renderer in the same host.

Use a staged RiftDesk checkout, matching model and tools. Supply a video and the
path to an independently obtained Flowframes NCNN binary. No downloads.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import desktop
import vulkan_profile


def render(host, method, factor, video):
    size = desktop.video_size(video)
    start = perf_counter()
    job = host.register(video.name, "v426", factor, "lossless rgb", 0, True, size)
    desktop.stage_local(video, job, size, lambda *_: None)
    if method == "F":
        # Match the reference AutoEncode defaults on a two-queue Radeon.
        with patch.object(app, "vulkan_threads", return_value="2:2:4"), \
             patch.object(vulkan_profile, "select_threads", return_value=2):
            host.perform(job)
    else:
        host.perform(job)
    elapsed = perf_counter() - start
    if job.status != "done":
        raise RuntimeError(job.message)
    cmd = [host.ffmpeg, "-v", "error", "-i", job.output]
    raw = subprocess.check_output(cmd + ["-map", "0:v", "-pix_fmt", "rgb24",
                                        "-fps_mode", "passthrough", "-f", "framehash", "-"])
    hashes = [line.split(b",")[-1].strip() for line in raw.splitlines() if not line.startswith(b"#")]
    audio = subprocess.check_output(cmd + ["-map", "0:a?", "-c:a", "copy", "-f", "adts", "-"]) \
        if desktop.probe(host.ffprobe, job.output)["has_audio"] else b""
    if len(hashes) != job.totalFrames:
        raise RuntimeError("Incomplete export")
    return dict(method=method, factor=factor, seconds=round(elapsed, 4), workers=job.vulkanThreads,
                frames=len(hashes), audio=sha256(audio).hexdigest(), stages=job.stageSeconds,
                rgb=sha256(b"".join(hashes)).hexdigest(), warnings=job.warnings)


def main():
    cli = ArgumentParser()
    cli.add_argument("video", type=Path)
    cli.add_argument("flowframes_cli", type=Path)
    cli.add_argument("--bin", type=Path, default=ROOT / "bin")
    cli.add_argument("--factor", type=int, choices=(2, 4), action="append",
                     help="Run only this multiplier. Default runs both.")
    cli.add_argument("--pairs", type=int, default=3, help="Pairs per multiplier, alternating order")
    cli.add_argument("--cold", action="store_true", help="Close the GPU worker between exports")
    args = cli.parse_args()
    if args.pairs < 1:
        cli.error("Provide at least one pair.")
    args.bin = args.bin.resolve()
    args.flowframes_cli = args.flowframes_cli.resolve()
    worker = args.bin / "vulkan426/rift-vulkan.exe"
    if not worker.is_file() or not args.flowframes_cli.is_file():
        cli.error("Both the staged RiftDesk worker and the Flowframes renderer are required.")
    with tempfile.TemporaryDirectory() as tmp:
        hosts = {}
        try:
            for k, exe in (("R", args.bin / "vulkan426/rife-ncnn-vulkan.exe"), ("F", args.flowframes_cli)):
                opts = desktop.parse_args(["--ffmpeg", str(args.bin / "ffmpeg.exe"),
                    "--ffprobe", str(args.bin / "ffprobe.exe"), "--rife426", str(exe),
                    "--model-dir426", str(args.bin / "vulkan426/rife-v4.26"),
                    "--scratch", tmp, "--output", str(Path(tmp) / "exports")])
                hosts[k] = desktop.App(opts)
                hosts[k].native.disabled = k == "F"
                hosts[k].native.exe = worker
            for factor in args.factor or (2, 4):
                records = []
                order = "".join("FR" if (i % 2 == 0) == (factor == 2) else "RF"
                                for i in range(args.pairs))
                for k in order:
                    if args.cold:
                        hosts[k].native.close()
                    row = render(hosts[k], k, factor, args.video)
                    print(json.dumps(row), flush=True)
                    if row["warnings"] or (k == "R" and "interpolate_and_encode" not in row["stages"]):
                        raise RuntimeError("Renderer fallback or warning. Exclude this trial.")
                    records.append(row)
                    if len({(r["frames"], r["rgb"], r["audio"]) for r in records}) != 1:
                        raise RuntimeError("Frame count, decoded pixels or audio changed")
                print({key: median(r["seconds"] for r in records if r["method"] == key)
                       for key in hosts})
        finally:
            for host in hosts.values():
                host.shutdown()


if __name__ == "__main__":
    main()
