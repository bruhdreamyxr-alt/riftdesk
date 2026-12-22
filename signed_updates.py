"""Anonymous, signed public release downloads. Never launches or installs anything."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile, BadZipFile

from rife_dependency import _safe_dir, _safe_file

ROOT = Path(__file__).resolve().parent
REPOSITORY = "bruhdreamyxr-alt/riftdesk"
EXPECTED_KEY_ID = "a258bcf04e7f9f7038cca26e8f55119681099ce637a2a0af033fd49fbf6f0341"
API_URL = "https://api.github.com/repos/" + REPOSITORY + "/releases/latest"
RELEASE_URL = "https://github.com/" + REPOSITORY + "/releases"
SETUP, MANIFEST, SIGNATURE = "RiftDesk-Setup.exe", "RiftDesk-update.json", "RiftDesk-update.sig"
MAX_SETUP, MAX_MANIFEST, SIG_SIZE, MAX_METADATA = 64*1024**2, 8192, 384, 1024**2
MIN_SETUP = 1024
_OWNED_LOCK = threading.Lock()
_OWNED_STAGES = {}
_FIELDS = {"schema","repository","version","channel","asset","size","sha256","key_id"}
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\Z")


def _version(value):
    if not isinstance(value,str) or not _VERSION.fullmatch(value):
        raise ValueError("Invalid stable update version.")
    return tuple(int(x) for x in value.split("."))


def _current(current=None):
    if current is None:
        current = (ROOT/"VERSION").read_text(encoding="ascii").strip()
    _version(current)
    return current


def _strict_json(raw):
    def pairs(items):
        result = {}
        for key,value in items:
            if key in result: raise ValueError("Duplicate update metadata field.")
            result[key] = value
        return result
    try:
        data = json.loads(raw.decode("utf-8"),object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Invalid update number.")))
        if not isinstance(data,dict): raise ValueError("Invalid update metadata.")
        return data
    except (UnicodeError,RecursionError,TypeError,json.JSONDecodeError) as exc:
        raise ValueError("Invalid update metadata.") from exc


def _canonical(data):
    return json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("utf-8")


def _digest_hex(value):
    return isinstance(value,str) and bool(_HEX.fullmatch(value))


def _read_anchor():
    path = _safe_file(ROOT/"release-signing-public.json")
    if path.stat().st_size > 4096: raise ValueError("Invalid release signing anchor.")
    data = _strict_json(path.read_bytes())
    if _anchor(data)[2] != EXPECTED_KEY_ID:
        raise ValueError("Release signing anchor is not the trusted publisher key.")
    return data


def _anchor(data):
    if set(data)!={"algorithm","modulus","exponent","key_id"} or data["algorithm"]!="RSA-PKCS1-SHA256":
        raise ValueError("Invalid release signing anchor.")
    modulus=data["modulus"]
    if not isinstance(modulus,str) or not re.fullmatch(r"[0-9a-f]{768}",modulus):
        raise ValueError("Invalid release signing modulus.")
    n=bytes.fromhex(modulus)
    if not n[0]&128 or not n[-1]&1 or type(data["exponent"]) is not int or data["exponent"]!=65537:
        raise ValueError("Invalid release signing key.")
    exponent=b"\x01\x00\x01"
    key_id=hashlib.sha256(n+exponent).hexdigest()
    if data["key_id"]!=key_id: raise ValueError("Invalid release signing key ID.")
    return n,exponent,key_id


def _verify_cng(modulus,exponent,payload,signature):
    """Windows CNG, imported public RSA key only. Fail closed, no Python crypto fallback."""
    if os.name!="nt" or len(signature)!=SIG_SIZE: return False
    try:
        bcrypt=ctypes.WinDLL("bcrypt.dll",use_last_error=True,winmode=0x800)
        handle=ctypes.c_void_p
        U=ctypes.c_ulong
        L=ctypes.c_long
        P=ctypes.c_void_p
        W=ctypes.c_wchar_p
        def fn(name,args):
            f=getattr(bcrypt,name);f.argtypes=args;f.restype=L;return f
        open_alg=fn("BCryptOpenAlgorithmProvider",[ctypes.POINTER(handle),W,W,U])
        import_key=fn("BCryptImportKeyPair",[handle,handle,W,ctypes.POINTER(handle),P,U,U])
        verify=fn("BCryptVerifySignature",[handle,P,P,U,P,U,U])
        destroy=fn("BCryptDestroyKey",[handle])
        close=fn("BCryptCloseAlgorithmProvider",[handle,U])
        class PKCS1(ctypes.Structure):
            _fields_=[("pszAlgId",W)]
        provider,key=handle(),handle()
        try:
            if open_alg(ctypes.byref(provider),"RSA",None,0)!=0:return False
            blob=struct.pack("<6I",0x31415352,3072,len(exponent),len(modulus),0,0)+exponent+modulus
            buf=ctypes.create_string_buffer(blob)
            if import_key(provider,None,"RSAPUBLICBLOB",ctypes.byref(key),buf,len(blob),0)!=0:return False
            digest=ctypes.create_string_buffer(hashlib.sha256(payload).digest())
            sig=ctypes.create_string_buffer(signature)
            options=PKCS1("SHA256")
            return verify(key,ctypes.byref(options),digest,32,sig,len(signature),2)==0
        finally:
            if key.value:destroy(key)
            if provider.value:close(provider,0)
    except (AttributeError,OSError,ValueError,TypeError,ctypes.ArgumentError):
        return False


def _validate_manifest(raw,sig,current,*,anchor_data=None):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_MANIFEST or not isinstance(sig,bytes) or len(sig)!=SIG_SIZE:
        raise ValueError("The release has no valid update signature.")
    manifest=_strict_json(raw)
    if set(manifest)!=_FIELDS or raw!=_canonical(manifest) or type(manifest["schema"]) is not int or manifest["schema"]!=1:
        raise ValueError("Invalid signed update manifest.")
    n,e,k=_anchor(_read_anchor() if anchor_data is None else anchor_data)
    if (manifest["repository"]!=REPOSITORY or manifest["channel"]!="stable"
            or manifest["asset"]!=SETUP or manifest["key_id"]!=k
            or type(manifest["size"]) is not int or not MIN_SETUP<=manifest["size"]<=MAX_SETUP
            or not _digest_hex(manifest["sha256"]) or _version(manifest["version"])<=_version(current)):
        raise ValueError("Signed update does not match this app or is not newer.")
    if not _verify_cng(n,e,raw,sig):
        raise ValueError("Release signature verification failed. No installer was launched.")
    return manifest


class _Redirect(HTTPRedirectHandler):
    def __init__(self,hosts):
        super().__init__();self.hosts=frozenset(hosts)
    def valid(self,url):
        p=urlsplit(url)
        return p.scheme=="https" and p.hostname in self.hosts and p.username is None and p.password is None and p.port in (None,443)
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not self.valid(newurl):raise ValueError("Unexpected update download redirect.")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _open(url,hosts,accept):
    redir=_Redirect(hosts)
    if not redir.valid(url):raise ValueError("Unexpected update source.")
    request=Request(url,headers={"User-Agent":"RiftDesk-signed-updater/1","Accept":accept,"Accept-Encoding":"identity"})
    response=build_opener(redir).open(request,timeout=25)
    try:
        if (not redir.valid(response.geturl()) or response.status!=200
                or response.headers.get("Content-Encoding","identity")!="identity"):
            raise ValueError("Unexpected update download response.")
        return response
    except BaseException:
        response.close();raise


def _metadata():
    try:
        with _open(API_URL,{"api.github.com"},"application/vnd.github+json") as r: raw=r.read(MAX_METADATA+1)
    except (HTTPError,URLError,TimeoutError,OSError) as exc:
        if isinstance(exc,HTTPError):exc.close()
        raise ValueError("Signed release information is unavailable. Try again later.") from None
    if len(raw)>MAX_METADATA:raise ValueError("Release metadata is too large.")
    return _strict_json(raw)


def _asset(assets,name,limit,minimum=1):
    found=[a for a in assets if isinstance(a,dict) and a.get("name")==name]
    if len(found)!=1:raise ValueError("This release has no unique signed update package. Use the official release page.")
    a=found[0]
    digest=a.get("digest")
    size=a.get("size"); aid=a.get("id")
    if (type(size) is not int or not minimum<=size<=limit or type(aid) is not int or not 0<aid<2**63
            or a.get("state")!="uploaded" or not isinstance(digest,str) or not digest.startswith("sha256:")
            or not _digest_hex(digest[7:])):
        raise ValueError("Invalid signed release asset metadata.")
    return size,digest[7:],aid


def _download_url(version,name):
    _version(version)
    if name not in (SETUP,MANIFEST,SIGNATURE):raise ValueError("Invalid update asset name.")
    return RELEASE_URL+"/download/v"+version+"/"+name


def _asset_open(version,name,size):
    r=_open(_download_url(version,name),{"github.com","release-assets.githubusercontent.com"},"application/octet-stream")
    try:
        if urlsplit(r.geturl()).hostname!="release-assets.githubusercontent.com" or int(r.headers.get("Content-Length","-1"))!=size:
            raise ValueError("Signed update file length or origin did not match.")
        return r
    except (TypeError,ValueError):
        r.close();raise ValueError("Signed update file length or origin did not match.") from None


def _small(version,name,spec):
    size,digest,_=spec
    try:
        with _asset_open(version,name,size) as r: raw=r.read(size+1)
    except (HTTPError,URLError,TimeoutError,OSError) as exc:
        if isinstance(exc,HTTPError):exc.close()
        raise ValueError("Could not download signed release metadata.") from None
    if len(raw)!=size or hashlib.sha256(raw).hexdigest()!=digest:raise ValueError("Release metadata did not match its declared identity.")
    return raw


@dataclass(frozen=True)
class SignedUpdate:
    current: str
    version: str
    size: int
    sha256: str
    asset_id: int
    manifest: bytes
    signature: bytes
    @property
    def release_url(self):
        _version(self.version)
        return RELEASE_URL+"/tag/v"+self.version


def check_signed_update(current=None):
    current=_current(current);data=_metadata()
    if data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("Only stable published releases are supported.")
    tag=data.get("tag_name")
    if not isinstance(tag,str) or not tag.startswith("v"):raise ValueError("Invalid stable release tag.")
    version=tag[1:]
    if _version(version)<=_version(current):return None
    assets=data.get("assets")
    if not isinstance(assets,list) or len(assets)>256:raise ValueError("Invalid release assets.")
    setup=_asset(assets,SETUP,MAX_SETUP,MIN_SETUP)
    manifest=_asset(assets,MANIFEST,MAX_MANIFEST)
    signature=_asset(assets,SIGNATURE,SIG_SIZE,SIG_SIZE)
    if len({setup[2],manifest[2],signature[2]})!=3:raise ValueError("Ambiguous update assets.")
    raw=_small(version,MANIFEST,manifest);sig=_small(version,SIGNATURE,signature)
    fields=_validate_manifest(raw,sig,current)
    if fields["version"]!=version or (fields["size"],fields["sha256"])!=setup[:2]:
        raise ValueError("Signed release manifest and GitHub asset metadata disagree.")
    return SignedUpdate(current,version,*setup[:2],setup[2],raw,sig)


def _validate_offer(update):
    if not isinstance(update,SignedUpdate):raise ValueError("Invalid signed update offer.")
    current=_current()
    if update.current!=current:raise ValueError("Update offer expired. Check for updates again.")
    m=_validate_manifest(update.manifest,update.signature,current)
    if (m["version"],m["size"],m["sha256"])!=(update.version,update.size,update.sha256):
        raise ValueError("Update offer changed. Check again.")
    return m


def _verify_setup(path,update):
    path=_safe_file(path)
    info=path.lstat()
    if info.st_nlink!=1 or info.st_size!=update.size:
        raise ValueError("Staged setup is not the approved regular file.")
    with path.open("rb") as file:
        if file.read(2)!=b"MZ":raise ValueError("Signed setup is not a Windows executable.")
        file.seek(0)
        if hashlib.file_digest(file,"sha256").hexdigest()!=update.sha256:
            raise ValueError("Downloaded setup failed the signed SHA-256 verification.")
        file.seek(0)
        try:
            with ZipFile(file) as z:
                names=z.namelist()
                if len(names)>512 or len(names)!=len({n.lower() for n in names}):raise ValueError("Ambiguous setup inventory.")
                if not {"VERSION","public_setup.json","release-signing-public.json"}.issubset(names):
                    raise ValueError("Signed release is not a compatible public setup.")
                def small(name,limit):
                    entry=z.getinfo(name)
                    if not 0<entry.file_size<=limit or entry.flag_bits&1:raise ValueError("Invalid setup metadata.")
                    return z.read(name)
                if small("VERSION",64).decode("ascii").strip()!=update.version:raise ValueError("Signed setup version mismatch.")
                marker=_strict_json(small("public_setup.json",8192))
                if type(marker.get("schema")) is not int or marker["schema"]!=1 or marker.get("version")!=update.version:
                    raise ValueError("Wrong public setup marker.")
                if _anchor(_strict_json(small("release-signing-public.json",4096)))!=_anchor(_read_anchor()):
                    raise ValueError("Signed setup has a different release signing key.")
        except (BadZipFile,KeyError,UnicodeError,OSError) as exc:
            raise ValueError("Invalid signed public setup payload.") from exc
    after=path.lstat()
    if (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_nlink)!=(
            after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_nlink):
        raise ValueError("Signed setup changed during verification.")
    return path


def _check_cancel(cancelled):
    if cancelled and cancelled():raise InterruptedError("Update download cancelled.")


def _default_home():
    return Path(os.environ["LOCALAPPDATA"])/"RiftDesk"/"SignedUpdates"


def verify_staged_update(update,path):
    """Call on worker immediately before explicit launch. No execution here."""
    _validate_offer(update)
    path=Path(path)
    parent=_safe_dir(path.parent)
    if path.name!=SETUP or not re.fullmatch(r"signed-update-[a-z0-9_]{8,32}",parent.name):
        raise ValueError("Unexpected signed update staging path.")
    if set(p.name for p in parent.iterdir())!={SETUP}:raise ValueError("Unexpected files beside signed setup.")
    return _verify_setup(path,update)


def download_verified_update(update,*,progress=None,cancelled=None,home=None):
    """Download only after explicit consent. Return a freshly verified local setup."""
    _validate_offer(update);_check_cancel(cancelled)
    home=_safe_dir(Path(home) if home is not None else _default_home(),create=True)
    if shutil.disk_usage(home).free < update.size+1024**2:raise ValueError("Not enough space to download the signed setup.")
    stage=Path(tempfile.mkdtemp(prefix="signed-update-",dir=home))
    path=stage/SETUP
    try:
        _safe_dir(stage)
        received=0;digest=hashlib.sha256();deadline=time.monotonic()+1800
        try:
            with _asset_open(update.version,SETUP,update.size) as response, path.open("xb") as dest:
                while received<update.size:
                    _check_cancel(cancelled)
                    if time.monotonic()>deadline:raise TimeoutError("Update download timed out.")
                    chunk=response.read(min(1024**2,update.size-received))
                    if not chunk:raise ValueError("Signed setup download ended early.")
                    dest.write(chunk);digest.update(chunk);received+=len(chunk)
                    if progress:progress(received,update.size)
                if response.read(1):raise ValueError("Signed setup exceeded its expected size.")
                dest.flush();os.fsync(dest.fileno())
        except InterruptedError:
            raise
        except (HTTPError,URLError,TimeoutError,OSError) as exc:
            if isinstance(exc,HTTPError):exc.close()
            raise ValueError("Could not download signed setup. Existing app is unchanged.") from None
        if digest.hexdigest()!=update.sha256:raise ValueError("Downloaded setup failed signed SHA-256 verification.")
        _check_cancel(cancelled)
        verified=verify_staged_update(update,path)
        _check_cancel(cancelled)
        parent_stat=stage.lstat()
        file_stat=verified.lstat()
        with _OWNED_LOCK:
            _OWNED_STAGES[str(verified)]=(update,(parent_stat.st_dev,parent_stat.st_ino),(file_stat.st_dev,file_stat.st_ino))
        return verified
    except BaseException:
        # Remove only our own regular staged file/empty folder, never arbitrary
        # directory contents, even if another process touched the staging path.
        try:
            _safe_dir(stage)
            if path.exists():
                if _safe_file(path).lstat().st_nlink==1:path.unlink()
            stage.rmdir()
        except (ValueError,OSError):pass
        raise



@contextmanager
def verified_launch_guard(update,path):
    """Hold a Windows read/share-read lock across the caller's explicit launch.

    This prevents normal concurrent writes/deletion while verifying and handing
    the file to CreateProcess. Same-account malicious code is not sandboxed.
    """
    if os.name!="nt":raise ValueError("Signed setup launch requires Windows.")
    path=Path(path)
    _safe_file(path)
    kernel=ctypes.WinDLL("kernel32.dll",use_last_error=True,winmode=0x800)
    create=kernel.CreateFileW
    create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                     wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    create.restype=wintypes.HANDLE
    close=kernel.CloseHandle;close.argtypes=[wintypes.HANDLE];close.restype=wintypes.BOOL
    # GENERIC_READ, share READ only, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle=create(str(path),0x80000000,1,None,3,0x00200000,None)
    if handle in (None,ctypes.c_void_p(-1).value):
        raise ValueError("Could not hold the signed setup safely for launch. Download it again.")
    try:
        yield verify_staged_update(update,path)
    finally:
        close(handle)


def discard_verified_update(update,path):
    """Discard only an exact verified stage created by this process.

    Returns False rather than deleting changed, unowned, or unexpected data.
    The Windows delete disposition is applied to the verified file handle, not
    a path that can be exchanged between verification and deletion.
    """
    if os.name!="nt":return False
    path=Path(path)
    with _OWNED_LOCK:
        owned=_OWNED_STAGES.get(str(path))
        if owned is None or owned[0]!=update:return False
        _OWNED_STAGES.pop(str(path),None)
    _,parent_id,file_id=owned
    try:
        _validate_offer(update)
        parent=_safe_dir(path.parent)
        info=parent.lstat()
        if (info.st_dev,info.st_ino)!=parent_id or set(p.name for p in parent.iterdir())!={SETUP}:
            return False
        _safe_file(path)
        import msvcrt
        kernel=ctypes.WinDLL("kernel32.dll",use_last_error=True,winmode=0x800)
        create=kernel.CreateFileW
        create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                         wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        create.restype=wintypes.HANDLE
        close=kernel.CloseHandle;close.argtypes=[wintypes.HANDLE];close.restype=wintypes.BOOL
        dispose=kernel.SetFileInformationByHandle
        dispose.argtypes=[wintypes.HANDLE,ctypes.c_int,wintypes.LPVOID,wintypes.DWORD]
        dispose.restype=wintypes.BOOL
        # GENERIC_READ | DELETE, share READ only, OPEN_EXISTING, no reparse follow.
        handle=create(str(path),0x80010000,1,None,3,0x00200000,None)
        if handle in (None,ctypes.c_void_p(-1).value):return False
        try:
            fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
        except OSError:
            close(handle);return False
        with os.fdopen(fd,"rb") as stream:
            st=os.fstat(stream.fileno())
            if ((st.st_dev,st.st_ino)!=file_id or st.st_nlink!=1 or st.st_size!=update.size
                    or getattr(st,"st_file_attributes",0)&0x400):
                return False
            if hashlib.file_digest(stream,"sha256").hexdigest()!=update.sha256:return False
            # FILE_DISPOSITION_INFO has BOOLEAN DeleteFile (1 byte).
            delete=ctypes.c_ubyte(1)
            if not dispose(handle,4,ctypes.byref(delete),ctypes.sizeof(delete)):return False
        # The original owned handle is closed; remove only its original empty directory.
        info=_safe_dir(parent).lstat()
        if (info.st_dev,info.st_ino)==parent_id and not any(parent.iterdir()):
            parent.rmdir()
        return True
    except (ValueError,OSError,AttributeError,ctypes.ArgumentError):
        return False
