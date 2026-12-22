"""Private, explicit desktop queue recovery. No jobs are opened or restored here.

The journal stores only local source identity, render options and ordering,
never staged frames, tokens, or output file contents. Its sibling lock is held
for the lifetime of the desktop process; do not delete the lock file.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import RLock


VERSION = 1
MAX_JOBS = 6
MAX_JSON = 256 * 1024
MAX_SOURCE_BYTES = 2 * 1024 ** 3
MAX_PATH = 4096
SAMPLE_BYTES = 64 * 1024
FACTORS = (2, 3, 4, 5, 6, 8, 10, 12, 16)
FORMATS = frozenset(("match source", "compatible mp4", "rgb avi",
                     "lossless rgb", "fast", "balanced", "high"))
EXTENSIONS = frozenset((".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi",
                        ".mpg", ".mpeg", ".ts", ".m2ts", ".wmv", ".3gp", ".flv"))
MODELS = frozenset(("v46", "v426", "v426cuda", "v426trt", "rifevs", "dain"))
VARIANT = re.compile(r"rife-v4\.([1-9][0-9]?)(?:-(?:lite|large|heavy))?\Z")
IDENT = re.compile(r"[0-9a-f]{20}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
FPS = re.compile(r"[0-9]{1,8}(?:/[0-9]{1,8}|\.[0-9]{1,8})?\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
FIELDS = frozenset(("id", "source", "size", "mtime_ns", "sample_sha256", "output",
                    "model", "factor", "quality", "gpu", "audio", "target_fps",
                    "protect_cuts", "anti_warp", "cadence"))
TERMINAL = frozenset(("done", "failed", "cancelled"))
CORRUPT_WARNING = ("The recovery journal could not be read safely. Its contents were "
                   "not restored or overwritten.")


class RecoveryError(ValueError):
    """Recovery-specific validation or I/O error; safe for a local UI notice."""


class RecoveryBusy(RecoveryError):
    """Another process currently owns the recovery journal."""


@dataclass(frozen=True)
class RecoverySnapshot:
    jobs: tuple[dict, ...] = ()
    paused: bool = False
    warning: str | None = None


def _local_drive(drive):
    if os.name != "nt":return True
    # Drive-type query does not open any media file. Reject mapped SMB drives,
    # unknown/no-root drives, and fail closed if Win32 cannot be queried.
    try:
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.GetDriveTypeW
        query.argtypes, query.restype = [ctypes.c_wchar_p], ctypes.c_uint32
        return query(drive + chr(92)) in (2, 3, 5, 6)
    except (OSError, AttributeError, ValueError):
        return False

def _reject_reparse(path):
    """Check ancestors from root to leaf before opening any destination/source."""
    for part in reversed((Path(path), *Path(path).parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise RecoveryError("A recovery folder could not be verified.") from None
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise RecoveryError("Links and junctions are not supported for recovery.")

def _path(value, *, source=False):
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_PATH or CONTROL.search(value):
        raise RecoveryError("Invalid local recovery path.")
    p = Path(value)
    # Never interpret a journal entry relative to the process working directory.
    if not p.is_absolute() or ".." in p.parts:
        raise RecoveryError("Recovery paths must be absolute local paths.")
    if os.name == "nt":
        normalized = value.replace("/", chr(92))
        # Reject all UNC, extended paths and device namespaces. Exactly a
        # drive-rooted local path; alternate data streams contain another colon.
        if not re.fullmatch(r"[A-Za-z]:[\\].*", normalized) or ":" in normalized[2:]:
            raise RecoveryError("Recovery paths must be ordinary local drive paths.")
        if not _local_drive(p.drive):
            raise RecoveryError("Network or unavailable drives are not recovery paths.")
        reserved = r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|COM[0-9¹²³]|LPT[0-9¹²³])(?:\..*)?"
        for part in p.parts[1:]:
            if (part != part.rstrip(" .") or any(c in part for c in '<>:"|?*')
                    or re.fullmatch(reserved, part, re.IGNORECASE)):
                raise RecoveryError("Ambiguous or device paths are not recovery paths.")
    if source and p.suffix.lower() not in EXTENSIONS:
        raise RecoveryError("Unsupported recovery source format.")
    return value


def _integer(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _model(value):
    if not isinstance(value, str):
        return False
    if value in MODELS:
        return True
    match = VARIANT.fullmatch(value)
    return bool(match and int(match[1]) >= 23 and value != "rife-v4.26")


def _rate(value):
    if value is None:
        return None
    if not isinstance(value, str) or not FPS.fullmatch(value):
        raise RecoveryError("Invalid recovery frame rate.")
    try:
        result = Fraction(value)
    except (ValueError, ZeroDivisionError):
        raise RecoveryError("Invalid recovery frame rate.") from None
    if not 1 <= result <= 480:
        raise RecoveryError("Unsupported recovery frame rate.")
    return result


def checked_record(record):
    """Return a validated, canonical copy. Never access a source file here."""
    if not isinstance(record, dict) or set(record) != FIELDS:
        raise RecoveryError("Recovery record fields are missing or unsupported.")
    job = dict(record)
    if not isinstance(job["id"], str) or not IDENT.fullmatch(job["id"]):
        raise RecoveryError("Invalid recovery job identifier.")
    _path(job["source"], source=True)
    if job["output"] is not None:
        _path(job["output"])
    if not _integer(job["size"], 1, MAX_SOURCE_BYTES) or not _integer(job["mtime_ns"], 0, 2**63-1):
        raise RecoveryError("Invalid recovery source fingerprint.")
    fingerprint = job["sample_sha256"]
    if fingerprint is not None and (not isinstance(fingerprint, str) or
                                    not DIGEST.fullmatch(fingerprint)):
        raise RecoveryError("Invalid recovery source fingerprint.")
    if not _model(job["model"]) or type(job["factor"]) is not int or job["factor"] not in FACTORS:
        raise RecoveryError("Unsupported recovery model or multiplier.")
    if not isinstance(job["quality"], str) or job["quality"] not in FORMATS:
        raise RecoveryError("Unsupported recovery export format.")
    if job["gpu"] is not None and not _integer(job["gpu"], -1, 15):
        raise RecoveryError("Unsupported recovery GPU setting.")
    if any(type(job[key]) is not bool for key in
           ("audio", "protect_cuts", "anti_warp", "cadence")):
        raise RecoveryError("Invalid recovery toggle setting.")
    rate = _rate(job["target_fps"])
    if rate is not None and job["model"] in ("v426cuda", "v426trt", "rifevs", "dain"):
        raise RecoveryError("Custom FPS is unsupported for this recovery model.")
    if job["model"] in ("v426cuda", "v426trt", "rifevs", "dain") and job["gpu"] == -1:
        raise RecoveryError("This recovery model requires a GPU.")
    native = (job["model"] == "v426" and job["factor"] in (2, 4)
              and rate is None and job["gpu"] != -1)
    if (job["anti_warp"] and not native or
            job["cadence"] and (not native or not job["protect_cuts"])):
        raise RecoveryError("Unsupported recovery motion options.")
    # Fractions use exact rational strings, not rounded float serialization.
    job["target_fps"] = None if rate is None else str(rate)
    return job


def record_options(record):
    j = checked_record(record)
    # Called on explicit recovery, not journal load. A saved destination
    # cannot silently resolve through a redirect or mounted network folder.
    if j["output"] is not None:_reject_reparse(j["output"])
    return (j["model"], j["factor"], j["quality"], j["gpu"], j["audio"],
            _rate(j["target_fps"]), j["protect_cuts"], j["anti_warp"], j["cadence"])


def record_from_job(job, output_dir=None):
    """Copy local desktop metadata without reading the media or staged files."""
    source = getattr(job, "original_source", None)
    signature = getattr(job, "source_signature", None)
    if (source is None or signature is None or
            getattr(job, "status", None) in TERMINAL or
            getattr(job, "preview_start", None) is not None):
        return None
    try:
        size, mtime = signature
    except (TypeError, ValueError):
        raise RecoveryError("Invalid recovery source fingerprint.") from None
    extra = getattr(job, "recovery_fingerprint", None)
    sample = None
    if extra is not None:
        if (not isinstance(extra, dict) or extra.get("size") != size or
                extra.get("mtime_ns") != mtime):
            raise RecoveryError("The recovery source fingerprint changed.")
        sample = extra.get("sample_sha256")
    rate = getattr(job, "target_fps", None)
    return checked_record(dict(
        id=job.id, source=str(source), size=size, mtime_ns=mtime,
        sample_sha256=sample, output=None if output_dir is None else str(output_dir),
        model=job.model_key, factor=job.factor, quality=job.quality,
        gpu=job.gpu, audio=job.audio,
        target_fps=None if rate is None else str(rate),
        protect_cuts=job.protect_cuts, anti_warp=job.anti_warp,
        cadence=getattr(job, "cadence", False)))


def _regular(info):
    return stat.S_ISREG(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) &
        getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _identity(info):
    return info.st_dev, info.st_ino


def fingerprint_source(path):
    """Bounded optional content fingerprint for staging/background workers.

    Size and nanosecond mtime are primary identity. A SHA-256 sample checks
    first, middle, last 64 KiB without opening/reading the entire video.
    This is not a full-file hash and cannot prove every unsampled byte.
    """
    p = Path(_path(str(path), source=True))
    _reject_reparse(p)
    try:
        initial = p.lstat()
        if not _regular(initial) or not _integer(initial.st_size, 1, MAX_SOURCE_BYTES):
            raise RecoveryError("The recovery source is unavailable.")
        key = (initial.st_size, initial.st_mtime_ns)
        digest = hashlib.sha256()
        with p.open("rb") as stream:
            current = os.fstat(stream.fileno())
            if (not _regular(current) or _identity(current) != _identity(initial)
                    or (current.st_size, current.st_mtime_ns) != key):
                raise RecoveryError("The recovery source changed while checking it.")
            end = max(0, key[0] - SAMPLE_BYTES)
            offsets = sorted({0, end // 2, end})
            for offset in offsets:
                stream.seek(offset)
                block = stream.read(min(SAMPLE_BYTES, key[0] - offset))
                if len(block) != min(SAMPLE_BYTES, key[0] - offset):
                    raise RecoveryError("The recovery source changed while checking it.")
                digest.update(offset.to_bytes(8, "little"))
                digest.update(block)
            final = os.fstat(stream.fileno())
            if _identity(final) != _identity(initial) or (final.st_size, final.st_mtime_ns) != key:
                raise RecoveryError("The recovery source changed while checking it.")
        final_path = p.lstat()
        if (not _regular(final_path) or _identity(final_path) != _identity(initial) or
                (final_path.st_size, final_path.st_mtime_ns) != key):
            raise RecoveryError("The recovery source changed while checking it.")
        return dict(size=key[0], mtime_ns=key[1], sample_sha256=digest.hexdigest())
    except OSError:
        raise RecoveryError("The recovery source is unavailable.") from None


def source_matches(record):
    """Explicit preflight after a user chooses recovery, never during load."""
    try:
        j = checked_record(record)
        p = Path(j["source"])
        _reject_reparse(p)
        current = p.lstat()
        if not _regular(current) or (current.st_size, current.st_mtime_ns) != (j["size"], j["mtime_ns"]):
            return False
        if j["sample_sha256"] is None:
            return True
        return fingerprint_source(p) == {key: j[key] for key in
                                       ("size", "mtime_ns", "sample_sha256")}
    except (ValueError, OSError):
        return False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RecoveryError("Duplicate recovery fields.")
        result[key] = value
    return result


def _invalid_constant(_):
    raise RecoveryError("Invalid recovery number.")


def _snapshot(jobs, paused):
    if type(paused) is not bool or not isinstance(jobs, (list, tuple)) or len(jobs) > MAX_JOBS:
        raise RecoveryError("Invalid recovery queue.")
    records = tuple(checked_record(j) for j in jobs)
    if len({j["id"] for j in records}) != len(records):
        raise RecoveryError("Duplicate recovery job identifier.")
    return RecoverySnapshot(records, paused)


class RecoveryJournal:
    """Exclusive journal; the caller alone decides whether and when to restore."""

    def __init__(self, path):
        self.path = Path(path).absolute()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._mutex = RLock()
        self._lockfile = None
        self._closed = False
        try:
            _path(str(self.path))
            _reject_reparse(self.path.parent)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _reject_reparse(self.path.parent)
            if self.lock_path.exists() or self.lock_path.is_symlink():
                if not _regular(self.lock_path.lstat()):
                    raise RecoveryError("The recovery lock is not a regular file.")
            handle = self.lock_path.open("a+b", buffering=0)
            try:
                lock_info = os.fstat(handle.fileno())
                path_info = self.lock_path.lstat()
                if (not _regular(lock_info) or not _regular(path_info)
                        or _identity(lock_info) != _identity(path_info)):
                    raise RecoveryError("The recovery lock is not a regular file.")
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b"\0")
                handle.seek(0)
                self._acquire(handle)
            except BaseException:
                handle.close()
                raise
            self._lockfile = handle
        except RecoveryError:
            raise
        except OSError:
            raise RecoveryError("The recovery journal could not be opened.") from None

    @staticmethod
    def _acquire(handle):
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RecoveryBusy("Another RiftDesk window already owns queue recovery.") from None

    def _ensure_open(self):
        if self._closed or self._lockfile is None:
            raise RecoveryError("The recovery journal is closed.")

    def _read(self):
        try:
            _reject_reparse(self.path.parent)
            info = self.path.lstat()
        except FileNotFoundError:
            return RecoverySnapshot()
        except (OSError, RecoveryError):
            return RecoverySnapshot(warning=CORRUPT_WARNING)
        if not _regular(info) or not 0 < info.st_size <= MAX_JSON:
            return RecoverySnapshot(warning=CORRUPT_WARNING)
        try:
            with self.path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if not _regular(opened) or _identity(opened) != _identity(info):
                    return RecoverySnapshot(warning=CORRUPT_WARNING)
                raw = stream.read(MAX_JSON + 1)
            if not 0 < len(raw) <= MAX_JSON:
                raise RecoveryError("Invalid recovery journal.")
            doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                             parse_constant=_invalid_constant)
            if (not isinstance(doc, dict) or set(doc) != {"version", "jobs", "paused"}
                    or type(doc["version"]) is not int or doc["version"] != VERSION):
                raise RecoveryError("Unsupported recovery journal version.")
            return _snapshot(doc["jobs"], doc["paused"])
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError, OverflowError):
            return RecoverySnapshot(warning=CORRUPT_WARNING)

    def load(self):
        with self._mutex:
            self._ensure_open()
            return self._read()

    def _write(self, snapshot):
        payload = (json.dumps(dict(version=VERSION, jobs=snapshot.jobs,
                                   paused=snapshot.paused), ensure_ascii=True,
                              allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(payload) > MAX_JSON:
            raise RecoveryError("The recovery journal is too large.")
        temporary = None
        try:
            _reject_reparse(self.path)
            with tempfile.NamedTemporaryFile(mode="wb", dir=self.path.parent,
                                             prefix=".recovery-", suffix=".tmp",
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            _reject_reparse(self.path)
            os.replace(temporary, self.path)
            temporary = None
            if os.name != "nt":
                # Best effort directory persistence; the complete file has
                # already been fsynced and the atomic rename committed.
                try:
                    fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                except OSError:
                    pass
        except OSError:
            raise RecoveryError("The recovery journal could not be saved.") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def save(self, jobs, paused=False, *, replace_corrupt=False):
        """Atomically persist the ordered queue, refusing silent corruption loss."""
        snapshot = _snapshot(jobs, paused)
        with self._mutex:
            self._ensure_open()
            if not replace_corrupt and self._read().warning:
                raise RecoveryError(CORRUPT_WARNING)
            self._write(snapshot)

    def discard(self):
        """Explicit user-approved clearing, also usable after a corrupt record."""
        self.save((), False, replace_corrupt=True)

    def take(self, ids=None):
        """Optional atomic claim for callers; normal Desktop may save only
        after successful staging to preserve its recoverable record on crash.
        """
        with self._mutex:
            self._ensure_open()
            before = self._read()
            if before.warning:
                return before
            wanted = {j["id"] for j in before.jobs} if ids is None else set(ids)
            selected = tuple(j for j in before.jobs if j["id"] in wanted)
            if selected:
                remaining = tuple(j for j in before.jobs if j["id"] not in wanted)
                self._write(RecoverySnapshot(remaining, before.paused))
            return RecoverySnapshot(selected, before.paused)

    def close(self):
        """Release process lock without changing the journal contents."""
        with self._mutex:
            if self._closed:
                return
            self._closed = True
            handle, self._lockfile = self._lockfile, None
            if handle is None:
                return
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass  # closing the acquired handle also releases its lock
            finally:
                handle.close()

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, *args):
        self.close()
