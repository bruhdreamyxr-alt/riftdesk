"""Measure 2x interpolation against withheld, analytically drawn RGB24 frames.

    py -B tests/benchmark_anti_warp.py generate motion.mkv
    # Export motion.mkv twice at 2x with Match source, retaining the originals.
    py -B tests/benchmark_anti_warp.py score motion.mkv baseline.mp4 candidate.mp4

Each command accepts --bin PATH for the directory containing ffmpeg and ffprobe.
Four scenes contain eight original frames each. Ignore the three shot boundaries
and the final hold when measuring interpolation error. Lower errors are better.
This fixture measures reconstruction on simple rigid motion, not subjective
quality on unseen clips. Scores are computed outside the render timer.
"""
from argparse import ArgumentParser
from collections import Counter
from contextlib import ExitStack, contextmanager
from fractions import Fraction
from functools import lru_cache
import json
from math import isqrt
from operator import sub
from pathlib import Path
import subprocess


WIDTH, HEIGHT = 1920, 1080
STRIDE = WIDTH * 3
SIZE = STRIDE * HEIGHT
SCENES = ("fast_lines", "pan", "textured", "occlusion")
FRAMES = 8
COUNT = FRAMES * len(SCENES)
TOOLS = Path(__file__).resolve().parents[1] / "bin"
INK, WHITE = bytes.fromhex("191536"), bytes.fromhex("f6f4ed")
PINK, TEAL = bytes.fromhex("fc586d"), bytes.fromhex("37d6c5")
CHIPS = (WHITE, PINK, TEAL, INK)


def rect(image, x, y, w, h, color):
    row = color * w
    for sy in range(y, y+h):
        pos = sy * STRIDE + 3*x
        image[pos:pos+len(row)] = row


def disc(image, x, y, radius, color):
    for dy in range(-radius, radius+1):
        dx = isqrt(radius**2 - dy**2)
        rect(image, x-dx, y+dy, 2*dx+1, 1, color)


def emblem(image, x, y, color):
    """A high-contrast moving disk with a narrow diagonal slash and speed lines."""
    disc(image, x, y, 133, INK)
    disc(image, x, y, 125, color)
    disc(image, x-30, y-29, 48, WHITE)
    for dy in range(-186, 187):
        rect(image, x-dy-6, y+dy, 13, 1, INK)
        rect(image, x-dy-1, y+dy, 3, 1, WHITE)
    for i in range(6):
        rect(image, x-228, y+82+i*10, 102-i*9, 2, INK)


