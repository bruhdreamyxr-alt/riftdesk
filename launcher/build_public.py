"""Build the small public first-party launcher; no bundled third-party dependency payload."""
from pathlib import Path
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED
if __package__:
    from .build_standalone import APP, assembly_info, digest, HERE, ROOT
    from .stage_release import inventory
else:
    from build_standalone import APP, assembly_info, digest, HERE, ROOT
    from stage_release import inventory

MAX_PUBLIC=32*1024*1024
HELPERS=("bin/vulkan426/rift-vulkan.exe", "bin/vulkan426/rift-anti-warp.dll", "bin/vulkan426/rift-anti-warp-timed.dll")
NATIVE_MANIFEST_SHA="0b164cbfc5819fd455db9e3179d212d4e48a56894bd887740b96ec219c176cd1"

def audited_native_files(native_helpers,native_notices):
    root=Path(native_notices);bin_folder=Path(native_helpers)
    manifest=root/"manifest.json"
    if not manifest.is_file() or manifest.is_symlink() or digest(manifest)!=NATIVE_MANIFEST_SHA:
        raise ValueError("Native source/notice manifest does not match the audited 1.0.0 staging set")
    entries=json.loads(manifest.read_text(encoding="utf8"));result={};helpers={}
    for name,row in entries.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)*",name) or any(p in {".",".."} for p in name.split("/")):
            raise ValueError("Invalid audited native manifest path")
        if name.startswith("bin/"):
            target="bin/vulkan426/"+Path(name).name
            if target not in HELPERS:raise ValueError("Unexpected executable in native manifest")
            path=bin_folder/Path(name).name;helpers[target]=row
        else:
            if not (name.startswith(("licenses/","source/")) or name in {"PROVENANCE.md","PE-IMPORTS.txt"}):raise ValueError("Unexpected native notice entry")
            if Path(name).suffix.lower() in {".dll",".exe",".pyd",".bin",".param"}:raise ValueError("Unexpected binary/model in native notices")
            target="native-release/"+name;path=root/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size!=row["bytes"] or digest(path)!=row["sha256"]:
            raise ValueError("Audited native file changed: "+name)
        result[target]=path
    if set(helpers)!=set(HELPERS):raise ValueError("Incomplete audited native helper set")
    result["native-release/manifest.json"]=manifest
    return result,helpers


def collect_public(stage, *, native_helpers=None, native_notices=None):
    files={name:ROOT/name for name in APP}
    for image in ("docs/workspace-1.0.png","docs/provider-setup-1.0.png"):
        if (ROOT/image).is_file():files[image]=ROOT/image
    helpers={}
    if bool(native_helpers)!=bool(native_notices):raise ValueError("Optional native helpers require exact corresponding notices")
    if native_helpers:
        audited,helpers=audited_native_files(native_helpers,native_notices)
        files.update(audited)
    for name,path in files.items():
        if path.is_symlink() or not path.is_file():raise ValueError("Expected regular first-party file: "+name)
        if name.endswith((".exe",".dll")) and name not in HELPERS:raise ValueError("Unexpected executable in public payload")
    version=files["VERSION"].read_text(encoding="ascii").strip(); assembly_info(version)
    marker=Path(stage)/"public_setup.json"
    marker.write_text(json.dumps({"schema":1,"version":version,"helpers":helpers}),encoding="ascii")
    files["public_setup.json"]=marker
    if sum(p.stat().st_size for p in files.values())>MAX_PUBLIC:raise ValueError("Public payload is too large")
    return files

def build(exe, *, native_helpers=None,native_notices=None):
    if sys.platform!="win32":raise SystemExit("Build the public launcher on Windows x64")
    exe=Path(exe);exe.parent.mkdir(parents=True,exist_ok=True)
    compiler=Path(os.environ["SystemRoot"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(dir=exe.parent) as td:
        stage=Path(td);files=collect_public(stage,native_helpers=native_helpers,native_notices=native_notices)
        rows=[];total=0
        for name,path in sorted(files.items()):
            size=path.stat().st_size;total+=size;rows.append(f"{digest(path)}\t{size}\t{name}")
        table=stage/"Files.txt";table.write_text(str(total)+"\n"+"\n".join(rows)+"\n",encoding="utf8")
        meta=stage/"AssemblyInfo.cs";meta.write_text(assembly_info(files["VERSION"].read_text().strip()),encoding="ascii")
        draft=stage/"RiftDesk-Setup.exe"
        subprocess.run([str(compiler),"/nologo","/target:winexe","/platform:x64","/optimize+","/define:PUBLIC_SETUP","/utf8output",
            "/r:System.IO.Compression.dll","/r:System.Windows.Forms.dll","/r:System.Drawing.dll",f"/win32icon:{HERE/'RiftDesk.ico'}",
            f"/resource:{HERE/'RiftDesk.png'},Logo",f"/resource:{table},Files",f"/out:{draft}",str(HERE/"Standalone.cs"),str(HERE/"PublicRuntime.cs"),str(meta)],check=True)
        with ZipFile(draft,"a",compression=ZIP_DEFLATED,compresslevel=4) as archive:
            for name,path in sorted(files.items()):archive.write(path,name)
        with ZipFile(draft) as archive:
            if set(archive.namelist())!=set(files) or archive.testzip() is not None:raise ValueError("Public inventory invalid")
        if exe.exists():raise FileExistsError("Choose a new release output filename")
        draft.replace(exe);shutil.copyfile(table,exe.with_suffix(".files.txt"))
        print(f"Public launcher {exe.stat().st_size:,} bytes; SHA-256 {digest(exe)}")

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("exe",type=Path)
    p.add_argument("--native-helpers",type=Path,help="Audit-approved helper directory only")
    p.add_argument("--native-notices",type=Path,help="Audit-approved source/notice root")
    a=p.parse_args();build(a.exe.resolve(),native_helpers=a.native_helpers,native_notices=a.native_notices)
