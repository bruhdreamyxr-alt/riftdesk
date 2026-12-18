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
    args = cli.parse_args()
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
            for factor, order in [(2, "FRRFFR"), (4, "RFFRRF")]:
                records = []
                for k in order:
                    row = render(hosts[k], k, factor, args.video)
                    print(json.dumps(row), flush=True)
                    records.append(row)
                if len({(r["rgb"], r["audio"]) for r in records}) != 1:
                    raise RuntimeError("Decoded pixels or audio changed")
                print({key: median(r["seconds"] for r in records if r["method"] == key)
                       for key in hosts})
        finally:
            for host in hosts.values():
                host.shutdown()


if __name__ == "__main__":
    main()
