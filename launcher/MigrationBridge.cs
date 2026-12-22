// Legacy 0.8.5 compatibility bridge. No interpreter, third-party code, downloads,
// elevation or automatic install. Actual setup is a separately verified resource.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Windows.Forms;

internal static class MigrationBridge {
    const long LegacySize=411087851;
    const string LegacyHash="ff3553f09149461aa5610aaa668b312d11a77ce3fa8774942bc4ea2d255ef200";
    const long Reserve=1024L*1024*1024;
    static readonly Assembly Self=Assembly.GetExecutingAssembly();
#if BRIDGE_TEST
    static readonly string Local=Environment.GetEnvironmentVariable("RIFTDESK_BRIDGE_TEST_HOME") ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
#else
    static readonly string Local=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
#endif
    static readonly Regex OldName=new Regex(@"^\.rift-update-[a-z0-9_]{8,32}\.backup$",RegexOptions.CultureInvariant);
    static readonly Regex SavedName=new Regex(@"^RiftDesk-0\.8\.5-preserved-[a-f0-9]{32}\.exe$",RegexOptions.CultureInvariant);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
    static extern bool CreateHardLink(string newFile,string existingFile,IntPtr reserved);

    static string Hash(Stream stream) {using(var sha=SHA256.Create())return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","").ToLowerInvariant();}
    static string FixedPath(string path,bool missingLeaf=false) {
        if(String.IsNullOrEmpty(path)||path.Length<3||path[1]!=':'||path[2]!='\\'||path.IndexOf(':',2)>=0)
            throw new IOException("Migration requires a regular path on a local fixed drive.");
        string full=Path.GetFullPath(path),root=Path.GetPathRoot(full);
        if(root.Length!=3||new DriveInfo(root).DriveType!=DriveType.Fixed)throw new IOException("Migration requires a local fixed drive.");
        string current=root;
        if((File.GetAttributes(current)&FileAttributes.ReparsePoint)!=0)throw new IOException("Unexpected link in migration path.");
        string[] parts=full.Substring(root.Length).Split('\\');
        for(int i=0;i<parts.Length;i++) {
            if(parts[i].Length==0)continue;
            current=Path.Combine(current,parts[i]);
            try {if((File.GetAttributes(current)&FileAttributes.ReparsePoint)!=0)throw new IOException("Unexpected link in migration path.");}
            catch(FileNotFoundException){if(missingLeaf&&i==parts.Length-1)return full;throw;}
            catch(DirectoryNotFoundException){if(missingLeaf&&i==parts.Length-1)return full;throw;}
        }
        return full;
    }
    static void LocalDirectory(string path) {
        string full=Path.GetFullPath(path),root=Path.GetPathRoot(full);
        if(root.Length!=3||root[1]!=':'||new DriveInfo(root).DriveType!=DriveType.Fixed)throw new IOException("Migration cache requires a local fixed drive.");
        string current=root;
        if((File.GetAttributes(current)&FileAttributes.ReparsePoint)!=0)throw new IOException("Unexpected link in migration cache.");
        foreach(string part in full.Substring(root.Length).Split('\\')) {
            if(part.Length==0)continue;current=Path.Combine(current,part);
            FileAttributes attrs;
            try {attrs=File.GetAttributes(current);}
            catch(FileNotFoundException){Directory.CreateDirectory(current);attrs=File.GetAttributes(current);}
            catch(DirectoryNotFoundException){Directory.CreateDirectory(current);attrs=File.GetAttributes(current);}
            if((attrs&FileAttributes.ReparsePoint)!=0||(attrs&FileAttributes.Directory)==0)throw new IOException("Unexpected migration cache entry.");
        }
    }
    static bool Matches(string path,long size,string sha) {
        try {
            path=FixedPath(path);
            if((File.GetAttributes(path)&(FileAttributes.Directory|FileAttributes.ReparsePoint))!=0)return false;
            using(var stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read,262144,FileOptions.SequentialScan))
                return stream.Length==size&&Hash(stream)==sha;
        }catch(IOException){return false;}catch(UnauthorizedAccessException){return false;}
    }
    static bool VerifySetup() {
        using(var stream=Self.GetManifestResourceStream("OfficialSetup")) {
            if(stream==null||stream.Length!=BridgeInfo.SetupSize||stream.Length>32L*1024*1024||Hash(stream)!=BridgeInfo.SetupHash)return false;
            stream.Position=0;
            using(var zip=new ZipArchive(stream,ZipArchiveMode.Read,false)) {
                var version=zip.GetEntry("VERSION");var marker=zip.GetEntry("public_setup.json");
                if(version==null||version.Length>64||marker==null||marker.Length>16384)return false;
                using(var r=new StreamReader(version.Open()))return r.ReadToEnd().Trim()==BridgeInfo.Version;
            }
        }
    }
    static string FindUnique(string folder,Regex pattern,bool requireLegacy) {
        FixedPath(folder);
        string found=null;
        string glob=requireLegacy?".rift-update-*.backup":"RiftDesk-0.8.5-preserved-*.exe";
        foreach(string candidate in Directory.EnumerateFiles(folder,glob,SearchOption.TopDirectoryOnly)) {
            if(!pattern.IsMatch(Path.GetFileName(candidate)))throw new IOException("An unexpected backup name exists. Nothing was changed.");
            if(found!=null)throw new IOException("More than one possible previous backup exists. Nothing was changed.");
            found=FixedPath(candidate);
        }
        if(found==null||!Matches(found,LegacySize,LegacyHash)) {
            if(requireLegacy)throw new IOException("The previous backup is not the exact verified public 0.8.5 executable. Use the new official RiftDesk-Setup.exe manually; the previous app will be restored.");
            return null;
        }
        return found;
    }
    static string Preserve(string backup) {
        if(!Matches(backup,LegacySize,LegacyHash))throw new IOException("Previous backup changed.");
        string target=Path.Combine(Path.GetDirectoryName(backup),"RiftDesk-0.8.5-preserved-"+Guid.NewGuid().ToString("N")+".exe");
        FixedPath(target,true);bool created=false;
        try {
            if(CreateHardLink(target,backup,IntPtr.Zero))created=true;
            else {
                if(new DriveInfo(Path.GetPathRoot(target)).AvailableFreeSpace<LegacySize+Reserve)throw new IOException("Not enough space to preserve the previous executable safely.");
                using(var input=new FileStream(backup,FileMode.Open,FileAccess.Read,FileShare.Read,262144,FileOptions.SequentialScan)) {
                    if(input.Length!=LegacySize||Hash(input)!=LegacyHash)throw new IOException("Previous backup changed.");
                    input.Position=0;
                    using(var output=new FileStream(target,FileMode.CreateNew,FileAccess.Write,FileShare.None,262144,FileOptions.SequentialScan)) {
                        created=true;byte[] buffer=new byte[262144];long remaining=LegacySize;
                        while(remaining>0){int n=input.Read(buffer,0,(int)Math.Min(remaining,buffer.Length));if(n==0)throw new IOException("Incomplete backup copy.");output.Write(buffer,0,n);remaining-=n;}
                        if(input.ReadByte()!=-1)throw new IOException("Previous backup changed.");output.Flush(true);
                    }
                }
            }
            if(!Matches(target,LegacySize,LegacyHash)||!Matches(backup,LegacySize,LegacyHash))throw new IOException("Backup integrity verification failed.");
            return target;
        }catch {
            if(created)try{FixedPath(target);File.Delete(target);}catch{}
            throw;
        }
    }
    static string PrepareSetup() {
        if(!VerifySetup())throw new IOException("The embedded official setup could not be verified.");
        string folder=Path.Combine(Local,"RiftDesk","Migration",BridgeInfo.Version+"-"+BridgeInfo.SetupHash.Substring(0,16));
        LocalDirectory(folder);
        string dest=Path.Combine(folder,"RiftDesk-Setup.exe");
        foreach(var entry in Directory.EnumerateFileSystemEntries(folder))if(!String.Equals(entry,dest,StringComparison.OrdinalIgnoreCase)||(File.GetAttributes(entry)&(FileAttributes.ReparsePoint|FileAttributes.Directory))!=0)throw new IOException("Unexpected file in migration cache. Nothing was deleted.");
        if(File.Exists(dest)){if(!Matches(dest,BridgeInfo.SetupSize,BridgeInfo.SetupHash))throw new IOException("Existing setup copy does not match the verified release.");return dest;}
        FixedPath(dest,true);
        string part=dest+"."+Guid.NewGuid().ToString("N")+".part";bool own=false;
        try {
            using(var source=Self.GetManifestResourceStream("OfficialSetup"))
            using(var output=new FileStream(part,FileMode.CreateNew,FileAccess.Write,FileShare.None)) {
                own=true;byte[] buffer=new byte[262144];long count=0;int n;
                while((n=source.Read(buffer,0,buffer.Length))>0){count+=n;if(count>BridgeInfo.SetupSize)throw new IOException("Unexpected setup size.");output.Write(buffer,0,n);}
                output.Flush(true);if(count!=BridgeInfo.SetupSize)throw new IOException("Incomplete setup copy.");
            }
            if(!Matches(part,BridgeInfo.SetupSize,BridgeInfo.SetupHash))throw new IOException("Setup integrity verification failed.");
            File.Move(part,dest);own=false;
            if(!Matches(dest,BridgeInfo.SetupSize,BridgeInfo.SetupHash))throw new IOException("Setup integrity verification failed.");
            return dest;
        }finally{if(own)try{FixedPath(part);File.Delete(part);}catch{}}
    }
    static void OpenSetup(bool migration=false,int remainingMs=240000) {
        string installed=Path.Combine(Local,"Programs","RiftDesk External","RiftDesk.exe");
        string setup=Matches(installed,BridgeInfo.SetupSize,BridgeInfo.SetupHash)?installed:PrepareSetup();
        if(!Matches(setup,BridgeInfo.SetupSize,BridgeInfo.SetupHash))throw new IOException("Setup changed before launch.");
        var start=new ProcessStartInfo(setup){UseShellExecute=false,WorkingDirectory=Path.GetDirectoryName(setup)};
        if(migration)start.Arguments="--legacy-migration";
#if BRIDGE_TEST
        start.Arguments="--smoke-ui";
        using(var child=Process.Start(start)){if(child==null||!child.WaitForExit(45000)||child.ExitCode!=0)throw new IOException("Test setup smoke failed.");}
#else
        using(var child=Process.Start(start)) {
            if(child==null)throw new IOException("Cannot open the verified setup.");
            if(migration) {
                if(!child.WaitForExit(remainingMs)){try{child.Kill();}catch{}throw new IOException("Migration timed out. The old updater will restore the previous copy.");}
                if(child.ExitCode!=0)throw new IOException("Setup was cancelled, Python is missing, or startup did not finish. The old updater will restore the previous copy.");
            }
        }
#endif
    }
    // A normal shortcut can point to the old migration bridge. Only the
    // exact installed Setup embedded in this bridge may be opened without a prompt.
    static bool TryLaunchInstalled() {
        string installed=Path.Combine(Local,"Programs","RiftDesk External","RiftDesk.exe");
        try {
            installed=FixedPath(installed);
            if((File.GetAttributes(installed)&(FileAttributes.Directory|FileAttributes.ReparsePoint))!=0)return false;
            using(var verified=new FileStream(installed,FileMode.Open,FileAccess.Read,FileShare.Read,262144,FileOptions.SequentialScan)) {
                if(verified.Length!=BridgeInfo.SetupSize||Hash(verified)!=BridgeInfo.SetupHash)return false;
                var start=new ProcessStartInfo(installed){UseShellExecute=false,WorkingDirectory=Path.GetDirectoryName(installed)};
#if BRIDGE_TEST
                start.Arguments="--smoke-ui";
                using(var child=Process.Start(start))return child!=null&&child.WaitForExit(45000)&&child.ExitCode==0;
#else
                using(var child=Process.Start(start))return child!=null;
#endif
            }
        } catch(IOException){return false;}catch(UnauthorizedAccessException){return false;}
          catch(System.ComponentModel.Win32Exception){return false;}
    }
    static DialogResult Ask(string text,string title,MessageBoxButtons buttons) {
#if BRIDGE_TEST
        string choice=Environment.GetEnvironmentVariable("RIFTDESK_BRIDGE_TEST_CHOICE");
        if(choice=="yes")return DialogResult.Yes;if(choice=="no")return DialogResult.No;return DialogResult.Cancel;
#else
        return MessageBox.Show(text,title,buttons,MessageBoxIcon.Information,MessageBoxDefaultButton.Button2);
#endif
    }
    static void Error(string text) {
#if !BRIDGE_TEST
        MessageBox.Show(text,"RiftDesk migration",MessageBoxButtons.OK,MessageBoxIcon.Warning);
#endif
    }
    [STAThread]
    static int Main(string[] args) {
        var deadline=Stopwatch.StartNew();
        bool check=args.Length==1&&(args[0]=="--smoke-ui"||args[0]=="--launcher-self-test");
        try {
            if(!VerifySetup())return 1;
            if(check)return 0;
            if(args.Length==1&&args[0]=="--post-update") {
                string folder=Path.GetDirectoryName(FixedPath(Self.Location));
                string backup=FindUnique(folder,OldName,true);
                if(Ask("RiftDesk "+BridgeInfo.Version+" uses a separate official setup and user-approved tools. It needs official installed Python 3.14 x64 and does not automatically install providers.\n\nOpen the new verified setup and keep an exact previous 0.8.5 executable beside this launcher?\n\nYes = preserve the old version and open setup. No = cancel migration and restore the previous working app.","RiftDesk migration",MessageBoxButtons.YesNo)!=DialogResult.Yes)return 2;
                if(deadline.ElapsedMilliseconds>180000)return 2;
                Preserve(backup);int remaining=(int)Math.Min(240000,440000-deadline.ElapsedMilliseconds);if(remaining<30000)return 2;OpenSetup(true,remaining);return 0;
            }
            if(args.Length!=0&&!(args.Length==1&&args[0]=="--portable"))return 2;
            if(args.Length==0&&TryLaunchInstalled())return 0;
            string prior=FindUnique(Path.GetDirectoryName(FixedPath(Self.Location)),SavedName,false);
            if(prior==null) {
                if(Ask("This is the legacy updater bridge, not the normal installer. Open the verified RiftDesk "+BridgeInfo.Version+" Setup?","RiftDesk setup",MessageBoxButtons.YesNo)==DialogResult.Yes)OpenSetup();
                return 0;
            }
            var choice=Ask("Yes = open the verified new RiftDesk setup or matching installed edition.\nNo = open your preserved, verified 0.8.5 copy.\nCancel = exit.\n\nClose any other RiftDesk window before opening another copy.","RiftDesk",MessageBoxButtons.YesNoCancel);
            if(choice==DialogResult.Yes)OpenSetup();
            else if(choice==DialogResult.No){if(!Matches(prior,LegacySize,LegacyHash))throw new IOException("The preserved app changed.");using(var child=Process.Start(new ProcessStartInfo(prior,"--portable"){UseShellExecute=false,WorkingDirectory=Path.GetDirectoryName(prior)}))if(child==null)throw new IOException("Unable to open the preserved version.");}
            return 0;
        }catch(Exception e){if(!check)Error(e.Message);return 1;}
    }
}
