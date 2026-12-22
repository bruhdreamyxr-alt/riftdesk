"""Opt-in private GitHub release updater for RiftDesk. Never stores credentials.

Release updates are source-only. The separately distributed stable Windows
launcher EXE, GPU tools, models and local settings are preserved.
"""
from __future__ import annotations

import argparse
from contextlib import suppress
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Callable
from zipfile import BadZipFile, ZipFile

ZIP_NAME = "RiftDesk-Windows.zip"
MANIFEST_NAME = "RiftDesk-Windows.manifest.json"
MAX_ZIP = 32 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_MANIFEST = 64 * 1024
CORE = frozenset((
    "VERSION", "RiftDesk.pyw", "Start RiftDesk.cmd", "app.py", "desktop.py", "studio.py",
    "installed_updates.py", "notifications.py", "nvidia_rife.py", "vulkan_profile.py", "vulkan_stream.py", "vs_stream.py",
    "engine.py", "latest.py", "pipeline.py", "rife_dependency.py", "updates.py",
    "diagnostics.py", "recovery.py", "storage_guard.py", "provider_workflow.py", "signed_updates.py", "release-signing-public.json", "anti_warp.py", "live_preview.py", "presence.py", "discord_presence.json",
))
APP_FILES = CORE | {"README.md", "START-HERE.md", "CUDA-SETUP.md", "index.html",
                    "Samples/RiftDesk Demo 12fps.mp4", "RELEASE-NOTES-1.0.0.md", "RELEASE-NOTES-1.0.1.md", "RELEASE-NOTES-1.0.2.md", "RELEASE-NOTES-1.0.3.md", "RELEASE-NOTES-1.0.4.md", "THIRD-PARTY-NOTICES.md"}
PIN = "updates.json"
DIRS = frozenset(("Samples", "bin", "bin/vulkan426", "models"))
ROOTS = ("RiftDesk/", "RiftDesk-Desktop/", "RiftDesk-Windows/")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")


def _version(value):
    m = VERSION.fullmatch(value) if isinstance(value, str) else None
    if not m:
        raise ValueError("Expected a stable three-part app version such as 0.3.0.")
    return tuple(map(int, m.groups()))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(path: Path, limit: int) -> bytes:
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("An update file exceeded its allowed size.")
    return data


def _object(data: bytes) -> dict:
    try:
        value = json.loads(data)
    except (UnicodeError, json.JSONDecodeError):
        value = None
    if not isinstance(value, dict):
        raise ValueError("The update did not contain valid JSON.")
    return value


