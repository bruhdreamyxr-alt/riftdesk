"""Compare the packaged Vulkan workers on one clip, starting fresh each run."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark_1080p import desktop, render, vulkan_profile
from pipeline import system_resources


def trial(folder, video, label, worker, tools):
    args = desktop.parse_args([
        "--ffmpeg", str(tools / "ffmpeg.exe"), "--ffprobe", str(tools / "ffprobe.exe"),
        "--rife426", str(tools / "vulkan426/rife-ncnn-vulkan.exe"),
        "--model-dir426", str(tools / "vulkan426/rife-v4.26"),
        "--scratch", str(folder), "--output", str(folder / "exports"),
    ])
    host = desktop.App(args)
    try:
        host.native.exe = worker
        free = system_resources()[1]
        # Changing available RAM can cause auto-tuning to select different GPU
        # lane counts. Use one lane for both builds without bypassing RAM checks.
        with patch.object(vulkan_profile, "select_threads", return_value=1):
            row = render(host, label, 2, video)
        row["available_mib"] = free
        row["streaming"] = "interpolate_and_encode" in row["stages"]
        return row
    finally:
        host.shutdown()


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("video", type=Path)
    cli.add_argument("baseline_bin", type=Path)
    cli.add_argument("candidate_bin", type=Path)
    cli.add_argument("--pairs", type=int, default=2)
    args = cli.parse_args()
    if args.pairs < 1:
        cli.error("Provide at least one pair.")
    workers = {key: folder.resolve() / "vulkan426/rift-vulkan.exe" for key, folder in
               [("baseline", args.baseline_bin), ("candidate", args.candidate_bin)]}
    if not all(p.is_file() for p in workers.values()):
        cli.error("Both bin folders must contain vulkan426/rift-vulkan.exe.")
    os.environ.pop("RIFTDESK_SERIAL_IO", None)
    os.environ.pop("RIFTDESK_CLASSIC", None)
    reference = None
    with TemporaryDirectory() as tmp:
        for pair in range(args.pairs):
            for key in (reversed(workers) if pair % 2 else workers):
                row = trial(Path(tmp), args.video.resolve(), key, workers[key],
                            args.candidate_bin.resolve())
                print(json.dumps(row), flush=True)
                hashes = row["frames"], row["rgb"], row["audio"]
                if reference is not None and hashes != reference:
                    raise RuntimeError("Frame count, decoded RGB or audio changed.")
                reference = hashes
                if not row["streaming"] or row["warnings"]:
                    raise RuntimeError("Renderer fallback or warning. Exclude this pair from timing.")


if __name__ == "__main__":
    main()
