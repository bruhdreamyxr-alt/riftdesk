"""Offline video-stage tests: fixtures use repeated frames, not RIFE or GPU inference."""
from __future__ import annotations
import hashlib
import json
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as p

FFMPEG = shutil.which("ffmpeg")
PROBE = shutil.which("ffprobe")


def quiet(*args):
    pass


def active():
    return False


@unittest.skipUnless(FFMPEG and PROBE, "FFmpeg and FFprobe required")
class Pipeline(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="Rift clip % ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.src = self.root / "test source.mp4"
        self.decoded = self.root / "decoded"
        self.rendered = self.root / "rendered"
        self.target = self.root / "test export.mp4"
        self.decoded.mkdir()
        self.rendered.mkdir()

    def make(self, *, rate="24000/1001", length="1.001", audio="1", delay="0",
             video_extra=(), codec="aac"):
        command = [FFMPEG, "-v", "error", "-n", "-nostdin", "-f", "lavfi",
                   "-i", f"testsrc2=size=160x90:rate={rate}:duration={length}"]
        if audio:
            command += ["-itsoffset", delay, "-f", "lavfi", "-i", f"sine=frequency=330:duration={audio}",
                        "-c:a", codec]
        command += ["-c:v", "libx264", "-threads", "2", *video_extra, str(self.src)]
        subprocess.run(command, check=True, timeout=20)
        self.info = p.probe(PROBE, self.src)

    def prepare(self, factor=2):
        events = []
        n = p.decode(FFMPEG, self.src, self.decoded, self.info, "fast", events.append, active)
        self.assertEqual(events[-1], 100)
        self.count = n * factor
        for i in range(self.count):
            shutil.copyfile(self.decoded / f"{i // factor + 1:08d}.png", self.rendered / f"{i + 1:08d}.png")
        return n

    def export(self, factor=2, quality="balanced", cancelled=active):
        events = []
        p.encode(FFMPEG, self.src, self.rendered, self.target, self.info, factor, quality, self.count,
                 events.append, cancelled)
        self.assertEqual(events[-1], 100)
        return p.probe(PROBE, self.target)

    @staticmethod
    def audio_hash(path):
        return hashlib.sha256(subprocess.check_output(
            [FFMPEG, "-v", "error", "-i", str(path), "-map", "0:a:0", "-c:a", "copy",
             "-f", "adts", "pipe:1"], timeout=20)).hexdigest()

    def test_fractional_rate_aac_copy(self):
        self.make()
        self.assertEqual(self.prepare(), 24)
        result = self.export()
        self.assertEqual(result["fps"], "48000/1001")
        self.assertEqual(result["estimated_frames"], 48)
        self.assertAlmostEqual(result["duration"], 1.001, places=5)
        self.assertEqual(self.audio_hash(self.src), self.audio_hash(self.target))

    def check_color(self, matrix, levels, primaries, transfer):
        tags = (f"setparams=range={levels}:colorspace={matrix}:"
                f"color_primaries={primaries}:color_trc={transfer}")
        self.make(rate="12", length="0.5", audio=None,
                  video_extra=("-vf", tags, "-crf", "0", "-color_range", levels,
                               "-colorspace", matrix, "-color_primaries", primaries, "-color_trc", transfer))
        self.assertEqual((self.info["color_range"], self.info["color_space"]), (levels, matrix))
        self.assertEqual((self.info["color_primaries"], self.info["color_transfer"]), (primaries, transfer))
        self.prepare()

        def rgb(path, vf):
            return subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-vf", vf,
                "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], timeout=20)

        original = rgb(self.src, "format=rgb24")
        exact = self.export(quality="lossless rgb")
        self.assertEqual((exact["color_range"], exact["color_space"]), ("pc", "gbr"))
        self.assertEqual((exact["color_primaries"], exact["color_transfer"]), (primaries, transfer))
        self.assertEqual(hashlib.sha256(original).digest(),
                         hashlib.sha256(rgb(self.target, "select='not(mod(n,2))'")).digest())
        self.target = self.root / "compressed.mp4"
        compressed = self.export(quality="high")
        self.assertEqual((compressed["color_range"], compressed["color_space"]), (levels, matrix))
        self.assertEqual((compressed["color_primaries"], compressed["color_transfer"]), (primaries, transfer))

    def test_limited_709_color_roundtrip(self):
        self.check_color("bt709", "tv", "bt709", "bt709")

    def test_full_601_color_roundtrip(self):
        self.check_color("smpte170m", "pc", "smpte170m", "smpte170m")

    def test_hd_png_predictor_preserves_rgb_and_scene_map(self):
        self.make(rate="24", length="0.167", audio=None,
                  video_extra=("-vf", "scale=1920:1080:flags=neighbor"))
        self.info["protect_cuts"] = True
        run = p._run

        def baseline(ffmpeg, args, *rest):
            index = args.index("-pred") + 1
            self.assertEqual(args[index], "up")
            args[index] = "none"
            return run(ffmpeg, args, *rest)

        def decode(folder):
            info = dict(self.info)
            count = p.decode(FFMPEG, self.src, folder, info, "lossless rgb", quiet, active)
            hashes = subprocess.check_output([FFMPEG, "-v", "error", "-start_number", "1",
                "-i", "%08d.png", "-pix_fmt", "rgb24", "-f", "framehash", "-"], cwd=folder, timeout=20)
            return count, info["cuts"], hashes

        with patch.object(p, "_run", baseline):
            reference = decode(self.decoded)
        self.assertEqual(decode(self.rendered), reference)

    def test_long_audio_trimmed(self):
        self.make(rate="20", length="1", audio="2.5")
        self.assertEqual(self.prepare(3), 20)
        result = self.export(3)
        self.assertAlmostEqual(result["audio_duration"], 1, delta=.025)
        self.assertAlmostEqual(result["duration"], 1, delta=.001)

    def test_late_audio_preserves_silence(self):
        self.make(rate="20", length="1", audio="0.5", delay="0.25")
        self.assertGreater(self.info["audio_offset"], .15)
        self.prepare()
        self.export()
        mono = subprocess.check_output([FFMPEG, "-v", "error", "-i", str(self.target), "-vn",
                                        "-ar", "8000", "-ac", "1", "-f", "s16le", "pipe:1"])
        import array
        samples = array.array("h", mono)
        self.assertLess(max(abs(n) for n in samples[:1200]), 12)
        self.assertGreater(max(abs(n) for n in samples[2600:3600]), 500)

    def test_vfr_to_cfr(self):
        self.make(rate="24", length="2", audio=None,
                  video_extra=("-vf", "select='if(lt(t,1),1,not(mod(n,2)))'", "-fps_mode", "vfr"))
        self.assertTrue(self.info["vfr"])
        n = self.prepare()
        out = self.export()
        self.assertEqual(out["estimated_frames"], 2 * n)
        # The last kept frame starts at 46/24 and runs for 1/24. The test
        # muxer writes a shorter stream duration because of reordered B-frames.
        # Actual presentation timestamps, not that estimate, define the grid.
        half_input_frame = .5 / float(Fraction(self.info["fps"]))
        self.assertAlmostEqual(out["duration"], 47 / 24, delta=half_input_frame + 1e-6)
        self.assertFalse(out["has_audio"])

    def test_amf_fallback_on_codec_error(self):
        self.make()
        self.prepare()
        real_run = p._run
        calls = []
        def runner(ffmpeg, args, *rest):
            calls.append(args[args.index("-c:v") + 1])
            if calls[-1] == "h264_amf":
                Path(args[-1]).write_bytes(b"partial")
                raise p._ProcessFailure("Mock driver unavailable.")
            return real_run(ffmpeg, args, *rest)
        with patch.object(p, "_try_amf", lambda q: q == "fast"), patch.object(p, "_run", runner):
            self.export(quality="fast")
        self.assertEqual(calls, ["h264_amf", "libx264"])
        self.assertTrue(self.info["encoder_fallback"])
        self.assertEqual(self.info["encoder_used"], "libx264")
        self.assertFalse(list(self.root.glob(".rift-*")))

    def test_no_clobber_and_cancel(self):
        self.make()
        self.prepare()
        with self.assertRaises(InterruptedError):
            self.export(cancelled=lambda: True)
        self.assertFalse(self.target.exists())
        self.target.write_bytes(b"keep me")
        with self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual(self.target.read_bytes(), b"keep me")

    def test_reject_gaps_and_overlimit(self):
        self.make()
        self.info["max_frames"] = 2
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(list(self.decoded.iterdir()))
        self.info["max_frames"] = 100
        self.prepare()
        (self.rendered / "00000003.png").unlink()
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.target.exists())

    def test_max_rate_exact_grid_without_hardware_assumption(self):
        self.make(rate="30", length="0.2", audio="0.1")
        source_n = self.prepare(16)
        real_run = p._run
        encoders = []
        def runner(ffmpeg, args, *rest):
            encoders.append(args[args.index("-c:v") + 1])
            return real_run(ffmpeg, args, *rest)
        with patch.object(p, "_try_amf", lambda q: True), patch.object(p, "_run", runner):
            result = self.export(16, "fast")
        self.assertEqual(encoders, ["libx264"])
        self.assertEqual(result["fps"], "480/1")
        self.assertAlmostEqual(result["duration"], source_n / 30, places=7)
        video = json.loads(subprocess.check_output([PROBE, "-v", "error", "-select_streams", "v:0",
                           "-show_entries", "stream=time_base:frame=pts", "-of", "json", str(self.target)]))
        base = Fraction(video["streams"][0]["time_base"])
        self.assertEqual([Fraction(int(f["pts"])) * base for f in video["frames"]],
                         [Fraction(i, 480) for i in range(source_n * 16)])

    def test_ntsc_multiplier_16_is_not_integer_480(self):
        self.make(rate="30000/1001", length="0.2", audio="0.1")
        source_n = self.prepare(16)
        result = self.export(16)
        self.assertEqual(result["fps"], "480000/1001")
        self.assertAlmostEqual(result["duration"], float(Fraction(source_n * 1001, 30000)), places=7)
        self.assertEqual(result["estimated_frames"], 16 * source_n)

    def test_above_max_export_fps_is_blocked(self):
        self.make(rate="31", length="0.2", audio=None)
        self.prepare(16)
        with self.assertRaisesRegex(ValueError, "480 FPS"):
            self.export(16)
        self.assertFalse(self.target.exists())

    def test_incompatible_inputs(self):
        self.src.write_text("#EXTM3U\n#EXTINF:1,\nhttps://example.invalid/foo.ts\n")
        with self.assertRaises(ValueError):
            p.probe(PROBE, self.src)


if __name__ == "__main__":
    unittest.main()
