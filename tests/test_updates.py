import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import updates as u

PIN = {"owner": "owner", "repo": "rift"}


def fake_release(extra=None):
    entries = {name: b"new code for " + name.encode() for name in u.CORE}
    entries.update({"VERSION": b"0.3.1\n", "updates.json": json.dumps(PIN).encode()})
    entries.update(extra or {})
    result = io.BytesIO()
    with ZipFile(result, "w") as z:
        z.writestr("RiftDesk/bin/vulkan426/", "")
        for n, data in entries.items():
            z.writestr("RiftDesk/" + n, data)
    return result.getvalue()


class TestUpdates(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,RIFTDESK_TEST_BUILD="1",RIFTDESK_PRIVATE_UPDATES="1"))
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / u.PIN).write_text(json.dumps(PIN))
        (self.root / "VERSION").write_text("0.3.0\n")
        (self.root / "app.py").write_text("old")
        (self.root / "bin").mkdir()
        (self.root / "bin/tool").write_text("save me")
        (self.root / "RiftDesk.exe").write_bytes(b"existing launcher")
        self.content = fake_release()
        m = json.dumps(u._manifest(self.content, "0.3.1")[0]).encode()
        self.m, self.z = u.Asset(1, len(m), None), u.Asset(2, len(self.content), None)
        self.payload = {1: m, 2: self.content}
        self.update = u.Update("0.3.0", "0.3.1", "owner", "rift", self.z, self.m)

    def mock_download(self, _, asset, destination, offset, progress, cancelled):
        u._check_cancel(cancelled)
        destination.write_bytes(self.payload[asset.id])
        progress(offset + asset.size, self.update.size)

    def test_public_source_check_delegates_anonymous_no_cli(self):
        import installed_updates
        with patch.dict(os.environ,RIFTDESK_TEST_BUILD="0",RIFTDESK_PRIVATE_UPDATES="0"):
            with patch.object(installed_updates,"check_for_update",return_value=None) as public, patch.object(u,"_gh_cmd") as gh:
                self.assertIsNone(u.check_for_update(self.root))
                public.assert_called_once_with(self.root);gh.assert_not_called()
            with self.assertRaisesRegex(ValueError,"manual-only"):u.stage_update(self.root,self.update)
            with self.assertRaisesRegex(ValueError,"manual-only"):u._apply(self.root,self.root/"stage")

    def test_manifest_and_install_preserve_tools_pin(self):
        zip_path = self.root / u.ZIP_NAME
        m = self.root / u.MANIFEST_NAME
        zip_path.write_bytes(self.content)
        u.make_manifest(zip_path, "0.3.1", m)
        self.assertEqual(json.loads(m.read_text())["zip_sha256"], u._sha(self.content))
        with patch.object(u, "_download", side_effect=self.mock_download):
            plan = u.stage_update(self.root, self.update)
        self.assertEqual((self.root / "app.py").read_text(), "old")
        u._apply(self.root, plan.stage)
        self.assertEqual(u.app_version(self.root), "0.3.1")
        self.assertTrue((self.root / "app.py").read_text().startswith("new code"))
        self.assertEqual((self.root / "bin/tool").read_text(), "save me")
        self.assertEqual((self.root / "RiftDesk.exe").read_bytes(), b"existing launcher")
        self.assertEqual(json.loads((self.root / "updates.json").read_text()), PIN)
        self.assertEqual(u.update_status(self.root)["status"], "updated")

    def test_update_does_not_allow_paths_binaries_or_injected_manifest(self):
        for file in ("../VERSION", "bin/rogue.exe", "RiftDesk.exe", "App.py", "C:/boot.ini", "Samples\\malware.exe"):
            with self.assertRaises(ValueError):
                u._manifest(fake_release({file: b"x"}), "0.3.1")
        self.payload[1] = self.payload[1].replace(b"0.3.1", b"0.3.2")
        with patch.object(u, "_download", side_effect=self.mock_download):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                u.stage_update(self.root, self.update)
        self.assertFalse(list(self.root.glob(".riftdesk-update-*")))
        self.assertEqual(u.app_version(self.root), "0.3.0")

    def test_apply_rolls_back_and_removes_new_files(self):
        with patch.object(u, "_download", side_effect=self.mock_download):
            plan = u.stage_update(self.root, self.update)
        replace = os.replace
        def fail_midway(src, dst):
            if Path(src).parent.name == "new" and Path(dst).name == "desktop.py":
                raise OSError("file locked")
            return replace(src, dst)
        with patch.object(u.os, "replace", side_effect=fail_midway):
            with self.assertRaisesRegex(ValueError, "restored"):
                u._apply(self.root, plan.stage)
        self.assertEqual((self.root / "app.py").read_text(), "old")
        self.assertFalse((self.root / "RiftDesk.pyw").exists())
        self.assertEqual(u.app_version(self.root), "0.3.0")

    def test_cancel_and_discard(self):
        with patch.object(u, "_download", side_effect=self.mock_download):
            with self.assertRaises(InterruptedError):
                u.stage_update(self.root, self.update, cancelled=lambda: True)
            self.assertFalse(list(self.root.glob(".riftdesk-update-*")))
            plan = u.stage_update(self.root, self.update)
        u.discard_update(plan)
        self.assertFalse(plan.stage.exists())

    def test_check_requires_exact_private_repo_and_stable_higher_version(self):
        remote = {"full_name": "owner/rift", "private": True}
        release = {"tag_name": "v0.3.1", "draft": False, "prerelease": False, "assets": [
            {"name": u.ZIP_NAME, "id": 2, "state": "uploaded", "size": self.z.size, "digest": None},
            {"name": u.MANIFEST_NAME, "id": 1, "state": "uploaded", "size": self.m.size, "digest": None}]}
        with patch.object(u, "_gh_json", return_value=remote), patch.object(u, "_latest_release", return_value=release):
            self.assertEqual(u.check_for_update(self.root), self.update)
            release["tag_name"] = "v0.2.5"
            self.assertIsNone(u.check_for_update(self.root))
            release["prerelease"] = True
            with self.assertRaisesRegex(ValueError, "published stable"):
                u.check_for_update(self.root)
            remote["private"] = False
            with self.assertRaisesRegex(ValueError, "expected private"):
                u.check_for_update(self.root)


if __name__ == "__main__":
    unittest.main()
