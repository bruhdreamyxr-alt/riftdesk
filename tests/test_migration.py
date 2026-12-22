import os, tempfile, unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import patch
from launcher.build_migration import verify_setup
from launcher.build_standalone import digest
from desktop import signal_migration_ready

class MigrationTests(unittest.TestCase):
    def test_bridge_builder_rejects_wrong_hash_version_and_missing_audit(self):
        with tempfile.TemporaryDirectory() as td:
            setup=Path(td)/"RiftDesk-Setup.exe"
            with ZipFile(setup,"w") as z:z.writestr("VERSION","1.0.0")
            with self.assertRaises(ValueError):verify_setup(setup,"0"*64)
            with self.assertRaises(ValueError):verify_setup(setup,digest(setup))
            with ZipFile(setup,"w") as z:
                z.writestr("VERSION","1.0.1");z.writestr("public_setup.json",'{"version":"1.0.1","schema":1,"helpers":{}}');z.writestr("native-release/manifest.json","{}")
            with self.assertRaises(ValueError):verify_setup(setup,digest(setup))
    def test_normal_launch_no_migration_event_and_invalid_event_ignored(self):
        with patch.dict(os.environ,{},clear=True):self.assertIsNone(signal_migration_ready())
        with patch.dict(os.environ,{"RIFTDESK_MIGRATION_READY_EVENT":"arbitrary-path"}):
            self.assertIsNone(signal_migration_ready());self.assertNotIn("RIFTDESK_MIGRATION_READY_EVENT",os.environ)
