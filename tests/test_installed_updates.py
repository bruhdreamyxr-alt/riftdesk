"""Isolated update checks. Never touch Windows app registration or a real EXE."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import installed_updates as updater


class InstalledUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.exe = self.root / "RiftDesk.exe"
        self.exe.write_bytes(b"current")
        self.enterContext(patch.dict(os.environ, RIFTDESK_PORTABLE_EXE=str(self.exe), RIFTDESK_TEST_BUILD="1", RIFTDESK_PRIVATE_UPDATES="1"))
        (self.root / "VERSION").write_text("0.8.0")
        buf = io.BytesIO()
        with ZipFile(buf, "w") as package:
            package.writestr("VERSION", "0.9.0\n")
        self.contents = buf.getvalue()
        self.data = dict(tag_name="v0.9.0", draft=False, prerelease=False, assets=[
            dict(id=123, name="RiftDesk.exe", state="uploaded", size=len(self.contents),
                 digest="sha256:" + hashlib.sha256(self.contents).hexdigest())])

    def offer(self):
        with patch.object(updater, "_metadata", return_value=(self.data, False)):
            return updater.check_for_update(self.root)

    def stage(self, data=None):
        with patch.object(updater, "_public", return_value=io.BytesIO(data or self.contents)):
            return updater.stage_update(self.root, self.offer(), lambda *_: None, lambda: False)

    def test_public_update_only_anonymous_metadata_and_manual_link(self):
        with patch.dict(os.environ, RIFTDESK_TEST_BUILD="0", RIFTDESK_PRIVATE_UPDATES="0"):
            offer=self.offer()
            self.assertTrue(offer.manual_only)
            self.assertEqual(offer.release_url, updater.RELEASE_PAGE+"/tag/v0.9.0")
            for code in (401,403,404,429):
                with patch.object(updater,"_public",side_effect=HTTPError("",code,"",{},None)), patch.object(updater,"_gh") as gh:
                    if code==404:self.assertIsNone(updater.check_for_update(self.root))
                    else:
                        with self.assertRaises(ValueError):updater.check_for_update(self.root)
                    gh.assert_not_called()
            with patch.object(updater,"_download") as download, self.assertRaisesRegex(ValueError,"manual-only"):
                updater.stage_update(self.root,offer,lambda *_:None,lambda:False)
            download.assert_not_called()
            plan=updater.Plan(self.exe,self.root/".rift-update-fake.exe",offer,"abc")
            with patch.object(updater.subprocess,"run") as run, patch.object(updater.subprocess,"Popen") as popen:
                with self.assertRaisesRegex(ValueError,"manual-only"):updater.schedule_install(plan)
                with self.assertRaisesRegex(ValueError,"manual-only"):updater._replace(plan)
                run.assert_not_called();popen.assert_not_called()
        self.assertEqual(self.exe.read_bytes(),b"current")

    def test_public_redirect_rejects_non_github(self):
        handler=updater._ReleaseRedirect()
        from urllib.request import Request
        for url in ("http://api.github.com/x","https://evil.test/x","https://api.github.com.evil.test/x",
                    "https://evil.test@api.github.com/x","file:///tmp/x"):
            with self.assertRaises(ValueError):
                handler.redirect_request(Request("https://api.github.com/x"),None,302,"",{},url)

    def test_private_repo_falls_back_to_cli(self):
        response = SimpleNamespace(returncode=0, stdout=json.dumps(self.data).encode())
        with patch.object(updater, "_public", side_effect=HTTPError("", 404, "", {}, None)), \
                patch.object(updater, "_gh", return_value={}) as gh, \
                patch.object(updater.subprocess, "run", return_value=response):
            self.assertTrue(updater.check_for_update(self.root).private)
            gh.assert_called_once_with(updater.LATEST, "application/vnd.github+json")

    def test_only_new_stable_digested_assets(self):
        for tag in ("v0.8.0", "v0.7.1"):
            self.data["tag_name"] = tag
            self.assertIsNone(self.offer())
        self.data["tag_name"] = "v0.9.0"
        for key in ("draft", "prerelease"):
            with patch.dict(self.data, {key: True}), self.assertRaises(ValueError):
                self.offer()
        self.data["assets"][0].pop("digest")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.offer()

    def test_major_release_offers_to_older_build_and_not_to_itself(self):
        self.data["tag_name"]="v1.0.0"
        self.assertEqual(self.offer().version,"1.0.0")
        (self.root/"VERSION").write_text("1.0.0")
        self.assertIsNone(self.offer())

    def test_cancel_discard_size_hash_and_version(self):
        with self.assertRaises(InterruptedError):
            updater.stage_update(self.root, self.offer(), lambda *_: None, lambda: True)
        plan = self.stage()
        self.assertEqual(plan.stage.read_bytes(), self.contents)
        plan.discard()
        self.assertFalse(plan.stage.exists())
        for data in (self.contents + b"x", self.contents[:-1], b"x" * len(self.contents)):
            with self.assertRaises(ValueError):
                self.stage(data)
        self.data["tag_name"] = "v1.0.0"
        with self.assertRaisesRegex(ValueError, "version"):
            self.stage()
        self.assertFalse(list(self.root.glob(".rift-update-*")))
        self.assertEqual(self.exe.read_bytes(), b"current")

    def test_tampering_or_failed_startup_does_not_close_app(self):
        plan = self.stage()
        plan.stage.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            updater.schedule_install(plan)
        with patch.object(updater.subprocess, "run", return_value=SimpleNamespace(returncode=1)), \
                patch.object(updater.subprocess, "Popen") as popen, self.assertRaisesRegex(ValueError, "startup test"):
            updater.schedule_install(self.stage())
        popen.assert_not_called()
        self.assertEqual(self.exe.read_bytes(), b"current")

    def test_changed_launcher_cancels_stale_update(self):
        plan = self.stage()
        self.exe.write_bytes(b"another version")
        with self.assertRaisesRegex(ValueError, "changed"):
            updater._replace(plan)
        self.assertEqual(self.exe.read_bytes(), b"another version")

    def test_replace_and_relaunch(self):
        with patch.object(updater.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            updater._replace(self.stage())
        self.assertEqual(run.call_args.args[0], [str(self.exe), "--post-update"])
        self.assertEqual(self.exe.read_bytes(), self.contents)
        self.assertFalse(list(self.root.glob(".rift-update-*")))

    @unittest.skipUnless(os.name == "nt", "Windows sharing modes")
    def test_reader_lock_on_either_exe_retries_without_prompt(self):
        for source in (False, True):
            with self.subTest(source=source):
                self.exe.write_bytes(b"current")
                plan = self.stage()
                with (plan.stage if source else self.exe).open("rb") as reader, \
                        patch.object(updater.time, "sleep", side_effect=lambda _: reader.close()) as sleep, \
                        patch.object(updater.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
                    updater._replace(plan, lambda _: self.fail("Unnecessary lock prompt"))
                sleep.assert_called_once()
                run.assert_called_once()
                self.assertEqual(self.exe.read_bytes(), self.contents)
                self.assertFalse(list(self.root.glob(".rift-update-*")))

    @unittest.skipUnless(os.name == "nt", "Windows sharing modes")
    def test_persistent_lock_retry_or_cancel(self):
        for retry in (False, True):
            with self.subTest(retry=retry):
                self.exe.write_bytes(b"current")
                plan = self.stage()
                with self.exe.open("rb") as reader, patch.object(updater, "LOCK_TIMEOUT", 0), \
                        patch.object(updater.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
                    def prompt(target):
                        self.assertEqual(target, self.exe)
                        self.assertEqual(target.read_bytes(), b"current")
                        reader.close()
                        return retry
                    updater._replace(plan, prompt)
                self.assertEqual(run.call_count, int(retry))
                self.assertEqual(self.exe.read_bytes(), self.contents if retry else b"current")
                self.assertFalse(list(self.root.glob(".rift-update-*")))

    @unittest.skipUnless(os.name == "nt", "Windows sharing modes")
    def test_retry_rejects_staged_file_changed_during_lock(self):
        plan = self.stage()
        with self.exe.open("rb") as reader, patch.object(updater, "LOCK_TIMEOUT", 0), \
                patch.object(updater.subprocess, "run") as run:
            def prompt(target):
                reader.close()
                plan.stage.write_bytes(b"X" * len(self.contents))
                return True
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                updater._replace(plan, prompt)
        run.assert_not_called()
        self.assertEqual(self.exe.read_bytes(), b"current")

    def test_unrelated_io_errors_are_not_retried(self):
        plan = self.stage()
        with patch.object(updater.os, "replace", side_effect=OSError("disk error")) as swap, \
                self.assertRaisesRegex(OSError, "disk error"):
            updater._replace(plan, lambda _: self.fail("Unnecessary lock prompt"))
        swap.assert_called_once()
        self.assertEqual(self.exe.read_bytes(), b"current")
        self.assertFalse(plan.stage.with_suffix(".backup").exists())

    @unittest.skipUnless(os.name == "nt", "Windows sharing modes")
    def test_rollback_waits_for_locked_new_exe(self):
        plan = self.stage()
        def fail_start(*args, **kwargs):
            self.reader = self.enterContext(self.exe.open("rb"))
            return SimpleNamespace(returncode=1)
        with patch.object(updater.subprocess, "run", side_effect=fail_start), \
                patch.object(updater.time, "sleep", side_effect=lambda _: self.reader.close()) as sleep, \
                patch.object(updater.subprocess, "Popen") as restart, self.assertRaisesRegex(RuntimeError, "restored"):
            updater._replace(plan)
        sleep.assert_called_once()
        restart.assert_called_once()
        self.assertEqual(self.exe.read_bytes(), b"current")
        self.assertFalse(list(self.root.glob(".rift-update-*")))

    def test_failed_launch_rolls_back(self):
        with patch.object(updater.subprocess, "run", return_value=SimpleNamespace(returncode=1)), \
                patch.object(updater.subprocess, "Popen") as restart, self.assertRaisesRegex(RuntimeError, "restored"):
            updater._replace(self.stage())
        self.assertEqual(restart.call_args.args[0], [str(self.exe), "--post-update"])
        self.assertEqual(self.exe.read_bytes(), b"current")
        self.assertFalse(list(self.root.glob(".rift-update-*")))
