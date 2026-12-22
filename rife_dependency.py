"""Fetch only the verified RIFE 4.26 Windows members, not the 789 MiB ZIP."""
from __future__ import annotations

import argparse
import binascii
import ctypes
import re
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import shutil
from zipfile import ZipFile, BadZipFile
import struct
import tempfile
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

ASSET_URL = "https://github.com/TNTwise/rife-ncnn-vulkan/releases/download/20250112/windows.zip"
ASSET_BYTES = 826923873
ASSET_ETAG = '"0x8DD3354E12380C1"'
ASSET_HOSTS = frozenset(("github.com", "release-assets.githubusercontent.com"))
ZIP_PREFIX = "rife-ncnn-vulkan-refs/heads/master-windows/"
CD_OFFSET = 826897468
CD_BYTES = 26383
CD_ENTRIES = 182
# name, local header offset, compressed bytes, uncompressed bytes, CRC32.
MEMBERS = (
    ("LICENSE", 73, 641, 1093, 0x880853CA),
    ("rife-ncnn-vulkan.exe", 131128070, 2276570, 7242752, 0x13844075),
    ("rife-v4.26/flownet.bin", 736924056, 10578781, 11360684, 0x565A21E0),
    ("rife-v4.26/flownet.param", 747502932, 5249, 68277, 0xC409E7F5),
    ("vcomp140.dll", 826801058, 96325, 192104, 0xD37525F6),
)
# Git object IDs at the exact published tag; text checkout changes LF to CRLF.
MODEL_GIT_BLOBS = {
    "rife-v4.26/flownet.bin": "be329ea09809bd9fc6eb14f079e2fa18de97f801",
    "rife-v4.26/flownet.param": "a1248c145badfac089573ed226bb18f2a0f64b85",
}
MEMBER_SHA256 = {
    "LICENSE": "de18cbedb0c3b0d1eeb9ccac3988cdf69c21fa89039cd97dd8846cb68f661f81",
    "rife-ncnn-vulkan.exe": "ddee627a5342e6ac4456625921b8d5ff52c2b459102c1c220106623ae358725a",
    "rife-v4.26/flownet.bin": "94d58e30b75d7c7609cfa6f3bdad524deddd14f5f75e85c36d2f827ef5c64731",
    "rife-v4.26/flownet.param": "a08a2bbe1cff44baad19a3ba9cef2a7b5db47b02300386de2422e5fc9f8459f2",
    "vcomp140.dll": "036b9b3f7ece8dfd48aeccd77113721c5305043aaa9c64d1e72812252727aa7c",
}
# Merge adjacent model members into one regular byte range. The fixed tail cap
# accommodates the local headers and excludes all unrelated large model files.
GROUPS = ((0,), (1,), (2, 3), (4,))
INDEX_RANGE = (CD_OFFSET, ASSET_BYTES - 1)
FETCH_BYTES = INDEX_RANGE[1] - INDEX_RANGE[0] + 1 + sum(
    MEMBERS[g[-1]][1] + MEMBERS[g[-1]][2] + 512 - MEMBERS[g[0]][1] + 1 for g in GROUPS
)
Progress = Callable[[int, int], None]
Cancelled = Callable[[], bool]


def _is_official(url: str) -> bool:
    u = urlsplit(url)
    return (u.scheme == "https" and u.hostname in ASSET_HOSTS and
            u.username is None and u.password is None and u.port in (None, 443))


