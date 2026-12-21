"""Build the Windows x64 one-file release, using only a curated dependency folder."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED
if __package__:
    from .stage_release import inventory
else:
    from stage_release import inventory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP = ("RiftDesk.pyw", "VERSION", "README.md", "START-HERE.md", "CUDA-SETUP.md",
       "app.py", "desktop.py", "studio.py", "launcher/RiftDesk.ico", "engine.py", "latest.py", "pipeline.py", "rife_dependency.py",
       "installed_updates.py", "anti_warp.py", "live_preview.py", "nvidia_rife.py", "vulkan_profile.py", "vulkan_stream.py", "vs_stream.py",
       "updates.py", "updates.json", "Samples/RiftDesk Demo 12fps.mp4")
GITHUB_MAX = 2**31


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def startup_sources():
    """Trace the desktop imports without opening a window or loading site packages."""
    probe = """import sys, json
sys.path.insert(0, sys.argv[1])
import desktop
print(json.dumps([m.__spec__.origin for m in tuple(sys.modules.values())
                  if getattr(m, '__spec__', None) and (m.__spec__.origin or '').endswith('.py')]))
"""
    result = subprocess.check_output([sys.executable, "-I", "-B", "-S", "-c", probe, str(ROOT)])
    return {Path(name) for name in json.loads(result)}


def write_stdlib(lib, scratch, startup):
    # zipimport cannot cache bytecode on disk. Build it once for the startup
    # modules only. Keep the source available to tracebacks and inspect.
    cache = scratch / "module.pyc"
    with ZipFile(scratch / "python314.zip", "w", compression=ZIP_DEFLATED) as archive:
        for folder in (lib, *(f for f in lib.iterdir() if f.is_dir() and f.name not in
                           {"__pycache__", "site-packages", "test", "idlelib", "ensurepip", "venv", "turtledemo"})):
            for path in sorted(folder.glob("*.py") if folder == lib else folder.rglob("*.py")):
                member = path.relative_to(lib).as_posix()
                archive.write(path, member)
                if path in startup:
                    # The launcher's SHA-256 inventory covers the entire archive.
                    py_compile.compile(str(path), cfile=str(cache), dfile=member, doraise=True,
                                       optimize=0, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
                    archive.write(cache, member + "c")


def collect(payload, scratch):
    files = {name: ROOT / name for name in APP}
    files["verify_bundle.py"] = HERE / "verify_bundle.py"
    for folder in ("bin", "models", "licenses", "Practical-RIFE"):
        for path in (payload / folder).rglob("*"):
            if path.is_file() and not {".git", "__pycache__"}.intersection(path.parts):
                if path.is_symlink() or path.suffix in {".log", ".pyc"} or path.name.startswith("."):
                    raise ValueError(f"Unexpected dependency: {path.name}")
                files[path.relative_to(payload).as_posix()] = path
    expected = inventory()
    if set(files).difference(APP, {"verify_bundle.py"}) != set(expected):
        raise ValueError("Staging must match the approved dependency inventory.")
    required = ("bin/vulkan426/rift-vulkan.exe", "bin/vulkan426/rift-anti-warp.dll",
                "bin/ffmpeg.exe", "bin/ffprobe.exe",
                "bin/vulkan426/rife-ncnn-vulkan.exe", "bin/dain/dain-ncnn-vulkan.exe",
                "bin/vapoursynth/vspipe.exe", "bin/vapoursynth/imwri.dll",
                "bin/vapoursynth/librife_windows_x86-64.dll", "Practical-RIFE/train_log/flownet.pkl")
    missing = sorted(set(required).difference(files))
    if missing:
        raise ValueError(f"Missing release dependencies: {missing}")
    variants = ("23", "24", "25", "25-lite", "25-heavy", "26-large")
    models = {f"models/rife-v4.{variant}/flownet.{ext}" for variant in variants for ext in ("bin", "param")}
    if {name for name in files if name.startswith("models/")} != models or not all(
            f"bin/vulkan426/rife-v4.26/flownet.{ext}" in files for ext in ("bin", "param")):
        raise ValueError("Expected RIFE 4.23 through 4.26 with six additional variants.")
    version = files["VERSION"].read_text().strip()
    config = scratch / "standalone.json"
    config.write_text(json.dumps(dict(version=version, vulkan_models=1 + len(variants))), encoding="ascii")
    files["standalone.json"] = config
    python = Path(sys.base_prefix)
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python314.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        files["runtime/" + name] = python / name
    for path in (python / "DLLs").glob("*"):
        if path.suffix.lower() in {".pyd", ".dll"}:
            files["runtime/DLLs/" + path.name] = path
    for sub in ("tcl8.6", "tk8.6", "tcl8"):
        for path in (python / "tcl" / sub).rglob("*"):
            if path.is_file() and "demos" not in path.parts:
                files["runtime/" + path.relative_to(python).as_posix()] = path
    write_stdlib(python / "Lib", scratch, startup_sources())
    (scratch / "python314._pth").write_text("python314.zip\nDLLs\n..\n", encoding="ascii")
    for name in ("python314.zip", "python314._pth"):
        files["runtime/" + name] = scratch / name
    return files


def build(payload, exe, *, private_test=False):
    if sys.version_info[:2] != (3, 14) or sys.maxsize < 2**32 or sys.platform != "win32":
        raise SystemExit("Build with Windows x64 CPython 3.14 and Tcl/Tk.")
    exe.parent.mkdir(parents=True, exist_ok=True)
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(dir=exe.parent) as stage:
        folder = Path(stage)
        files = collect(payload, folder)
        expected = inventory()
        rows = []
        total = 0
        for name, path in sorted(files.items()):
            size = path.stat().st_size
            total += size
            sha = digest(path)
            if name in expected and (sha, size) != expected[name]:
                raise ValueError("Unknown dependency: " + name)
            rows.append(f"{sha}\t{size}\t{name}")
        table = folder / "Files.txt"
        table.write_text(str(total) + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        draft = folder / "RiftDesk.exe"
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                        *(["/define:PRIVATE_TEST"] if private_test else []),
                        "/utf8output", "/r:System.IO.Compression.dll", "/r:System.Windows.Forms.dll",
                        "/r:System.Drawing.dll", f"/win32icon:{HERE / 'RiftDesk.ico'}",
                        f"/resource:{HERE / 'RiftDesk.png'},Logo",
                        f"/resource:{table},Files", f"/out:{draft}",
                        str(HERE / "Standalone.cs")], check=True)
        with ZipFile(draft, "a", compression=ZIP_DEFLATED, compresslevel=4) as archive:
            for name, path in sorted(files.items()):
                archive.write(path, name)
        if draft.stat().st_size >= GITHUB_MAX:
            raise ValueError("The EXE exceeds the GitHub per-file limit.")
        with ZipFile(draft) as package:
            if package.testzip() is not None:
                raise ValueError("Corrupt release archive.")
        draft.replace(exe)
        shutil.copyfile(table, exe.with_suffix(".files.txt"))
        print(f"{len(files)} files, {total:,} unpacked, {exe.stat().st_size:,} packaged. SHA-256 {digest(exe)}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("payload", type=Path)
    cli.add_argument("exe", type=Path)
    cli.add_argument("--private-test", action="store_true", help="Open as a clearly labeled portable test build")
    options = cli.parse_args()
    build(options.payload.resolve(), options.exe.resolve(), private_test=options.private_test)