def _reparse(path: Path) -> bool:
    try:
        s = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(s.st_mode) or bool(
        getattr(s, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _safe(path: Path) -> Path:
    p = Path(os.path.abspath(path))
    if os.name == "nt" and (p.drive.startswith("\\\\") or ":" in str(p)[2:]):
        raise ValueError("Run RiftDesk from a local folder, not a network or device path.")
    if any(_reparse(part) for part in (p, *p.parents)):
        raise ValueError("Run RiftDesk from a normal local folder, not a link or junction.")
    return p


def app_version(root: Path) -> str:
    try:
        path = _safe(Path(root) / "VERSION")
        value = _read(path, 64).decode("ascii").strip()
    except (OSError, UnicodeError):
        raise ValueError("This RiftDesk copy has no managed version. Extract the latest release first.") from None
    _version(value)
    return value


def _pin(root: Path) -> tuple[str, str]:
    try:
        d = _object(_read(_safe(root / PIN), 4096))
    except FileNotFoundError:
        raise ValueError("No private update repository has been configured for this copy.") from None
    owner, repo = d.get("owner"), d.get("repo")
    if not isinstance(owner, str) or not OWNER.fullmatch(owner) or not isinstance(repo, str) or not NAME.fullmatch(repo):
        raise ValueError("The pinned GitHub repository configuration is invalid.")
    if set(d) != {"owner", "repo"}:
        raise ValueError("The update repository configuration has unexpected fields.")
    return owner, repo


def _private_dev_enabled():
    return (os.environ.get("RIFTDESK_TEST_BUILD") == "1"
            and os.environ.get("RIFTDESK_PRIVATE_UPDATES") == "1")

def _require_private_dev():
    if not _private_dev_enabled():
        raise ValueError("Unsigned updates are manual-only. Open the official release page.")

def _gh_cmd():
    _require_private_dev()
    raw = shutil.which("gh.exe" if os.name == "nt" else "gh")
    if not raw:
        raise ValueError("GitHub CLI is missing. Install it and sign in using gh auth login in a terminal.")
    env = dict(os.environ)
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_DEBUG", "GH_HOST", "GH_CONFIG_DIR"):
        env.pop(key, None)
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1",
               GH_NO_EXTENSION_UPDATE_NOTIFIER="1", NO_COLOR="1")
    return [str(Path(raw).absolute()), "api", "--hostname", "github.com", "--method", "GET"], env


def _gh_json(endpoint: str, limit=MAX_MANIFEST) -> dict:
    cmd, env = _gh_cmd()
    try:
        r = subprocess.run([*cmd, endpoint], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=env, timeout=25,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub did not respond. Check your connection and sign-in.") from None
    if r.returncode:
        raise ValueError("GitHub refused access. Run gh auth status and check access to the private repository.")
    if len(r.stdout) > limit:
        raise ValueError("The GitHub update response was too large.")
    return _object(r.stdout)


@dataclass(frozen=True)
class Asset:
    id: int
    size: int
    digest: str | None


@dataclass(frozen=True)
class Update:
    current: str
    version: str
    owner: str
    repo: str
    zip: Asset
    manifest: Asset

    @property
    def size(self):
        return self.zip.size + self.manifest.size


@dataclass(frozen=True)
class UpdatePlan:
    root: Path
    stage: Path
    current: str
    version: str


def _asset(items: list, name: str, limit: int) -> Asset:
    matches = [i for i in items if isinstance(i, dict) and i.get("name") == name]
    if len(matches) != 1:
        raise ValueError("The release is missing the required ZIP or manifest.")
    a = matches[0]
    ident, size, digest = a.get("id"), a.get("size"), a.get("digest")
    if type(ident) is not int or ident < 1 or type(size) is not int or not 0 < size <= limit or a.get("state") != "uploaded":
        raise ValueError("A release asset has unexpected metadata.")
    if digest is not None:
        if not isinstance(digest, str) or not digest.startswith("sha256:") or not SHA.fullmatch(digest[7:]):
            raise ValueError("A release asset has an invalid GitHub digest.")
        digest = digest[7:]
    return Asset(ident, size, digest)


def check_for_update(root: Path) -> Update | None:
    """Public checks are always anonymous, fixed-repo and manual-only."""
    if not _private_dev_enabled():
        from installed_updates import check_for_update as public_check
        return public_check(root)
    root = _safe(Path(root))
    owner, repo = _pin(root)
    current = app_version(root)
    endpoint = f"repos/{owner}/{repo}"
    info = _gh_json(endpoint)
    if str(info.get("full_name", "")).casefold() != f"{owner}/{repo}".casefold() or info.get("private") is not True:
        raise ValueError("The configured repository did not match the expected private GitHub repository.")
    # A repo with no release yet produces 404 from /releases/latest; a pinned
    # inaccessible repo rejects the metadata request above instead.
    latest = _latest_release(endpoint)
    if latest is None:
        return None
    if latest.get("draft") is not False or latest.get("prerelease") is not False:
        raise ValueError("RiftDesk only installs published stable releases.")
    tag = latest.get("tag_name")
    v = tag[1:] if isinstance(tag, str) and tag.startswith("v") else tag
    if _version(v) <= _version(current):
        return None
    a = latest.get("assets")
    if not isinstance(a, list):
        raise ValueError("GitHub did not list any update assets.")
    return Update(current, v, owner, repo, _asset(a, ZIP_NAME, MAX_ZIP), _asset(a, MANIFEST_NAME, MAX_MANIFEST))


def _latest_release(endpoint: str) -> dict | None:
    # --include makes a public 404 distinguishable from a lost login, without
    # showing any raw gh diagnostics or response headers to the app.
    cmd, env = _gh_cmd()
    try:
        r = subprocess.run([*cmd, "--include", endpoint + "/releases/latest"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=env, timeout=25,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub did not respond while checking for a RiftDesk release.") from None
    if len(r.stdout) > 1024 * 1024:
        raise ValueError("The GitHub release metadata was too large.")
    normalized = r.stdout.replace(b"\r\n", b"\n")
    header, sep, body = normalized.partition(b"\n\n")
    status = re.match(rb"HTTP/\S+ (\d{3})", header)
    if status and status[1] == b"404":
        return None
    if r.returncode or not sep or not status or status[1] != b"200":
        raise ValueError("Could not read the private GitHub release. Check GitHub CLI access.")
    return _object(body)


def _check_cancel(cancelled):
    if cancelled():
        raise InterruptedError("Update download cancelled.")


def _download(update: Update, asset: Asset, filename: Path, offset: int,
              report: Callable[[int, int], None], cancelled: Callable[[], bool]):
    _check_cancel(cancelled)
    cmd, env = _gh_cmd()
    endpoint = f"repos/{update.owner}/{update.repo}/releases/assets/{asset.id}"
    child = None
    started = time.monotonic()
    try:
        with filename.open("xb") as stream:
            child = subprocess.Popen([*cmd, "--header", "Accept: application/octet-stream", endpoint],
                                     stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.DEVNULL, env=env,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            while child.poll() is None:
                _check_cancel(cancelled)
                size = filename.stat().st_size
                if size > asset.size:
                    raise ValueError("GitHub sent a larger update asset than expected.")
                if time.monotonic() - started > 120:
                    raise ValueError("GitHub did not send the update in time.")
                report(offset + size, update.size)
                time.sleep(.15)
            if child.returncode or filename.stat().st_size != asset.size:
                raise ValueError("Could not download the complete private GitHub update asset.")
    except InterruptedError:
        raise
    except OSError:
        raise ValueError("Could not save the private GitHub update asset.") from None
    finally:
        if child is not None and child.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                child.kill()
                child.wait(timeout=5)
    if asset.digest and _sha(_read(filename, asset.size)) != asset.digest:
        raise ValueError("The downloaded asset did not match its GitHub SHA-256 digest.")
    report(offset + asset.size, update.size)


def _zip_files(raw: bytes) -> dict[str, bytes]:
    """Never extract paths from an untrusted archive. Use an exact allowlist."""
    from io import BytesIO
    entries = {}
    normalized = set()
    total = 0
    mode = None
    try:
        with ZipFile(BytesIO(raw)) as z:
            if len(z.infolist()) > 36:
                raise ValueError("The release ZIP contains too many entries.")
            for f in z.infolist():
                full = f.filename
                prefix = next((x for x in ROOTS if full.startswith(x)), "")
                rel = full[len(prefix):]
                if "\\" in full or f.flag_bits & 1 or stat.S_ISLNK(f.external_attr >> 16):
                    raise ValueError("The release ZIP has an unsafe member.")
                ft = stat.S_IFMT(f.external_attr >> 16)
                if ft not in (0, stat.S_IFDIR if f.is_dir() else stat.S_IFREG):
                    raise ValueError("The release ZIP contains an unexpected file type.")
                k = rel.rstrip("/").casefold()
                if k in normalized or (mode is not None and mode != prefix):
                    raise ValueError("The release ZIP contains duplicate or mixed-root paths.")
                normalized.add(k)
                mode = prefix
                if f.is_dir():
                    if rel.rstrip("/") not in DIRS | {""}:
                        raise ValueError("The release ZIP contains a directory RiftDesk does not update.")
                    continue
                if rel not in APP_FILES | {PIN} or f.file_size > MAX_FILE:
                    raise ValueError("The release ZIP contains a file RiftDesk does not update.")
                total += f.file_size
                if total > MAX_ZIP:
                    raise ValueError("The unpacked app update was too large.")
                with z.open(f) as member:
                    payload = member.read(f.file_size + 1)
                if len(payload) != f.file_size:
                    raise ValueError("A release ZIP member was incomplete.")
                entries[rel] = payload
    except (BadZipFile, RuntimeError, NotImplementedError, OSError) as exc:
        raise ValueError("Could not read a valid RiftDesk release ZIP.") from None
    if not CORE <= entries.keys():
        raise ValueError("The ZIP is missing required RiftDesk app files.")
    return entries


def _manifest(raw: bytes, version: str) -> tuple[dict, dict[str, bytes]]:
    _version(version)
    files = _zip_files(raw)
    if files["VERSION"] not in {version.encode("ascii"), (version + "\n").encode("ascii"),
                                (version + "\r\n").encode("ascii")}:
        raise ValueError("The release version and the ZIP's VERSION file don't match.")
    return {"schema": 1, "version": version, "asset": ZIP_NAME,
            "zip_sha256": _sha(raw), "files": {name: _sha(data) for name, data in sorted(files.items())}}, files


def make_manifest(zip_path: Path, version: str, output: Path):
    """Publisher entry point: validate the ZIP and write its release manifest."""
    manifest, _ = _manifest(_read(zip_path, MAX_ZIP), version)
    with output.open("x", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(manifest, indent=2) + "\n")


def _stage_temp(root: Path) -> Path:
    return Path(tempfile.mkdtemp(prefix=".riftdesk-update-", dir=root))


def stage_update(root: Path, update: Update, progress=None, cancelled=None) -> UpdatePlan:
    """Private developer workflow; public unsigned updates cannot stage."""
    _require_private_dev()
    root = _safe(Path(root))
    if _pin(root) != (update.owner, update.repo) or app_version(root) != update.current:
        raise ValueError("The installed version or repo pin changed. Check for updates again.")
    if _version(update.version) <= _version(update.current):
        raise ValueError("RiftDesk won't apply a duplicate or older version.")
    report = progress or (lambda _n, _total: None)
    stop = cancelled or (lambda: False)
    dest = _stage_temp(root)
    success = False
    try:
        try:
            manifest_path, zip_path = dest / MANIFEST_NAME, dest / ZIP_NAME
            _download(update, update.manifest, manifest_path, 0, report, stop)
            claimed = _object(_read(manifest_path, MAX_MANIFEST))
            _download(update, update.zip, zip_path, update.manifest.size, report, stop)
            computed, files = _manifest(_read(zip_path, MAX_ZIP), update.version)
            if claimed != computed:
                raise ValueError("The downloaded ZIP did not match its release SHA-256 manifest.")
            if PIN in files:
                d = _object(files[PIN])
                if d != {"owner": update.owner, "repo": update.repo}:
                    raise ValueError("The release tried to change the pinned update repository.")
            _check_cancel(stop)
            (dest / "plan.json").write_text(json.dumps({
                "from": update.current, "to": update.version, "owner": update.owner, "repo": update.repo,
                "manifest_sha256": _sha(_read(manifest_path, MAX_MANIFEST)),
            }), encoding="utf-8")
            success = True
            return UpdatePlan(root, dest, update.current, update.version)
        except InterruptedError:
            raise
        except OSError:
            raise ValueError("RiftDesk couldn't write the verified update staging files.") from None
    finally:
        if not success:
            shutil.rmtree(dest, ignore_errors=True)


def discard_update(plan: UpdatePlan) -> None:
    """Discard only an unarmed app-owned stage; never touch the installed app."""
    root, stage = _safe(plan.root), _safe(plan.stage)
    if (stage.parent != root or not stage.name.startswith(".riftdesk-update-")
            or (stage / "helper.py").exists() or (stage / "waiting").exists()):
        raise ValueError("A running update helper may still be using this stage.")
    if stage.exists():
        shutil.rmtree(stage)


def update_status(root: Path) -> dict | None:
    """Read the most recent local helper result, if any."""
    try:
        result = _object(_read(_safe(Path(root) / ".rift-update-result.json"), 4096))
        if result.get("status") not in {"updated", "not updated"} or not isinstance(result.get("message"), str):
            return None
        return result
    except (OSError, ValueError):
        return None


def _log(root: Path, status: str, summary: str):
    with suppress(OSError, ValueError):
        target = _safe(root / ".rift-update-result.json")
        fd, temp = tempfile.mkstemp(prefix=".rift-result-", dir=root)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"status": status, "message": summary}) + "\n")
        os.replace(temp, target)


def _apply(root: Path, stage: Path):
    """Private developer workflow after the parent app process exited."""
    _require_private_dev()
    root, stage = _safe(root), _safe(stage)
    if stage.parent != root or not stage.name.startswith(".riftdesk-update-"):
        raise ValueError("The independent update stage was not in the application folder.")
    plan = _object(_read(stage / "plan.json", MAX_MANIFEST))
    current, new = app_version(root), plan.get("to")
    if current != plan.get("from") or _version(new) <= _version(current):
        raise ValueError("The installed version changed. No update was applied.")
    if _pin(root) != (plan.get("owner"), plan.get("repo")):
        raise ValueError("The repository pin changed. No update was applied.")
    m = _read(stage / MANIFEST_NAME, MAX_MANIFEST)
    actual, files = _manifest(_read(stage / ZIP_NAME, MAX_ZIP), new)
    if _sha(m) != plan.get("manifest_sha256") or _object(m) != actual:
        raise ValueError("The staged update changed after download. Nothing was installed.")
    files.pop(PIN, None)
    lock = root / ".rift-update.lock"
    new_dir, backups = stage / "new", stage / "backup"
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError("Another app update is already applying. Wait and try again.") from None
    completed = []
    try:
        new_dir.mkdir()
        backups.mkdir()
        order = sorted(files, key=lambda f: f == "VERSION")
        for file in order:
            p = _safe(root / file)
            if p.exists() and not p.is_file():
                raise ValueError("A local RiftDesk file was not a normal file. Nothing was installed.")
            if p.exists():
                pb = backups / file
                pb.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, pb)
            dest = new_dir / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as f:
                f.write(files[file])
                f.flush()
                os.fsync(f.fileno())
        for file in order:
            p = _safe(root / file)
            p.parent.mkdir(parents=True, exist_ok=True)
            os.replace(new_dir / file, p)
            completed.append(file)
        _log(root, "updated", f"RiftDesk updated to {new}.")
    except (OSError, ValueError):
        rollback_errors = []
        for file in reversed(completed):
            try:
                backup, original = backups / file, _safe(root / file)
                if backup.exists():
                    os.replace(backup, original)
                else:
                    original.unlink()
            except (OSError, ValueError):
                rollback_errors.append(file)
        if rollback_errors:
            raise ValueError(f"Update rollback was incomplete. Recover from the backup in {stage.name}.") from None
        raise ValueError("The app files could not be replaced. Existing files were restored.") from None
    finally:
        with suppress(OSError):
            lock.rmdir()


def _wait_parent(pid: int, stage: Path):
    if os.name != "nt":
        raise ValueError("RiftDesk self-updates are supported on Windows only.")
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes, k.OpenProcess.restype = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD), wintypes.HANDLE
    k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = (wintypes.HANDLE, wintypes.DWORD), wintypes.DWORD
    k.CloseHandle.argtypes, k.CloseHandle.restype = (wintypes.HANDLE,), wintypes.BOOL
    h = k.OpenProcess(0x00100000, False, pid)
    if not h:
        raise ValueError("Could not watch the running RiftDesk process. No files were updated.")
    try:
        (stage / "waiting").touch(exist_ok=False)
        if k.WaitForSingleObject(h, 15 * 60 * 1000) != 0:
            raise ValueError("RiftDesk did not close in time. No app files were updated.")
    finally:
        k.CloseHandle(h)


