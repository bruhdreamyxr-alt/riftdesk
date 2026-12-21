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
        self.target = self.root / "matched.mp4"
        matched = self.export(quality="match source")
        for key in ("color_range", "color_space", "color_primaries", "color_transfer", "pix_fmt"):
            self.assertEqual(matched[key], self.info[key], key)
        self.assertEqual(self.samples(self.src), self.samples(self.target)[::2])
        self.assertEqual(hashlib.sha256(original).digest(),
                         hashlib.sha256(rgb(self.target, "select='not(mod(n,2))'")).digest())

    @staticmethod
    def samples(path):
        lines = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-an",
            "-fps_mode", "passthrough", "-f", "framehash", "-"], timeout=20).splitlines()
        return [line.split(b",")[-1] for line in lines if not line.startswith(b"#")]

    def test_match_source_exact_ntsc_and_audio(self):
        self.make()
        self.prepare()
        info = self.export(quality="match source")
        self.assertEqual(info["fps"], "48000/1001")
        self.assertEqual(self.samples(self.src), self.samples(self.target)[::2])
        self.assertEqual(self.audio_hash(self.src), self.audio_hash(self.target))

    def test_midpoint_stream_matches_complete_ntsc_sequence(self):
        self.make(video_extra=("-colorspace", "bt709", "-chroma_sample_location", "center"))
        n = self.prepare()
        self.info.update(source_frames=n, cuts={3, 7}, repeats={9})
        # Populate each generated slot with a different, known RGB frame.
        for index in range(1, n):
            shutil.copyfile(self.decoded / f"{index + 1:08d}.png", self.rendered / f"{2*index:08d}.png")
        self.export(quality="match source")
        baseline = self.target
        rgb = subprocess.check_output([FFMPEG, "-v", "error", "-i", "%08d.png",
                                       "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                                      cwd=self.rendered, timeout=20)
        size = 160 * 90 * 3
        frames = [rgb[i:i+size] for i in range(0, len(rgb), size)]
        self.assertEqual(len(frames), self.count)
        for fmt in ("rgb24", "gbrp"):
            def produce(stop):
                for frame in frames:
                    yield frame if fmt == "rgb24" else frame[1::3] + frame[2::3] + frame[::3]
            self.target = self.root / (fmt + ".mp4")
            stream = self.info["stream"] = p.RawFrameStream(produce, 160, 90, self.count, fmt)
            self.export(quality="match source")
            self.assertTrue(stream.midpoints)
            self.assertEqual(self.samples(baseline), self.samples(self.target))
            self.assertEqual(self.audio_hash(baseline), self.audio_hash(self.target))
        self.target = self.root / "rgb.mp4"
        self.export(quality="lossless rgb")
        self.assertFalse(stream.midpoints)

    def test_match_preserves_centered_chroma_on_edges(self):
        self.make(rate="12", length="0.5", audio=None,
                  video_extra=("-chroma_sample_location", "center", "-colorspace", "bt709"))
        self.assertEqual(self.info["chroma_location"], "center")
        n = p.decode(FFMPEG, self.src, self.decoded, self.info, "match source", lambda _: None, active)
        self.count = n * 2
        for i in range(self.count):
            shutil.copyfile(self.decoded / f"{i // 2 + 1:08d}.png", self.rendered / f"{i + 1:08d}.png")
        result = self.export(quality="match source")
        self.assertEqual(result["chroma_location"], "center")
        self.assertIn("chromalin=center", p.display_rgb(result))
        self.assertEqual(self.samples(self.src), self.samples(self.target)[::2])

    def test_match_custom_rate_uses_only_coincident_source_frames(self):
        self.make(rate="8", length="1", audio=None)
        self.info.update(output_rate=Fraction(12), source_frames=8)
        self.count = 12
        p.decode(FFMPEG, self.src, self.decoded, self.info, "match source", quiet, active)
        # Deliberately wrong placeholders must be replaced only on the shared
        # grid. All other slots must still receive the renderer's image.
        for i in range(self.count):
            shutil.copyfile(self.decoded / "00000001.png", self.rendered / f"{i+1:08d}.png")
        result = self.export(quality="match source")
        output = self.samples(self.target)
        self.assertEqual(result["fps"], "12/1")
        self.assertEqual(self.samples(self.src)[::2], output[::3])
        self.assertEqual(self.samples(self.src)[-1], output[-1])
        self.assertEqual(output[1], output[4])
        self.assertNotEqual(output[3], output[4])

    def test_match_ten_bit_420(self):
        self.make(rate="12", length="0.5", audio=None, video_extra=("-pix_fmt", "yuv420p10le"))
        self.prepare()
        result = self.export(quality="match source")
        self.assertEqual(result["pix_fmt"], "yuv420p10le")
        self.assertEqual(self.samples(self.src), self.samples(self.target)[::2])

    def test_match_repeated_frames_and_protected_cuts(self):
        self.make(rate="8", length="1", audio=None, video_extra=(
            "-vf", "fps=4,fps=8", "-crf", "0"))
        n = p.decode(FFMPEG, self.src, self.decoded, self.info, "match source", quiet, active)
        self.assertEqual(self.info["repeats"], {2, 4, 6, 8})
        self.info["cuts"] = {3, 5, 7}
        self.count = 2 * n
        for i in range(self.count):
            shutil.copyfile(self.decoded / "00000001.png", self.rendered / f"{i+1:08d}.png")
        result = self.export(quality="match source")
        self.assertEqual(result["color_space"], self.info["color_space"])
        self.assertEqual(self.samples(self.target), [x for x in self.samples(self.src) for _ in range(2)])

    def test_match_rgb_and_unsupported_formats(self):
        for fmt in ("gbrp", "rgb24", "yuv420p12le"):
            self.assertIsNone(p._match_format({"pix_fmt": fmt}))
        self.assertIsNone(p._match_format({"pix_fmt": "yuv420p", "width": 721, "height": 480}))
        self.assertEqual(p._match_format({"pix_fmt": "yuv444p", "width": 721, "height": 481}), "yuv444p")

    def test_match_static_colors_on_generated_frames(self):
        # The bars are static, but the lower half moves. Pass a normalized
        # frame through the generated slot to isolate conversion rounding.
        swatches = ("f3f3f3", "d9cac8", "9c84ab", "2a237d")
        bars = [f"drawbox=x={i*40}:y=0:w=40:h=40:color=0x{color}:t=fill"
                for i, color in enumerate(swatches)]
        filters = ["format=rgb24", *bars, "scale=in_range=pc:out_color_matrix=bt709:out_range=tv",
                   "format=yuv420p", "setparams=range=tv:colorspace=bt709"]
        self.make(rate="8", length="0.5", audio=None,
                  video_extra=("-vf", ",".join(filters), "-qp", "0", "-colorspace", "bt709"))
        n = p.decode(FFMPEG, self.src, self.decoded, self.info, "match source", quiet, active)
        self.assertFalse(self.info["repeats"])
        self.count = n * 2
        for i in range(self.count):
            shutil.copyfile(self.decoded / f"{i//2+1:08d}.png", self.rendered / f"{i+1:08d}.png")
        self.export(quality="match source")
        data = subprocess.check_output([FFMPEG, "-v", "error", "-i", self.target, "-pix_fmt", "rgb24",
                                        "-f", "rawvideo", "-"], timeout=20)
        for j in range(self.count):
            for i in range(4):
                pos = (20 * 160 + i * 40 + 20) * 3
                sample = pos + j * 160 * 90 * 3
                self.assertEqual(data[pos:pos+3], data[sample:sample+3])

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
