"""Discord UI integration tests. No actual Discord client or IPC."""
import tempfile, threading, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
import desktop,studio

class Toggle:
    def __init__(self,value=False): self.value=value
    def get(self): return self.value
    def set(self,val): self.value=bool(val)

class PresenceIntegration(unittest.TestCase):
    def make_ui(self):
        ui=desktop.Desktop.__new__(desktop.Desktop)
        ui.presence=Mock(available=True,connected=False,status="Waiting for Discord")
        ui.presence_opted_in=False;ui.presence_preference=False;ui.presence_save_warning=""
        ui._presence_last=None;ui.closing=False
        ui.presence_status=Mock();ui.presence_toggle_value=Toggle()
        ui.app=SimpleNamespace(lock=threading.Lock(),jobs={})
        ui.current_jobs=Mock(return_value=[])
        return ui

    def test_default_off_never_dispatches(self):
        ui=self.make_ui()
        ui._update_presence([{"status":"interpolating","name":"SECRET.avi","targetFps":60}])
        ui.presence.configure.assert_not_called()
        ui.presence.update.assert_not_called()

    def test_explicit_enable_and_immediate_disable(self):
        ui=self.make_ui()
        with tempfile.TemporaryDirectory() as tmp, patch("studio.appearance_path", return_value=Path(tmp)/"appearance.json"):
            self.assertFalse(studio.read_presence_preference())
            ui.presence_toggle_value.set(True)
            ui.change_presence_preference()
            self.assertTrue(studio.read_presence_preference())
            ui.presence.configure.assert_called_once_with(True)
            ui.presence.update.assert_called_once_with("idle",None,None,None)
            studio.save_appearance({"theme":"Paper","accent":"#72bbff"})
            self.assertTrue(studio.read_presence_preference())
            ui.presence_toggle_value.set(False)
            ui.change_presence_preference()
            self.assertFalse(studio.read_presence_preference())
            ui.presence.configure.assert_called_with(False)
            ui._update_presence([{"status":"interpolating"}])
            self.assertEqual(ui.presence.update.call_count,1)
            self.assertEqual(studio.read_appearance(),{"theme":"Paper","accent":"#72bbff"})

    def test_unconfigured_never_enables(self):
        ui=self.make_ui();ui.presence.available=False
        ui.presence_toggle_value.set(True)
        with patch("desktop.save_presence_preference") as save:
            ui.change_presence_preference()
        save.assert_not_called()
        ui.presence.configure.assert_called_once_with(False)
        self.assertFalse(ui.presence_toggle_value.get())
        ui.presence.update.assert_not_called()

    def test_sharing_contains_only_allowed_stage_model_numbers(self):
        ui=self.make_ui();ui.presence_opted_in=True
        ui.app.jobs["private-id"]=SimpleNamespace(model_key="v426")
        job={"id":"private-id","status":"interpolating","targetFps":60.0,"progress":42.0,
             "name":"secret film.avi","output":"C:/private/output.avi","message":"C:/secret/input.avi",
             "warnings":["sensitive"],"sourceFps":24}
        ui._update_presence([job]);ui._update_presence([job])
        ui.presence.update.assert_called_once_with("interpolating","v426",60.0,42.0)
        ui.app.jobs["private-id"].model_key="C:/private/model"
        job["targetFps"]=float("inf");job["progress"]=999
        ui._update_presence([job])
        ui.presence.update.assert_called_with("interpolating",None,None,None)
        ui._update_presence([dict(job,status="done")])
        ui.presence.update.assert_called_with("idle",None,None,None)
        self.assertNotIn("private",str(ui.presence.update.call_args_list))
        self.assertNotIn("secret",str(ui.presence.update.call_args_list))

    def test_write_failure_does_not_enable(self):
        ui=self.make_ui();ui.presence_toggle_value.set(True)
        with patch("desktop.save_presence_preference",side_effect=OSError("read-only")):
            ui.change_presence_preference()
        self.assertFalse(ui.presence_opted_in)
        ui.presence.configure.assert_called_with(False)
        ui.presence.update.assert_not_called()
        self.assertIn("sharing remains off",ui.presence_save_warning)

if __name__=="__main__":unittest.main()
