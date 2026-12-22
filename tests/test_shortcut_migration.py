"""Actual isolated Windows COM shortcut tests; never touches real user shortcuts."""
import os
import hashlib
import shutil
from zipfile import ZipFile
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(sys.platform=="win32","Windows shortcut COM")
class ShortcutMigration(unittest.TestCase):
    def test_repair_backup_conflict_and_duplicate_archive(self):
        windows=Path(os.environ["SystemRoot"]);csc=windows/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not csc.is_file():self.skipTest("Windows C# compiler missing")
        ps=windows/"System32/WindowsPowerShell/v1.0/powershell.exe"
        with tempfile.TemporaryDirectory(prefix="rift-shortcut-qa-") as d:
            p=Path(d);lib=p/"ShortcutQA.dll"
            subprocess.run([str(csc),"/nologo","/target:library","/define:PUBLIC_SETUP","/r:System.IO.Compression.dll","/r:System.Windows.Forms.dll","/r:System.Drawing.dll",f"/out:{lib}",str(ROOT/"launcher/Standalone.cs"),str(ROOT/"launcher/PublicRuntime.cs")],check=True,timeout=45)
            script=r"""
$ErrorActionPreference='Stop'
$base=$env:RIFT_SHORTCUT_QA
$a=[Reflection.Assembly]::LoadFile([IO.Path]::Combine($base,'ShortcutQA.dll'))
$t=$a.GetType('Standalone')
$flags=[Reflection.BindingFlags]'NonPublic,Static'
$r=$t.GetMethod('RepairLegacyShortcut',$flags)
$e=$t.GetMethod('EnsureDirectShortcut',$flags)
$d=$t.GetMethod('ArchiveDuplicateShortcut',$flags)
$id=$t.GetMethod('ReadShortcutIdentity',$flags)
$repairId=$t.GetMethod('RepairCurrentIdentity',$flags)
$old=[IO.Path]::Combine($base,'old.exe');$new=[IO.Path]::Combine($base,'new.exe');$other=[IO.Path]::Combine($base,'other.exe')
[IO.File]::WriteAllBytes($old,[byte[]](1,2,3));[IO.File]::WriteAllBytes($new,[byte[]](4,5,6));[IO.File]::WriteAllBytes($other,[byte[]](7,8,9))
$folder=[IO.Path]::Combine($base,'links');[IO.Directory]::CreateDirectory($folder)|Out-Null
$backup=[IO.Path]::Combine($base,'backups')
$shell=New-Object -ComObject WScript.Shell
function Get-FileHash($path) {
 $sha=[Security.Cryptography.SHA256]::Create()
 try { [PSCustomObject]@{Hash=[BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes([string]$path)))} } finally {$sha.Dispose()}
}
function New-Link($name,$target,$arguments='') {
 $path=[IO.Path]::Combine($folder,$name)
 $link=$shell.CreateShortcut($path);$link.TargetPath=$target;$link.Arguments=$arguments;$link.Description='qa original';$link.Save()
 [Runtime.InteropServices.Marshal]::FinalReleaseComObject($link)|Out-Null; return $path
}
function Invoke-Method($method,[string[]]$argv) { $args2=[object[]]::new($argv.Count);for($i=0;$i -lt $argv.Count;$i++){$args2[$i]=[string]$argv[$i]};$method.Invoke($null,$args2) }
function Read-Link($path) { $l=$shell.CreateShortcut($path);$v=@($l.TargetPath,$l.Arguments,$l.Description);[Runtime.InteropServices.Marshal]::FinalReleaseComObject($l)|Out-Null;return ,$v }
$legacy=New-Link 'RiftDesk.lnk' $old
$before=(Get-FileHash $legacy).Hash
if(!(Invoke-Method $r @($legacy,$old,$new,$backup))){throw 'repair failed'}
$v=Read-Link $legacy;if($v[0] -ne $new -or $v[1] -ne '' -or $v[2] -ne 'qa original'){throw 'repaired link invalid'}
$copies=@(Get-ChildItem -LiteralPath $backup -File);if($copies.Count -ne 1 -or (Get-FileHash $copies[0].FullName).Hash -ne $before){throw 'backup not exact'}
if(Invoke-Method $r @($legacy,$old,$new,$backup)){throw 'already repaired link changed'}
$custom=New-Link 'custom.lnk' $old '--portable';$customhash=(Get-FileHash $custom).Hash
if(Invoke-Method $r @($custom,$old,$new,$backup)){throw 'custom changed'}
if(Invoke-Method $e @($custom,$new)){throw 'custom overwritten'}
if((Get-FileHash $custom).Hash -ne $customhash){throw 'custom bytes changed'}
$unrelated=New-Link 'unrelated.lnk' $other;$unhash=(Get-FileHash $unrelated).Hash
if(Invoke-Method $r @($unrelated,$old,$new,$backup)){throw 'unrelated changed'}
if(Invoke-Method $e @($unrelated,$new)){throw 'unrelated overwritten'}
if((Get-FileHash $unrelated).Hash -ne $unhash){throw 'unrelated bytes changed'}
$direct=[IO.Path]::Combine($folder,'new-start.lnk')
if(!(Invoke-Method $e @($direct,$new))){throw 'new link creation failed'}
if((Read-Link $direct)[0] -ne $new){throw 'new link target invalid'}
if((Invoke-Method $id @($direct)) -ne 'RiftDesk.Desktop' -or (Invoke-Method $id @($legacy)) -ne 'RiftDesk.Desktop'){throw 'app identity missing'}
$current=New-Link 'existing-current.lnk' $new
$currenthash=(Get-FileHash $current).Hash
if(!(Invoke-Method $repairId @($current,$new,$backup)) -or (Invoke-Method $id @($current)) -ne 'RiftDesk.Desktop'){throw 'current identity repair failed'}
$fixedhash=(Get-FileHash $current).Hash
if(!(Invoke-Method $repairId @($current,$new,$backup)) -or (Get-FileHash $current).Hash -ne $fixedhash){throw 'identity repair not idempotent'}
if(Invoke-Method $repairId @($unrelated,$new,$backup)){throw 'unrelated identity changed'}
$dupe=New-Link 'RiftDesk (external tools).lnk' $new;$dupehash=(Get-FileHash $dupe).Hash
if(!(Invoke-Method $d @($dupe,$new,$backup)) -or (Test-Path -LiteralPath $dupe)){throw 'duplicate not archived'}
$copies=@(Get-ChildItem -LiteralPath $backup -File);if($copies.Count -ne 3 -or $dupehash -notin @($copies|ForEach-Object {(Get-FileHash $_.FullName).Hash})){throw 'duplicate backup not exact'}
if(Invoke-Method $d @($custom,$new,$backup)){throw 'custom archived'}
if(Invoke-Method $d @($unrelated,$new,$backup)){throw 'unrelated archived'}
[Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell)|Out-Null
Write-Output 'COM SHORTCUT REPAIR, BACKUP, NEW LINK, CONFLICT AND DUPLICATE ARCHIVE PASSED'
"""
            run=subprocess.run([str(ps),"-NoProfile","-NonInteractive","-Command",script],env=dict(os.environ,RIFT_SHORTCUT_QA=str(p)),capture_output=True,text=True,timeout=45)
            self.assertEqual(run.returncode,0,run.stdout+run.stderr)
            self.assertIn("COM SHORTCUT REPAIR",run.stdout)


    def test_bridge_open_only_matching_installed_bytes(self):
        windows=Path(os.environ["SystemRoot"]);csc=windows/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not csc.is_file():self.skipTest("Windows C# compiler missing")
        with tempfile.TemporaryDirectory(prefix="rift-bridge-qa-") as d:
            p=Path(d);home=p/"local";home.mkdir()
            setup=p/"Setup.exe";fake=p/"Fake.cs"
            fake.write_text('using System; using System.IO; internal static class Fake { static int Main(string[] a) { if(a.Length!=1||a[0]!="--smoke-ui")return 2; File.WriteAllText(Environment.GetEnvironmentVariable("RIFT_BRIDGE_QA_MARKER"),"direct"); return 0; } }',encoding="ascii")
            subprocess.run([str(csc),"/nologo","/target:exe",f"/out:{setup}",str(fake)],check=True,timeout=30)
            version=(ROOT/"VERSION").read_text().strip()
            with ZipFile(setup,"a") as z:
                z.writestr("VERSION",version)
                z.writestr("public_setup.json",'{"schema":1,"version":"'+version+'"}')
            data=setup.read_bytes();info=p/"BridgeInfo.cs"
            info.write_text(f'internal static class BridgeInfo {{ public const string Version="{version}", SetupHash="{hashlib.sha256(data).hexdigest()}"; public const long SetupSize={len(data)}; }}',encoding="ascii")
            bridge=home/"Programs/RiftDesk/RiftDesk.exe";bridge.parent.mkdir(parents=True)
            subprocess.run([str(csc),"/nologo","/target:exe","/define:BRIDGE_TEST","/r:System.IO.Compression.dll","/r:System.Windows.Forms.dll",f"/resource:{setup},OfficialSetup",f"/out:{bridge}",str(ROOT/"launcher/MigrationBridge.cs"),str(info)],check=True,timeout=30)
            installed=home/"Programs/RiftDesk External/RiftDesk.exe";installed.parent.mkdir(parents=True)
            shutil.copyfile(setup,installed)
            marker=p/"opened.txt"
            env=dict(os.environ,RIFTDESK_BRIDGE_TEST_HOME=str(home),RIFTDESK_BRIDGE_TEST_CHOICE="cancel",RIFT_BRIDGE_QA_MARKER=str(marker))
            def run(*args):
                result=subprocess.run([str(bridge),*args],env=env,capture_output=True,text=True,timeout=45)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            run("--smoke-ui");self.assertFalse(marker.exists())
            run();self.assertEqual(marker.read_text(),"direct")
            marker.unlink()
            run("--portable");self.assertFalse(marker.exists())
            installed.write_bytes(data+b"x");run();self.assertFalse(marker.exists())
            installed.unlink();run();self.assertFalse(marker.exists())

if __name__=="__main__":unittest.main()
