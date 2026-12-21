"""Check the actual editor-facing bytes and tags without running an interpolation model."""
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as p

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def ff(*args, data=None):
    return subprocess.check_output([FFMPEG, "-nostdin", "-v", "error", "-n", *args],
                                   input=data, timeout=20)


def tracks(path):
    return json.loads(subprocess.check_output(
        [FFPROBE, "-v", "error", "-show_streams", "-of", "json", path], timeout=20
    ))["streams"]


def rgb(path, vf="format=rgb24"):
    return ff("-i", path, "-an", "-vf", vf, "-fps_mode", "passthrough",
              "-threads:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")


def pcm(path):
    return ff("-i", path, "-map", "0:a:0", "-c:a", "copy", "-f", "s16le", "-")


def quiet(*_):
    pass


class EditorPolicyTests(unittest.TestCase):
    def test_automatic_rgb_avi_is_limited_to_unprofiled_windows_rgb(self):
        source = dict(container="avi", video_codec="rawvideo", pix_fmt="bgr24")
        self.assertEqual(p.export_suffix(source, "match source"), ".avi")
        for alternate in (dict(container="mov"), dict(video_codec="ffv1"),
                          dict(pix_fmt="yuv420p"), dict(color_range="tv"),
                          dict(color_primaries="bt709"), dict(color_transfer="iec61966-2-1")):
            with self.subTest(alternate=alternate):
                info = {**source, **alternate}
                self.assertEqual(p.export_suffix(info, "match source"), ".mp4")
                self.assertEqual(p.export_suffix(info, "rgb avi"), ".avi")
        self.assertEqual(p.avi_frame_bytes(99, 61), 300 * 61)
        self.assertEqual(p.avi_frame_bytes(1920, 1080), 1920 * 1080 * 3)


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe required")
class EditorColorTests(unittest.TestCase):
    # 99 * 3 bytes needs three bytes of row padding in a Windows RGB DIB.
    width, height = 99, 61
    palette = ((0, 0, 0), (16, 16, 16), (127, 188, 120), (235, 235, 235), (255, 255, 255))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Rift editor ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "source.avi"
        bars = b"".join(bytes(c) * 18 for c in self.palette)
        # Asymmetric top/bottom and a moving right edge expose accidental
        # vertical flips, bad row strides, channel swaps and frame reordering.
        self.originals = [
            (bars + bytes((210, 40*i, 110)) * 9) * 46 +
            bytes((37, 77, 207)) * self.width * (self.height-46)
            for i in range(4)
        ]
        ff("-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{self.width}x{self.height}",
           "-framerate", "24", "-i", "pipe:0", "-f", "lavfi", "-i",
           "sine=frequency=440:sample_rate=48000,atrim=end_sample=8000",
           "-vf", "format=bgr24,vflip", "-c:v", "rawvideo", "-threads:v", "1",
           "-flipped_raw_rgb", "1", "-c:a", "pcm_s16le", "-ac", "2", self.src,
           data=b"".join(self.originals))

    def export(self, src, quality, *, stream=True):
        info = p.probe(FFPROBE, src)
        folder = self.root / quality
        folder.mkdir()
        target = folder / ("render" + p.export_suffix(info, quality))
        decoded, rendered = folder/"decoded", folder/"rendered"
        decoded.mkdir()
        rendered.mkdir()
        n = p.decode(FFMPEG, src, decoded, info, quality, quiet, lambda: False)
        self.assertEqual(n, len(self.originals))
        info["source_frames"] = n
        if stream:
            size = info["width"] * info["height"] * 3
            frames = rgb(decoded/"%08d.png")
            self.assertEqual(len(frames), n*size)
            def produce(_):
                for i in range(n):
                    frame = frames[i*size:(i+1)*size]
                    yield frame
                    yield frame
            info["stream"] = p.RawFrameStream(produce, info["width"], info["height"], 2*n)
        else:
            for i in range(2*n):
                shutil.copyfile(decoded / f"{i//2+1:08d}.png", rendered / f"{i+1:08d}.png")
        p.encode(FFMPEG, src, rendered, target, info, 2, quality, 2*n, quiet, lambda: False)
        return target

    def check_nclx(self, path, primaries, transfer, matrix, full):
        # ffprobe can infer these flags from H.264 alone, even when MP4
        # readers would see no container-level color atom.
        atom = struct.pack(">I4s4sHHHB", 19, b"colr", b"nclx", primaries,
                           transfer, matrix, 0x80 if full else 0)
        self.assertTrue(atom in path.read_bytes(), f"Missing {atom!r}")
        # Strip the container to check the VUI independently.
        elementary = ff("-i", path, "-an", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb",
                        "-f", "h264", "-")
        stream = json.loads(subprocess.check_output(
            [FFPROBE, "-v", "error", "-f", "h264", "-show_streams", "-of", "json", "-"],
            input=elementary, timeout=20))["streams"][0]
        self.assertEqual(stream["color_range"], "pc" if full else "tv")
        self.assertEqual(stream["color_space"], {0: "gbr", 1: "bt709", 6: "smpte170m"}[matrix])

    def test_rgb_avi_match_and_manual_round_trip(self):
        source = p.probe(FFPROBE, self.src)
        self.assertEqual(source["pix_fmt"], "bgr24")
        self.assertIn(source["color_range"], (None, "unknown"))
        self.assertEqual(p.export_suffix(source, "match source"), ".avi")
        self.assertEqual(p.export_suffix(source, "high"), ".mp4")
        for quality, stream in (("match source", True), ("rgb avi", False)):
            with self.subTest(quality=quality):
                path = self.export(self.src, quality, stream=stream)
                self.assertEqual(path.suffix, ".avi")
                video, audio = tracks(path)
                self.assertEqual((video["codec_name"], video["pix_fmt"]), ("rawvideo", "bgr24"))
                self.assertEqual((video["width"], video["height"]), (self.width, self.height))
                self.assertEqual(video["avg_frame_rate"], "48/1")
                data = path.read_bytes()
                header = data.index(b"strf") + 8
                self.assertEqual(struct.unpack_from("<IiiHHI", data, header),
                                 (40, self.width, self.height, 1, 24, 0))
                self.assertEqual(audio["codec_name"], "pcm_s16le")
                self.assertEqual(pcm(self.src), pcm(path))
                self.assertEqual(rgb(path), b"".join(f*2 for f in self.originals))

    def test_avi_space_check_precedes_encoding_and_publication(self):
        with patch.object(p.shutil, "disk_usage") as disk:
            disk.return_value.free = 1
            with self.assertRaisesRegex(ValueError, "space"):
                self.export(self.src, "match source")
        self.assertFalse((self.root / "match source/render.avi").exists())

    def test_rgb_mp4_full_range_in_container_and_bitstream(self):
        path = self.export(self.src, "lossless rgb")
        self.assertEqual(path.suffix, ".mp4")
        video = tracks(path)[0]
        self.assertEqual((video["codec_name"], video["color_space"], video["color_range"]),
                         ("h264", "gbr", "pc"))
        self.check_nclx(path, 2, 2, 0, True)
        self.assertEqual(rgb(path), b"".join(f*2 for f in self.originals))

    def check_compatible(self, src, matrix, nclx):
        path = self.export(src, "compatible mp4")
        self.assertEqual(path.suffix, ".mp4")
        video = tracks(path)[0]
        self.assertEqual((video["codec_name"], video["profile"], video["pix_fmt"]),
                         ("h264", "High", "yuv420p"))
        self.assertEqual((video["width"], video["height"]), (100, 62))
        self.assertEqual((video["color_space"], video["color_range"]), (matrix, "tv"))
        self.check_nclx(path, *nclx, False)
        # Black, dark gray, grass, light gray and white must have the right
        # actual levels, even when both container and bitstream tags agree.
        frames = rgb(path, f"scale=in_color_matrix={matrix}:in_range=tv:out_range=pc,format=rgb24")
        size = 100*62*3
        self.assertEqual(len(frames), size*8)
        for index in range(8):
            for bar, expected in enumerate(self.palette):
                at = index*size + (20*100+bar*18+9)*3
                got = frames[at:at+3]
                self.assertLessEqual(max(abs(a-b) for a,b in zip(got, expected)), 7, (index, bar, got))

    def test_rgb_to_compatible_uses_limited_sdr_and_pads_once(self):
        self.check_compatible(self.src, "smpte170m", (2, 2, 6))

    def test_full_yuv_match_stays_full_and_compatible_converts_once(self):
        src = self.root / "tagged.mp4"
        ff("-i", self.src, "-an", "-vf",
           "pad=100:62,scale=in_range=pc:out_range=pc:out_color_matrix=bt709,format=yuv420p,"
           "setparams=range=pc:colorspace=bt709:color_primaries=bt709:color_trc=bt709",
           "-c:v", "libx264", "-threads:v", "2", "-qp", "0", "-color_range", "pc",
           "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709", src)
        info = p.probe(FFPROBE, src)
        self.assertEqual(info["color_range"], "pc")
        self.assertEqual(p.export_suffix(info, "match source"), ".mp4")
        self.assertEqual(p.export_suffix(info, "rgb avi"), ".avi")
        path = self.export(src, "match source")
        self.check_nclx(path, 1, 1, 1, True)
        self.assertEqual(rgb(src), rgb(path, "select='not(mod(n,2))',format=rgb24"))
        self.check_compatible(src, "bt709", (1, 1, 1))