def schedule_install(plan: UpdatePlan) -> None:
    """Launch private developer helper after explicit opt-in."""
    _require_private_dev()
    if os.name != "nt":
        raise ValueError("RiftDesk self-updates are supported on Windows only.")
    source = _safe(Path(__file__))
    root, stage = _safe(plan.root), _safe(plan.stage)
    if stage.parent != root or source.parent != root or not stage.name.startswith(".riftdesk-update-"):
        raise ValueError("The staged update did not belong to this app folder.")
    helper = stage / "helper.py"
    try:
        with helper.open("xb") as f:
            f.write(_read(source, MAX_FILE))
        child = subprocess.Popen([sys.executable, "-I", "-B", str(helper), "_apply",
                                  "--app-dir", str(root), "--stage", str(stage), "--pid", str(os.getpid())],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        raise ValueError("Could not start the independent RiftDesk update helper.") from None
    until = time.monotonic() + 5
    while time.monotonic() < until:
        if (stage / "waiting").is_file() and child.poll() is None:
            return
        if child.poll() is not None:
            break
        time.sleep(.08)
    with suppress(OSError, subprocess.TimeoutExpired):
        child.kill()
        child.wait(timeout=3)
    raise ValueError("The update helper could not prepare safely. No files were replaced.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    m = sub.add_parser("manifest")
    m.add_argument("--zip", type=Path, required=True)
    m.add_argument("--version", required=True)
    m.add_argument("--output", type=Path, required=True)
    h = sub.add_parser("_apply", help=argparse.SUPPRESS)
    h.add_argument("--app-dir", type=Path, required=True)
    h.add_argument("--stage", type=Path, required=True)
    h.add_argument("--pid", type=int, required=True)
    a = parser.parse_args()
    if a.action == "manifest":
        try:
            make_manifest(a.zip, a.version, a.output)
        except (OSError, ValueError) as e:
            parser.error(str(e))
        print(f"Verified manifest saved: {a.output}")
        return 0
    if not _private_dev_enabled():
        return 1
    try:
        _wait_parent(a.pid, _safe(a.stage))
        _apply(a.app_dir, a.stage)
    except (OSError, ValueError) as e:
        _log(a.app_dir, "not updated", str(e))
        return 1
    shutil.rmtree(a.stage, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
