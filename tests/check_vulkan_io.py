"""Check a staged Windows worker with serial and automatic I/O on a Vulkan GPU."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vulkan_stream import request


def render(folder, worker, serial):
    # Two requests on one process exercise end-of-job flushing, cut holds,
    # repeated RGB data, a fractional grid and the two-input boundary.
    jobs = [(8, 21, {4, 5}), (2, 32, set())]
    data = b"".join(request(folder, 320, 192, n, count, 1, holds)
                    for n, count, holds in jobs)
    env = os.environ.copy()
    env.pop("RIFTDESK_SERIAL_IO", None)
    if serial:
        env["RIFTDESK_SERIAL_IO"] = "1"
    raw = subprocess.check_output([worker, worker.parent / "rife-v4.26", "-1"],
                                  input=data, env=env, timeout=120)
    ready, queues = struct.unpack_from("<II", raw)
    if ready != 0x52444630 or not queues:
        raise RuntimeError("Worker failed to initialize")
    pos = 8
    for n, count, _ in jobs:
        pos += 320 * 192 * 3 * count
        ack, predictions = struct.unpack_from("<II", raw, pos)
        if ack != 0x52444631 or not 0 < predictions < count:
            raise RuntimeError("Invalid or missing job trailer")
        pos += 8
    if pos != len(raw):
        raise RuntimeError("Unexpected trailing bytes")
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin", type=Path)
    parser.add_argument("--reference-bin", type=Path,
                        help="Also compare every raw RGB byte and prediction count with an older worker")
    args = parser.parse_args()
    worker = args.bin.resolve() / "vulkan426/rift-vulkan.exe"
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        subprocess.run([args.bin / "ffmpeg.exe", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=320x192:rate=8:d=1", "-pix_fmt", "rgb24",
                        folder / "%08d.png"], check=True, timeout=30)
        shutil.copyfile(folder / "00000003.png", folder / "00000004.png")
        reference = render(folder, worker, True)
        if render(folder, worker, False) != reference:
            raise RuntimeError("Automatic and serial output differ")
        print("Serial and automatic output matched for 53 frames.", reference)
        if args.reference_bin:
            baseline = args.reference_bin.resolve() / "vulkan426/rift-vulkan.exe"
            if render(folder, baseline, True) != reference:
                raise RuntimeError("Output differs from the reference worker")
            print("Reference worker matched for all 53 frames.")


if __name__ == "__main__":
    main()
