import hashlib
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch,Mock
from app import App
from desktop import Desktop,parse_args,stage_local,ranked_models
from launcher.build_public import collect_public,HELPERS,MAX_PUBLIC
from recovery import fingerprint_source

class PublicSetupTests(unittest.TestCase):
    def test_public_manifest_contains_no_upstream_binaries(self):
        with tempfile.TemporaryDirectory() as td:
            files=collect_public(Path(td))
            marker=json.loads(files["public_setup.json"].read_text())
            self.assertEqual(marker["version"],"1.0.4");self.assertEqual(marker["helpers"],{})
            self.assertTrue(all(not name.startswith(("bin/","runtime/","models/","Practical-RIFE/")) for name in files))
            self.assertTrue(all(Path(name).suffix not in (".exe",".dll",".pyd",".bin",".param") for name in files))
            self.assertLess(sum(p.stat().st_size for p in files.values()),MAX_PUBLIC)
            with self.assertRaises(ValueError):collect_public(Path(td),native_helpers=Path(td))
    def test_public_missing_tools_ignore_arbitrary_path_and_cli(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);args=parse_args(["--output",str(p/"out"),"--scratch",str(p/"scratch"),"--ffmpeg",str(p/"unsafe.exe")]);args.public_setup=True
            with patch("rife_dependency.provider_status",return_value={"ffmpeg_candidate":str(p/"unsafe.exe"),"rife_ready":False}),patch("app.locate",side_effect=AssertionError("Public mode must not use source/path locator")):
                app=App(args)
                try:
                    self.assertFalse(app.ffmpeg);self.assertFalse(app.vulkan426);self.assertTrue(app.native.disabled)
                    choices=ranked_models(app.config()["models"])
                    self.assertEqual(len(choices),6);self.assertFalse(any(m["available"] for m in choices.values()))
                    with self.assertRaises(ValueError):app.validate_public_tools("v426")
                    self.assertTrue(app.provider_invalid)
                finally:app.shutdown()
    def test_public_changed_verified_provider_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);args=parse_args(["--output",str(p/"out"),"--scratch",str(p/"scratch")]);args.public_setup=True
            state=dict(ffmpeg_ready=True,ffmpeg=p/"ffmpeg.exe",ffprobe=p/"ffprobe.exe",rife_ready=True,rife_root=p/"suite")
            with patch("rife_dependency.provider_status",return_value=state):
                app=App(args)
                try:
                    app.validate_public_tools("v426")
                    state["ffmpeg_ready"]=False
                    with self.assertRaises(ValueError):app.validate_public_tools("v426")
                    self.assertTrue(app.provider_invalid)
                finally:app.shutdown()
    def test_provider_download_requires_explicit_consent(self):
        ui=Desktop.__new__(Desktop);ui.setup_window=Mock();ui.app=SimpleNamespace(lock=threading.RLock(),jobs={},provider_state={});ui.setup_worker=None;ui.comparison=None;ui.closing=False;ui.is_importing=lambda:False
        with patch("desktop.messagebox.askyesno",return_value=False) as consent,patch("desktop.threading.Thread") as thread:
            ui.download_provider("rife");ui.download_provider("ffmpeg");ui.get_everything()
        self.assertEqual(consent.call_count,3);thread.assert_not_called()
    def test_source_handle_fingerprint_mismatch_refuses_copy(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);source=p/"clip.mp4";source.write_bytes(b"original!");signature=fingerprint_source(source)
            source.write_bytes(b"modified!")
            j=SimpleNamespace(input=p/"copy.mp4",cancel=threading.Event(),recovery_fingerprint=signature)
            with self.assertRaises(ValueError):stage_local(source,j,9,lambda _:None)
            self.assertFalse(j.input.exists());self.assertEqual(source.read_bytes(),b"modified!")
