"""Opt-in local diagnostics; no telemetry, files, or hardware scans at startup.

Snapshot runs the bounded read-only display-driver query on the CALLER'S
worker thread. The UI should not call snapshot on its main thread. No GPU
kernels or model initialization; only Windows display controller name and
driver version. Export requires an explicitly selected new filename.

Reference: Microsoft Win32_VideoController / Get-CimInstance documentation.
"""
from __future__ import annotations
from collections import deque
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading

_MAX_EVENTS=64
_MAX_GPUS=12
_STAGES=frozenset({
    "startup","preflight","import","probe","probing","queue","queued",
    "decode","decoding","interpolate","interpolating","encode","encoding",
    "job","done","failed","cancelled","setup","update","export",
    "diagnostics","shutdown","preview",
})
_CODES=frozenset({
    "entered","complete","completed","started","ok","ready","failed","cancelled",
    "timeout","unavailable","invalid_input","source_invalid","low_space",
    "tool_missing","unsupported","backend_error","gpu_failed","destination_exists",
    "io_error","internal_error","unknown_error","bad_config","setup_needed",
})
_TOOLS=frozenset({
    "ffmpeg","ffprobe","rife","rife426","vulkan","v426","cuda","tensorrt",
    "vapoursynth","dain","native","latest","ready","vulkan426","rifevs",
    "v426cuda","v426trt","native_worker","vulkan_worker",
})
_GPU_STATUS=frozenset({"ok","installed","unavailable","timeout","unsupported","error"})

def classify_error(message):
    """Map known user-safe failure categories. Never return input text."""
    if not isinstance(message,str):return "unknown_error"
    # Bound work and avoid retaining raw exception or file name in the report.
    s=message[:1000].casefold()
    if any(x in s for x in ("not enough free space","low on space","disk full","disk space",
                            "no space left","winerror 112","not enough space","drive is low")):
        return "low_space"
    if any(x in s for x in ("already exists","file exists","destination exists","winerror 183")):
        return "destination_exists"
    if any(x in s for x in ("out of memory","gpu memory","vulkan gpu","cuda is unavailable",
                            "cuda inference failed","gpu selection","vulkan initialization",
                            "gpu failed","device lost","nvidia driver","tensorrt engine")):
        return "gpu_failed"
    if any(x in s for x in ("ffmpeg not found","ffprobe not found","missing tool","tools are missing",
                            "set up the","setup needed","matching rife","could not locate",
                            "executable not found","rife executable","install the official","requires native vspipe")):
        return "tool_missing"
    if any(x in s for x in ("source changed","source ended","source file was moved",
                            "unsupported video","invalid video","nonempty video",
                            "source frame rate is unsupported","at least two frames",
                            "could not read source","invalid data found when processing input")):
        return "source_invalid"
    if "cancelled" in s or "canceled" in s:return "cancelled"
    if "timed out" in s or "timeout" in s:return "timeout"
    return "unknown_error"

def _ms(value):
    if type(value) in (int,float) and 0<=value<=86400000 and math.isfinite(value):
        return round(value)
    return None

def _safe_gpu(raw):
    if not isinstance(raw,dict):return None
    name=raw.get("name",raw.get("Name"))
    driver=raw.get("driver",raw.get("DriverVersion"))
    # Only common display adapter vendor/model strings. Unrecognized or
    # suspicious (path, account, serial, URI, newline) names are omitted.
    if (not isinstance(name,str) or not 1<=len(name)<=96
            or not re.fullmatch(r"[A-Za-z0-9 .()+&,_-]+",name)
            or not re.match(r"(?i)^(NVIDIA|AMD|ATI|Intel|Microsoft|Qualcomm|ARM|Apple|VMware|VirtualBox|Parallels|Matrox|ASPEED|DisplayLink|Remote Desktop|Basic Display|Radeon|GeForce|S3|SiS|Imagination|VirtIO|Red Hat|Citrix)(?:[ .()_-]|$)",name)):
        return None
    driver=driver if isinstance(driver,str) and re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8}){1,7}",driver) else "Unknown"
    return {"name":name.strip(),"driver":driver}

def _safe_gpus(raw):
    if isinstance(raw,dict):raw=[raw]
    if not isinstance(raw,list):return []
    result=[]
    for item in raw[:_MAX_GPUS]:
        gpu=_safe_gpu(item)
        if gpu and gpu not in result:result.append(gpu)
    return result

