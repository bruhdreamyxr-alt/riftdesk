import queue,threading,tempfile,unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from app import PendingQueue
from desktop import (ClipRate,comparison_lengths,save_sample_file,checked_preset,load_presets,write_presets)

def sample_preset():
    return {"model":"v426","mode":"factor","factor":4,"target":"60","quality":"Match source",
            "audio":True,"protect_cuts":True,"anti_warp":True,"cadence":False}

class WorkflowTests(unittest.TestCase):
    def test_preview_limit_exact_frame_budget(self):
        clip=ClipRate(Fraction(24),1000,duration=41,width=1920,height=1080)
        self.assertEqual(comparison_lengths(clip,Fraction(48)),[.25,.5])
        self.assertEqual(comparison_lengths(clip,Fraction(480)),[])
        clip=ClipRate(Fraction(24),8,duration=1/3,width=320,height=180)
        self.assertEqual(comparison_lengths(clip,Fraction(48)),[.25,.333])

    def test_sample_copy_does_not_overwrite_and_cancel_cleans_only_own_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            src,dst=path/"src.avi",path/"dst.avi";src.write_bytes(b"sample")
            save_sample_file(src,dst)
            self.assertEqual(dst.read_bytes(),src.read_bytes())
            with self.assertRaises(FileExistsError):save_sample_file(src,dst)
            self.assertEqual(dst.read_bytes(),b"sample")
            other=path/"cancelled.avi"
            with self.assertRaises(InterruptedError):save_sample_file(src,other,lambda:True)
            self.assertFalse(other.exists())
            self.assertEqual(src.read_bytes(),b"sample")

    def test_presets_validate_and_roundtrip_without_overwriting_invalid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"presets.json"
            record=sample_preset();write_presets({"Mine":record},path)
            self.assertEqual(load_presets(path),{"Mine":record})
            for changed in (dict(record,factor=7),dict(record,target="999"),dict(record,model=[]),
                            dict(record,cadence=True,mode="fps"),dict(record,anti_warp="true")):
                with self.assertRaises(ValueError):checked_preset(changed)
                with self.assertRaises(ValueError):write_presets({"Mine":changed},path)
                self.assertEqual(load_presets(path),{"Mine":record})
            path.write_text("{invalid")
            with self.assertRaises(ValueError):load_presets(path)
            self.assertEqual(path.read_text(),"{invalid")

    def test_paused_queue_move_cancel_resume_and_accounting(self):
        q=PendingQueue();a,b,c=object(),object(),object()
        q.pause();q.put(a);q.put(b);q.put(c)
        with self.assertRaises(queue.Empty):q.get_nowait()
        self.assertTrue(q.move(c,-1));self.assertEqual(q.snapshot(),(a,c,b))
        self.assertTrue(q.remove_waiting(a));self.assertFalse(q.remove_waiting(a))
        q.resume();self.assertIs(q.get_nowait(),c);q.task_done()
        self.assertIs(q.get_nowait(),b);q.task_done();q.join()
        self.assertEqual(q.snapshot(),())

if __name__=="__main__":unittest.main()
