"""Offline signed-update regression and real ephemeral Windows CNG test."""
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import signed_updates as s


def digest(data):return hashlib.sha256(data).hexdigest()


def make_key_and_sig(data):
    """Ephemeral QA key in BCrypt provider; never accesses release keys."""
    lib=ctypes.WinDLL("bcrypt.dll",winmode=0x800)
    H=ctypes.c_void_p;P=ctypes.c_void_p;U=ctypes.c_ulong;L=ctypes.c_long;W=ctypes.c_wchar_p
    def fn(name,args):
        f=getattr(lib,name);f.argtypes=args;f.restype=L;return f
    def ok(result):
        if result:raise RuntimeError(f"CNG test failed: {result}")
    open_=fn("BCryptOpenAlgorithmProvider",[ctypes.POINTER(H),W,W,U])
    generate=fn("BCryptGenerateKeyPair",[H,ctypes.POINTER(H),U,U])
    finalize=fn("BCryptFinalizeKeyPair",[H,U])
    export=fn("BCryptExportKey",[H,H,W,P,U,ctypes.POINTER(U),U])
    sign=fn("BCryptSignHash",[H,P,P,U,P,U,ctypes.POINTER(U),U])
    destroy=fn("BCryptDestroyKey",[H]);close=fn("BCryptCloseAlgorithmProvider",[H,U])
    class Info(ctypes.Structure):_fields_=[("alg",W)]
    provider,key=H(),H()
    try:
        ok(open_(ctypes.byref(provider),"RSA",None,0))
        ok(generate(provider,ctypes.byref(key),3072,0));ok(finalize(key,0))
        length=U();ok(export(key,None,"RSAPUBLICBLOB",None,0,ctypes.byref(length),0))
        blob=ctypes.create_string_buffer(length.value)
        ok(export(key,None,"RSAPUBLICBLOB",blob,len(blob),ctypes.byref(length),0))
        _,bits,elen,nlen,_,_=struct.unpack_from("<6I",blob.raw)
        e=blob.raw[24:24+elen];n=blob.raw[24+elen:24+elen+nlen]
        sig=ctypes.create_string_buffer(bits//8);h=ctypes.create_string_buffer(hashlib.sha256(data).digest())
        options=Info("SHA256")
        ok(sign(key,ctypes.byref(options),h,32,sig,len(sig),ctypes.byref(length),2))
        return n,e,sig.raw
    finally:
        if key.value:destroy(key)
        if provider.value:close(provider,0)


class Response(io.BytesIO):
    def __init__(self,body):super().__init__(body)


class SignedUpdatesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n=bytes.fromhex("81"+"34"*382+"35")
        cls.e=b"\x01\x00\x01"
        cls.anchor={"algorithm":"RSA-PKCS1-SHA256","modulus":cls.n.hex(),"exponent":65537,
                    "key_id":digest(cls.n+cls.e)}
        cls.sig=b"a"*384
        payload=io.BytesIO(b"MZ"+b"\x00"*1500)
        with ZipFile(payload,"a") as z:
            z.writestr("VERSION","1.9.0\n")
            z.writestr("public_setup.json", '{"schema":1,"version":"1.9.0","helpers":{}}')
            z.writestr("release-signing-public.json",s._canonical(cls.anchor))
        cls.setup=payload.getvalue()
        cls.manifest={"schema":1,"repository":s.REPOSITORY,"version":"1.9.0","channel":"stable","asset":s.SETUP,
                      "size":len(cls.setup),"sha256":digest(cls.setup),"key_id":cls.anchor["key_id"]}
        cls.raw=s._canonical(cls.manifest)
        cls.offer=s.SignedUpdate("1.0.2","1.9.0",len(cls.setup),digest(cls.setup),1,cls.raw,cls.sig)
    def setUp(self):
        for p in (patch.object(s,"_current",side_effect=lambda current=None:current or "1.0.2"),
                  patch.object(s,"_read_anchor",return_value=self.anchor),
                  patch.object(s,"_verify_cng",side_effect=lambda n,e,raw,sig:raw==self.raw and sig==self.sig)):
            p.start();self.addCleanup(p.stop)
    def metadata(self):
        def asset(name,body,aid):return {"name":name,"id":aid,"size":len(body),"digest":"sha256:"+digest(body),"state":"uploaded"}
        return {"draft":False,"prerelease":False,"tag_name":"v1.9.0","assets":[
            asset(s.SETUP,self.setup,1),asset(s.MANIFEST,self.raw,2),asset(s.SIGNATURE,self.sig,3)]}
    def test_check_and_metadata_agreement(self):
        with patch.object(s,"_metadata",return_value=self.metadata()),patch.object(s,"_small",side_effect=[self.raw,self.sig]):
            self.assertEqual(s.check_signed_update(),self.offer)
        m=self.metadata();m["assets"][0]["digest"]="sha256:"+"a"*64
        with patch.object(s,"_metadata",return_value=m),patch.object(s,"_small",side_effect=[self.raw,self.sig]):
            with self.assertRaises(ValueError):s.check_signed_update()
    def test_compromised_repo_forgery(self):
        fake=dict(self.manifest,sha256="f"*64);raw=s._canonical(fake)
        m=self.metadata();m["assets"][0]["digest"]="sha256:"+"f"*64
        m["assets"][1]["size"]=len(raw);m["assets"][1]["digest"]="sha256:"+digest(raw)
        with patch.object(s,"_metadata",return_value=m),patch.object(s,"_small",side_effect=[raw,self.sig]):
            with self.assertRaisesRegex(ValueError,"signature verification failed"):s.check_signed_update()
    def test_replay_downgrade(self):
        with patch.object(s,"_metadata",return_value=self.metadata()),patch.object(s,"_small") as small:
            self.assertIsNone(s.check_signed_update("1.9.0"));self.assertIsNone(s.check_signed_update("2.0.0"));small.assert_not_called()
        with self.assertRaises(ValueError):s._validate_manifest(self.raw,self.sig,"2.0.0")
    def test_duplicate_invalid_signature_and_metadata(self):
        for change in ("duplicate","draft","unsigned","wrong_tag","bool_size"):
            m=self.metadata()
            if change=="duplicate":m["assets"].append(m["assets"][0])
            if change=="draft":m["draft"]=True
            if change=="unsigned":m["assets"].pop()
            if change=="wrong_tag":m["tag_name"]="v1.9.0-rc"
            if change=="bool_size":m["assets"][0]["size"]=True
            with patch.object(s,"_metadata",return_value=m):
                with self.assertRaises(ValueError):s.check_signed_update()
        with self.assertRaises(ValueError):s._validate_manifest(self.raw,b"x"*384,"1.0.2")
        with self.assertRaises(ValueError):s._strict_json(b'{"a":1,"a":2}')
        with self.assertRaises(ValueError):s._validate_manifest(self.raw+b"\n",self.sig,"1.0.2")
    def test_redirect_host_policy(self):
        r=s._Redirect({"github.com","release-assets.githubusercontent.com"})
        for url in ("http://github.com/x","https://github.com.evil/x","https://foo@github.com/x","https://github.com:444/x"):
            self.assertFalse(r.valid(url))
        self.assertTrue(r.valid("https://release-assets.githubusercontent.com/releases/123"))
    def test_verified_stage_and_tamper(self):
        with tempfile.TemporaryDirectory() as home:
            progress=[]
            with patch.object(s,"_asset_open",return_value=Response(self.setup)):
                p=s.download_verified_update(self.offer,home=home,progress=lambda a,b:progress.append((a,b)))
            self.assertEqual(s.verify_staged_update(self.offer,p),p)
            self.assertEqual(progress[-1],(len(self.setup),len(self.setup)))
            p.write_bytes(b"X"+self.setup[1:])
            with self.assertRaises(ValueError):s.verify_staged_update(self.offer,p)
    def test_extra_sibling_hardlink_and_cancel_or_corrupt_download(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.object(s,"_asset_open",return_value=Response(self.setup)):
                p=s.download_verified_update(self.offer,home=home)
            evil=p.parent/"side.dll";evil.write_bytes(b"x")
            with self.assertRaises(ValueError):s.verify_staged_update(self.offer,p)
            evil.unlink()
            link=Path(home)/"alias.exe";os.link(p,link)
            try:
                with self.assertRaises(ValueError):s.verify_staged_update(self.offer,p)
            finally:link.unlink()
        for kind in ("corrupt","cancel"):
            with tempfile.TemporaryDirectory() as home:
                stop=[False]
                body=self.setup if kind=="cancel" else self.setup[:-1]+b"X"
                with patch.object(s,"_asset_open",return_value=Response(body)):
                    with self.assertRaises(InterruptedError if kind=="cancel" else ValueError):
                        s.download_verified_update(self.offer,home=home,progress=lambda a,b:stop.__setitem__(0,kind=="cancel"),cancelled=lambda:stop[0])
                self.assertEqual(list(Path(home).iterdir()),[])
    def test_launch_guard_blocks_normal_concurrent_write(self):
        if os.name!="nt":self.skipTest("Windows only")
        with tempfile.TemporaryDirectory() as home:
            with patch.object(s,"_asset_open",return_value=Response(self.setup)):
                p=s.download_verified_update(self.offer,home=home)
            with s.verified_launch_guard(self.offer,p) as checked:
                self.assertEqual(checked,p)
                with self.assertRaises(OSError):p.write_bytes(b"tamper")
                with self.assertRaises(OSError):p.unlink()
            self.assertEqual(p.read_bytes(),self.setup)
    def test_discard_only_owned_unchanged_stage(self):
        if os.name!="nt":self.skipTest("Windows only")
        with tempfile.TemporaryDirectory() as home:
            with patch.object(s,"_asset_open",return_value=Response(self.setup)):
                p=s.download_verified_update(self.offer,home=home)
            self.assertTrue(s.discard_verified_update(self.offer,p))
            self.assertFalse(p.exists());self.assertFalse(p.parent.exists())
            self.assertFalse(s.discard_verified_update(self.offer,p))
            other=Path(home)/"unowned.exe";other.write_bytes(self.setup)
            self.assertFalse(s.discard_verified_update(self.offer,other));self.assertTrue(other.exists())
            with patch.object(s,"_asset_open",return_value=Response(self.setup)):
                p=s.download_verified_update(self.offer,home=home)
            p.write_bytes(b"X"+self.setup[1:])
            self.assertFalse(s.discard_verified_update(self.offer,p));self.assertTrue(p.exists())
    def test_real_ephemeral_cng(self):
        if os.name!="nt":self.skipTest("Windows CNG only")
        data=b"QA manifest, not a production signature"
        n,e,sig=make_key_and_sig(data)
        # Restore real function for this test from fresh module globals by unpatching only verifier.
        verify=s._verify_cng
        real=verify._mock_wraps if getattr(verify,"_mock_wraps",None) else REAL_VERIFY
        self.assertTrue(real(n,e,data,sig))
        self.assertFalse(real(n,e,data+b"!",sig))
        self.assertFalse(real(n,e,data,bytes([sig[0]^1])+sig[1:]))


REAL_VERIFY=s._verify_cng

if __name__=="__main__":unittest.main()