def _query_gpus(*,runner=subprocess.run):
    if sys.platform!="win32":return "unsupported",[]
    # Explicit system path, no profile, no interactive prompt, no remote CIM
    # session, and a narrow selection instead of full Win32 inventory.
    shell=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    command=(
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "try { Import-Module (Join-Path $PSHOME 'Modules/CimCmdlets/CimCmdlets.psd1'); "
        r"$g=@(CimCmdlets\Get-CimInstance -ClassName Win32_VideoController "
        "-Property Name,DriverVersion | Select-Object -First 12 Name,DriverVersion); "
        "if (!$g.Count) { throw 'No display controllers' }; $status='ok' } "
        "catch { $status='installed'; "
        "$g=@(Get-ChildItem -LiteralPath "
        r"'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}' "
        "| Where-Object {$_.PSChildName -match '^[0-9]{4}$'} | Select-Object -First 12 "
        "| ForEach-Object { $v=Get-ItemProperty -LiteralPath $_.PSPath "
        "-Name DriverDesc,DriverVersion -ErrorAction SilentlyContinue; "
        "if ($null -ne $v) { [PSCustomObject]@{Name=$v.DriverDesc;DriverVersion=$v.DriverVersion} } }); "
        "}; ConvertTo-Json -InputObject @{status=$status;gpus=$g} -Depth 3 -Compress"
    )
    try:
        result=runner([str(shell),"-NoLogo","-NoProfile","-NonInteractive","-Command",command],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            encoding="utf-8",errors="replace",timeout=3.0,check=False,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if result.returncode!=0:return "unavailable",[]
        if not isinstance(result.stdout,str) or len(result.stdout)>32768:return "error",[]
        payload=json.loads(result.stdout.lstrip("\ufeff"))
        if isinstance(payload,dict) and "gpus" in payload:
            status=payload.get("status")
            if status not in ("ok","installed"):return "error",[]
            gpu=_safe_gpus(payload["gpus"])
        else:
            status="ok";gpu=_safe_gpus(payload)
        return (status,gpu) if gpu else ("unavailable",[])
    except subprocess.TimeoutExpired:
        return "timeout",[]
    except (OSError,ValueError,TypeError):
        return "error",[]

def _safe_tools(raw):
    if not isinstance(raw,dict):return {}
    return {key:raw[key] for key in sorted(_TOOLS) if type(raw.get(key)) is bool}

def _safe_event(raw):
    if not isinstance(raw,dict):return None
    stage,code=raw.get("stage"),raw.get("code")
    sequence=raw.get("sequence")
    if not isinstance(stage,str) or stage not in _STAGES:return None
    if not isinstance(code,str) or code not in _CODES:return None
    if type(sequence) is not int or not 1<=sequence<=2**53-1:return None
    out={"sequence":sequence,"stage":stage,"code":code}
    elapsed=_ms(raw.get("elapsed_ms"))
    if elapsed is not None:out["elapsed_ms"]=elapsed
    return out

def safe_snapshot(raw):
    """Revalidate even UI-mutated snapshots before formatting/export."""
    if not isinstance(raw,dict):raw={}
    status=raw.get("gpu_status")
    if not isinstance(status,str) or status not in _GPU_STATUS:status="unavailable"
    gpus=_safe_gpus(raw.get("gpus"))
    if status not in ("ok","installed"):gpus=[]
    if not gpus and status in ("ok","installed"):status="unavailable"
    events=[]
    if isinstance(raw.get("events"),list):
        for event in raw["events"][-_MAX_EVENTS:]:
            safe=_safe_event(event)
            if safe is not None:events.append(safe)
    return {"schema":1,"gpu_status":status,"gpus":gpus,
            "tools":_safe_tools(raw.get("tools")),"events":events}

def format_snapshot(snapshot):
    return json.dumps(safe_snapshot(snapshot),ensure_ascii=False,indent=2)

class Diagnostics:
    """Bounded, in-memory safe event ring. No persistent log by default."""
    def __init__(self,*,gpu_query=None):
        self._gpu_query=gpu_query or _query_gpus
        self._events=deque(maxlen=_MAX_EVENTS)
        self._seq=0
        self._lock=threading.Lock()
    def record(self,stage,code,elapsed_ms=None):
        if not isinstance(stage,str) or stage not in _STAGES:return False
        if not isinstance(code,str) or code not in _CODES:return False
        with self._lock:
            self._seq+=1
            entry={"sequence":self._seq,"stage":stage,"code":code}
            elapsed=_ms(elapsed_ms)
            if elapsed is not None:entry["elapsed_ms"]=elapsed
            self._events.append(entry)
        return True
    def events(self):
        with self._lock:return [dict(event) for event in self._events]
    def snapshot(self,tools=None):
        # Slow hardware query is explicitly invoked by the UI's worker only.
        # Lock never held across CIM, so job-stage event recording remains fast.
        try:status,gpus=self._gpu_query()
        except Exception:status,gpus="error",[]
        with self._lock:events=[dict(event) for event in self._events]
        return safe_snapshot({"gpu_status":status,"gpus":gpus,"tools":tools,"events":events})
    @staticmethod
    def export(path,snapshot):
        """Call only after explicit Save selection. Refuse existing files."""
        output=Path(path)
        data=format_snapshot(snapshot)+"\n"
        with output.open("x",encoding="utf-8",newline="\n") as handle:
            handle.write(data)
        return output
    format_snapshot=staticmethod(format_snapshot)