import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from vulkan_stream import request
from anti_warp import AdaptiveAntiWarp

class CadenceTests(unittest.TestCase):
    def test_opt_in_flag_and_supported_rates(self):
        folder=Path(tempfile.gettempdir())
        for factor in (2,4):
            count=6*factor
            off=request(folder,320,240,6,count,1,{2:1})
            on=request(folder,320,240,6,count,1,{2:1},cadence=True,smooth=True)
            self.assertEqual(off[-count],0)
            self.assertEqual(on[-count],4|(2 if factor==4 else 0))
            self.assertEqual(on[-count+1],1)
            self.assertEqual(off[-count+1:],on[-count+1:])
        self.assertEqual(request(folder,320,240,6,18,1,{},cadence=True)[-18],0)

    def test_guard_does_not_correct_retimed_intervals(self):
        guard=AdaptiveAntiWarp(2,2,2)
        frames=[bytes([i]*12) for i in range(8)]
        with patch.object(guard,'_interval',side_effect=lambda l,g,r:g) as repair:
            result=list(guard.frames(iter(frames),{},cadence_skips={2,3,4}))
        self.assertEqual(result,frames)
        self.assertEqual(repair.call_count,1)
        self.assertEqual(repair.call_args.args[0],frames[4])

if __name__=='__main__':unittest.main()
