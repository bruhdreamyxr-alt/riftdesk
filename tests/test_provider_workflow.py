import unittest
from provider_workflow import make_plan,run_plan

class FakeProviders:
    FFMPEG_DOWNLOAD_BYTES=20;FFMPEG_DISK_BYTES=40
    RIFE_SUITE_FETCH_BYTES=10;RIFE_SUITE_DISK_BYTES=15
    VS_DOWNLOAD_BYTES=30;VS_DISK_BYTES=50
    def __init__(self):self.state={};self.calls=[];self.fail=set();self.disk_fail=False;self.cancel=False
    def provider_status(self):return dict(self.state)
    def check_provider_space(self,amount):
        self.calls.append(("disk",amount))
        if self.disk_fail:raise ValueError("not enough free space")
    def _install(self,key,ready,progress,stopped):
        self.calls.append(key);progress(1,2)
        if self.cancel:raise InterruptedError()
        if key in self.fail:raise ValueError(f"{key} verification failed")
        progress(2,2);self.state[ready]=True
    def install_ffmpeg(self,*,progress,cancelled):self._install("ffmpeg","ffmpeg_ready",progress,cancelled)
    def install_rife_suite(self,*,progress,cancelled):self._install("rife","rife_ready",progress,cancelled)
    def install_vapoursynth(self,*,progress,cancelled):self._install("vs","vs_ready",progress,cancelled)

class ProviderWorkflowTests(unittest.TestCase):
    def run_setup(self,p,plan):return run_plan(p,plan,progress=lambda *_:None,stopped=lambda:False)
    def test_plan_read_only_and_only_missing(self):
        p=FakeProviders();p.state["rife_ready"]=True;plan=make_plan(p,p.state)
        self.assertFalse(p.calls);self.assertEqual([c.key for c in plan.components],["ffmpeg","vs"])
        self.assertEqual(plan.download,50);self.assertEqual(plan.peak,90)
        result=self.run_setup(p,plan);self.assertEqual(p.calls,[("disk",90),"ffmpeg","vs"])
        self.assertEqual(set(result.verified),{"ffmpeg","rife","vs"})
    def test_partial_failure_and_retry_skips_completed(self):
        p=FakeProviders();p.fail={"rife"};result=self.run_setup(p,make_plan(p,p.state))
        self.assertEqual(result.failed,(("rife","rife verification failed"),));self.assertTrue(p.state["ffmpeg_ready"] and p.state["vs_ready"])
        p.fail.clear();p.calls.clear();result=self.run_setup(p,make_plan(p,p.state))
        self.assertEqual(p.calls,[("disk",15),"rife"]);self.assertFalse(result.failed)
    def test_never_expand_consent_after_state_change(self):
        p=FakeProviders();p.state["rife_ready"]=True;plan=make_plan(p,p.state);p.state.clear();p.state["vs_ready"]=True
        result=self.run_setup(p,plan);self.assertEqual(p.calls,[("disk",40),"ffmpeg"])
        self.assertEqual(result.failed[0][0],"rife")
    def test_disk_guard_cancellation_and_blocked_provider(self):
        p=FakeProviders();p.disk_fail=True;result=self.run_setup(p,make_plan(p,p.state));self.assertEqual(p.calls,[("disk",105)])
        self.assertEqual(result.failed[0][0],"setup")
        p=FakeProviders();p.cancel=True;result=self.run_setup(p,make_plan(p,p.state));self.assertTrue(result.cancelled);self.assertEqual(p.calls,[("disk",105),"ffmpeg"])
        p=FakeProviders();p.state["vs_error"]="changed managed files";result=self.run_setup(p,make_plan(p,p.state));self.assertNotIn("vs",p.calls);self.assertIn(("vs","changed managed files"),result.failed)
    def test_guided_vs_if_no_verified_installer(self):
        p=FakeProviders();p.install_vapoursynth=None;plan=make_plan(p,p.state)
        self.assertEqual([c.key for c in plan.components],["ffmpeg","rife"]);self.assertEqual(plan.blocked[0][0],"vs")
    def test_explicit_single_component_plan(self):
        p=FakeProviders();plan=make_plan(p,p.state,{"vs"});result=self.run_setup(p,plan)
        self.assertEqual(p.calls,[("disk",50),"vs"]);self.assertEqual(result.verified,("vs",))

    def test_early_cancel_and_storage_preserve_existing_ready(self):
        p=FakeProviders();p.state["rife_ready"]=True;plan=make_plan(p,p.state)
        cancel=run_plan(p,plan,progress=lambda *_:None,stopped=lambda:True)
        self.assertEqual(cancel.verified,("rife",));self.assertTrue(cancel.cancelled)
        p.disk_fail=True;no_space=self.run_setup(p,plan)
        self.assertEqual(no_space.verified,("rife",));self.assertTrue(no_space.failed)
    def test_aggregate_transfer_monotonic_even_on_failed_component(self):
        p=FakeProviders();p.fail={"ffmpeg"};seen=[]
        result=run_plan(p,make_plan(p,p.state),progress=lambda key,state,overall,fraction:seen.append(overall),stopped=lambda:False)
        self.assertEqual(seen,sorted(seen));self.assertLessEqual(max(seen),1.0)
        self.assertNotIn("ffmpeg",result.verified)
