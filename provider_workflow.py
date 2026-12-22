"""Consent-scoped sequential provider setup; no network or writes during planning."""
from dataclasses import dataclass
from typing import Callable

@dataclass(frozen=True)
class Component:
    key:str
    title:str
    publisher:str
    download:int
    peak:int
    retained:int
    ready_key:str
    error_key:str
    install:Callable|None

@dataclass(frozen=True)
class SetupPlan:
    components:tuple[Component,...]
    blocked:tuple[tuple[str,str],...]
    ready:tuple[str,...]
    @property
    def download(self):return sum(c.download for c in self.components)
    @property
    def peak(self):
        # Components publish serially; retained prior components coexist with
        # the current component's archive/stage peak (already-ready files are
        # accounted for by actual drive free space, not counted again).
        return setup_peak(self.components)

@dataclass(frozen=True)
class SetupResult:
    verified:tuple[str,...]
    failed:tuple[tuple[str,str],...]
    cancelled:bool


def setup_peak(selected):
    retained=0;peak=0
    for c in selected:
        peak=max(peak,retained+c.peak)
        retained+=c.retained
    return peak


def components(provider):
    return (
        Component("ffmpeg","Media tools","Gyan FFmpeg 8.1.1",getattr(provider,"FFMPEG_DOWNLOAD_BYTES",252194496),provider.FFMPEG_DISK_BYTES,getattr(provider,"FFMPEG_UNPACKED_BYTES",provider.FFMPEG_DISK_BYTES)+ (4*1024**2 if hasattr(provider,"FFMPEG_UNPACKED_BYTES") else 0),"ffmpeg_ready","ffmpeg_error",provider.install_ffmpeg),
        Component("rife","RIFE models","TNTwise 20250112 (all five NCNN variants)",provider.RIFE_SUITE_FETCH_BYTES,provider.RIFE_SUITE_DISK_BYTES,provider.RIFE_SUITE_DISK_BYTES,"rife_ready","rife_error",provider.install_rife_suite),
        Component("vs","VapourSynth","Official VapourSynth R80, Python.org, IMWRI R2 and RIFE r9_mod_v33",getattr(provider,"VS_DOWNLOAD_BYTES",0),getattr(provider,"VS_DISK_BYTES",0),getattr(provider,"VS_INSTALLED_BYTES",getattr(provider,"VS_DISK_BYTES",0)),"vs_ready","vs_error",getattr(provider,"install_vapoursynth",None)),
    )


def make_plan(provider,state,keys=None):
    selected=tuple(c for c in components(provider) if keys is None or c.key in keys)
    missing=[];blocked=[];ready=[]
    for c in selected:
        if state.get(c.ready_key):ready.append(c.key)
        elif state.get("provider_error") or state.get(c.error_key):blocked.append((c.key,state.get("provider_error") or state[c.error_key]))
        elif not c.install or c.download<=0 or c.peak<=0:blocked.append((c.key,"Verified automatic setup is unavailable. Use guided manual setup."))
        else:missing.append(c)
    return SetupPlan(tuple(missing),tuple(blocked),tuple(ready))


def run_plan(provider,plan,*,progress,stopped):
    """Only components listed in the previously approved plan can be installed.
    A new missing dependency never expands that consent. Each component is
    checked afresh; subsequent retries skip a verified, published component.
    """
    verified=list(plan.ready);failed=list(plan.blocked);completed=0;cancelled=False
    total=max(1,plan.download)
    for c in plan.components:progress(c.key,"Waiting",0,0)
    if stopped():return SetupResult(tuple(verified),tuple(failed),True)
    try:
        fresh=provider.provider_status()
        for c in components(provider):
            if c.key in verified and not fresh.get(c.ready_key):
                verified.remove(c.key)
                failed.append((c.key,"Previously verified tools changed; review and approve setup again."))
        # Skip setup space for components that became verified before work began.
        required=setup_peak(c for c in plan.components if not fresh.get(c.ready_key) and not fresh.get("provider_error") and not fresh.get(c.error_key))
        check=getattr(provider,"check_provider_space",None)
        if check and required:check(required)
    except Exception as exc:
        # No component starts if the aggregate storage guard rejects the plan.
        return SetupResult(tuple(verified),tuple(failed)+(("setup",str(exc)),),False)
    for i,c in enumerate(plan.components):
        if stopped():cancelled=True;break
        progress(c.key,"Checking",completed/total,0)
        last=0.0
        try:
            latest=provider.provider_status()
            if latest.get(c.ready_key):
                verified.append(c.key);completed+=c.download
                progress(c.key,"Verified",completed/total,1);continue
            problem=latest.get("provider_error") or latest.get(c.error_key)
            if problem:raise ValueError(problem)
            def report(done,declared):
                nonlocal last
                if stopped():raise InterruptedError("Setup cancelled")
                if not declared:return
                last=max(last,min(1.0,max(0.0,done/declared)))
                progress(c.key,"Checking files" if last>=1 else "Downloading",(completed+c.download*last)/total,last)
            c.install(progress=report,cancelled=stopped)
            if not provider.provider_status().get(c.ready_key):raise ValueError("Installed files did not pass verification.")
            verified.append(c.key);completed+=c.download;progress(c.key,"Verified",completed/total,1)
        except InterruptedError:
            completed+=c.download*last
            cancelled=True;progress(c.key,"Cancelled",completed/total,last);break
        except Exception as exc:
            completed+=c.download*last
            failed.append((c.key,str(exc)));progress(c.key,"Needs review",completed/total,last)
            # Independent later providers can still succeed. Invalid managed
            # paths are refused by each provider, never silently repaired.
    if cancelled:
        for c in plan.components:
            if c.key not in verified and c.key not in {k for k,_ in failed}:progress(c.key,"Cancelled",completed/total,0)
    return SetupResult(tuple(verified),tuple(failed),cancelled)