class _ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_official(newurl):
            raise ValueError("The download redirected outside the official GitHub release hosts.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Ranges:
    def __init__(self, report: Progress, cancelled: Cancelled, *, total=FETCH_BYTES, allowed=None):
        self.open = build_opener(_ReleaseRedirect()).open
        self.report = report
        self.cancelled = cancelled
        self.loaded = 0
        self.url = ASSET_URL
        self.total = total
        self.allowed = frozenset(allowed or (INDEX_RANGE, *((MEMBERS[g[0]][1], MEMBERS[g[-1]][1] + MEMBERS[g[-1]][2] + 512) for g in GROUPS)))

    def check(self):
        if self.cancelled():
            raise InterruptedError("Dependency download cancelled.")

    def get(self, start: int, end: int) -> bytes:
        self.check()
        if (start, end) not in self.allowed or not 0 <= start <= end < ASSET_BYTES or end-start+1 > 48*1024**2:
            raise ValueError("Unapproved dependency byte range.")
        r = Request(self.url, headers={
            "Range": f"bytes={start}-{end}", "Accept-Encoding": "identity",
            "User-Agent": "RiftDesk dependency setup/1.0",
        })
        expected = end - start + 1
        try:
            with self.open(r, timeout=25) as resp:
                final_url = resp.geturl()
                if not _is_official(final_url) or urlsplit(final_url).hostname != "release-assets.githubusercontent.com":
                    raise ValueError("The source was not the official GitHub release CDN.")
                if resp.status != 206:
                    raise ValueError("GitHub or your network did not allow partial downloads. Use the manual setup guide.")
                if (resp.headers.get("Content-Range") != f"bytes {start}-{end}/{ASSET_BYTES}"
                        or resp.headers.get("ETag") != ASSET_ETAG
                        or resp.headers.get("Content-Encoding", "identity") != "identity"):
                    raise ValueError("The release bytes do not match the pinned Windows archive.")
                self.url = final_url
                buf = io.BytesIO()
                while buf.tell() < expected:
                    self.check()
                    chunk = resp.read(min(128 * 1024, expected - buf.tell()))
                    if not chunk:
                        raise ValueError("GitHub stopped sending the dependency before it was complete.")
                    buf.write(chunk)
                    self.loaded += len(chunk)
                    self.report(self.loaded, self.total)
                return buf.getvalue()
        except HTTPError as e:
            code = e.code
            e.close()
            raise ValueError(f"GitHub returned HTTP {code} for the pinned RIFE dependency. Retry or use manual setup.") from None
        except InterruptedError:
            raise
        except (URLError, TimeoutError, OSError):
            raise ValueError("Could not download the RIFE dependency from GitHub. Check your connection and try again.") from None


def _check_index(data: bytes, members=MEMBERS):
    if len(data) != CD_BYTES + 22:
        raise ValueError("The pinned release ZIP index was truncated.")
    eocd = struct.unpack_from("<4s4H2IH", data, len(data) - 22)
    if eocd != (b"PK\x05\x06", 0, 0, CD_ENTRIES, CD_ENTRIES, CD_BYTES, CD_OFFSET, 0):
        raise ValueError("The pinned release ZIP index changed.")
    wanted = {ZIP_PREFIX + n: (off, cs, us, crc) for n, off, cs, us, crc in members}
    selected = frozenset(wanted)
    p = 0
    for _ in range(CD_ENTRIES):
        if p + 46 > CD_BYTES:
            raise ValueError("The pinned release ZIP index is invalid.")
        sig, _, _, flags, method, _, _, crc, cs, us, nl, xl, cl, _, _, _, off = struct.unpack_from(
            "<4s6H3I5H2I", data, p,
        )
        stop = p + 46 + nl + xl + cl
        if sig != b"PK\x01\x02" or stop > CD_BYTES:
            raise ValueError("The pinned release ZIP index is invalid.")
        n = data[p + 46:p + 46 + nl].decode("utf-8")
        if n in selected:
            if n not in wanted or flags & 1 or method != 8 or wanted.pop(n) != (off, cs, us, crc):
                raise ValueError("A selected Windows dependency no longer matches the release index.")
        p = stop
    if p != CD_BYTES or wanted:
        raise ValueError("A selected Windows dependency is missing from the release index.")


def _member(data: bytes, start: int, member: tuple) -> bytes:
    name, off, cs, us, checksum = member
    p = off - start
    if p < 0 or p + 30 > len(data):
        raise ValueError("A dependency header was outside its pinned range.")
    sig, _, flags, method, _, _, _, _, _, nl, xl = struct.unpack_from("<4s5H3I2H", data, p)
    rawname = data[p+30:p+30+nl].decode("utf-8")
    a = p + 30 + nl + xl
    if sig != b"PK\x03\x04" or method != 8 or flags & 1 or rawname != ZIP_PREFIX + name or a + cs > len(data):
        raise ValueError("A selected dependency's ZIP record did not match the official release.")
    decoder = zlib.decompressobj(-15)
    payload = decoder.decompress(data[a:a + cs], us + 1)
    if not decoder.eof or decoder.unused_data or len(payload) != us or binascii.crc32(payload) != checksum:
        raise ValueError("A selected dependency failed its exact ZIP length or CRC check.")
    if name in MODEL_GIT_BLOBS:
        normalized = payload.replace(b"\r\n", b"\n") if name.endswith(".param") else payload
        blob = b"blob " + str(len(normalized)).encode("ascii") + b"\0" + normalized
        if hashlib.sha1(blob, usedforsecurity=False).hexdigest() != MODEL_GIT_BLOBS[name]:
            raise ValueError("RIFE model bytes did not match the published model in the tagged repository.")
    if hashlib.sha256(payload).hexdigest() != MEMBER_SHA256[name]:
        raise ValueError("A selected dependency failed the pinned SHA-256 check.")
    if name.endswith((".exe", ".dll")):
        if len(payload) < 64 or payload[:2] != b"MZ":
            raise ValueError("The downloaded Windows binary does not have a PE header.")
        pe = struct.unpack_from("<I", payload, 0x3c)[0]
        if pe > len(payload) - 6 or payload[pe:pe+6] != b"PE\0\0\x64\x86":
            raise ValueError("The downloaded Windows binary is not an x64 PE file.")
    return payload


def _is_reparse_stat(f) -> bool:
    return stat.S_ISLNK(f.st_mode) or bool(
        getattr(f, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _is_reparse(path: Path) -> bool:
    try:
        return _is_reparse_stat(path.lstat())
    except FileNotFoundError:
        return False


def install_vulkan426(
    project_root: Path, progress: Progress | None = None, cancelled: Cancelled | None = None,
) -> Path:
    """Download and verify the exact GitHub asset members; never run or overwrite them."""
    project_root = _safe_dir(project_root)
    bin_dir = _safe_dir(project_root / "bin", create=True)
    destination = bin_dir / "vulkan426"
    if _is_reparse(destination):
        raise ValueError("Use a regular RiftDesk bin folder, not a link.")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        if destination.is_dir() and all((destination / n).is_file() for n, *_ in MEMBERS if n != "LICENSE"):
            raise ValueError("RIFE 4.26 files already exist. Use Refresh tools instead.")
        raise ValueError("RIFE setup would overwrite existing files. Use the manual setup guide.")
    report = progress or (lambda _done, _total: None)
    stop = cancelled or (lambda: False)
    fetcher = _Ranges(report, stop)
    report(0, FETCH_BYTES)
    try:
        _safe_dir(bin_dir)
        with tempfile.TemporaryDirectory(prefix=".rift-deps-", dir=bin_dir) as private:
            payloads = Path(private) / "verified"
            payloads.mkdir()
            provenance = {}
            _check_index(fetcher.get(*INDEX_RANGE))
            for g in GROUPS:
                start = MEMBERS[g[0]][1]
                end = MEMBERS[g[-1]][1] + MEMBERS[g[-1]][2] + 512
                data = fetcher.get(start, end)
                for idx in g:
                    fetcher.check()
                    member = MEMBERS[idx]
                    name = member[0]
                    item = _member(data, start, member)
                    path = payloads / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(item)
                    provenance[name] = hashlib.sha256(item).hexdigest()
            (payloads / "SOURCE.json").write_text(json.dumps({
                "github_release": ASSET_URL, "release_asset_id": 219906046,
                "archive_size": ASSET_BYTES, "archive_etag": ASSET_ETAG,
                "members_sha256": provenance,
                "model_git_blobs": {n: MODEL_GIT_BLOBS[n] for n in provenance if n in MODEL_GIT_BLOBS},
                "runtime_note": "vcomp140.dll is a Microsoft runtime file, not covered by the project MIT license."
            }, indent=2) + "\n", encoding="utf-8")
            fetcher.check()
            _safe_dir(bin_dir)
            if _is_reparse(destination):
                raise ValueError("Setup destination changed during download. No existing files were overwritten.")
            if destination.exists():
                if not destination.is_dir() or any(destination.iterdir()):
                    raise ValueError("Another setup changed the target folder. No existing files were overwritten.")
                destination.rmdir()
            payloads.rename(destination)
    except (struct.error, zlib.error, UnicodeError):
        raise ValueError("Could not read the pinned GitHub dependency archive.") from None
    except InterruptedError:
        raise
    except OSError:
        raise ValueError("Could not save the dependency. Check free disk space and folder permissions.") from None
    return destination



# Exact selected GitHub release ZIP records from the audited model manifest.
EXTRA_MODELS = ('rife-v4.25', 'rife-v4.25-heavy', 'rife-v4.25-lite', 'rife-v4.26-large')
EXTRA_MEMBERS = (
    ('rife-v4.25/flownet.bin', 675440578, 10574990, 11360684, 112406337),
    ('rife-v4.25/flownet.param', 686015663, 4250, 31669, 2886240957),
    ('rife-v4.25-heavy/flownet.bin', 686020100, 40397415, 43376108, 734869346),
    ('rife-v4.25-heavy/flownet.param', 726417616, 5249, 68226, 666485897),
    ('rife-v4.25-lite/flownet.bin', 726423057, 10496103, 11276252, 2162727880),
    ('rife-v4.25-lite/flownet.param', 736919260, 4610, 36221, 498532610),
    ('rife-v4.26-large/flownet.bin', 747508368, 10685222, 11483660, 925415733),
    ('rife-v4.26-large/flownet.param', 758193691, 4608, 36224, 1742550218),
)
MEMBER_SHA256.update({
    'rife-v4.25/flownet.bin': '10de487a095e61cb2971c39e3b5e17005a70fba6201c77fb96e063f4423b583f',
    'rife-v4.25/flownet.param': '99d0f49866ff06f170c08e570e3e1b67b89019e3d11a87c8f0e7908fa50ab4c1',
    'rife-v4.25-heavy/flownet.bin': '9b4c71aa1f6d6265585f39e0ea670e52dcf73d43f897e7fc44e5b5563ed2cfb9',
    'rife-v4.25-heavy/flownet.param': '7cc110ae86462d18602279c3ce4338aa30ad4cc737332adf60348d5896e092ab',
    'rife-v4.25-lite/flownet.bin': '350a15e464bea5ad378e06c0fb43996e90a0d35653d5a6ef6bc980d832538fb7',
    'rife-v4.25-lite/flownet.param': '5bd2ecebc17487798bd421476b44fe4e1730250bd91d402140cdf1ed6e23468f',
    'rife-v4.26-large/flownet.bin': '6b2606352ff5c7da1c0affcea3a572e651c02ead1d2514b9670f1d67769cbdd2',
    'rife-v4.26-large/flownet.param': 'f5c91c7608b5dcf22d895af87dc92103ef9b76b80fc3d374cf954fdeb6458dfe',
})
MODEL_GIT_BLOBS.update({
    'rife-v4.25/flownet.bin': '3ad486b3346d78096b75b7d4409c4862a69a6be4',
    'rife-v4.25/flownet.param': '7e8b02281edd17f0548b54898163dc7231368c8f',
    'rife-v4.25-heavy/flownet.bin': 'cd95f9a916e863cce5ddd4bc073266da77d9d8e9',
    'rife-v4.25-heavy/flownet.param': '17dfa9b072fc38891960e0965f81b6b3a4171fe2',
    'rife-v4.25-lite/flownet.bin': 'f9f37b87dc9fbd5ffa9845b912cbd5ccaeea82b1',
    'rife-v4.25-lite/flownet.param': 'de23a29edab52390e042decf0fe62e5afaf2e9f1',
    'rife-v4.26-large/flownet.bin': '199efdf0ee9d2c65c36a75a68791090aab1f0f57',
    'rife-v4.26-large/flownet.param': 'ef703836ff73f8decca476f5c2b8908ab2608dd3',
})

# First-run direct-provider setup. This module is intentionally separate from the
# private self-contained package builder: no upstream binary is redistributed.
RIFE_SUITE_NAME = "rife-20250112"
SUITE_MEMBERS = MEMBERS + EXTRA_MEMBERS
_SUITE_GROUPS = tuple(tuple(m for m in SUITE_MEMBERS if m[0].startswith(model + "/"))
                      for model in ("rife-v4.26", *EXTRA_MODELS))
_SUITE_GROUPS += tuple((m,) for m in MEMBERS if "/" not in m[0])
_SUITE_RANGES = tuple((group[0][1], group[-1][1]+group[-1][2]+512) for group in _SUITE_GROUPS)
RIFE_SUITE_FETCH_BYTES = INDEX_RANGE[1]-INDEX_RANGE[0]+1 + sum(b-a+1 for a,b in _SUITE_RANGES)
RIFE_SUITE_DISK_BYTES = sum(member[3] for member in SUITE_MEMBERS) + 1024**2

FFMPEG_NAME = "ffmpeg-8.1.1"
FFMPEG_URL = "https://github.com/GyanD/codexffmpeg/releases/download/8.1.1/ffmpeg-8.1.1-full_build.zip"
# Published release asset digest, independently matching the Microsoft winget manifest.
FFMPEG_ZIP_SHA256 = "49b28c5f16addd40239a66949973458769b7056fb7752c30ac0d53389d09a552"
FFMPEG_DOWNLOAD_MAX_BYTES = 300 * 1024**2
FFMPEG_MEMBER_SPECS = {
    "ffmpeg.exe": (227398656, "09948d4cdd0650da6ff5a87577469f2a218dc2615ae379f8f734d24c49de0f73"),
    "ffprobe.exe": (227193344, "a6618e99bb58869ded3c6f37b53aa1a8d701c3591dbb7b5b317d47369c112be2"),
}
FFMPEG_UNPACKED_BYTES = sum(n for n, _ in FFMPEG_MEMBER_SPECS.values())
FFMPEG_DISK_BYTES = FFMPEG_DOWNLOAD_MAX_BYTES + FFMPEG_UNPACKED_BYTES + 4*1024**2
PROVIDER_GUIDES = {
    "ffmpeg": "https://github.com/GyanD/codexffmpeg/releases/tag/8.1.1",
    "ffmpeg_general": "https://www.gyan.dev/ffmpeg/builds/",
    "rife": "https://github.com/TNTwise/rife-ncnn-vulkan/releases/tag/20250112",
    "vapoursynth": "https://www.vapoursynth.com/doc/installation.html",
    "vs_imwri": "https://github.com/vapoursynth/vs-imwri/releases/tag/R2",
    "vs_rife": "https://github.com/styler00dollar/VapourSynth-RIFE-ncnn-Vulkan/releases/tag/r9_mod_v33",
    "vs_models": "https://github.com/styler00dollar/VapourSynth-RIFE-ncnn-Vulkan/tree/r9_mod_v33/models",
}
_FREE_FLOOR = 1024**3
_TRUST_FILE = "trusted-tools.json"
_HASH_CACHE = {}


def dependency_home() -> Path:
    """Version-independent writable provider folder; not the immutable app cache."""
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / "RiftDesk" / "Dependencies" if local else Path.home() / ".riftdesk-dependencies"


def _home(home=None):
    return _local_path(dependency_home() if home is None else home)


def rife_suite_root(home=None):
    return _home(home) / RIFE_SUITE_NAME


def ffmpeg_root(home=None):
    return _home(home) / FFMPEG_NAME


def _windows_drive_type(anchor):
    # A drive letter can be mapped SMB or another non-local volume. The
    # Windows API checks the drive root without opening any child path.
    get_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    get_type.argtypes = [ctypes.c_wchar_p]
    get_type.restype = ctypes.c_uint
    return get_type(anchor)


def _local_path(path):
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw or "\0" in raw:
        raise ValueError("Choose a regular local dependency path.")
    original = Path(raw)
    if os.name == "nt":
        # Reject UNC, NT device/extended paths, drive-relative paths, ADS and
        # Win32 reserved names before abspath or any filesystem access.
        drive = original.drive
        if (raw.startswith(("\\", "/")) or (drive and
                (not re.fullmatch(r"[A-Za-z]:", drive) or not original.is_absolute()))
                or ":" in raw[len(drive):]):
            raise ValueError("Choose a local dependency folder, not a network or device path.")
        for part in original.parts[1:] if original.anchor else original.parts:
            if (part == ".." or part.endswith((" ", ".")) or
                    re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])(?:\..*)?", part)):
                raise ValueError("Unexpected reserved or parent component in dependency path.")
    path = Path(os.path.abspath(raw))
    if os.name == "nt":
        if not re.fullmatch(r"[A-Za-z]:", path.drive) or ":" in str(path)[2:]:
            raise ValueError("Choose a normal local drive for dependency setup.")
        # Fixed and removable local volumes only. Reject network mappings,
        # unknown/unmounted/device paths and non-persistent RAM drives.
        if _windows_drive_type(path.anchor) not in (2, 3):
            raise ValueError("Dependency setup requires a local fixed or removable drive, not a mapped network drive.")
    return path


def _safe_dir(path: Path, *, create=False):
    path = _local_path(path)
    # Validate each ancestor before even looking at the next child. Never
    # follow a junction to discover that its parent was redirected.
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if not create:
                raise
            try:
                part.mkdir()
            except FileExistsError:
                pass  # another creator: inspect its type before continuing
            info = part.lstat()
        if _is_reparse_stat(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Use a regular dependency folder without links or redirection.")
    return path


def _safe_file(path):
    path = _local_path(path)
    _safe_dir(path.parent)
    info = path.lstat()
    if _is_reparse_stat(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError("Choose a regular local file, not a link or redirected file.")
    return path


def _present(path):
    # A test for a leaf is only allowed once its parents were safely walked.
    path = _local_path(path)
    try:
        _safe_dir(path.parent)
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _managed_tree_valid(root, expected_files):
    """Exact regular file/directory inventory, including non-executable data.

    Do not tolerate extra DLLs, modules, directories, links or case variants
    in a managed provider. A valid hash does not make side-by-side DLLs safe.
    """
    try:
        root = _safe_dir(root)
        files = {Path(name) for name in expected_files}
        children = {Path("."): {}}
        for file in files:
            if file.is_absolute() or ".." in file.parts:
                return False
            parent = Path(".")
            for i, part in enumerate(file.parts):
                leaf = i == len(file.parts)-1
                listing = children.setdefault(parent, {})
                if part in listing and listing[part] != leaf:
                    return False
                listing[part] = leaf
                parent = parent / part
        for relative, expected in children.items():
            directory = _safe_dir(root / relative)
            with os.scandir(directory) as scan:
                items = {item.name: item for item in scan}
            if set(items) != set(expected):
                return False
            for name, leaf in expected.items():
                info = items[name].stat(follow_symlinks=False)
                if _is_reparse_stat(info) or not (stat.S_ISREG(info.st_mode) if leaf else stat.S_ISDIR(info.st_mode)):
                    return False
        return True
    except (ValueError, OSError):
        return False


def _check_free(path, additional=0):
    try:
        enough = shutil.disk_usage(path).free >= _FREE_FLOOR + additional
    except OSError as exc:
        raise ValueError("Could not verify free space for dependency setup.") from exc
    if not enough:
        raise ValueError("Not enough free space for setup while preserving 1 GiB. Free space or use existing tools.")


def _check_cancel(cancelled):
    if cancelled():
        raise InterruptedError("Dependency setup cancelled.")


def _safe_publish(staging, destination):
    # Windows directory rename fails if the destination exists. Never remove a
    # user's existing folder, even if it is empty or contains a failed setup.
    _safe_dir(destination.parent)
    _safe_dir(staging)
    if _present(destination):
        raise ValueError("Dependency destination changed. Existing files were not overwritten.")
    staging.rename(destination)


def _sha_file(path, *, max_bytes=512*1024**2):
    path = _safe_file(path)
    before = path.stat()
    if not 0 < before.st_size <= max_bytes:
        raise ValueError("A dependency file has an invalid size.")
    signature = (str(path), before.st_dev, before.st_ino, before.st_size,
                 before.st_mtime_ns, before.st_ctime_ns)
    found = _HASH_CACHE.get(signature)
    if found is not None:
        return found, before.st_size
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("A dependency file changed while being verified.")
    if len(_HASH_CACHE) > 128:
        _HASH_CACHE.clear()
    _HASH_CACHE[signature] = digest
    return digest, before.st_size


def _matches_file(path, size, sha):
    try:
        digest, length = _sha_file(path)
        return length == size and digest == sha
    except (ValueError, OSError):
        return False


def _pe64_file(path):
    path = _safe_file(path)
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("Choose a native Windows x64 executable or library.")
        off = struct.unpack_from("<I", header, 0x3c)[0]
        if off > min(path.stat().st_size-6, 1024**2):
            raise ValueError("Invalid Windows executable header.")
        stream.seek(off)
        if stream.read(6) != b"PE\0\0\x64\x86":
            raise ValueError("Choose a native Windows x64 executable or library.")
    return path


def _rife_relative(member):
    name = member[0]
    return Path("models") / name if name.split("/")[0] in EXTRA_MODELS else Path("bin/vulkan426") / name


def _rife_valid(root):
    expected = [*(_rife_relative(m) for m in SUITE_MEMBERS), Path("SOURCE.json")]
    return (_managed_tree_valid(root, expected)
            and all(_matches_file(root / _rife_relative(m), m[3], MEMBER_SHA256[m[0]]) for m in SUITE_MEMBERS))


def install_rife_suite(home=None, progress: Progress | None = None,
                       cancelled: Cancelled | None = None) -> Path:
    """Explicit opt-in: fetch all five NCNN models from the pinned publisher.

    No command is executed. Cancelled or invalid downloads leave no published
    suite. A complete existing verified suite is reused; conflicts are untouched.
    """
    _HASH_CACHE.clear()
    home = _safe_dir(_home(home), create=True)
    dest = rife_suite_root(home)
    report = progress or (lambda _done, _total: None)
    stop = cancelled or (lambda: False)
    _check_cancel(stop)
    if _present(dest):
        if _rife_valid(dest):
            report(RIFE_SUITE_FETCH_BYTES, RIFE_SUITE_FETCH_BYTES)
            return dest
        raise ValueError("RIFE dependency folder exists but does not match the approved files. Existing files were not overwritten.")
    _check_free(home, RIFE_SUITE_DISK_BYTES)
    def checked_progress(done, total):
        _check_cancel(stop)
        _check_free(home)
        report(done, total)
    fetcher = _Ranges(checked_progress, stop, total=RIFE_SUITE_FETCH_BYTES,
                      allowed=(INDEX_RANGE, *_SUITE_RANGES))
    report(0, RIFE_SUITE_FETCH_BYTES)
    try:
        with tempfile.TemporaryDirectory(prefix=".rift-provider-", dir=home) as private:
            staging = Path(private) / "verified"
            staging.mkdir()
            _check_index(fetcher.get(*INDEX_RANGE), SUITE_MEMBERS)
            for group, (start, end) in zip(_SUITE_GROUPS, _SUITE_RANGES):
                data = fetcher.get(start, end)
                for member in group:
                    fetcher.check()
                    payload = _member(data, start, member)
                    target = staging / _rife_relative(member)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as f:
                        f.write(payload)
                _check_free(home)
            (staging / "SOURCE.json").write_text(json.dumps({
                "github_release": ASSET_URL, "release_asset_id": 219906046,
                "archive_size": ASSET_BYTES, "archive_etag": ASSET_ETAG,
                "members_sha256": {m[0]: MEMBER_SHA256[m[0]] for m in SUITE_MEMBERS},
                "model_git_blobs": {m[0]: MODEL_GIT_BLOBS[m[0]] for m in SUITE_MEMBERS if m[0] in MODEL_GIT_BLOBS},
                "runtime_note": "vcomp140.dll has separate Microsoft runtime terms. Downloaded directly from the publisher archive."
            }, indent=2)+"\n", encoding="utf-8")
            fetcher.check()
            if not _rife_valid(staging):
                raise ValueError("Staged RIFE files changed or contain unexpected entries. No files were installed.")
            _safe_publish(staging, dest)
    except (struct.error, zlib.error, UnicodeError) as exc:
        raise ValueError("Could not verify the pinned RIFE dependency archive.") from exc
    except InterruptedError:
        raise
    except OSError as exc:
        raise ValueError("Could not save RIFE dependencies. Existing files were not overwritten.") from exc
    return dest


def _ffmpeg_valid(root):
    expected = [*(Path("bin")/name for name in FFMPEG_MEMBER_SPECS), Path("LICENSE.txt"), Path("SOURCE.json")]
    return (_managed_tree_valid(root, expected)
            and all(_matches_file(root/"bin"/name, size, sha) for name, (size, sha) in FFMPEG_MEMBER_SPECS.items()))


def _download_ffmpeg_zip(destination, report, stop):
    """Download fixed HTTPS asset to disk with bounded length and SHA verification."""
    req = Request(FFMPEG_URL, headers={"Accept-Encoding": "identity",
                                      "User-Agent": "RiftDesk dependency setup/1.0"})
    opener = build_opener(_ReleaseRedirect())
    digest = hashlib.sha256()
    loaded = 0
    try:
        with opener.open(req, timeout=25) as response:
            final = response.geturl()
            if (not _is_official(final) or urlsplit(final).hostname != "release-assets.githubusercontent.com"
                    or response.status != 200 or response.headers.get("Content-Encoding","identity") != "identity"):
                raise ValueError("The download was not the approved publisher release asset.")
            try:
                size = int(response.headers["Content-Length"])
            except (KeyError, ValueError, TypeError):
                raise ValueError("The publisher archive did not declare a bounded file size.") from None
            if not 0 < size <= FFMPEG_DOWNLOAD_MAX_BYTES:
                raise ValueError("The publisher archive exceeds the approved download size.")
            report(0, size)
            with destination.open("xb") as output:
                while loaded < size:
                    _check_cancel(stop)
                    _check_free(destination.parent)
                    chunk = response.read(min(1024**2, size-loaded))
                    if not chunk:
                        raise ValueError("The media-tools download ended early.")
                    output.write(chunk)
                    digest.update(chunk)
                    loaded += len(chunk)
                    report(loaded, size)
                if response.read(1):
                    raise ValueError("The media-tools archive exceeded its declared size.")
    except HTTPError as exc:
        code=exc.code;exc.close()
        raise ValueError(f"Publisher download returned HTTP {code}. Try manual setup.") from None
    except InterruptedError:
        raise
    except (URLError, TimeoutError, OSError) as exc:
        raise ValueError("Could not download the approved media tools. Check connectivity and disk space.") from exc
    if digest.hexdigest() != FFMPEG_ZIP_SHA256:
        raise ValueError("The publisher ZIP failed the pinned SHA-256 check. No files were installed.")


def _extract_ffmpeg_zip(archive_path, staging, stop):
    """Extract only the two exact binary members and original small license file."""
    prefix = "ffmpeg-8.1.1-full_build/"
    with ZipFile(archive_path) as archive:
        expected = {prefix+"bin/"+name: (name, length, sha)
                    for name,(length,sha) in FFMPEG_MEMBER_SPECS.items()}
        records = archive.infolist()
        if len(records) > 10000:
            raise ValueError("The publisher ZIP contains an unexpected number of entries.")
        for path, (name, size, sha) in expected.items():
            matches = [record for record in records if record.filename == path]
            if len(matches) != 1:
                raise ValueError("The publisher ZIP did not contain exactly one expected media tool.")
            record = matches[0]
            if (record.file_size != size or record.flag_bits & 1 or record.is_dir()
                    or stat.S_ISLNK(record.external_attr >> 16)):
                raise ValueError("The publisher ZIP contains an invalid media tool entry.")
            dest = staging / "bin" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(); written = 0
            with archive.open(record) as inp, dest.open("xb") as out:
                while written < size:
                    _check_cancel(stop)
                    _check_free(staging)
                    chunk = inp.read(min(1024**2,size-written))
                    if not chunk:
                        raise ValueError("The media tool was truncated.")
                    out.write(chunk);digest.update(chunk);written+=len(chunk)
                if inp.read(1) or digest.hexdigest() != sha:
                    raise ValueError("The media tool failed its pinned member SHA-256 check.")
            _pe64_file(dest)
        # Original publisher license text is authenticated by the complete ZIP
        # SHA. Extract only an explicitly named, small non-executable document.
        licenses = [r for r in records if r.filename in (prefix+"LICENSE",prefix+"LICENSE.txt")]
        if len(licenses) != 1:
            raise ValueError("The publisher ZIP's license document was not found.")
        record=licenses[0]
        if not 0 < record.file_size <= 1024**2 or record.flag_bits & 1 or stat.S_ISLNK(record.external_attr >> 16):
            raise ValueError("Unexpected publisher license entry.")
        with archive.open(record) as inp:
            content=inp.read(record.file_size+1)
        if len(content)!=record.file_size:
            raise ValueError("The publisher license document was truncated.")
        with (staging/"LICENSE.txt").open("xb") as out:
            out.write(content)


def install_ffmpeg(home=None, progress: Progress | None = None,
                   cancelled: Cancelled | None = None) -> Path:
    """Explicit opt-in: direct publisher download, never system/PATH changes."""
    _HASH_CACHE.clear()
    home = _safe_dir(_home(home), create=True)
    dest = ffmpeg_root(home)
    report=progress or (lambda _d,_t:None)
    stop=cancelled or (lambda:False)
    _check_cancel(stop)
    if _present(dest):
        if _ffmpeg_valid(dest):
            report(1,1)
            return dest
        raise ValueError("Media-tools folder exists but did not match the approved files. Existing files were not overwritten.")
    _check_free(home, FFMPEG_DISK_BYTES)
    try:
        with tempfile.TemporaryDirectory(prefix=".rift-provider-",dir=home) as private:
            archive=Path(private)/"publisher.zip"
            staging=Path(private)/"verified";staging.mkdir()
            _download_ffmpeg_zip(archive,report,stop)
            _extract_ffmpeg_zip(archive,staging,stop)
            (staging/"SOURCE.json").write_text(json.dumps({
                "publisher_release":FFMPEG_URL, "archive_sha256":FFMPEG_ZIP_SHA256,
                "license":"GPLv3 (see original publisher license)",
                "source":"https://github.com/FFmpeg/FFmpeg/commit/239f2c733d",
                "member_sha256":{name: sha for name,(_,sha) in FFMPEG_MEMBER_SPECS.items()},
                "download_note":"Downloaded directly by the user; not bundled or rehosted by RiftDesk."
            },indent=2)+"\n",encoding="utf-8")
            _check_cancel(stop)
            if not _ffmpeg_valid(staging):
                raise ValueError("Staged media tools changed or contain unexpected entries. No files were installed.")
            _safe_publish(staging,dest)
    except BadZipFile as exc:
        raise ValueError("The media-tools archive is invalid. No files were installed.") from exc
    except InterruptedError:
        raise
    except OSError as exc:
        raise ValueError("Could not save media tools. Existing files were not overwritten.") from exc
    return dest


def _trust_records(home):
    path=home/_TRUST_FILE
    if not _present(path):
        return {}
    _safe_file(path)
    if path.stat().st_size > 65536:
        raise ValueError("The local trusted-tools settings are invalid.")
    value=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value,dict) or set(value)-{"ffmpeg","vapoursynth"}:
        raise ValueError("The local trusted-tools settings are invalid.")
    return value


def _save_trust(home, key, record):
    home=_safe_dir(home,create=True)
    path=home/_TRUST_FILE
    data=_trust_records(home)
    data[key]=record
    with tempfile.TemporaryDirectory(prefix=".rift-trust-",dir=home) as private:
        staged=Path(private)/"trusted.json"
        staged.write_text(json.dumps(data,indent=2)+"\n",encoding="utf-8")
        _safe_dir(home)
        if _is_reparse(path):
            raise ValueError("Trusted-tool settings path changed unexpectedly.")
        os.replace(staged,path)


def _trusted_entry(path):
    path=_safe_file(path)
    sha,size=_sha_file(path)
    return {"path":str(path), "sha256":sha, "size":size}


def _entry_path(value):
    if not isinstance(value,dict) or set(value)!={"path","sha256","size"}:
        return None
    try:
        path=Path(value["path"])
        if not path.is_absolute() or not _matches_file(path,value["size"],value["sha256"]):
            return None
        return path
    except (TypeError, ValueError, OSError):
        return None


def trust_ffmpeg_folder(folder, home=None, *, allow_unverified=False):
    """Approve selected paired native tools without executing either program.

    A different build requires an explicit caller confirmation; its exact
    selected fingerprints are recorded, and any later file change invalidates it.
    """
    _HASH_CACHE.clear()
    folder=_safe_dir(Path(folder))
    names=("ffmpeg.exe","ffprobe.exe")
    if not all((folder/name).is_file() for name in names) and (folder/"bin").is_dir():
        folder=_safe_dir(folder/"bin")
    files=[_pe64_file(folder/name) for name in names]
    entries={name:_trusted_entry(path) for name,path in zip(names,files)}
    pinned=all((entries[name]["size"], entries[name]["sha256"])==FFMPEG_MEMBER_SPECS[name] for name in names)
    if allow_unverified is not True:
        detail = ("The selected executables match the tested publisher hashes, but external folders can contain other DLLs."
                  if pinned else "These media tools do not match the tested publisher build.")
        raise ValueError(detail + " Explicitly approve the selected external software and its surrounding runtime, or download the verified managed build.")
    _save_trust(_home(home),"ffmpeg",{"files":entries,"publisher_verified":pinned})
    return tuple(files)


def trust_vapoursynth(vspipe, plugin, model, home=None, *, imwri=None, allow_unverified=False):
    """Explicitly trust selected, user-managed VSPipe/plugin/model files.

    This does not certify the wider VapourSynth installation or run any tools.
    The user remains responsible for installed runtimes and autoloaded plugins.
    """
    if allow_unverified is not True:
        raise ValueError("Explicitly approve the external VapourSynth runtime and plugins before use.")
    _HASH_CACHE.clear()
    vspipe=_pe64_file(Path(vspipe));plugin=_pe64_file(Path(plugin));model=_safe_dir(Path(model))
    if (vspipe.name.lower()!="vspipe.exe" or plugin.name.lower()!="librife_windows_x86-64.dll"
            or model.name!="rife-v4.26_ensembleFalse"):
        raise ValueError("Choose the supported native VSPipe, RIFE DLL and matching RIFE 4.26 model folder.")
    entries={"vspipe":_trusted_entry(vspipe),"vs_plugin":_trusted_entry(plugin),
             "vs_param":_trusted_entry(model/"flownet.param"),"vs_weights":_trusted_entry(model/"flownet.bin")}
    imwri=Path(imwri) if imwri is not None else plugin.parent/"imwri.dll"
    if imwri.exists() or _is_reparse(imwri):
        imwri=_pe64_file(imwri)
        if imwri.parent != plugin.parent or imwri.name.lower()!="imwri.dll":
            raise ValueError("Place the IMWRI DLL beside the selected RIFE plugin.")
        entries["vs_imwri"]=_trusted_entry(imwri)
    _save_trust(_home(home),"vapoursynth",{"files":entries})
    return {"vspipe":vspipe,"vs_plugin":plugin,"vs_model":model,
            "vs_imwri":imwri if "vs_imwri" in entries else None}


def provider_status(home=None, *, fresh=True):
    """Verified/approved local dependencies; mere PATH discovery never grants trust.

    Fresh hashing is the default for every execution gate. A passive settings
    display can opt out of rehashing, but must not use that snapshot to launch.
    The exact managed directory inventory is always rechecked.
    """
    if fresh:
        _HASH_CACHE.clear()
    result={
        "rife_root":None, "rife_ready":False, "rife_models":(),
        "ffmpeg":None, "ffprobe":None, "ffmpeg_ready":False, "ffmpeg_verified":False,
        "ffmpeg_candidate":None,"ffprobe_candidate":None,"vspipe_candidate":None,
        "vspipe":None,"vs_plugin":None,"vs_model":None,"vs_imwri":None,"vs_ready":False,
        "provider_error":"","rife_error":"","ffmpeg_error":"",
        "ffmpeg_external":False,"vs_external":False,"guides":dict(PROVIDER_GUIDES),
    }
    try:
        home=_home(home)
        suite=rife_suite_root(home); ffroot=ffmpeg_root(home)
        result["rife_root"]=suite
        _safe_dir(home)
    except FileNotFoundError:
        result.update(ffmpeg_candidate=shutil.which("ffmpeg.exe"),ffprobe_candidate=shutil.which("ffprobe.exe"),vspipe_candidate=shutil.which("vspipe.exe"))
        return result  # not installed, nothing to inspect
    except (ValueError, OSError):
        result["provider_error"]="Dependency folder is unsafe or inaccessible. Select a regular local drive without redirection."
        return result
    result.update(ffmpeg_candidate=shutil.which("ffmpeg.exe"),ffprobe_candidate=shutil.which("ffprobe.exe"),vspipe_candidate=shutil.which("vspipe.exe"))
    try:
        rife_present=_present(suite); ffmpeg_present=_present(ffroot)
    except (ValueError,OSError):
        result["provider_error"]="Could not safely inspect managed dependency folders."
        return result
    if rife_present:
        if _rife_valid(suite):
            result.update(rife_ready=True,rife_models=("rife-v4.26",*EXTRA_MODELS))
        else:
            result["rife_error"]="Managed RIFE folder contains changed, missing or unexpected files. Nothing in it will run; existing files have not been removed."
    if ffmpeg_present:
        if _ffmpeg_valid(ffroot):
            result.update(ffmpeg=ffroot/"bin/ffmpeg.exe",ffprobe=ffroot/"bin/ffprobe.exe",
                          ffmpeg_ready=True,ffmpeg_verified=True)
        else:
            result["ffmpeg_error"]="Managed FFmpeg folder contains changed, missing or unexpected files. Nothing in it will run; existing files have not been removed."
    try:
        records=_trust_records(home)
    except (ValueError, OSError, TypeError, json.JSONDecodeError):
        return result
    record=records.get("ffmpeg")
    if not ffmpeg_present and not result["ffmpeg_ready"] and isinstance(record,dict) and isinstance(record.get("files"),dict):
        paths=[_entry_path(record["files"].get(n)) for n in ("ffmpeg.exe","ffprobe.exe")]
        if (all(paths) and paths[0].parent==paths[1].parent
                and tuple(path.name.lower() for path in paths)==("ffmpeg.exe","ffprobe.exe")):
            # Recompute provider status from the pinned identities, not a mutable preference flag.
            verified=all(_matches_file(path,*FFMPEG_MEMBER_SPECS[path.name.lower()]) for path in paths)
            result.update(ffmpeg=paths[0],ffprobe=paths[1],ffmpeg_ready=True,ffmpeg_verified=verified,ffmpeg_external=True)
    record=records.get("vapoursynth")
    if isinstance(record,dict) and isinstance(record.get("files"),dict):
        fields=record["files"]
        required=("vspipe","vs_plugin","vs_param","vs_weights")
        paths={k:_entry_path(fields.get(k)) for k in required}
        imwri=_entry_path(fields.get("vs_imwri")) if "vs_imwri" in fields else None
        if (all(paths.values()) and paths["vs_param"].parent==paths["vs_weights"].parent
                and paths["vspipe"].name.lower()=="vspipe.exe"
                and paths["vs_plugin"].name.lower()=="librife_windows_x86-64.dll"
                and paths["vs_param"].name=="flownet.param" and paths["vs_weights"].name=="flownet.bin"
                and paths["vs_param"].parent.name=="rife-v4.26_ensembleFalse"
                and ("vs_imwri" not in fields or imwri is not None
                    and imwri.parent==paths["vs_plugin"].parent and imwri.name.lower()=="imwri.dll")):
            result.update(vspipe=paths["vspipe"],vs_plugin=paths["vs_plugin"],
                          vs_model=paths["vs_param"].parent,vs_imwri=imwri,vs_ready=True,vs_external=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-dir", type=Path, default=Path(__file__).parent,
                        help="existing RiftDesk app folder to receive bin/vulkan426")
    args = parser.parse_args()
    current = -1
    def meter(done, total):
        nonlocal current
        percent = 100 * done // total
        if percent // 10 > current:
            current = percent // 10
            print(f"RIFE dependency: {percent:3d}% ({done:,}/{total:,} bytes)", flush=True)
    try:
        result = install_vulkan426(args.app_dir, meter)
    except (InterruptedError, KeyboardInterrupt):
        print("Dependency download cancelled.")
        return 130
    except ValueError as exc:
        print(str(exc))
        return 1
    print(f"RIFE 4.26 is ready in: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
