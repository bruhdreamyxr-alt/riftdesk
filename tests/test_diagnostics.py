"""All GPU probes mocked. No GPU work, networking or real diagnostics exports."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnostics as d

class Tests(unittest.TestCase):
    def test_no_startup_probe_or_file(self):
        query=Mock(return_value=("ok",[{"name":"NVIDIA GeForce RTX 4060","driver":"32.0.15.1234"}]))
        diag=d.Diagnostics(gpu_query=query)
        query.assert_not_called()
        self.assertTrue(diag.record("probing","entered",120))
        query.assert_not_called()
        snapshot=diag.snapshot({"ffmpeg":True,"cuda":False,"private":"C:\\Users\\someone"})
        query.assert_called_once()
        self.assertEqual(snapshot["tools"],{"cuda":False,"ffmpeg":True})
        self.assertEqual(snapshot["gpus"][0]["name"],"NVIDIA GeForce RTX 4060")
        self.assertEqual(snapshot["events"][0],{"sequence":1,"stage":"probing","code":"entered","elapsed_ms":120})
    def test_bounded_events_and_invalid_inputs(self):
        diag=d.Diagnostics(gpu_query=lambda:("unavailable",[]))
        self.assertFalse(diag.record("C:\\private.mp4","failed"))
        self.assertFalse(diag.record("failed","Exception: name.mp4"))
        self.assertFalse(diag.record([],{}))
        for i in range(100):self.assertTrue(diag.record("interpolating","entered",i))
        snapshot=diag.snapshot()
        self.assertEqual(len(snapshot["events"]),64)
        self.assertEqual(snapshot["events"][0]["sequence"],37)
        self.assertEqual(snapshot["events"][-1]["sequence"],100)
        diag.record("done","complete",float("nan"))
        self.assertNotIn("elapsed_ms",diag.snapshot()["events"][-1])
    def test_classify_error(self):
        self.assertEqual(d.classify_error("Temporary drive is low on space: C:\\private"),"low_space")
        self.assertEqual(d.classify_error("Not enough GPU memory"),"gpu_failed")
        self.assertEqual(d.classify_error("FFmpeg not found"),"tool_missing")
        self.assertEqual(d.classify_error("The source changed while importing"),"source_invalid")
        self.assertEqual(d.classify_error("destination already exists"),"destination_exists")
        self.assertEqual(d.classify_error("private filename or traceback"),"unknown_error")
    @unittest.skipUnless(sys.platform=="win32","Windows command only")
    def test_bounded_local_query(self):
        runner=Mock(return_value=Mock(returncode=0,stdout=json.dumps([
            {"Name":"AMD Radeon(TM) Graphics","DriverVersion":"31.0.12027.9001","PNPDeviceID":"SECRET"},
            {"Name":"C:\\Users\\someone","DriverVersion":"PRIVATE"}])))
        status,gpus=d._query_gpus(runner=runner)
        self.assertEqual(status,"ok")
        self.assertEqual(gpus,[{"name":"AMD Radeon(TM) Graphics","driver":"31.0.12027.9001"}])
        args,kw=runner.call_args
        self.assertEqual(kw["timeout"],3)
        self.assertIn("-NoProfile",args[0])
        self.assertIn("-NonInteractive",args[0])
        self.assertNotIn("ComputerName",args[0][-1])
        self.assertIn("Win32_VideoController",args[0][-1])
        runner.side_effect=subprocess.TimeoutExpired("private",3)
        self.assertEqual(d._query_gpus(runner=runner),("timeout",[]))
        runner.side_effect=None
        runner.return_value.stdout="malformed"
        self.assertEqual(d._query_gpus(runner=runner),("error",[]))
    def test_export_exclusive_and_sanitized(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"diagnostics.json"
            malicious={"gpu_status":"ok","gpus":[{"name":"NVIDIA GeForce RTX 4060","driver":"C:\\secret","serial":"secret"}],
                "tools":{"ffmpeg":True,"rife":"C:\\secret"},"private":"secret",
                "events":[{"sequence":1,"stage":"failed","code":"unknown_error","message":"secret"},
                          {"sequence":2,"stage":"failed","code":"C:\\secret"}]}
            self.assertEqual(d.Diagnostics.export(path,malicious),path)
            text=path.read_text(encoding="utf-8")
            self.assertNotIn("secret",text)
            report=json.loads(text)
            self.assertEqual(report["gpus"][0]["driver"],"Unknown")
            self.assertEqual(len(report["events"]),1)
            with self.assertRaises(FileExistsError):d.Diagnostics.export(path,{})
            self.assertEqual(path.read_text(encoding="utf-8"),text)
    def test_gpu_failure_omits_exception(self):
        diag=d.Diagnostics(gpu_query=Mock(side_effect=RuntimeError("private location")))
        report=diag.snapshot()
        self.assertEqual(report["gpu_status"],"error")
        self.assertEqual(report["gpus"],[])
        self.assertNotIn("private",d.format_snapshot(report))

    def test_installed_driver_fallback_and_event_only(self):
        query=Mock(return_value=("installed",[{"name":"Intel UHD Graphics","driver":"31.0.101.4824"}]))
        diag=d.Diagnostics(gpu_query=query)
        diag.record("queued","entered")
        self.assertEqual(diag.events(),[{"sequence":1,"stage":"queued","code":"entered"}])
        query.assert_not_called()
        report=diag.snapshot()
        self.assertEqual(report["gpu_status"],"installed")
        self.assertEqual(report["gpus"][0]["name"],"Intel UHD Graphics")
        self.assertIn("installed",d.format_snapshot(report))
if __name__=="__main__":unittest.main()