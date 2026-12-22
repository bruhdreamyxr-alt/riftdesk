"""Release inventory, extra model selection and optional runtime checks."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from zipimport import zipimporter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import latest
from launcher.build_standalone import write_stdlib, assembly_info, APP
from launcher.stage_release import inventory


class PortableTests(unittest.TestCase):
    def test_only_startup_stdlib_gets_bytecode_and_keeps_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "Lib"
            hot = lib / "widget" / "__init__.py"
            hot.parent.mkdir(parents=True)
            hot.write_text("value = 42\n", encoding="utf-8")
            (lib / "cold.py").write_text("pass\n", encoding="utf-8")
            extra = lib / "site-packages" / "external.py"
            extra.parent.mkdir()
            extra.write_text("pass\n", encoding="utf-8")
            write_stdlib(lib, root, {hot, extra})
            archive = root / "python314.zip"
            with ZipFile(archive) as bundle:
                self.assertEqual(set(bundle.namelist()), {"widget/__init__.py", "widget/__init__.pyc", "cold.py"})
            loader = zipimporter(str(archive))
            self.assertTrue(loader.get_filename("widget").endswith(".pyc"))
            self.assertEqual(loader.get_code("widget").co_filename, "widget/__init__.py")
            self.assertEqual(loader.get_source("widget").strip(), "value = 42")
            self.assertTrue(loader.get_filename("cold").endswith(".py"))

    def test_release_version_and_metadata(self):
        from updates import _version
        root=Path(__file__).resolve().parents[1]
        version=(root/"VERSION").read_text().strip()
        self.assertEqual(_version(version),(1,0,1))
        info=assembly_info(version)
        self.assertIn('AssemblyFileVersion("1.0.1.0")',info)
        self.assertIn('AssemblyInformationalVersion("1.0.1")',info)
        for invalid in ('1.0','1.0.0-beta','1.0.65535','1.0.0"'):
            with self.assertRaises(ValueError):assembly_info(invalid)
        self.assertTrue({'diagnostics.py','recovery.py','storage_guard.py','RELEASE-NOTES-1.0.0.md','THIRD-PARTY-NOTICES.md'}.issubset(APP))

    def test_required_assets(self):
        files = inventory()
        self.assertIn("bin/vapoursynth/vspipe.exe", files)
        self.assertNotIn("bin/dain/dain-ncnn-vulkan.exe", files)
        self.assertIn("bin/vulkan426/rife-ncnn-vulkan.exe", files)
        self.assertIn("bin/vulkan426/rift-vulkan.exe", files)
        self.assertIn("bin/vulkan426/rift-anti-warp.dll", files)
        self.assertIn("bin/ffmpeg.exe", files)
        self.assertIn("bin/ffprobe.exe", files)
        self.assertNotIn("Practical-RIFE/train_log/flownet.pkl", files)
        models = [p for p in files if p.startswith("models/rife-v4") and p.endswith("flownet.bin")]
        self.assertNotIn("bin/rife-ncnn-vulkan.exe", files)
        self.assertEqual({p.split("/")[1] for p in models}, {
            "rife-v4.25", "rife-v4.25-lite", "rife-v4.25-heavy", "rife-v4.26-large"})
        for model in models:
            self.assertIn(model[:-3] + "param", files)

    def test_variant_names_and_missing_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("rife-v4", "rife-v4.6", "rife-v4.26", "rife-v4.26-large", "rife-v4.1",
                         "rife-v4.25-lite", "rife-v4.22", "rife-v4.22-lite", "rife-v4.23",
                         "rife-v4.21", "rife-v4.24", "rife-v3.9", "other"):
                folder = root / "models" / name
                folder.mkdir(parents=True)
                (folder / "flownet.param").write_bytes(b"test")
                if name != "rife-v4.24":
                    (folder / "flownet.bin").write_bytes(b"test")
            self.assertEqual(list(app.extra_models(root)), ["rife-v4.26-large", "rife-v4.25-lite",
                                                           "rife-v4.23"])
            self.assertEqual(app.model_label("rife-v4.26-large"), "RIFE v4.26 Large")

    def test_models_show_newest_versions_first_across_backends(self):
        labels = ["RIFE v4.6", "RIFE v4.26", "RIFE v4.26 Large", "RIFE v4.25 Lite",
                  "RIFE v4.23", "RIFE v4.26", "DAIN (legacy)"]
        self.assertEqual(sorted(labels, key=lambda label: app.model_order({"label": label})),
                         ["RIFE v4.26", "RIFE v4.26 Large", "RIFE v4.26", "RIFE v4.25 Lite",
                          "RIFE v4.23", "RIFE v4.6", "DAIN (legacy)"])

    def test_untrusted_or_cancelled_runtime_does_not_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "runtime"
            pack = Path(tmp) / "cuda.zip"
            with ZipFile(pack, "w") as archive:
                archive.writestr("python.exe", b"fixture")
            with patch.object(latest, "portable_runtime", return_value=target), \
                    patch.object(latest.shutil, "disk_usage") as usage:
                usage.return_value.free = 5_000_000_000
                with self.assertRaisesRegex(ValueError, "Wrong CUDA archive"):
                    latest.portable_install(pack, lambda *a: None, lambda: False)
                with self.assertRaises(InterruptedError):
                    latest.portable_install(pack, lambda *a: None, lambda: True)
                self.assertFalse(target.exists())
                with patch.object(latest, "CUDA_SHA256", hashlib.sha256(pack.read_bytes()).hexdigest()):
                    latest.portable_install(pack, lambda *a: None, lambda: False)
                self.assertEqual((target / "python.exe").read_bytes(), b"fixture")
