"""Opt-in, complete RiftDesk.exe updates for installed and portable copies."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from updates import _asset, _check_cancel, _object, _safe, _version, app_version


REPO = "repos/bruhdreamyxr-alt/riftdesk"
LATEST = REPO + "/releases/latest"
MAX_METADATA = 1024 * 1024
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOCK_TIMEOUT = 10
RELEASE_PAGE = "https://github.com/bruhdreamyxr-alt/riftdesk/releases"

def _private_dev_enabled():
    # Public launcher clears RIFTDESK_TEST_BUILD. Private authenticated access
    # and legacy executable replacement need an explicit opt-in as well.
    return (os.environ.get("RIFTDESK_TEST_BUILD") == "1"
            and os.environ.get("RIFTDESK_PRIVATE_UPDATES") == "1")

def _require_private_dev():
    if not _private_dev_enabled():
        raise ValueError("Unsigned updates are manual-only. Open the official release page to review and download.")


class UpdateLocked(RuntimeError):
    """Windows still has one of the update files open."""


def _retry_locked(operation, recheck=None):
    # Windows reports a destination held open for reading as ACCESS_DENIED,
    # while the same lock on the staged EXE gives SHARING_VIOLATION.
    deadline = None
    delay = .15
    while True:
        try:
            if deadline is not None and recheck is not None:
                recheck()
            return operation()
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33, 1224):
                raise
            now = time.monotonic()
            if deadline is None:
                deadline = now + LOCK_TIMEOUT
            remaining = deadline - now
            if remaining <= 0:
                raise UpdateLocked(
                    "Windows couldn't access the RiftDesk files. Close other copies of RiftDesk "
                    "and check that you can write to the app folder."
                ) from exc
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 1.)


@dataclass(frozen=True)
class Release:
    current: str
    version: str
    size: int
    asset_id: int
    digest: str
    private: bool = False
    manual_only: bool = True
    tag: str | None = None

    @property
    def release_url(self):
        # Never trust a release's HTML URL or asset browser URL.
        _version(self.version)
        tag = self.tag if self.tag in (self.version, "v" + self.version) else "v" + self.version
        return RELEASE_PAGE + "/tag/" + tag


@dataclass(frozen=True)
class Plan:
    target: Path
    stage: Path
    release: Release
    previous_hash: str

    def discard(self):
        _retry_locked(lambda: self.stage.unlink(missing_ok=True))


class _ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in ("api.github.com", "release-assets.githubusercontent.com"):
            raise ValueError("Unexpected GitHub redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _public(endpoint, accept):
    request = Request("https://api.github.com/" + endpoint, headers={
        "User-Agent": "RiftDesk-updater", "Accept": accept,
    })
    return build_opener(_ReleaseRedirect).open(request, timeout=30)


def _gh(endpoint, accept):
    _require_private_dev()
    # The bundled launcher intentionally restricts PATH to bin and System32.
    # Check the standard CLI locations explicitly. Never ask for or store tokens.
    paths = [Path(os.environ[key]) / "GitHub CLI" / "gh.exe"
             for key in ("ProgramFiles", "ProgramW6432") if os.environ.get(key)]
    if "LOCALAPPDATA" in os.environ:
        paths.append(Path(os.environ["LOCALAPPDATA"]) / "Programs/GitHub CLI/gh.exe")
    exe = next((str(p) for p in paths if p.is_file()), None)
    if not exe:
        raise ValueError("The release is private or unavailable. Install GitHub CLI and sign in with gh auth login.")
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST", "GH_DEBUG", "GH_CONFIG_DIR"):
        env.pop(key, None)
    return dict(args=[exe, "api", "--hostname", "github.com", "--method", "GET",
                      "--header", "Accept: " + accept, endpoint],
                env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=HIDDEN)


def _metadata():
    try:
        with _public(LATEST, "application/vnd.github+json") as source:
            raw = source.read(MAX_METADATA + 1)
        private = False
    except HTTPError as exc:
        exc.close()
        if not _private_dev_enabled():
            if exc.code == 404:
                return None, False
            raise ValueError("Public GitHub release information is unavailable. Try again later.") from None
        if exc.code not in (401, 403, 404, 429):
            raise ValueError("GitHub could not provide release information. Try again later.") from None
        result = subprocess.run(**_gh(LATEST, "application/vnd.github+json"), timeout=35, stdout=subprocess.PIPE)
        if result.returncode:
            raise ValueError("Could not access this release. Verify gh auth status and access to the private repository.")
        raw, private = result.stdout, True
    except (URLError, TimeoutError):
        raise ValueError("Cannot reach GitHub. Check your connection or try again later.") from None
    if len(raw) > MAX_METADATA:
        raise ValueError("GitHub release metadata exceeded the allowed size.")
    return _object(raw), private


def check_for_update(root, *, asset_name="RiftDesk.exe"):
    current = app_version(root)
    data, private = _metadata()
    if data is None:return None
    if data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("RiftDesk requires a published stable release.")
    tag = data.get("tag_name")
    version = tag.removeprefix("v") if isinstance(tag, str) else ""
    if _version(version) <= _version(current):
        return None
    assets = data.get("assets")
    if not isinstance(assets, list) or sum(isinstance(a, dict) and a.get("name") == asset_name for a in assets) != 1:
        raise ValueError("A compatible automatic update asset is not published. Open the official release page for setup instructions.")
    asset = _asset(assets, asset_name, 2**31 - 1)
    if not asset.digest:
        raise ValueError("GitHub did not provide the required SHA-256 digest.")
    return Release(current, version, asset.size, asset.id, asset.digest, private, not _private_dev_enabled(), tag)


def _download(release, output, report, cancelled):
    _require_private_dev()
    if release.manual_only:raise ValueError("This unsigned release is manual-only.")
    endpoint = f"{REPO}/releases/assets/{release.asset_id}"
    accept = "application/octet-stream"
    deadline = time.monotonic() + 3600

    def progress():
        _check_cancel(cancelled)
        if time.monotonic() > deadline:
            raise TimeoutError("The update download timed out.")
        size = os.fstat(output.fileno()).st_size
        if size > release.size:
            raise ValueError("GitHub sent more data than expected.")
        report(size, release.size)

    if release.private:
        with subprocess.Popen(**_gh(endpoint, accept), stdout=output) as child:
            try:
                while child.poll() is None:
                    progress()
                    time.sleep(.2)
                if child.returncode:
                    raise ValueError("GitHub could not download the private release. Check your sign-in.")
            finally:
                if child.poll() is None:
                    child.kill()
    else:
        with _public(endpoint, accept) as source:
            while chunk := source.read(1024 * 1024):
                output.write(chunk)
                progress()
    output.flush()
    os.fsync(output.fileno())
    progress()


def _digest(path):
    with _safe(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verify(path, release):
    if _safe(path).stat().st_size != release.size or _digest(path) != release.digest:
        raise ValueError("The downloaded EXE did not match GitHub's SHA-256 digest or size.")
    with ZipFile(path) as package:
        if package.getinfo("VERSION").file_size > 64 or package.read("VERSION").decode("ascii").strip() != release.version:
            raise ValueError("The EXE version does not match the published release.")


def _launcher():
    raw = os.environ.get("RIFTDESK_PORTABLE_EXE", "")
    if not raw or not Path(raw).is_absolute() or Path(raw).suffix.lower() != ".exe" or not Path(raw).is_file():
        raise ValueError("Reopen the app from RiftDesk.exe to update it.")
    return _safe(Path(raw))


def stage_update(root, release, report, cancelled):
    _require_private_dev()
    if release.manual_only:raise ValueError("This unsigned release is manual-only.")
    _check_cancel(cancelled)
    target = _launcher()
    if app_version(root) != release.current or _version(release.version) <= _version(release.current):
        raise ValueError("The update offer has expired. Check again.")
    if shutil.disk_usage(target.parent).free < release.size:
        raise ValueError("Free up space for the full RiftDesk.exe download.")
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".rift-update-", suffix=".exe",
                                     delete=False, buffering=0) as out:
        staged = Path(out.name)
        try:
            _download(release, out, report, cancelled)
        except BaseException:
            out.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        _verify(staged, release)
        _check_cancel(cancelled)
        return Plan(target, staged, release, _digest(target))
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def _validate_paths(plan):
    if (plan.target != _launcher() or _safe(plan.stage) == plan.target or plan.stage.parent != plan.target.parent or
            not plan.stage.name.startswith(".rift-update-") or plan.stage.suffix != ".exe"):
        raise ValueError("The staged file is outside this RiftDesk installation.")


def _validate(plan):
    _validate_paths(plan)
    _verify(plan.stage, plan.release)
    if _digest(plan.target) != plan.previous_hash:
        raise ValueError("The installed app has changed. Check for updates again.")


def schedule_install(plan):
    """Private test only: never execute an unsigned public update."""
    _require_private_dev()
    if plan.release.manual_only:raise ValueError("This unsigned release is manual-only.")
    try:
        def preflight():
            _validate(plan)
            return subprocess.run([str(plan.stage), "--smoke-ui"], stdin=subprocess.DEVNULL,
                                  timeout=480, creationflags=HIDDEN)
        probe = _retry_locked(preflight)
        if probe.returncode:
            raise ValueError("The new app failed its startup test. Your existing copy is unchanged.")
        payload = json.dumps([os.getpid(), str(plan.stage), vars(plan.release), plan.previous_hash]).encode()
        with tempfile.TemporaryFile() as handoff:
            handoff.write(payload)
            handoff.seek(0)
            subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--apply"],
                             stdin=handoff, creationflags=HIDDEN)
    except BaseException:
        plan.discard()
        raise


def _prepare_backup(plan, backup):
    _validate(plan)
    try:
        os.link(plan.target, backup)
    except OSError:
        dest = backup.open("xb")
        try:
            with dest, plan.target.open("rb") as source:
                shutil.copyfileobj(source, dest, length=1024 * 1024)
        except BaseException:
            backup.unlink(missing_ok=True)
            raise


def _replace(plan, retry=None):
    _require_private_dev()
    if plan.release.manual_only:raise ValueError("This unsigned release is manual-only.")
    backup = plan.stage.with_suffix(".backup")
    while True:
        try:
            _retry_locked(lambda: _prepare_backup(plan, backup))
            try:
                # Keep a single backup, but verify both files again after any wait.
                _retry_locked(lambda: os.replace(plan.stage, plan.target), lambda: _validate(plan))
            except BaseException:
                _retry_locked(lambda: backup.unlink(missing_ok=True))
                raise
            break
        except UpdateLocked:
            if retry is None:
                raise
            if not retry(plan.target):
                _validate_paths(plan)
                plan.discard()
                return
    try:
        # --post-update refreshes the Windows registration if installed, skips
        # setup if portable, and reports early runtime startup failures.
        child = _retry_locked(lambda: subprocess.run(
            [str(plan.target), "--post-update"], creationflags=HIDDEN, timeout=480),
            lambda: _verify(plan.target, plan.release))
        if child.returncode:
            raise RuntimeError("The updated app could not start.")
    except Exception:
        def restore():
            if _digest(backup) != plan.previous_hash:
                raise RuntimeError("The backup changed. Reinstall RiftDesk from the official release.")
            os.replace(backup, plan.target)
        try:
            _retry_locked(restore)
        except (UpdateLocked, OSError) as exc:
            raise RuntimeError(
                "The update couldn't start and Windows blocked recovery. Close RiftDesk and reinstall "
                f"from the official release. The previous copy is saved here.\n\n{backup}"
            ) from exc
        def relaunch():
            if _digest(plan.target) != plan.previous_hash:
                raise RuntimeError("The restored app changed. Reinstall RiftDesk from the official release.")
            return subprocess.Popen([str(plan.target), "--post-update"], creationflags=HIDDEN)
        _retry_locked(relaunch)
        raise RuntimeError("The update did not start. RiftDesk restored the previous version.") from None
    try:
        _retry_locked(lambda: backup.unlink(missing_ok=True))
    except (UpdateLocked, OSError) as exc:
        raise RuntimeError(f"RiftDesk updated successfully. Windows couldn't remove this backup. "
                           f"You can delete it later.\n\n{backup}") from exc


def _retry_prompt(target):
    import ctypes
    message = (
        "Windows is blocking the update. Your current copy is unchanged.\n\n"
        "Close other copies of RiftDesk, wait for any file scans to finish, then choose Retry. "
        "Check that you can write to the folder below. Cancel discards the download.\n\n"
        f"{target.parent}"
    )
    return ctypes.windll.user32.MessageBoxW(None, message, "RiftDesk update", 0x35) == 4  # IDRETRY


def _apply():
    _require_private_dev()
    import ctypes
    from ctypes import wintypes
    # pythonw has no sys.stdin. Read the inherited handoff handle directly.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel.GetStdHandle(-10))
    buffer = ctypes.create_string_buffer(16384)
    size = wintypes.DWORD()
    if not kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(size), None):
        raise RuntimeError("The verified update handoff was unavailable.")
    pid, staged, release, previous = json.loads(buffer.raw[:size.value])
    plan = Plan(_launcher(), Path(staged), Release(**release), previous)
    kernel.OpenProcess.restype = wintypes.HANDLE
    process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
    if process:
        try:
            if kernel.WaitForSingleObject(wintypes.HANDLE(process), 120000) != 0:
                raise TimeoutError("RiftDesk is still open. Close all windows before updating.")
        finally:
            kernel.CloseHandle(wintypes.HANDLE(process))
    _replace(plan, _retry_prompt)


if __name__ == "__main__" and sys.argv[1:] == ["--apply"]:
    import ctypes
    try:
        _apply()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), "RiftDesk update", 0x10)
        sys.exit(1)
