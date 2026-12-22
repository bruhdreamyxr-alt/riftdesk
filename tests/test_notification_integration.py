import queue, unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from desktop import Desktop

class NotificationIntegrationTests(unittest.TestCase):
    def make_desktop(self):
        ui = Desktop.__new__(Desktop)
        ui.notifications = Mock()
        ui.closing = False
        ui._notified_jobs = set()
        ui._notified_release = set()
        ui._auto_update_running = False
        ui._auto_update_after = None
        ui.setup_worker = None
        ui.update_helper = "installed_updates"
        ui.root = Mock()
        ui.events = queue.SimpleQueue()
        return ui

    def test_completed_output_notifies_once(self):
        ui=self.make_desktop()
        job={"id":"j1","status":"encoding","output":None}
        ui._notify_completed([job]);ui.notifications.notify.assert_not_called()
        job.update(status="done",output="output.avi")
        ui._notify_completed([job]);ui._notify_completed([job])
        ui.notifications.notify.assert_called_once_with("Interpolation complete","One video is ready in your output folder.",key="job:j1")
        ui._notify_completed([job,{"id":"j2","status":"failed","output":None}]);self.assertEqual(ui.notifications.notify.call_count,1)

    def test_batch_completion_coalesces(self):
        ui=self.make_desktop();ui._notify_completed([{"id":"a","status":"done","output":"1.avi"},{"id":"b","status":"done","output":"2.avi"}]);ui.notifications.notify.assert_called_once_with("Interpolation complete","2 videos are ready in your output folder.",key="job:a:b")

    def test_update_dedup_and_no_download(self):
        ui=self.make_desktop();release=SimpleNamespace(version="0.8.7");ui._notify_update_available(None);ui._notify_update_available(release);ui._notify_update_available(release);ui.notifications.notify.assert_called_once_with("New RiftDesk update","RiftDesk 0.8.7 is available. Open Settings → Manage tools & updates to review.",key="update:0.8.7")
        helper=Mock();helper.check_for_update.return_value=release
        with patch("desktop.import_module",return_value=helper),patch("desktop.threading.Thread",side_effect=lambda target,**kw:SimpleNamespace(start=target)):
            ui._automatic_update_check()
        helper.check_for_update.assert_called_once();helper.stage_update.assert_not_called();self.assertEqual(ui.events.get_nowait(),("auto_update",release))

    def test_auto_update_unavailable_is_silent(self):
        ui=self.make_desktop();helper=Mock();helper.check_for_update.side_effect=OSError("offline")
        with patch("desktop.import_module",return_value=helper),patch("desktop.threading.Thread",side_effect=lambda target,**kw:SimpleNamespace(start=target)):
            ui._automatic_update_check()
        self.assertEqual(ui.events.get_nowait(),("auto_update",None));ui.notifications.notify.assert_not_called()

if __name__=="__main__": unittest.main()
