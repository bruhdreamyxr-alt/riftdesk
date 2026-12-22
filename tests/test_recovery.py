"""Desktop recovery journal tests. Every journal/source is a TemporaryDirectory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from fractions import Fraction
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recovery as r


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "journal.json"
        self.source = self.root / "clip.mp4"
        self.source.write_bytes(b"fake-video" * 24000)
        self.output = self.root / "exports"
        self.output.mkdir()

    def record(self, index=0, **changes):
        stamp = self.source.stat()
        j = dict(id=f"{index:020x}", source=str(self.source),
                 size=stamp.st_size, mtime_ns=stamp.st_mtime_ns,
                 sample_sha256=None, output=str(self.output),
                 model="v426", factor=2, quality="match source",
                 gpu=None, audio=True, target_fps=None, protect_cuts=True,
                 anti_warp=True, cadence=True)
        j.update(changes)
        return j

    def open(self):
        journal = r.RecoveryJournal(self.path)
        self.addCleanup(journal.close)
        return journal

    def test_order_pause_and_exact_settings_round_trip(self):
        a = self.record(7, model="rife-v4.26-lite", gpu=1, factor=3,
                        target_fps="60000/1001", cadence=False, anti_warp=False)
        b = self.record(2, factor=4, gpu=-1, cadence=False, anti_warp=False,
                        audio=False, quality="compatible mp4")
        with r.RecoveryJournal(self.path) as initial:
            self.assertEqual(initial.load(), r.RecoverySnapshot())
            initial.save([a,b], paused=True)
        with r.RecoveryJournal(self.path) as reopened:
            s = reopened.load()
            self.assertEqual(s.jobs, (a,b))
            self.assertTrue(s.paused)
            self.assertIsNone(s.warning)
            self.assertEqual(r.record_options(a),
                       ("rife-v4.26-lite",3,"match source",1,True,Fraction(60000,1001),True,False,False))
            reopened.save([])
            self.assertEqual(reopened.load(), r.RecoverySnapshot())

    def test_explicit_claim_no_duplicate_and_order_remains(self):
        j = self.open()
        a,b,c=(self.record(n) for n in [3,8,1])
        j.save([a,b,c], paused=True)
        # Merely reading a snapshot doesn't claim or stage anything.
        self.assertEqual(j.load().jobs,(a,b,c))
        self.assertEqual(j.take([b["id"]]).jobs,(b,))
        self.assertEqual(j.take([b["id"]]).jobs,())
        self.assertEqual(j.load().jobs,(a,c))
        self.assertEqual(j.take().jobs,(a,c))
        self.assertEqual(j.load().jobs,())

    def test_two_instances_and_subprocess_exclusion(self):
        first = self.open()
        with self.assertRaises(r.RecoveryBusy):
            r.RecoveryJournal(self.path)
        code = """import sys
sys.path.insert(0, sys.argv[1])
from recovery import RecoveryJournal,RecoveryBusy
try:
    instance=RecoveryJournal(sys.argv[2])
except RecoveryBusy:
    sys.exit(13)
