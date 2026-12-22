"""Desktop signed updater state and queue handoff tests without network or executable launch."""
import queue
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from desktop import Desktop

class SignedUI(unittest.TestCase):
    def make(self):
        ui=Desktop.__new__(Desktop);ui.public_setup=True;ui.closing=False
        ui._signed_worker=None;ui._signed_state="idle";ui.signed_current="1.0.3"
        ui._signed_stop=threading.Event();ui._signed_offer=ui._signed_path=None
        ui.events=queue.SimpleQueue();ui.signed_controls=Mock();ui.signed_cancel_button=Mock()
        ui.signed_status_label=Mock();ui.root=Mock();ui._notify_update_available=Mock()
        ui._signed_handoff=None;ui.close=Mock()
        ui.setup_worker=None;ui.comparison=None;ui.is_importing=lambda:False
        ui.app=SimpleNamespace(lock=threading.RLock(),jobs={},ready=SimpleNamespace(snapshot=lambda:(),paused=True),
            recovery=Mock(),recovery_warning="",persist_recovery=Mock(),output=Path("outputs"))
        return ui

    def test_check_current_and_bad_signature(self):
        ui=self.make()
        with patch("signed_updates.check_signed_update",return_value=None):
            ui.check_signed_release();ui._signed_worker.join(2)
            ui.signed_result(ui.events.get_nowait()[1])
        self.assertIn("up to date",ui.signed_status)
        with patch("signed_updates.check_signed_update",side_effect=ValueError("invalid sig")):
            ui.check_signed_release();ui._signed_worker.join(2)
            ui.signed_result(ui.events.get_nowait()[1])
        self.assertEqual(ui._signed_state,"manual");self.assertIsNone(ui._signed_offer)

    def test_offer_download_requires_consent_and_progress(self):
        ui=self.make();release=SimpleNamespace(version="1.0.4",size=3100000)
        ui.signed_result(("offer",release))
        with patch("desktop.messagebox.askyesno",return_value=False),patch("signed_updates.download_verified_update") as fetch:
            ui.signed_update_action();fetch.assert_not_called()
        def download(offer,progress,cancelled):
            self.assertEqual(offer,release);progress(10,20);return Path("verified.exe")
        with patch("desktop.messagebox.askyesno",return_value=True),patch("signed_updates.download_verified_update",side_effect=download):
            ui.signed_update_action();ui._signed_worker.join(2)
            self.assertEqual(ui.events.get_nowait(),("signed_progress",50))
            ui.signed_result(ui.events.get_nowait()[1])
        self.assertEqual(ui._signed_state,"staged");ui.close.assert_not_called()

    def test_cancel_and_failed_download_do_not_handoff(self):
        ui=self.make();ui._signed_state="downloading";ui.cancel_signed_download()
        self.assertTrue(ui._signed_stop.is_set())
        ui.signed_result(("cancelled",None));self.assertEqual(ui._signed_state,"offered")
        ui.signed_result(("manual","Verification failed"))
        ui.close.assert_not_called();self.assertIsNone(ui._signed_handoff)

    def test_queue_gates_and_persistence(self):
        ui=self.make();job=SimpleNamespace(id="a",status="interpolating",destination=None)
        ui.app.jobs={"a":job};self.assertIn("finish",ui.signed_queue_issue())
        job.status="queued";ui.app.ready.snapshot=lambda:(job,);ui.app.ready.paused=False
        self.assertIn("Pause",ui.signed_queue_issue())
        ui.app.ready.paused=True
        with patch("desktop.record_from_job",return_value=None):self.assertIn("recovery",ui.signed_queue_issue())
        with patch("desktop.record_from_job",return_value={"id":"a"}):
            self.assertEqual(ui.signed_queue_issue(),"");ui.app.persist_recovery.assert_called_with(required=True)
            ui.app.persist_recovery.side_effect=ValueError("disk")
            self.assertIn("Could not save",ui.signed_queue_issue())

    def test_handoff_rechecks_queue_after_verification(self):
        ui=self.make();ui._signed_offer=SimpleNamespace(version="1.0.4")
        ui._signed_path=Path("verified.exe");ui._signed_state="staged"
        with patch("desktop.messagebox.askyesno",return_value=True),patch("signed_updates.verify_staged_update",return_value=ui._signed_path):
            ui.signed_update_action();ui._signed_worker.join(2)
            ui.is_importing=lambda:True
            ui.signed_result(ui.events.get_nowait()[1])
        ui.close.assert_not_called();self.assertEqual(ui._signed_state,"staged")
        ui.is_importing=lambda:False
        ui.signed_result(("handoff",ui._signed_path))
        ui.close.assert_called_once();self.assertEqual(ui._signed_handoff,(ui._signed_offer,ui._signed_path))

if __name__=="__main__":unittest.main()
