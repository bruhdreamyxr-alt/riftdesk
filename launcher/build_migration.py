"""Build the first-party legacy 0.8.5 migration bridge; embeds exact audited setup."""
import argparse, hashlib, json, os, subprocess, sys, tempfile
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
if __package__:
    from .build_standalone import HERE, ROOT, APP, assembly_info, digest
    from .build_public import HELPERS, NATIVE_MANIFEST_SHA, MAX_PUBLIC
else:
    from build_standalone import HERE, ROOT, APP, assembly_info, digest
    from build_public import HELPERS, NATIVE_MANIFEST_SHA, MAX_PUBLIC

def verify_setup(path, expected_sha):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=MAX_PUBLIC or digest(path)!=expected_sha.lower():
        raise ValueError("Official setup differs from the explicitly supplied SHA-256 or size limit")
    version=(ROOT/"VERSION").read_text(encoding="ascii").strip()
    with ZipFile(path) as z:
        names=z.namelist();n=set(names)
        if len(n)!=len(names) or z.read("VERSION").decode("ascii").strip()!=version:raise ValueError("Setup version or inventory mismatch")
        marker=json.loads(z.read("public_setup.json"))
        manifest=z.read("native-release/manifest.json")
        if marker.get("schema")!=1 or marker.get("version")!=version or set(marker.get("helpers",{}))!=set(HELPERS) or hashlib.sha256(manifest).hexdigest()!=NATIVE_MANIFEST_SHA:
            raise ValueError("Setup does not contain the audited public helper manifest")
        allowed=set(APP)|{"public_setup.json","native-release/manifest.json"}
        for image in ("docs/workspace-1.0.png","docs/provider-setup-1.0.png"):
            if (ROOT/image).is_file():allowed.add(image)
        for name in allowed-{"public_setup.json","native-release/manifest.json"}:
            if hashlib.sha256(z.read(name)).hexdigest()!=digest(ROOT/name):raise ValueError("Setup source differs: "+name)
        for name,row in json.loads(manifest).items():
            target="bin/vulkan426/"+Path(name).name if name.startswith("bin/") else "native-release/"+name
            allowed.add(target);content=z.read(target)
            if len(content)!=row["bytes"] or hashlib.sha256(content).hexdigest()!=row["sha256"]:raise ValueError("Setup audited file differs: "+name)
            if target in HELPERS and marker["helpers"].get(target)!=row:raise ValueError("Setup helper marker differs")
        if n!=allowed:raise ValueError("Unexpected setup package contents")
    return version

def build(setup, exe, sha, *, test_bridge=False):
    if sys.platform!="win32":raise SystemExit("Build on Windows x64")
    version=verify_setup(setup,sha);exe=Path(exe);exe.parent.mkdir(parents=True,exist_ok=True)
    if exe.exists():raise FileExistsError(exe)
    compiler=Path(os.environ["SystemRoot"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(dir=exe.parent) as td:
        stage=Path(td);draft=stage/"RiftDesk.exe";meta=stage/"AssemblyInfo.cs";meta.write_text(assembly_info(version),encoding="ascii")
        info=stage/"BridgeInfo.cs";info.write_text(f'internal static class BridgeInfo {{ public const string Version="{version}", SetupHash="{sha.lower()}"; public const long SetupSize={setup.stat().st_size}; }}',encoding="ascii")
        subprocess.run([str(compiler),"/nologo","/target:winexe","/platform:x64","/optimize+",*(["/define:BRIDGE_TEST"] if test_bridge else []),
            "/r:System.IO.Compression.dll","/r:System.Windows.Forms.dll",f"/win32icon:{HERE/'RiftDesk.ico'}",f"/resource:{setup},OfficialSetup",f"/out:{draft}",str(HERE/"MigrationBridge.cs"),str(info),str(meta)],check=True)
        with ZipFile(draft,"a",compression=ZIP_DEFLATED) as z:z.writestr("VERSION",version+"\n")
        with ZipFile(draft) as z:
            if z.namelist()!=["VERSION"] or z.testzip() is not None:raise ValueError("Unexpected bridge ZIP inventory")
        draft.replace(exe)
    print(f"Legacy migration bridge {exe.stat().st_size:,} bytes; SHA-256 {digest(exe)}")

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("setup",type=Path);p.add_argument("exe",type=Path);p.add_argument("--setup-sha",required=True)
    # Testing harness is built only through direct Python build(...,test_bridge=True), not the release CLI.
    a=p.parse_args();build(a.setup.resolve(),a.exe.resolve(),a.setup_sha)
