"""Provider setup regressions; no external downloads, commands or system changes."""
import binascii
import hashlib
import io
import json
import os
import stat
import struct
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import zlib

import rife_dependency as r


def pe64(extra=b""):
    return b"MZ"+bytes(58)+struct.pack("<I",64)+b"PE\0\0\x64\x86"+extra


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.home=self.root/"deps"
        r._HASH_CACHE.clear()

    def test_all_five_models_only_and_bounded_ranges(self):
        models={m[0].split("/")[0] for m in r.SUITE_MEMBERS if "/" in m[0]}
        self.assertEqual(models,{"rife-v4.26","rife-v4.25","rife-v4.25-heavy","rife-v4.25-lite","rife-v4.26-large"})
        self.assertEqual(len(r.SUITE_MEMBERS),13)
        self.assertEqual(r.RIFE_SUITE_FETCH_BYTES,85161014)
        for a,b in r._SUITE_RANGES:
            self.assertTrue(0<=a<=b<r.ASSET_BYTES)
            self.assertLess(b-a+1,48*1024**2)
        for m in r.SUITE_MEMBERS:
            self.assertIn(m[0],r.MEMBER_SHA256)
            self.assertEqual(len(r.MEMBER_SHA256[m[0]]),64)
            self.assertNotIn("..",r._rife_relative(m).parts)

    def test_http_range_outside_manifest_rejected_before_network(self):
        service=r._Ranges(lambda *_:None,lambda:False)
        with patch.object(service,"open") as op:
            with self.assertRaisesRegex(ValueError,"Unapproved"):
                service.get(0,r.ASSET_BYTES-1)
            op.assert_not_called()

    def test_member_exact_crc_sha_and_path(self):
        name="test.bin";payload=b"approved bytes"
        compressed=zlib.compress(payload,wbits=-15);crc=binascii.crc32(payload)
        rawname=(r.ZIP_PREFIX+name).encode()
        header=struct.pack("<4s5H3I2H",b"PK\x03\x04",20,0,8,0,0,crc,
                           len(compressed),len(payload),len(rawname),0)
        member=(name,10,len(compressed),len(payload),crc)
        data=header+rawname+compressed
        with patch.dict(r.MEMBER_SHA256,{name:hashlib.sha256(payload).hexdigest()}):
            self.assertEqual(r._member(data,10,member),payload)
            with self.assertRaises(ValueError):
                r._member(data,11,member)
            with self.assertRaises(ValueError):
                r._member(header+b"X"+rawname[1:]+compressed,10,member)
        with patch.dict(r.MEMBER_SHA256,{name:"0"*64}):
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                r._member(data,10,member)

    def test_rife_suite_atomic_staging_mocked(self):
        class Fake:
            def __init__(self,*a,**kw):pass
            def check(self):pass
            def get(self,*a):return b"x"
        mock_members=tuple((m[0],m[1],m[2],len(m[0].encode()),m[4]) for m in r.SUITE_MEMBERS)
        mock_sha={m[0]:hashlib.sha256(m[0].encode()).hexdigest() for m in mock_members}
        with patch.object(r,"_Ranges",Fake),patch.object(r,"_check_index"),patch.object(r,"_check_free"),patch.object(r,"_member",lambda data,start,m:m[0].encode()),patch.object(r,"SUITE_MEMBERS",mock_members),patch.dict(r.MEMBER_SHA256,mock_sha):
            dest=r.install_rife_suite(self.home)
        self.assertEqual(dest,r.rife_suite_root(self.home))
        for m in r.SUITE_MEMBERS:
            self.assertEqual((dest/r._rife_relative(m)).read_bytes(),m[0].encode())
        self.assertTrue((dest/"SOURCE.json").is_file())
        self.assertFalse(list(self.home.glob(".rift-provider-*")))

    def test_rife_conflict_preserves_user_files_and_cancel_cleanup(self):
        dest=r.rife_suite_root(self.home);dest.mkdir(parents=True)
        (dest/"user.txt").write_text("keep")
        with self.assertRaisesRegex(ValueError,"not overwritten"):
            r.install_rife_suite(self.home)
        self.assertEqual((dest/"user.txt").read_text(),"keep")
        home=self.root/"cancel"
        class Fake:
            def __init__(self,*a,**kw):pass
            def get(self,*a):raise InterruptedError("Cancelled")
        with patch.object(r,"_Ranges",Fake),patch.object(r,"_check_free"):
            with self.assertRaises(InterruptedError):
                r.install_rife_suite(home)
        self.assertFalse(r.rife_suite_root(home).exists())
        self.assertFalse(list(home.glob(".rift-provider-*")))

    def archive(self,path,*,bad=False,duplicate=False):
        payloads={"ffmpeg.exe":pe64(b"ffmpeg"),"ffprobe.exe":pe64(b"probe")}
        specs={n:(len(v),hashlib.sha256(v).hexdigest()) for n,v in payloads.items()}
        with ZipFile(path,"w") as archive:
            for n,v in payloads.items():
                archive.writestr("ffmpeg-8.1.1-full_build/bin/"+n,v+(b"x" if bad else b""))
            archive.writestr("ffmpeg-8.1.1-full_build/LICENSE","original license")
            archive.writestr("../../untrusted-file","never extracted")
            if duplicate:
                archive.writestr("ffmpeg-8.1.1-full_build/bin/ffmpeg.exe",payloads["ffmpeg.exe"])
        return specs,payloads

    def test_ffmpeg_only_extracts_exact_selected_members(self):
        archive=self.root/"test.zip";specs,payloads=self.archive(archive)
        stage=self.root/"stage";stage.mkdir()
        with patch.dict(r.FFMPEG_MEMBER_SPECS,specs,clear=True),patch.object(r,"_check_free"):
            r._extract_ffmpeg_zip(archive,stage,lambda:False)
        for n,v in payloads.items():
            self.assertEqual((stage/"bin"/n).read_bytes(),v)
        self.assertEqual((stage/"LICENSE.txt").read_text(),"original license")
        self.assertFalse((self.root/"untrusted-file").exists())
        self.assertEqual(len(list(stage.rglob("*"))),4)

    def test_ffmpeg_zip_member_mismatch_aborts_atomic_publish(self):
        archive=self.root/"test.zip";specs,_=self.archive(archive,bad=True)
        def copy(path,report,stop):
            path.write_bytes(archive.read_bytes())
        with patch.dict(r.FFMPEG_MEMBER_SPECS,specs,clear=True),patch.object(r,"_check_free"),patch.object(r,"_download_ffmpeg_zip",copy):
            with self.assertRaisesRegex(ValueError,"invalid media tool"):
                r.install_ffmpeg(self.home)
        self.assertFalse(r.ffmpeg_root(self.home).exists())
        self.assertFalse(list(self.home.glob(".rift-provider-*")))

    def test_ffmpeg_full_zip_download_hash_and_cancel(self):
        data=b"small mocked archive"
        class Response(io.BytesIO):
            status=200
            headers={"Content-Length":str(len(data))}
            def geturl(self):return "https://release-assets.githubusercontent.com/example"
        def opener():return SimpleNamespace(open=lambda *_a,**_kw:Response(data))
        path=self.root/"mock.zip"
        with patch.object(r,"build_opener",lambda *a:opener()),patch.object(r,"_check_free"),patch.object(r,"FFMPEG_ZIP_SHA256",hashlib.sha256(data).hexdigest()):
            r._download_ffmpeg_zip(path,lambda *_:None,lambda:False)
        self.assertEqual(path.read_bytes(),data)
        with patch.object(r,"build_opener",lambda *a:opener()),patch.object(r,"_check_free"),patch.object(r,"FFMPEG_ZIP_SHA256","0"*64):
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                r._download_ffmpeg_zip(self.root/"wrong.zip",lambda *_:None,lambda:False)
        with patch.object(r,"build_opener",lambda *a:opener()),patch.object(r,"_check_free"):
            with self.assertRaises(InterruptedError):
                r._download_ffmpeg_zip(self.root/"cancel.zip",lambda *_:None,lambda:True)

    def test_path_candidate_never_auto_trusted_and_explicit_selection_hashes(self):
        folder=self.root/"selected";folder.mkdir()
        (folder/"ffmpeg.exe").write_bytes(pe64(b"a"))
        (folder/"ffprobe.exe").write_bytes(pe64(b"b"))
        with patch.object(r.shutil,"which",side_effect=lambda n:str(folder/n)):
            info=r.provider_status(self.home)
        self.assertFalse(info["ffmpeg_ready"])
        self.assertIsNone(info["ffmpeg"])
        self.assertIsNotNone(info["ffmpeg_candidate"])
        with self.assertRaisesRegex(ValueError,"Explicitly approve"):
            r.trust_ffmpeg_folder(folder,self.home)
        self.assertFalse((self.home/r._TRUST_FILE).exists())
        pair=r.trust_ffmpeg_folder(folder,self.home,allow_unverified=True)
        self.assertEqual(pair,(folder/"ffmpeg.exe",folder/"ffprobe.exe"))
        status=r.provider_status(self.home)
        self.assertTrue(status["ffmpeg_ready"]);self.assertFalse(status["ffmpeg_verified"])
        (folder/"ffprobe.exe").write_bytes(pe64(b"modified"))
        self.assertFalse(r.provider_status(self.home)["ffmpeg_ready"])

    def test_vapoursynth_user_managed_requires_consent_and_unchanged_hash(self):
        folder=self.root/"vs";folder.mkdir()
        vspipe=folder/"vspipe.exe";vspipe.write_bytes(pe64())
        plugin=folder/"librife_windows_x86-64.dll";plugin.write_bytes(pe64())
        model=folder/"rife-v4.26_ensembleFalse";model.mkdir()
        (model/"flownet.param").write_bytes(b"param")
        (model/"flownet.bin").write_bytes(b"weights")
        with self.assertRaisesRegex(ValueError,"Explicitly approve"):
            r.trust_vapoursynth(vspipe,plugin,model,self.home)
        r.trust_vapoursynth(vspipe,plugin,model,self.home,allow_unverified=True)
        self.assertTrue(r.provider_status(self.home)["vs_ready"])
        (model/"flownet.bin").write_bytes(b"changed")
        self.assertFalse(r.provider_status(self.home)["vs_ready"])

    def test_managed_rife_rejects_extra_dll_and_directory(self):
        dest=r.rife_suite_root(self.home)
        records=[];digests={}
        for m in r.SUITE_MEMBERS:
            payload=("approved-"+m[0]).encode()
            records.append((m[0],m[1],m[2],len(payload),m[4]))
            digests[m[0]]=hashlib.sha256(payload).hexdigest()
            path=dest/r._rife_relative(m)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(payload)
        (dest/"SOURCE.json").write_text("{}")
        with patch.object(r,"SUITE_MEMBERS",tuple(records)),patch.dict(r.MEMBER_SHA256,digests):
            info=r.provider_status(self.home)
            self.assertTrue(info["rife_ready"]);self.assertFalse(info["rife_error"])
            injected=dest/"bin"/"vulkan426"/"vulkan-1.dll"
            injected.write_bytes(b"untrusted")
            info=r.provider_status(self.home)
            self.assertFalse(info["rife_ready"]);self.assertTrue(info["rife_error"])
            with self.assertRaisesRegex(ValueError,"not overwritten"):
                r.install_rife_suite(self.home)
            self.assertEqual(injected.read_bytes(),b"untrusted")
            injected.unlink()
            stray=dest/"bin"/"vulkan426"/"other-tools";stray.mkdir()
            self.assertFalse(r.provider_status(self.home)["rife_ready"])

    def test_managed_ffmpeg_rejects_extra_dll_and_no_external_fallback(self):
        dest=r.ffmpeg_root(self.home);media=dest/"bin";media.mkdir(parents=True)
        for name in ("ffmpeg.exe","ffprobe.exe"):
            (media/name).write_bytes(pe64(name.encode()))
        (dest/"SOURCE.json").write_text("{}")
        (dest/"LICENSE.txt").write_text("publisher license")
        specs={n:(p.stat().st_size,hashlib.sha256(p.read_bytes()).hexdigest())
               for n in ("ffmpeg.exe","ffprobe.exe") for p in (media/n,)}
        external=self.root/"external";external.mkdir()
        for name in specs:
            (external/name).write_bytes(pe64(b"external"))
        with patch.dict(r.FFMPEG_MEMBER_SPECS,specs,clear=True):
            r.trust_ffmpeg_folder(external,self.home,allow_unverified=True)
            self.assertTrue(r.provider_status(self.home)["ffmpeg_verified"])
            injected=media/"version.dll";injected.write_bytes(b"injected")
            state=r.provider_status(self.home)
            self.assertFalse(state["ffmpeg_ready"]);self.assertIsNone(state["ffmpeg"])
            self.assertTrue(state["ffmpeg_error"])
            self.assertEqual(injected.read_bytes(),b"injected")
            with self.assertRaisesRegex(ValueError,"not overwritten"):
                r.install_ffmpeg(self.home)
            injected.unlink()
            (media/"unexpected-subfolder").mkdir()
            self.assertFalse(r.provider_status(self.home)["ffmpeg_ready"])

    def test_ancestor_reparse_rejected_before_child_access(self):
        parent=self.root/"junction";parent.mkdir()
        child=parent/"child";child.mkdir()
        original=Path.lstat;visited=[]
        def inspect(path,*a,**kw):
            visited.append(path)
            if path==parent:
                return SimpleNamespace(st_mode=stat.S_IFDIR,st_file_attributes=0x400)
            if path==child or parent in path.parents:
                self.fail("child accessed through a reparse point")
            return original(path,*a,**kw)
        with patch.object(Path,"lstat",inspect):
            with self.assertRaisesRegex(ValueError,"redirection"):
                r._safe_dir(child)
        self.assertIn(parent,visited);self.assertNotIn(child,visited)
        self.assertLess(visited.index(parent.parent),visited.index(parent))

    @unittest.skipUnless(os.name=="nt","Windows path rules")
    def test_unc_device_ads_and_mapped_drive_rejected_before_stat(self):
        with patch.object(Path,"lstat",side_effect=AssertionError("unsafe path inspected")),patch.object(r,"_windows_drive_type",return_value=4) as drive:
            with self.assertRaisesRegex(ValueError,"mapped network"):
                r._safe_dir(Path("Z:/mapped/folder"))
            drive.assert_called_once_with("Z:\\")
            drive.reset_mock()
            for path in (r"\\server\share\path",r"\\?\C:\folder",r"C:\folder\file:stream",r"C:\folder\CON.txt",r"C:relative",r"C:\folder\..\child"):
                with self.subTest(path=path):
                    with self.assertRaises(ValueError):
                        r._safe_dir(path)
            drive.assert_not_called()

    def test_external_even_pinned_requires_runtime_consent(self):
        external=self.root/"external";external.mkdir()
        for name in ("ffmpeg.exe","ffprobe.exe"):
            (external/name).write_bytes(pe64(name.encode()))
        specs={n:(p.stat().st_size,hashlib.sha256(p.read_bytes()).hexdigest())
               for n in ("ffmpeg.exe","ffprobe.exe") for p in (external/n,)}
        with patch.dict(r.FFMPEG_MEMBER_SPECS,specs,clear=True):
            with self.assertRaisesRegex(ValueError,"other DLLs"):
                r.trust_ffmpeg_folder(external,self.home)
            r.trust_ffmpeg_folder(external,self.home,allow_unverified=True)
            info=r.provider_status(self.home)
            self.assertTrue(info["ffmpeg_ready"])
            self.assertTrue(info["ffmpeg_external"])

    def test_staged_ffmpeg_extra_dll_fails_before_publish(self):
        archive=self.root/"test.zip";specs,_=self.archive(archive)
        original=r._extract_ffmpeg_zip
        def copy(path,report,stop):
            path.write_bytes(archive.read_bytes())
        def inject(*args):
            original(*args)
            (args[1]/"bin"/"version.dll").write_bytes(b"injected")
        with patch.dict(r.FFMPEG_MEMBER_SPECS,specs,clear=True),patch.object(r,"_check_free"),patch.object(r,"_download_ffmpeg_zip",copy),patch.object(r,"_extract_ffmpeg_zip",inject):
            with self.assertRaisesRegex(ValueError,"unexpected entries"):
                r.install_ffmpeg(self.home)
        self.assertFalse(r.ffmpeg_root(self.home).exists())
        self.assertFalse(list(self.home.glob(".rift-provider-*")))

    def test_default_status_rehashes_even_with_poisoned_stat_cache(self):
        dest=r.ffmpeg_root(self.home);media=dest/"bin";media.mkdir(parents=True)
        for name in ("ffmpeg.exe","ffprobe.exe"):
            (media/name).write_bytes(pe64(name.encode()))
        (dest/"SOURCE.json").write_text("{}");(dest/"LICENSE.txt").write_text("license")
        specs={n:(p.stat().st_size,hashlib.sha256(p.read_bytes()).hexdigest())
               for n in ("ffmpeg.exe","ffprobe.exe") for p in (media/n,)}
        with patch.dict(r.FFMPEG_MEMBER_SPECS,specs,clear=True):
            self.assertTrue(r.provider_status(self.home)["ffmpeg_ready"])
            victim=media/"ffmpeg.exe"
            content=victim.read_bytes();victim.write_bytes(content[:-1]+b"X")
            current=victim.stat()
            signature=(str(victim),current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns)
            r._HASH_CACHE[signature]=specs["ffmpeg.exe"][1]
            self.assertFalse(r.provider_status(self.home)["ffmpeg_ready"])

    def test_vs_provider_pins_all_direct_assets_and_disk_budget(self):
        self.assertEqual(r.VS_DOWNLOAD_BYTES,73913589)
        self.assertEqual(r.VS_INSTALLED_BYTES,68631760)
        self.assertEqual(r.VS_DISK_BYTES,145691077)
        self.assertEqual(len(r.VS_FILE_SPECS),26)
        self.assertEqual(len(r.VS_ASSETS),6)
        self.assertTrue(all(url.startswith("https://") and len(sha)==64 and size>0
                            for url,size,sha in r.VS_ASSETS.values()))
        self.assertTrue(all(not Path(n).is_absolute() and ".." not in Path(n).parts
                            for n in r.VS_FILE_SPECS))
        self.assertFalse(any(n.endswith(".py") or "/plugins/" in n for n in r.VS_FILE_SPECS))
        self.assertEqual(r.FFMPEG_DOWNLOAD_BYTES,252194496)
        with patch.object(r,"_check_free") as check:
            home=r.check_provider_space(10,self.home)
        self.assertEqual(home,self.home)
        check.assert_called_once_with(self.home,10)

    def test_vs_asset_pinned_length_hash_and_wrong_redirect(self):
        payload=b"verified fixture"
        class Response(io.BytesIO):
            status=200
            headers={"Content-Length":str(len(payload))}
            def geturl(self):return "https://release-assets.githubusercontent.com/fixture"
        url="https://github.com/test/release.zip"
        record=(url,len(payload),hashlib.sha256(payload).hexdigest())
        with patch.dict(r.VS_ASSETS,{"fixture.zip":record},clear=True),patch.object(r,"_check_free"),patch.object(r,"build_opener",return_value=SimpleNamespace(open=lambda *_a,**_kw:Response(payload))):
            dest=self.root/"fixture.zip"
            r._download_vs_asset("fixture.zip",dest,lambda *_:None,lambda:False)
            self.assertEqual(dest.read_bytes(),payload)
            with self.assertRaises(InterruptedError):
                r._download_vs_asset("fixture.zip",self.root/"cancel.zip",lambda *_:None,lambda:True)
        with patch.dict(r.VS_ASSETS,{"fixture.zip":(url,len(payload)+1,record[2])},clear=True),patch.object(r,"_check_free"),patch.object(r,"build_opener",return_value=SimpleNamespace(open=lambda *_a,**_kw:Response(payload))):
            with self.assertRaisesRegex(ValueError,"size"):
                r._download_vs_asset("fixture.zip",self.root/"wrong.zip",lambda *_:None,lambda:False)
        redir=r._VSRedirect({"github.com","release-assets.githubusercontent.com"})
        self.assertFalse(redir.valid("https://example.com/file"))
        self.assertFalse(redir.valid("http://github.com/file"))

    def test_vs_zip_selected_member_case_collision_rejected(self):
        data=b"approved";spec=(len(data),hashlib.sha256(data).hexdigest())
        archive=self.root/"test.zip"
        with ZipFile(archive,"w") as z:
            z.writestr("wheel/approved.dll",data)
            z.writestr("../untrusted.dll",b"never used")
        with ZipFile(archive) as z:self.assertEqual(r._zip_exact(z,"wheel/approved.dll",spec),data)
        collision=self.root/"collision.zip"
        with ZipFile(collision,"w") as z:
            z.writestr("wheel/approved.dll",data)
            z.writestr("wheel/APPROVED.dll",data)
        with ZipFile(collision) as z:
            with self.assertRaisesRegex(ValueError,"ambiguous"):
                r._zip_exact(z,"wheel/approved.dll",spec)

    def test_vs_atomic_mocked_install_strict_inventory_and_runtime_gate(self):
        payloads={"vspipe.exe":pe64(b"vspipe"),"imwri.dll":pe64(b"imwri"),
                  "librife_windows_x86-64.dll":pe64(b"rife"),
                  "rife-v4.26_ensembleFalse/flownet.param":b"param",
                  "rife-v4.26_ensembleFalse/flownet.bin":b"weights"}
        specs={name:(len(data),hashlib.sha256(data).hexdigest()) for name,data in payloads.items()}
        def fake_download(name,target,report,stop):target.write_bytes(b"mock")
        def fake_compose(archives,staging,private,system,stop):
            for name,data in payloads.items():
                dest=staging/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)
            (staging/"SOURCE.json").write_text("{}")
        with patch.dict(r.VS_FILE_SPECS,specs,clear=True),patch.object(r,"_check_free"),patch.object(r,"check_vapoursynth_prerequisites",return_value=self.root),patch.object(r,"_download_vs_asset",side_effect=fake_download),patch.object(r,"_compose_vs",side_effect=fake_compose):
            dest=r.install_vapoursynth(self.home)
            info=r.provider_status(self.home)
            self.assertTrue(info["vs_ready"]);self.assertFalse(info["vs_external"])
            self.assertEqual(info["vspipe"],dest/"vspipe.exe")
            with patch.object(r,"check_vapoursynth_prerequisites",side_effect=ValueError("Install Microsoft runtime")):
                info=r.provider_status(self.home)
                self.assertFalse(info["vs_ready"]);self.assertIn("Microsoft runtime",info["vs_error"])
            planted=dest/"evil.dll";planted.write_bytes(b"untrusted")
            self.assertFalse(r.provider_status(self.home)["vs_ready"])
            self.assertTrue(planted.exists())
            with self.assertRaisesRegex(ValueError,"not overwritten"):
                r.install_vapoursynth(self.home)
            planted.unlink()
            external=self.root/"hardlink";os.link(dest/"vspipe.exe",external)
            self.assertFalse(r.provider_status(self.home)["vs_ready"])
            self.assertTrue(external.exists())

    def test_vs_cancel_no_partial_and_missing_runtime_no_download(self):
        with patch.object(r,"check_vapoursynth_prerequisites",side_effect=ValueError("Microsoft runtime missing")),patch.object(r,"_download_vs_asset") as downloader:
            with self.assertRaisesRegex(ValueError,"runtime missing"):
                r.install_vapoursynth(self.home)
            downloader.assert_not_called()
        with patch.object(r,"check_vapoursynth_prerequisites",return_value=self.root),patch.object(r,"_check_free"),patch.object(r,"_download_vs_asset",side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                r.install_vapoursynth(self.home)
        self.assertFalse(r.vapoursynth_root(self.home).exists())
        self.assertFalse(list(self.home.glob(".rift-provider-*")))