@lru_cache(maxsize=1)
def backdrop():
    """Extra width permits camera translation without wrapping or padding."""
    rows = []
    for y in range(HEIGHT):
        tile = y // 60
        row = bytearray()
        for i in range(40):
            seed = (i * 53 + tile * 89 + i * tile * 29) % 127
            fill = bytes((82 + seed, 110 + seed//2, 200 - seed//2))
            row += (INK * 60 if y % 60 < 3 else INK * 3 + fill * 57)
        rows.append(bytes(row))
    return rows


def frame(scene, t):
    """Return frame t on the 24 fps clock. Even positions form the source."""
    if scene in ("pan", "textured"):
        offset = 3 * 32 * t if scene == "pan" else 0
        image = bytearray().join(row[offset:offset+STRIDE] for row in backdrop())
    else:
        image = bytearray(bytes.fromhex("e1d5f2")) * (WIDTH * HEIGHT)
    if scene == "fast_lines":
        emblem(image, 280+88*t, 688-16*t, PINK)
    elif scene == "pan":
        emblem(image, 1250-32*t, 520, TEAL)
    elif scene == "textured":
        emblem(image, 490+64*t, 360+32*t, PINK)
    elif scene == "occlusion":
        emblem(image, 400+80*t, 540, PINK)
        emblem(image, 1520-80*t, 634, TEAL)
    else:
        raise ValueError(scene)
    for i, color in enumerate(CHIPS):
        rect(image, i*480, 0, 480, 128, color)
    if len(image) != SIZE:
        raise RuntimeError("Drawing exceeded frame bounds")
    return image


def generate(path, tools=TOOLS):
    cmd = [tools/"ffmpeg.exe", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", "1920x1080", "-framerate", "12", "-i", "pipe:0", "-vf",
           "setsar=1,setparams=colorspace=gbr:range=full:color_primaries=bt709:color_trc=bt709",
           "-c:v", "libx264rgb", "-qp", "0", "-preset", "ultrafast", "-threads", "3",
           "-colorspace", "rgb", "-color_range", "pc", "-color_primaries", "bt709",
           "-color_trc", "bt709", path]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        for scene in SCENES:
            for i in range(FRAMES):
                proc.stdin.write(frame(scene, 2*i))
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError("Could not encode motion fixture")


@contextmanager
def decode(path, rate, tools):
    data = subprocess.check_output([tools/"ffprobe.exe", "-v", "error", "-select_streams",
                                    "v:0", "-show_streams", "-of", "json", path])
    info = json.loads(data)["streams"][0]
    if ((info["width"], info["height"]) != (WIDTH, HEIGHT)
            or Fraction(info["r_frame_rate"]) != rate
            or info.get("color_space") != "gbr" or info.get("color_range") != "pc"
            or (info.get("color_transfer"), info.get("color_primaries")) != ("bt709", "bt709")):
        raise ValueError(f"Incorrect dimensions, frame rate or RGB color metadata in {path}")
    cmd = [tools/"ffmpeg.exe", "-v", "error", "-threads", "2", "-i", path, "-an",
           "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-threads", "1", "-f", "rawvideo", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        def read():
            image = proc.stdout.read(SIZE)
            if len(image) != SIZE:
                raise ValueError(f"Incomplete RGB frame in {path}")
            return image
        yield read
        if proc.stdout.read(1) or proc.wait():
            raise ValueError(f"Extra frames or decode failed in {path}")


def error(image, target):
    # All three full-resolution channels contribute equally. Count high-contrast
    # misses separately so changes to fine lines are visible in the report.
    diff = bytes(map(abs, map(sub, image, target)))
    return sum(diff), sum(diff.translate(bytes([0])*32 + bytes([1])*224))


def score(source, baseline, candidate, tools=TOOLS):
    totals = {scene: Counter() for scene in (*SCENES, "overall")}
    with ExitStack() as stack:
        src = stack.enter_context(decode(source, 12, tools))
        ref = stack.enter_context(decode(baseline, 24, tools))
        test = stack.enter_context(decode(candidate, 24, tools))
        for scene in SCENES:
            row = totals[scene]
            for i in range(FRAMES):
                original = src()
                if original != frame(scene, 2*i) or ref() != original or test() != original:
                    raise ValueError(f"Original frame changed in {scene} at index {i}")
                a, b = ref(), test()
                if i == FRAMES-1:
                    row["boundary_changes"] += int(a != b)
                    continue
                truth = frame(scene, 2*i+1)
                row["midpoints"] += 1
                row["changed"] += int(a != b)
                for k in range(len(CHIPS)):
                    pos = 64 * STRIDE + (240+480*k)*3
                    for channel in range(pos, pos+3):
                        row["baseline_chip_error"] += abs(a[channel] - truth[channel])
                        row["candidate_chip_error"] += abs(b[channel] - truth[channel])
                a_error = error(a, truth)
                b_error = error(b, truth) if a != b else a_error
                for name, (absolute, large) in (("baseline", a_error), ("candidate", b_error)):
                    row[name+"_abs"] += absolute
                    row[name+"_errors_ge32"] += large
                row["better"] += int(b_error[0] < a_error[0])
                row["worse"] += int(b_error[0] > a_error[0])
            totals["overall"].update(row)
    for row in totals.values():
        for name in ("baseline", "candidate"):
            row[name+"_mae"] = round(row.pop(name+"_abs") / (row["midpoints"] * SIZE), 6)
    return {"exact_originals": COUNT, "rgb_metadata_match": True, **totals}


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    verbs = cli.add_subparsers(dest="action", required=True)
    for action in ("generate", "score"):
        subcli = verbs.add_parser(action)
        subcli.add_argument("source", type=Path)
        subcli.add_argument("--bin", type=Path, default=TOOLS)
        if action == "score":
            subcli.add_argument("baseline", type=Path)
            subcli.add_argument("candidate", type=Path)
    opts = cli.parse_args()
    if opts.action == "generate":
        generate(opts.source, opts.bin)
    else:
        print(json.dumps(score(opts.source, opts.baseline, opts.candidate, opts.bin), indent=2))
