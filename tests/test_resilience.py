from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from app import App,Job
from desktop import stage_local,save_sample_file
from storage_guard import StorageError

class ResilienceTests(unittest.TestCase):
    def test_serial_working_peak_and_all_staged_sources_and_exports_reserved(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);app=App.__new__(App);app.lock=threading.RLock();app.scratch=p;app.output=p
            def job(source,work,out,status):
                return SimpleNamespace(storage_source_remaining=source,storage_scratch_remaining=work,
                                       storage_output_remaining=out,destination=p,status=status)
            a,b=job(20,200,40,"queued"),job(30,300,60,"interpolating")
            app.jobs={"a":a,"b":b,"finished":job(90,900,900,"done")}
            items=app.storage_requirements([(10,400,80,p)])
            self.assertEqual(items,[(p,460),(p,40),(p,60),(p,80)])
            self.assertEqual(app.storage_requirements(excluding=a),[(p,330),(p,60)])
            with patch("app.check_space",side_effect=StorageError("Not enough free space")):
                with self.assertRaises(StorageError):app.check_storage([(0,20,30,p)])
    def test_import_low_space_does_not_modify_source(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);src=p/"source.mp4";src.write_bytes(b"original")
            j=Job(src.name,"v426",2,"high",None,False,p)
            try:
                with patch("desktop.check_free_floor",side_effect=StorageError("Low disk")):
                    with self.assertRaises(StorageError):stage_local(src,j,8,lambda _:None)
                self.assertEqual(src.read_bytes(),b"original")
                self.assertEqual(j.input.stat().st_size,0)
            finally:j.tmp.cleanup()
    def test_sample_export_refused_before_destination_created(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);source=p/"source.avi";target=p/"new.avi";source.write_bytes(b"sample")
            with patch("desktop.check_space",side_effect=StorageError("Low disk")):
                with self.assertRaises(StorageError):save_sample_file(source,target)
            self.assertFalse(target.exists());self.assertEqual(source.read_bytes(),b"sample")
