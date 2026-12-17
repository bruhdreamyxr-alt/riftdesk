"""Offline wrapper tests only; these fixtures do not perform neural inference."""
from __future__ import annotations
import io
import os
from pathlib import Path
import sys
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
import subprocess
import zlib
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import _Meter, interpolate


def png():
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" * 14)) + chunk(b"IEND", b""))


_MOCK = """#!/usr/bin/env python3
from pathlib import Path
import sys,time
args=sys.argv
value=lambda x:args[args.index(x)+1]
model=Path(value('-m'))
mode=(model/'flownet.param').read_text()
n=int(value('-n'))
assert value('-f')=='%08d.png' and value('-j')=='1:2:2'
if mode=='fail':
    print('invalid gpu device',file=sys.stderr)
    sys.exit(1)
if mode=='hang':time.sleep(30)
src=Path(value('-i'))/'00000001.png'
for i in reversed(range(1,n+1)):
    if mode=='missing' and i==1:continue
    out=Path(value('-o'))/('%08d.png'%i)
    out.write_bytes(src.read_bytes()[:-1] if mode=='broken' else src.read_bytes())
    if mode!='silent':
        print('a b 0.500000 -> %s done'%out,flush=True,file=sys.stderr)
        print('a b 0.500000 -> %s done'%out,flush=True,file=sys.stderr)
    if mode=='slow':time.sleep(.1)
if mode=='silent':time.sleep(1.3)
"""


class LogTests(unittest.TestCase):
    def test_windows_and_linux_done(self):
        m = _Meter(3)
        text = (b"input -> C:\\Dir 1\\00000003.png done\r\n"
                b"input -> /temp/00000002.png done (q - 100.000000%)\n"
                b"input -> /temp/00000002.png done\n"
                b"input -> /temp/00000000.png done\n"
                b"input -> /temp/00000004.png done\n"
                b"input -> /temp/00000001.png not done\n")
        m.consume(io.BytesIO(text))
        self.assertEqual(m.count, 2)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="rift test & ")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.rife = root / ("mock rife.exe" if os.name == "nt" else "mock rife")
        if os.name == "nt":
            # The mock is Python source. Keep the real subprocess, pipes,
            # cancellation and wait paths, substituting only its interpreter.
            popen = subprocess.Popen
            def spawn(args, **kwargs):
                self.assertEqual(Path(args[0]), self.rife)
                return popen([sys.executable, "-B", *args], **kwargs)
            fixture = patch("engine.subprocess.Popen", side_effect=spawn)
            fixture.start()
            self.addCleanup(fixture.stop)
        self.rife.write_text(_MOCK)
        self.rife.chmod(0o700)
        self.model, self.src, self.out = [root/name for name in ("rife-v4.26", "input", "out")]
        for d in (self.model, self.src, self.out):
            d.mkdir()
        (self.model/"flownet.bin").write_bytes(b"FAKE")
        for i in range(1, 4):
            (self.src/f"{i:08d}.png").write_bytes(png())
        self.calls = []

    def process(self, mode, *, factor=2, gpu=None, threads="1:2:2", timeout=6, cancelled=lambda:False):
        (self.model/"flownet.param").write_text(mode)
        return interpolate(self.rife, self.model, self.src, self.out, 3, factor, gpu, threads,
                           lambda *args: self.calls.append(args), cancelled, timeout=timeout)

    def test_success_progress_and_time_grid(self):
        self.assertEqual(self.process("slow", factor=3), 9)
        self.assertGreater(len(self.calls), 2)
        self.assertEqual(self.calls[-1][:2], (9, 9))
        self.assertGreater(self.calls[-1][-1], 0)
        self.assertEqual(sorted(self.calls, key=lambda x:x[0]), self.calls)
        self.assertLessEqual(max(x[0] for x in self.calls), 9)

    def test_high_multiplier_uses_exact_output_count(self):
        self.assertEqual(self.process("ready", factor=16), 48)
        self.assertEqual(self.calls[-1][:2], (48, 48))

    def test_no_verbose_fallback(self):
        self.assertEqual(self.process("silent",factor=4), 12)
        self.assertEqual(self.calls[-1][:2], (12, 12))

    def test_missing_frames_after_success_exit(self):
        with self.assertRaisesRegex(ValueError, "Expected 6 PNG"):
            self.process("missing")

    def test_truncated_png(self):
        with self.assertRaisesRegex(ValueError, "not fully written"):
            self.process("broken")

    def test_protected_destination(self):
        old = self.out / "existing"
        old.write_bytes(b"preserve")
        with self.assertRaisesRegex(ValueError, "empty output"):
            self.process("slow")
        self.assertEqual(old.read_bytes(), b"preserve")

    def test_gpu_failure(self):
        with self.assertRaisesRegex(RuntimeError, "GPU"):
            self.process("fail", gpu=14)

    def test_timeout(self):
        with self.assertRaises(TimeoutError):
            self.process("hang", timeout=.15)

    def test_active_cancel(self):
        start = time.monotonic()
        with self.assertRaises(InterruptedError):
            self.process("hang", cancelled=lambda: time.monotonic()-start > .15)

    def test_invalid_args(self):
        for kwargs in (dict(factor=1), dict(factor=True), dict(threads="1:1:1 & echo injected"),
                       dict(gpu=-2), dict(gpu=16), dict(timeout=float("inf"))):
            with self.assertRaises(ValueError):
                self.process("unused", **kwargs)


if __name__ == "__main__":
    unittest.main()
