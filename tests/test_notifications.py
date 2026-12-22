"""No real notifications are sent: the Shell and UI HWND are mocked."""
import ctypes
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notifications as n


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.backend = Mock()
        self.backend.send.return_value = True
        self.factory = Mock(return_value=self.backend)
        self.client = n.WindowsNotifications(lambda: 123, backend_factory=self.factory,
                                             clock=lambda: self.now)

    def tearDown(self):
        self.client.dispose()

    def test_lazy_dispatch_and_cleanup(self):
        self.factory.assert_not_called()
        self.assertTrue(self.client.notify("Complete", "Clip exported", key="job:1"))
        self.factory.assert_called_once_with(123)
        self.backend.send.assert_called_once_with("Complete", "Clip exported")
        self.client.dispose()
        self.client.dispose()
        self.backend.close.assert_called_once()
        self.assertFalse(self.client.notify("Later", "Never sent"))

    def test_dedup_by_event_and_bounded(self):
        self.assertTrue(self.client.notify("Complete", "Same name", key="job:1"))
        self.assertFalse(self.client.notify("Complete", "Changed detail", key="job:1"))
        self.assertTrue(self.client.notify("Complete", "Same name", key="job:2"))
        for i in range(150):
            self.client.notify("Update", "Available", key=f"update:{i}")
        self.assertLessEqual(len(self.client._seen), 128)

    def test_unkeyed_coalescing_and_os_rejection(self):
        self.assertTrue(self.client.notify("Info", "Text"))
        self.assertFalse(self.client.notify("Info", "Text"))
        self.now += 31
        self.assertTrue(self.client.notify("Info", "Text"))
        self.backend.send.return_value = False
        self.assertFalse(self.client.notify("Blocked", "Quiet mode", key="failure"))
        self.backend.send.return_value = True
        self.assertFalse(self.client.notify("Blocked", "Quiet mode", key="failure"))
        self.now += 11
        self.assertTrue(self.client.notify("Blocked", "Quiet mode", key="failure"))

    def test_errors_are_best_effort(self):
        self.factory.side_effect = OSError("Explorer unavailable")
        self.assertFalse(self.client.notify("Complete", "Exported", key="job"))
        self.factory.side_effect = None
        self.now += 11
        self.assertTrue(self.client.notify("Complete", "Exported", key="job"))

    def test_no_worker_thread_shell_dispatch(self):
        result = []
        worker = threading.Thread(target=lambda: result.append(
            self.client.notify("Complete", "Exported", key="job")))
        worker.start()
        worker.join()
        self.assertEqual(result, [False])
        self.factory.assert_not_called()

    def test_unicode_utf16_clip_and_no_nul(self):
        self.assertEqual(n._clip("hi\x00\nthere", 20), "hi  there")
        self.assertEqual(n._clip("abc😀xyz", 4), "abc")
        self.assertEqual(n._clip("😀xyz", 2), "😀")
        self.assertTrue(self.client.notify("😀" * 100, "x" * 500))
        title, body = self.backend.send.call_args.args
        self.assertLessEqual(len(title.encode("utf-16-le")) // 2, 63)
        self.assertEqual(len(body), 255)

    def test_win32_retry_and_delete_without_shell(self):
        tray = object.__new__(n._ShellTray)
        tray.hwnd, tray.icon, tray.registered = 123, 456, False
        commands = []
        results = iter([True, True, False, True, True, True, True, True])
        def fake(command, data):
            commands.append((command, data.uFlags, data.szInfoTitle, data.szInfo,
                             data.dwInfoFlags))
            return next(results)
        tray._call = fake
        self.assertTrue(tray.send("Completed", "Export saved"))
        tray.close()
        self.assertEqual([c[0] for c in commands], [
            n.NIM_ADD, n.NIM_SETVERSION, n.NIM_MODIFY, n.NIM_DELETE,
            n.NIM_ADD, n.NIM_SETVERSION, n.NIM_MODIFY, n.NIM_DELETE])
        self.assertEqual(commands[6][2:4], ("Completed", "Export saved"))
        self.assertTrue(commands[6][4] & n.NIIF_RESPECT_QUIET_TIME)
        self.assertFalse(tray.registered)

    def test_branding_uses_own_logo_not_python(self):
        from xml.etree import ElementTree
        xml = n._toast_xml("RiftDesk <complete>", "It's ready & safe", n.LOGO.resolve())
        tree = ElementTree.fromstring(xml)
        self.assertEqual(tree.find(".//image").attrib["placement"], "appLogoOverride")
        self.assertTrue(tree.find(".//image").attrib["src"].endswith("/launcher/RiftDesk.png"))
        self.assertEqual(tree.findall(".//text")[0].text, "RiftDesk <complete>")
        self.assertEqual(tree.findall(".//text")[1].text, "It's ready & safe")
        self.assertEqual(n.APP_ID, "RiftDesk.Desktop")
        self.assertIs(n.WindowsNotifications(123)._factory, n._BrandedToast)

    @unittest.skipUnless(sys.platform == "win32", "Windows ABI only")
    def test_notification_data_abi(self):
        self.assertEqual(ctypes.sizeof(n._NOTIFYICONDATAW),
                         976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956)


if __name__ == "__main__":
    unittest.main()