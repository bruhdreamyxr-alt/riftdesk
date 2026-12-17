"""Fetch only the verified RIFE 4.26 Windows members, not the 789 MiB ZIP."""
from __future__ import annotations

import argparse
import binascii
import hashlib
import io
import json
import os
from pathlib import Path
import stat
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
    def __init__(self, report: Progress, cancelled: Cancelled):
        self.open = build_opener(_ReleaseRedirect()).open
        self.report = report
        self.cancelled = cancelled
        self.loaded = 0
        self.url = ASSET_URL

    def check(self):
        if self.cancelled():
            raise InterruptedError("Dependency download cancelled.")

    def get(self, start: int, end: int) -> bytes:
        self.check()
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
                    self.report(self.loaded, FETCH_BYTES)
                return buf.getvalue()
        except HTTPError as e:
            code = e.code
            e.close()
            raise ValueError(f"GitHub returned HTTP {code} for the pinned RIFE dependency. Retry or use manual setup.") from None
        except InterruptedError:
            raise
        except (URLError, TimeoutError, OSError):
            raise ValueError("Could not download the RIFE dependency from GitHub. Check your connection and try again.") from None


def _check_index(data: bytes):
    if len(data) != CD_BYTES + 22:
        raise ValueError("The pinned release ZIP index was truncated.")
    eocd = struct.unpack_from("<4s4H2IH", data, len(data) - 22)
    if eocd != (b"PK\x05\x06", 0, 0, CD_ENTRIES, CD_ENTRIES, CD_BYTES, CD_OFFSET, 0):
        raise ValueError("The pinned release ZIP index changed.")
    wanted = {ZIP_PREFIX + n: (off, cs, us, crc) for n, off, cs, us, crc in MEMBERS}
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
        if n in wanted:
            if flags & 1 or method != 8 or wanted.pop(n) != (off, cs, us, crc):
                raise ValueError("A selected Windows dependency no longer matches the release index.")
        p = stop
    if p != CD_BYTES or wanted:
        raise ValueError("A selected Windows dependency is missing from the release index.")


def _member(data: bytes, start: int, member: tuple) -> bytes:
    name, off, cs, us, checksum = member
    p = off - start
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


def _is_reparse(path: Path) -> bool:
    try:
        f = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(f.st_mode) or bool(
        getattr(f, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def install_vulkan426(
    project_root: Path, progress: Progress | None = None, cancelled: Cancelled | None = None,
) -> Path:
    """Download and verify the exact GitHub asset members; never run or overwrite them."""
    project_root = Path(os.path.abspath(project_root))
    if os.name == "nt" and (project_root.drive.startswith("\\\\") or ":" in str(project_root)[2:]):
        raise ValueError("Choose a local RiftDesk folder, not a network or device path.")
    if any(_is_reparse(path) for path in (project_root, *project_root.parents)):
        raise ValueError("Choose a regular RiftDesk app folder, without links or redirection.")
    if not project_root.is_dir():
        raise ValueError("Choose an existing RiftDesk app folder.")
    bin_dir = project_root / "bin"
    destination = bin_dir / "vulkan426"
    if _is_reparse(bin_dir) or _is_reparse(destination):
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
        bin_dir.mkdir(exist_ok=True)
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
                "model_git_blobs": MODEL_GIT_BLOBS,
                "runtime_note": "vcomp140.dll is a Microsoft runtime file, not covered by the project MIT license."
            }, indent=2) + "\n", encoding="utf-8")
            fetcher.check()
            if _is_reparse(bin_dir) or _is_reparse(destination):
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