else:
    instance.close()
    sys.exit(0)"""
        command = [sys.executable,"-B","-c",code,str(Path(r.__file__).parent),str(self.path)]
        held = subprocess.run(command, capture_output=True, timeout=10)
        self.assertEqual(held.returncode,13,held.stderr.decode(errors="replace"))
        first.close();first.close()
        free = subprocess.run(command, capture_output=True, timeout=10)
        self.assertEqual(free.returncode,0,free.stderr.decode(errors="replace"))
        with self.assertRaises(r.RecoveryError):
            first.load()
        # Stale on-disk lock path is not an active process lock.
        self.assertTrue(first.lock_path.is_file())

    def test_corrupt_journal_is_never_automatically_destroyed(self):
        j = self.open()
        for raw in (b"{bad", b"\xff", b'{"version":1,"version":1,"jobs":[],"paused":false}',
                    b'{"version":2,"jobs":[],"paused":false}', b"["*(r.MAX_JSON+1),
                    b'{"version":1,"jobs":[],"paused":NaN}'):
            self.path.write_bytes(raw)
            with self.subTest(raw=raw[:25]):
                s=j.load()
                self.assertEqual(s.jobs,())
                self.assertEqual(s.warning,r.CORRUPT_WARNING)
                with self.assertRaises(r.RecoveryError):
                    j.save([self.record()])
                self.assertEqual(j.take().warning,r.CORRUPT_WARNING)
                self.assertEqual(self.path.read_bytes(),raw)
        j.discard()
        self.assertEqual(j.load(),r.RecoverySnapshot())
        j.save([self.record()])
        self.assertEqual(len(j.load().jobs),1)

    def test_atomic_replace_failure_preserves_previous_journal(self):
        j=self.open();a=self.record(0);j.save([a])
        before=self.path.read_bytes()
        with patch.object(r.os,"replace",side_effect=OSError("simulated interruption")):
            with self.assertRaises(r.RecoveryError):
                j.save([self.record(1)])
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(j.load().jobs,(a,))
        self.assertEqual(list(self.root.glob(".recovery-*.tmp")),[])

    def test_strict_schema_and_bounded_queue(self):
        j=self.open();a=self.record();j.save([a])
        for changes in (
            dict(id="bad"),dict(source="clip.mp4"),dict(source=str(self.source)+":stream"),
            dict(source=str(self.root/"unknown.exe")),dict(output="relative"),
            dict(size=True),dict(size=0),dict(size=2**31+1),dict(mtime_ns=-1),
            dict(sample_sha256="not-hash"),dict(factor=True),dict(factor=17),
            dict(model="untrusted-model"),dict(model="rife-v4.19"),
            dict(quality="script"),dict(gpu=True),dict(gpu=16),dict(audio=1),
            dict(target_fps="1/0"),dict(target_fps="481"),
            dict(model="v426cuda",gpu=-1,anti_warp=False,cadence=False),
            dict(anti_warp=True,model="v46",cadence=False),dict(protect_cuts=False,cadence=True),
            dict(extra="unexpected")
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(r.RecoveryError):j.save([self.record(**changes)])
        with self.assertRaises(r.RecoveryError):j.save([a,a])
        with self.assertRaises(r.RecoveryError):j.save([self.record(i) for i in range(7)])
        with self.assertRaises(r.RecoveryError):j.save([a],paused=1)
        self.assertEqual(j.load().jobs,(a,))

    @unittest.skipUnless(os.name=="nt","Windows device namespaces")
    def test_windows_device_namespaces_and_reserved_names_rejected(self):
        slash=chr(92)
        for value in (slash*2+"."+slash+"PhysicalDrive0",
                      slash*2+"?"+slash+"GLOBALROOT"+slash+"Device"+slash+"Harddisk",
                      str(self.root/"NUL")):
            with self.subTest(value=value):
                with self.assertRaises(r.RecoveryError):
                    r.checked_record(self.record(output=value))

    @unittest.skipUnless(os.name=="nt","Windows local paths")
    def test_unc_ads_mapped_drive_and_ambiguous_names_rejected(self):
        slash=chr(92)
        for value in (slash*2+"host"+slash+"share"+slash+"clip.mp4",
                      slash*2+"?"+slash+"UNC"+slash+"host"+slash+"share"+slash+"clip.mp4",
                      str(self.source)+":stream.mp4",str(self.root/"CONIN$"),
                      str(self.root/"folder."),str(self.root/"COM¹.mp4")):
            with self.subTest(value=value):
                with self.assertRaises(r.RecoveryError):r.checked_record(self.record(output=value))
        with patch.object(r,"_local_drive",return_value=False):
            with self.assertRaises(r.RecoveryError):r.checked_record(self.record())
        with patch.object(r,"_reject_reparse",side_effect=r.RecoveryError("unsafe")):
            self.assertFalse(r.source_matches(self.record()))
            with self.assertRaises(r.RecoveryError):r.record_options(self.record())

    def test_optional_sample_detects_same_size_same_mtime_replacement(self):
        fingerprint = r.fingerprint_source(self.source)
        a=self.record(**fingerprint)
        self.assertTrue(r.source_matches(a))
        raw=self.source.read_bytes()
        self.source.write_bytes(b"X"+raw[1:])
        os.utime(self.source,ns=(self.source.stat().st_atime_ns,a["mtime_ns"]))
        self.assertEqual(self.source.stat().st_mtime_ns,a["mtime_ns"])
        self.assertFalse(r.source_matches(a))
        self.assertTrue(r.source_matches(self.record()))  # weak-only legacy fallback is explicit
        self.source.unlink()
        self.assertFalse(r.source_matches(a))

    def test_load_never_opens_unavailable_source(self):
        a=self.record()
        j=self.open();j.save([a],paused=True)
        self.source.unlink()
        with patch.object(r,"fingerprint_source",side_effect=AssertionError("must not open source")):
            self.assertEqual(j.load().jobs,(a,))
        self.assertTrue(j.load().paused)
        self.assertFalse(r.source_matches(a))

    def test_record_from_job_excludes_nonlocal_terminal_and_preview(self):
        stamp=self.source.stat()
        settings=dict(id="a"*20,original_source=self.source,
                      source_signature=(stamp.st_size,stamp.st_mtime_ns),
                      status="queued",preview_start=None,model_key="v426",
                      factor=4,quality="match source",gpu=0,audio=False,
                      target_fps=None,protect_cuts=True,anti_warp=True,cadence=True)
        job=SimpleNamespace(**settings)
        self.assertEqual(r.record_options(r.record_from_job(job,self.output)),
                         ("v426",4,"match source",0,False,None,True,True,True))
        self.assertEqual(r.record_from_job(job,self.output)["output"],str(self.output))
        job.recovery_fingerprint=r.fingerprint_source(self.source)
        self.assertIsNotNone(r.record_from_job(job)["sample_sha256"])
        job.preview_start=0.0
        self.assertIsNone(r.record_from_job(job))
        job.preview_start=None;job.status="done"
        self.assertIsNone(r.record_from_job(job))
        job.status="queued";job.original_source=None
        self.assertIsNone(r.record_from_job(job))

    def test_journal_does_not_store_non_json_values_or_raw_media(self):
        j=self.open();a=self.record()
        j.save([a],paused=False)
        parsed=json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(set(parsed),{"version","jobs","paused"})
        self.assertEqual(set(parsed["jobs"][0]),r.FIELDS)
        self.assertNotIn("fake-video",self.path.read_text(encoding="utf-8"))
        self.assertLess(self.path.stat().st_size,2048)


if __name__ == "__main__":
    unittest.main()
