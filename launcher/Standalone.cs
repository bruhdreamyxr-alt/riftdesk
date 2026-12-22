// The release EXE contains a ZIP payload and a compiled-in SHA-256 inventory.
// No Python discovery, shell invocation, PATH dependency, or startup download.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Standalone
{
    static readonly Assembly Self = Assembly.GetExecutingAssembly();
#if PUBLIC_SETUP
    const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\RiftDeskExternal";
    const string InstallFolder = @"Programs\RiftDesk External";
    const string AppDisplay = "RiftDesk";
    const string CacheFolder = "PublicBuilds";
#else
    const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\RiftDesk";
    const string InstallFolder = @"Programs\RiftDesk";
    const string AppDisplay = "RiftDesk";
    const string CacheFolder = "Builds";
#endif
    static readonly string Local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
    static readonly string Installed = Path.Combine(Local, InstallFolder, "RiftDesk.exe");
    static readonly string Shortcut = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), AppDisplay + ".lnk");

    static void NoLinks(string path) {
#if PUBLIC_SETUP
        string full=Path.GetFullPath(path),root=Path.GetPathRoot(full);
        if(root.Length!=3 || root[1]!=':' || new DriveInfo(root).DriveType!=DriveType.Fixed)
            throw new IOException("RiftDesk requires a local fixed drive for its app cache and installation.");
        string current=root;
        if((File.GetAttributes(current)&FileAttributes.ReparsePoint)!=0)throw new IOException("Unexpected reparse point.");
        foreach(string part in full.Substring(root.Length).Split('\\')) {
            if(String.IsNullOrEmpty(part))continue;
            current=Path.Combine(current,part);
            try {if((File.GetAttributes(current)&FileAttributes.ReparsePoint)!=0)throw new IOException("RiftDesk cannot install through a symbolic link or junction.");}
            catch(FileNotFoundException){break;}catch(DirectoryNotFoundException){break;}
        }
#else
        for (; path != null; path = Path.GetDirectoryName(path)) {
            if ((Directory.Exists(path) || File.Exists(path)) && (File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0)
                throw new IOException("RiftDesk cannot install through a symbolic link or junction.");
        }
#endif
    }

    static void Register(string version) {
#if !PUBLIC_SETUP
        NoLinks(Shortcut);
        Directory.CreateDirectory(Path.GetDirectoryName(Shortcut));
        var shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        object link = shell.GetType().InvokeMember("CreateShortcut", BindingFlags.InvokeMethod,
            null, shell, new object[] { Shortcut });
        var type = link.GetType();
        type.InvokeMember("TargetPath", BindingFlags.SetProperty, null, link, new object[] { Installed });
        type.InvokeMember("IconLocation", BindingFlags.SetProperty, null, link, new object[] { Installed + ",0" });
        type.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, link,
            new object[] { Path.GetDirectoryName(Installed) });
        type.InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
#endif
        using (var key = Registry.CurrentUser.CreateSubKey(UninstallKey)) {
            key.SetValue("DisplayName", AppDisplay);
            key.SetValue("DisplayVersion", version);
            key.SetValue("InstallLocation", Path.GetDirectoryName(Installed));
            key.SetValue("DisplayIcon", Installed);
            key.SetValue("UninstallString", Quote(Installed) + " --uninstall");
            key.SetValue("NoModify", 1);
            key.SetValue("NoRepair", 1);
        }
#if PUBLIC_SETUP
        RepairLegacyShortcuts();
#endif
    }

#if PUBLIC_SETUP
    const long MaxShortcutBytes=256L*1024;
    const string DesktopAppId="RiftDesk.Desktop";
    // WScript can set the target but not the Windows application identity.
    // Use the documented shell-link property store on our exclusively staged link.
    [StructLayout(LayoutKind.Sequential, Pack=4)]
    struct PropertyKey { public Guid Format; public uint Id; }
    [StructLayout(LayoutKind.Explicit, Size=24)]
    struct PropVariant {
        [FieldOffset(0)] public ushort Type;
        [FieldOffset(8)] public IntPtr String;
    }
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int GetAt(uint index, out PropertyKey key);
        [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
        [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant value);
        [PreserveSig] int Commit();
    }
    [DllImport("ole32.dll")] static extern int PropVariantClear(ref PropVariant value);
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    static extern void SHChangeNotify(int eventId,uint flags,string item1,IntPtr item2);
    static PropertyKey AppIdKey() {
        return new PropertyKey{Format=new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"),Id=5};
    }
    static string ReadShortcutIdentity(string path) {
        object obj=null;PropVariant value=new PropVariant();
        try {
            obj=Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("00021401-0000-0000-C000-000000000046"),true));
            var file=(System.Runtime.InteropServices.ComTypes.IPersistFile)obj;
            file.Load(path,0);
            var key=AppIdKey();Marshal.ThrowExceptionForHR(((IPropertyStore)obj).GetValue(ref key,out value));
            return value.Type==31 ? Marshal.PtrToStringUni(value.String) : value.Type==0 ? "" : null;
        } finally {PropVariantClear(ref value);ReleaseCom(obj);}
    }
    static void SetShortcutIdentity(string path) {
        object obj=null;PropVariant value=new PropVariant();
        try {
            obj=Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("00021401-0000-0000-C000-000000000046"),true));
            var file=(System.Runtime.InteropServices.ComTypes.IPersistFile)obj;
            file.Load(path,2);
            var store=(IPropertyStore)obj;var key=AppIdKey();
            value.Type=31;value.String=Marshal.StringToCoTaskMemUni(DesktopAppId);
            Marshal.ThrowExceptionForHR(store.SetValue(ref key,ref value));
            Marshal.ThrowExceptionForHR(store.Commit());
            file.Save(path,true);
        } finally {PropVariantClear(ref value);ReleaseCom(obj);}
    }
    static bool RepairCurrentIdentity(string path,string target,string backups) {
        try {
            if(!ExactCurrentShortcut(path,target))return false;
            string identity=ReadShortcutIdentity(path);
            if(identity==DesktopAppId)return true;
            // Never overwrite an explicitly different user-assigned app ID.
            if(identity!="")return false;
            return RepairLegacyShortcut(path,target,target,backups);
        }catch(Exception){return false;}
    }

    static object ShortcutObject(object shell,string path) {
        return shell.GetType().InvokeMember("CreateShortcut",BindingFlags.InvokeMethod,null,shell,new object[]{path});
    }
    static string LinkProperty(object link,string name) {
        return Convert.ToString(link.GetType().InvokeMember(name,BindingFlags.GetProperty,null,link,null));
    }
    static void SetLinkProperty(object link,string name,string value) {
        link.GetType().InvokeMember(name,BindingFlags.SetProperty,null,link,new object[]{value});
    }
    static void ReleaseCom(object obj) {if(obj!=null&&Marshal.IsComObject(obj))try{Marshal.FinalReleaseComObject(obj);}catch(COMException){}}
    static bool ExactLegacyLink(object shell,string path,string expected) {
        object link=null;
        try {
            link=ShortcutObject(shell,path);
            return String.Equals(LinkProperty(link,"TargetPath"),expected,StringComparison.OrdinalIgnoreCase)
                && String.IsNullOrEmpty(LinkProperty(link,"Arguments"));
        } finally {ReleaseCom(link);}
    }
    static bool RegularLink(string path) {
        NoLinks(path);
        if(!File.Exists(path))return false;
        var info=new FileInfo(path);
        return (info.Attributes&(FileAttributes.Directory|FileAttributes.ReparsePoint))==0
            && info.Length>0 && info.Length<=MaxShortcutBytes;
    }
    // Only callers below supply the two fixed legacy names. Keep an untouched
    // backup outside the Start menu/TaskBar and replace only the original link.
    static bool RepairLegacyShortcut(string path,string legacy,string target,string backupFolder) {
        object shell=null,link=null;
        string stage=null;bool ownStage=false;
        try {
            NoLinks(legacy);NoLinks(target);
            if(!RegularLink(path)||!File.Exists(target))return false;
            if((File.GetAttributes(target)&(FileAttributes.Directory|FileAttributes.ReparsePoint))!=0)return false;
            shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
            if(!ExactLegacyLink(shell,path,legacy))return false;
            long size;string hash;
            using(var original=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read)) {
                size=original.Length;if(size<1||size>MaxShortcutBytes)return false;
                hash=Hash(original);
            }
            NoLinks(backupFolder);Directory.CreateDirectory(backupFolder);NoLinks(backupFolder);
            string token=Guid.NewGuid().ToString("N");
            string backup=Path.Combine(backupFolder,"RiftDesk-legacy-"+token+".lnk.backup");
            stage=Path.Combine(Path.GetDirectoryName(path),".rift-shortcut-"+token+".lnk");
            NoLinks(backup);NoLinks(stage);
            // Exclusive copies preserve exact original bytes and metadata.
            File.Copy(path,backup,false);
            if(!Matches(backup,size,hash))return false;
            File.Copy(backup,stage,false);ownStage=true;
            if(!RegularLink(stage)||!Matches(stage,size,hash)||!ExactLegacyLink(shell,stage,legacy))return false;
            link=ShortcutObject(shell,stage);
            SetLinkProperty(link,"TargetPath",target);
            SetLinkProperty(link,"IconLocation",target+",0");
            SetLinkProperty(link,"WorkingDirectory",Path.GetDirectoryName(target));
            link.GetType().InvokeMember("Save",BindingFlags.InvokeMethod,null,link,null);
            ReleaseCom(link);link=null;
            SetShortcutIdentity(stage);
            if(!RegularLink(stage)||!ExactLegacyLink(shell,stage,target)
                ||ReadShortcutIdentity(stage)!=DesktopAppId)return false;
            if(!RegularLink(path)||!Matches(path,size,hash)||!ExactLegacyLink(shell,path,legacy))return false;
            // Same-folder stage makes File.Replace atomic on the link's volume.
            File.Replace(stage,path,null);ownStage=false;
            SHChangeNotify(0x2000,0x5,path,IntPtr.Zero);
            return true;
        } catch(IOException){return false;}catch(UnauthorizedAccessException){return false;}
          catch(COMException){return false;}catch(TargetInvocationException){return false;}
        finally {
            ReleaseCom(link);ReleaseCom(shell);
            if(ownStage)try {if(RegularLink(stage))File.Delete(stage);}catch{}
        }
    }
    static bool ExactCurrentShortcut(string path,string target) {
        object shell=null;
        try {
            if(!RegularLink(path))return false;
            shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
            return ExactLegacyLink(shell,path,target);
        }catch(Exception){return false;}finally{ReleaseCom(shell);}
    }
    // New shortcuts use an exclusive same-directory temporary, then a no-replace
    // atomic move. If the canonical name is occupied by anything else, leave it.
    static bool EnsureDirectShortcut(string path,string target) {
        object shell=null,link=null;string stage=null;bool own=false;
        try {
            NoLinks(path);NoLinks(target);
            if(File.Exists(path))return ExactCurrentShortcut(path,target);
            string folder=Path.GetDirectoryName(path);
            NoLinks(folder);Directory.CreateDirectory(folder);NoLinks(folder);
            stage=Path.Combine(folder,".rift-shortcut-"+Guid.NewGuid().ToString("N")+".lnk");
            NoLinks(stage);
            // Claim a new file exclusively before WScript accesses its path.
            using(var temp=new FileStream(stage,FileMode.CreateNew,FileAccess.Write,FileShare.None)){own=true;}
            shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
            link=ShortcutObject(shell,stage);
            SetLinkProperty(link,"TargetPath",target);
            SetLinkProperty(link,"Arguments","");
            SetLinkProperty(link,"IconLocation",target+",0");
            SetLinkProperty(link,"WorkingDirectory",Path.GetDirectoryName(target));
            link.GetType().InvokeMember("Save",BindingFlags.InvokeMethod,null,link,null);
            ReleaseCom(link);link=null;
            SetShortcutIdentity(stage);
            if(!RegularLink(stage)||!ExactLegacyLink(shell,stage,target)
                ||ReadShortcutIdentity(stage)!=DesktopAppId)return false;
            NoLinks(path);
            File.Move(stage,path);own=false;SHChangeNotify(0x2,0x5,path,IntPtr.Zero);return true;
        }catch(Exception){return false;}finally{
            ReleaseCom(link);ReleaseCom(shell);
            if(own)try{NoLinks(stage);if(File.Exists(stage))File.Delete(stage);}catch{}
        }
    }
    // Duplicate Start link cleanup is conditional on the exact current target
    // and no arguments. Archive an independent backup before removal.
    static bool ArchiveDuplicateShortcut(string path,string target,string backupFolder) {
        try {
            if(!ExactCurrentShortcut(path,target))return false;
            long size;string hash;
            using(var original=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read)) {
                size=original.Length;if(size<1||size>MaxShortcutBytes)return false;hash=Hash(original);
            }
            NoLinks(backupFolder);Directory.CreateDirectory(backupFolder);NoLinks(backupFolder);
            string backup=Path.Combine(backupFolder,"RiftDesk-duplicate-"+Guid.NewGuid().ToString("N")+".lnk.backup");
            NoLinks(backup);File.Copy(path,backup,false);
            if(!Matches(backup,size,hash)||!ExactCurrentShortcut(path,target)||!Matches(path,size,hash))return false;
            File.Delete(path);return true;
        }catch(Exception){return false;}
    }
    static void RemoveOwnStartShortcuts() {
        // Uninstall never deletes someone else's custom link under the plain name.
        try {
            string programs=Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            if(String.IsNullOrEmpty(programs)||!Path.IsPathRooted(programs))return;
            foreach(string name in new[]{"RiftDesk.lnk","RiftDesk (external tools).lnk"}) {
                string path=Path.Combine(programs,name);
                if(ExactCurrentShortcut(path,Installed))File.Delete(path);
            }
        }catch(Exception){}
    }
    static void RepairLegacyShortcuts() {
        // Best effort only after explicit install and successful registration.
        try {
            string programs=Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            string roaming=Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            if(String.IsNullOrEmpty(programs)||String.IsNullOrEmpty(roaming)||!Path.IsPathRooted(programs)||!Path.IsPathRooted(roaming))return;
            string legacy=Path.Combine(Local,"Programs","RiftDesk","RiftDesk.exe");
            string backups=Path.Combine(Local,"RiftDesk","ShortcutBackups");
            string start=Path.Combine(programs,"RiftDesk.lnk");
            string pinned=Path.Combine(roaming,@"Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar\RiftDesk.lnk");
            NoLinks(Installed);
            using(var target=new FileStream(Installed,FileMode.Open,FileAccess.Read,FileShare.Read))
            using(var source=new FileStream(Self.Location,FileMode.Open,FileAccess.Read,FileShare.Read)) {
                if(target.Length!=source.Length||Hash(target)!=Hash(source))return;
                string duplicate=Path.Combine(programs,"RiftDesk (external tools).lnk");
                RepairLegacyShortcut(start,legacy,Installed,backups);
                if(EnsureDirectShortcut(start,Installed))
                    ArchiveDuplicateShortcut(duplicate,Installed,backups);
                else EnsureDirectShortcut(duplicate,Installed);
                RepairLegacyShortcut(pinned,legacy,Installed,backups);
                RepairCurrentIdentity(start,Installed,backups);
                RepairCurrentIdentity(pinned,Installed,backups);
                RepairCurrentIdentity(duplicate,Installed,backups);
            }
        }catch(Exception){} // Unsafe/unavailable links remain untouched; install is already complete.
    }
#endif

    static Version StrictVersion(string text) {
        if(!System.Text.RegularExpressions.Regex.IsMatch(text,@"^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$"))
            throw new InvalidDataException("Invalid installed app version.");
        return new Version(text);
    }

    // Read only the local public launcher VERSION entry; never load its code.
    // A malformed/foreign existing launcher is never overwritten by an in-app update.
    static bool MayReplaceVersion(string installedPath,string incoming) {
        NoLinks(installedPath);
        Version requested=StrictVersion(incoming);
        if(!File.Exists(installedPath))return true;
        using(var input=new FileStream(installedPath,FileMode.Open,FileAccess.Read,FileShare.Read)) {
            if(input.Length<1 || input.Length>64L*1024*1024)throw new InvalidDataException("Existing installed launcher cannot be validated.");
            using(var archive=new ZipArchive(input,ZipArchiveMode.Read)) {
                ZipArchiveEntry entry=null;
                int count=0;
                foreach(var item in archive.Entries) {
                    if(++count>512)throw new InvalidDataException("Existing launcher inventory is too large.");
                    if(item.FullName=="VERSION") {
                        if(entry!=null)throw new InvalidDataException("Duplicate installed VERSION.");
                        entry=item;
                    }
                }
                if(entry==null || entry.Length<1 || entry.Length>32)throw new InvalidDataException("Existing installed VERSION missing.");
                byte[] bytes=new byte[(int)entry.Length];
                using(var stream=entry.Open()) {
                    int n=0;
                    while(n<bytes.Length) {int got=stream.Read(bytes,n,bytes.Length-n);if(got==0)throw new InvalidDataException("Incomplete VERSION.");n+=got;}
                    if(stream.ReadByte()!=-1)throw new InvalidDataException("Invalid VERSION length.");
                }
                Version old=StrictVersion(Encoding.ASCII.GetString(bytes).Trim());
                if(requested<old)throw new IOException("A newer RiftDesk is already installed. It was not replaced.");
                return requested>old; // Equal version is a no-op.
            }
        }
    }

    static void Install(string version,bool signedUpdate=false) {
        using(var guard=new Mutex(false,@"Local\RiftDesk-Install-External-Tools")) {
            bool owned=false;
            try {
                try {owned=guard.WaitOne(TimeSpan.FromMinutes(1));}catch(AbandonedMutexException){owned=true;}
                if(!owned)throw new IOException("Another RiftDesk installation is in progress.");
                if(signedUpdate && !MayReplaceVersion(Installed,version))return;
                InstallCore(version,signedUpdate);
            } finally {if(owned)guard.ReleaseMutex();}
        }
    }

    static void InstallCore(string version,bool signedUpdate) {
        NoLinks(Installed);
        Directory.CreateDirectory(Path.GetDirectoryName(Installed));
        string tmp = Installed + "." + Guid.NewGuid().ToString("N");
        string backup = tmp + ".previous";
        bool copied = false;
        try {
            File.Copy(Self.Location, tmp);
            using (var input = File.OpenRead(Self.Location))
                if (!Matches(tmp, input.Length, Hash(input))) throw new IOException("Incomplete installer copy.");
            // Recheck inside the installation mutex immediately before replacing.
            if(signedUpdate && !MayReplaceVersion(Installed,version))return;
            if (File.Exists(Installed)) File.Replace(tmp, Installed, backup);
            else File.Move(tmp, Installed);
            copied = true;
            Register(version);
        } catch {
            if (copied) {
                if (File.Exists(backup)) File.Replace(backup, Installed, null);
                else {
                    File.Delete(Installed);
#if !PUBLIC_SETUP
                    File.Delete(Shortcut);
#endif
                    Registry.CurrentUser.DeleteSubKey(UninstallKey, false);
                }
            }
            throw;
        } finally { File.Delete(tmp); }
        if (File.Exists(backup)) {
            // A retained previous launcher is safe; cleanup failure must not
            // misreport a committed, successfully started signed update.
            if(signedUpdate) {try{File.Delete(backup);}catch(IOException){}catch(UnauthorizedAccessException){}}
            else File.Delete(backup);
        }
    }

    static void Uninstall(string root) {
        NoLinks(Installed);
#if !PUBLIC_SETUP
        NoLinks(Shortcut);
#endif
        NoLinks(root);
        if (MessageBox.Show("Remove RiftDesk and this version's bundled files?\n\n" +
                "Close RiftDesk first. Your videos, settings and separately installed tools will be kept.",
                "Uninstall RiftDesk", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
        // Only remove files in this build's inventory. Leave user files, other
        // builds, links, downloads and any unrelated directories untouched.
        using (var reader = new StreamReader(Self.GetManifestResourceStream("Files"))) {
            reader.ReadLine();
            string line;
            while ((line = reader.ReadLine()) != null) {
                string path = Path.GetFullPath(Path.Combine(root, line.Split('\t')[2]));
                if (!path.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Unexpected package path.");
                if (!File.Exists(path)) continue;
                NoLinks(path);
                File.Delete(path);
                string parent = Path.GetDirectoryName(path);
                while (parent.Length >= root.Length && Directory.GetFileSystemEntries(parent).Length == 0) {
                    Directory.Delete(parent);
                    parent = Path.GetDirectoryName(parent);
                }
            }
        }
        // Windows keeps a running EXE locked. Use the system PowerShell only
        // to remove this fixed per-user launcher once we have exited.
        string command = "Wait-Process -Id " + Process.GetCurrentProcess().Id + " -ErrorAction SilentlyContinue; " +
            @"$p = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) '" + InstallFolder + @"\RiftDesk.exe'; " +
            @"Remove-Item -LiteralPath $p -ErrorAction Stop; " +
            @"Remove-Item -LiteralPath 'HKCU:\" + UninstallKey + "' -ErrorAction Stop; " +
            @"$d = Split-Path -Parent $p; if (![IO.Directory]::GetFileSystemEntries($d).Length) { [IO.Directory]::Delete($d) }";
        var cleanup = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            "-NoProfile -NonInteractive -WindowStyle Hidden -Command " + Quote(command)) {
            WorkingDirectory = Environment.SystemDirectory, UseShellExecute = false, CreateNoWindow = true
        };
#if PUBLIC_SETUP
        RemoveOwnStartShortcuts();
#else
        File.Delete(Shortcut);
#endif
        using (Process.Start(cleanup)) { }
    }
    [ThreadStatic] static byte[] hashBuffer;
    static string Hash(Stream source) {
        if (hashBuffer == null) hashBuffer = new byte[262144];
        using (var sha = new SHA256Cng()) {
            int count;
            while ((count = source.Read(hashBuffer, 0, hashBuffer.Length)) > 0)
                sha.TransformBlock(hashBuffer, 0, count, null, 0);
            sha.TransformFinalBlock(hashBuffer, 0, 0);
            return BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant();
        }
    }
    static string Quote(string arg) {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in arg) {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') result.Append('\\', slashes * 2 + 1).Append('"');
            else result.Append('\\', slashes).Append(c);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    static bool Matches(string file, long size, string expected) {
        if (!File.Exists(file) || new FileInfo(file).Length != size) return false;
        if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("Unexpected link in the local app cache.");
        using (var input = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read, 262144, FileOptions.SequentialScan)) return Hash(input) == expected;
    }

    sealed class Asset {
        public string Name, Target, Expected;
        public long Size;
    }

#if PUBLIC_SETUP
    static void ValidatePublicCache(string root, List<Asset> files) {
        var expectedFiles=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var expectedDirs=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        expectedDirs.Add(root);
        foreach(var file in files) {
            expectedFiles.Add(file.Target);
            string parent=Path.GetDirectoryName(file.Target);
            while(parent!=null && parent.StartsWith(root,StringComparison.OrdinalIgnoreCase)) {
                expectedDirs.Add(parent); if(parent.Equals(root,StringComparison.OrdinalIgnoreCase))break;
                parent=Path.GetDirectoryName(parent);
            }
        }
        var stack=new Stack<string>();stack.Push(root);
        while(stack.Count>0) {
            string folder=stack.Pop();NoLinks(folder);
            foreach(string entry in Directory.EnumerateFileSystemEntries(folder)) {
                var attrs=File.GetAttributes(entry);
                if((attrs & FileAttributes.ReparsePoint)!=0)throw new IOException("Unexpected link in app cache. No files were deleted. Move the affected PublicBuilds cache aside and reopen RiftDesk.");
                if((attrs & FileAttributes.Directory)!=0) {
                    if(!expectedDirs.Contains(entry))throw new IOException("Unexpected folder in app cache. No files were deleted. Move the affected PublicBuilds cache aside and reopen RiftDesk.");
                    stack.Push(entry);
                } else if(!expectedFiles.Contains(entry))throw new IOException("Unexpected file in app cache. No files were deleted. Move the affected PublicBuilds cache aside and reopen RiftDesk.");
            }
        }
    }
#endif

    static void Restore(string root, Action<int,string> report) {
        Directory.CreateDirectory(root);
        var files = new List<Asset>();
        var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        long declared=0;
        long total, done = 0;
        using (var reader = new StreamReader(Self.GetManifestResourceStream("Files"))) {
            total = long.Parse(reader.ReadLine());
#if PUBLIC_SETUP
            if(total<1 || total>32L*1024*1024)throw new InvalidDataException("Public payload exceeds its limit.");
#endif
            string line;
            while ((line = reader.ReadLine()) != null) {
                string[] fields = line.Split('\t');
                if(fields.Length!=3)throw new InvalidDataException("Invalid package manifest.");
                string expected = fields[0], name = fields[2];
                long size = long.Parse(fields[1]);
                if(size<0 || expected.Length!=64 || !Array.TrueForAll(expected.ToCharArray(),Uri.IsHexDigit) ||
                    !names.Add(name) || String.IsNullOrEmpty(name) || name.IndexOf('\\')>=0 || name.IndexOf(':')>=0 ||
                    Array.Exists(name.Split('/'),part=>String.IsNullOrEmpty(part)||part=="."||part==".."))
                    throw new InvalidDataException("Invalid package manifest entry.");
                checked {declared+=size;}
                if(declared>total)throw new InvalidDataException("Invalid package size.");
                string target = Path.GetFullPath(Path.Combine(root, name));
                if (!target.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Unexpected package path.");
                string parent = Path.GetDirectoryName(target);
                if (directories.Add(parent)) NoLinks(parent);
                files.Add(new Asset { Name = name, Target = target, Size = size, Expected = expected });
            }
        }
        if(declared!=total)throw new InvalidDataException("Incomplete package manifest.");
#if PUBLIC_SETUP
        ValidatePublicCache(root,files);
#endif
        // Start large models first. On a warm launch no thread opens the ZIP.
        // Each worker has an independent reader because ZipArchive shares its seek position.
        files.Sort((a, b) => b.Size.CompareTo(a.Size));
        var previous = new Lazy<string[]>(() => PreviousBuilds(root));
        var lastRefresh = Stopwatch.StartNew();
        var options = new ParallelOptions { MaxDegreeOfParallelism = Math.Min(4, Environment.ProcessorCount) };
        using (var readers = new ThreadLocal<ZipArchive>(() =>
                new ZipArchive(File.OpenRead(Self.Location), ZipArchiveMode.Read), true)) {
            try {
                Parallel.ForEach(files, options, file => {
                    if (!Matches(file.Target, file.Size, file.Expected)) RestoreAsset(file, readers, previous);
                    lock (lastRefresh) {
                        done += file.Size;
                        if (report != null && lastRefresh.ElapsedMilliseconds >= 50) {
                            lastRefresh.Restart();
                            report((int)(100L * done / total), "Verifying local app files");
                        }
                    }
                });
            } catch (AggregateException ex) {
                throw new IOException(ex.GetBaseException().Message, ex);
            } finally {
                foreach (var archive in readers.Values) archive.Dispose();
            }
        }
        if (done != total) throw new InvalidDataException("Incomplete app package.");
#if PUBLIC_SETUP
        ValidatePublicCache(root,files);
#endif
    }

    // Only look for previous builds when a large dependency needs restoring.
    // An absent or inaccessible cache is never required for a fresh install.
    static string[] PreviousBuilds(string root) {
        var candidates = new List<DirectoryInfo>();
        try {
            var parent = Directory.GetParent(root);
            int inspected = 0;
            foreach (var item in parent.EnumerateDirectories()) {
                if (++inspected > 32) break;
                if (item.Name.Length != 16 || item.FullName.Equals(root, StringComparison.OrdinalIgnoreCase)
                    || (item.Attributes & FileAttributes.ReparsePoint) != 0) continue;
                if (Array.TrueForAll(item.Name.ToCharArray(), Uri.IsHexDigit)) candidates.Add(item);
            }
            candidates.Sort((a, b) => b.LastWriteTimeUtc.CompareTo(a.LastWriteTimeUtc));
        } catch (IOException) { return new string[0]; }
          catch (UnauthorizedAccessException) { return new string[0]; }
        var paths = new string[Math.Min(2, candidates.Count)];
        for (int i = 0; i < paths.Length; i++) paths[i] = candidates[i].FullName;
        return paths;
    }

    static bool CopyVerified(Stream input, string tmp, long size, string expected) {
        if (hashBuffer == null) hashBuffer = new byte[262144];
        using (var sha = new SHA256Cng())
        using (var output = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
            long written = 0;
            int count;
            while ((count = input.Read(hashBuffer, 0, hashBuffer.Length)) > 0) {
                written += count;
                if (written > size) return false;
                sha.TransformBlock(hashBuffer, 0, count, null, 0);
                output.Write(hashBuffer, 0, count);
            }
            sha.TransformFinalBlock(hashBuffer, 0, 0);
            output.Flush();
            return written == size && BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant() == expected;
        }
    }

    static bool CopyPrevious(Asset file, string root, string tmp) {
        try {
            // Walk from the trusted Builds directory down, rejecting links before
            // touching their children. Copy just the data into an independent file.
            string source = root;
            if ((File.GetAttributes(source) & FileAttributes.ReparsePoint) != 0) return false;
            foreach (string part in file.Name.Split('/')) {
                source = Path.Combine(source, part);
                if ((File.GetAttributes(source) & FileAttributes.ReparsePoint) != 0) return false;
            }
            using (var input = new FileStream(source, FileMode.Open, FileAccess.Read, FileShare.Read, 262144, FileOptions.SequentialScan)) {
                if (input.Length != file.Size) return false;
                // Validate bytes while copying against the embedded SHA-256, never a previous cache stamp.
                return CopyVerified(input, tmp, file.Size, file.Expected);
            }
        } catch (IOException) { return false; }
          catch (UnauthorizedAccessException) { return false; }
    }

    static void RestoreAsset(Asset file, ThreadLocal<ZipArchive> readers, Lazy<string[]> previous) {
        Directory.CreateDirectory(Path.GetDirectoryName(file.Target));
        string tmp = file.Target + "." + Guid.NewGuid().ToString("N") + ".part";
        try {
            bool copied = false;
            if (file.Size >= 1048576 && (file.Name.StartsWith("bin/", StringComparison.Ordinal)
                    || file.Name.StartsWith("models/", StringComparison.Ordinal)
                    || file.Name.StartsWith("Practical-RIFE/", StringComparison.Ordinal))) {
                foreach (var path in previous.Value) {
                    if (CopyPrevious(file, path, tmp)) { copied = true; break; }
                    if (File.Exists(tmp)) File.Delete(tmp);
                }
            }
            if (!copied) {
                var entry = readers.Value.GetEntry(file.Name);
                if (entry == null || entry.Length != file.Size) throw new InvalidDataException(file.Name);
                using (var src = entry.Open())
                    if (!CopyVerified(src, tmp, file.Size, file.Expected))
                        throw new InvalidDataException("Damaged asset: " + file.Name);
            }
            if (File.Exists(file.Target)) File.Replace(tmp, file.Target, null);
            else File.Move(tmp, file.Target);
        } finally { if (File.Exists(tmp)) File.Delete(tmp); }
    }

    // Scale every logical coordinate and font together. System DPI awareness
    // keeps launcher text crisp without altering the bundled Python process.
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("shell32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string id);
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(
        IntPtr hwnd, int attribute, ref int value, int size);

    static readonly Color Background = Color.FromArgb(16,17,20);
    static readonly Color ControlFill = Color.FromArgb(34,37,44);
    static readonly Color Edge = Color.FromArgb(48,52,61);
    static readonly Color Primary = Color.FromArgb(244,245,247);
    static readonly Color Secondary = Color.FromArgb(162,168,181);
    static readonly Color Accent = Color.FromArgb(185,243,106);
    static readonly Color Ink = Color.FromArgb(17,25,11);

    sealed class LauncherWindow : Form {
        readonly float scale;
        public int Px(int value) { return (int)Math.Round(value * scale); }
        public LauncherWindow(string title, int width, int height) {
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            Text = title;
            BackColor = Background;
            ForeColor = Primary;
            // ExtractAssociatedIcon cannot resolve a UNC path.
            if (!Self.Location.StartsWith(@"\\")) Icon = Icon.ExtractAssociatedIcon(Self.Location);
            using (var g = CreateGraphics()) scale = g.DpiX / 96f;
            ClientSize = new Size(Px(width), Px(height));
            // Dark caption on supporting Windows builds. Older versions ignore it.
            int dark = 1;
            DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int));
        }
        public Label Copy(string text, int x, int y, int width, int height, int size, Color color, bool emphasis) {
            var label = new Label {
                Text = text, UseMnemonic = false, AutoEllipsis = true, ForeColor = color,
                Bounds = new Rectangle(Px(x),Px(y),Px(width),Px(height)),
                TextAlign = ContentAlignment.MiddleLeft,
                Font = new Font(emphasis ? "Segoe UI Semibold" : "Segoe UI", size*scale, GraphicsUnit.Pixel)
            };
            Controls.Add(label);
            return label;
        }
        public void Heading(string heading, string detail) {
            var mark = new PictureBox { Bounds = new Rectangle(Px(28),Px(26),Px(44),Px(44)) };
            using (var source = Self.GetManifestResourceStream("Logo"))
            using (var logo = source == null ? Icon.ToBitmap() : Image.FromStream(source)) {
                mark.Image = new Bitmap(mark.Width, mark.Height);
                using (var g = Graphics.FromImage(mark.Image)) {
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                    g.DrawImage(logo, 0, 0, mark.Width, mark.Height);
                }
            }
            mark.Disposed += delegate { mark.Image.Dispose(); };
            Controls.Add(mark);
            Copy(heading, 84, 19, 367, 32, 23, Primary, true);
            Copy(detail, 85, 50, 385, 24, 14, Secondary, false);
        }
        public void Rule(int y) {
            Controls.Add(new Panel { Left = Px(28), Top = Px(y), Height = Px(1),
                Width = ClientSize.Width-Px(56), BackColor = Edge });
        }
        public Button Choice(string label, DialogResult result, int x, int y, int width, Color bg, Color fg) {
            var button = new ChoiceButton {
                Text = label, DialogResult = result, ForeColor = fg, BackColor = bg,
                FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand,
                Font = new Font("Segoe UI Semibold", 14*scale, GraphicsUnit.Pixel),
                Bounds = new Rectangle(Px(x),Px(y),Px(width),Px(40))
            };
            button.FlatAppearance.BorderSize = 0;
            button.FlatAppearance.MouseOverBackColor = ControlPaint.Light(bg,0.12f);
            button.FlatAppearance.MouseDownBackColor = ControlPaint.Dark(bg,0.1f);
            Controls.Add(button);
            return button;
        }
    }

    // Keep the native button's keyboard, dialog, hover and accessibility behavior.
    sealed class ChoiceButton : Button {
        protected override void OnPaint(PaintEventArgs e) {
            int d = Height / 3;
            using (var path = new GraphicsPath()) {
                path.AddArc(0,0,d,d,180,90);
                path.AddArc(Width-d,0,d,d,270,90);
                path.AddArc(Width-d,Height-d,d,d,0,90);
                path.AddArc(0,Height-d,d,d,90,90);
                path.CloseFigure();
                e.Graphics.Clear(Parent.BackColor);
                e.Graphics.SetClip(path, CombineMode.Intersect);
                base.OnPaint(e);
            }
        }
    }

    static LauncherWindow SetupWindow(bool replacing) {
        var dialog = new LauncherWindow("RiftDesk Setup", 606, 335);
        long cacheMB;
        int models = 0;
        using (var reader = new StreamReader(Self.GetManifestResourceStream("Files"))) {
            cacheMB = (long.Parse(reader.ReadLine()) + 999999L) / 1000000L;
            string row;
            while ((row = reader.ReadLine()) != null) {
                string name = row.Split('\t')[2];
                if ((name.StartsWith("bin/vulkan426/rife-v") || name.StartsWith("models/rife-v")) &&
                    name.EndsWith("/flownet.bin")) models++;
            }
        }
#if PUBLIC_SETUP
        dialog.Heading("RiftDesk", "Frame interpolation  ·  tools set up separately");
#else
        dialog.Heading("RiftDesk", "Frame interpolation  ·  " + models + " Vulkan models");
#endif
        dialog.Rule(94);
        dialog.Copy(replacing ? "Existing installation" : "Install for this account",
            25, 111, 351, 27, 17, Primary, true);
        dialog.Copy(replacing ? "Replace the current app for this account." :
            "Adds RiftDesk to Start and Installed apps.", 26, 140, 355, 22, 14, Secondary, false);
        dialog.Copy(Path.GetDirectoryName(Installed), 26, 163, 355, 22, 13, Secondary, false);
        dialog.AcceptButton = dialog.Choice(replacing ? "Replace installed app" : "Install RiftDesk",
            DialogResult.Yes, 396, 128, 182, Accent, Ink);
        dialog.Rule(202);
        dialog.Copy("Portable mode", 25, 217, 351, 27, 17, Primary, true);
        dialog.Copy("Run this file without adding it to Start.", 26, 245, 355, 22, 14, Secondary, false);
        dialog.Choice("Run portable", DialogResult.No, 396, 222, 182, ControlFill, Primary);
        dialog.Rule(283);
        long appMB = (new FileInfo(Self.Location).Length + 999999L) / 1000000L;
        dialog.Copy("Both modes cache " + cacheMB + " MB. Installing adds a " + appMB + " MB copy.",
            26, 294, 448, 28, 13, Secondary, false);
        dialog.CancelButton = dialog.Choice("Cancel", DialogResult.Cancel, 498, 288, 90, Background, Secondary);
        return dialog;
    }

    static DialogResult Setup(bool migration=false) {
        using (var dialog = SetupWindow(File.Exists(Installed))) {
            if (!migration) return dialog.ShowDialog();
            using (var timer = new System.Windows.Forms.Timer { Interval=120000 }) {
                timer.Tick += delegate {timer.Stop();dialog.DialogResult=DialogResult.Cancel;dialog.Close();};
                timer.Start();return dialog.ShowDialog();
            }
        }
    }

    static void PrepareFiles(string root, string build, bool check, bool install, bool update,
                             Action<int,string> report) {
        NoLinks(root);
        using (var guard = new Mutex(false, @"Local\RiftDesk-" + build)) {
            try {
                try { if (!guard.WaitOne(TimeSpan.FromMinutes(4))) throw new TimeoutException("Another copy is starting."); }
                catch (AbandonedMutexException) { }
                Restore(root, report);
            } finally { try { guard.ReleaseMutex(); } catch (ApplicationException) { } }
        }
        if (!check && (install || update)) {
            report(-1, install ? "Saving the app and Start shortcut" : "Updating the Start shortcut");
            string version = File.ReadAllText(Path.Combine(root, "VERSION")).Trim();
            if (install) Install(version);
            else Register(version);
        }
    }

    static Process PrepareAndOpen(string root, string build, bool install, bool update, ProcessStartInfo start) {
        using (var dialog = new LauncherWindow("RiftDesk", 484, 165)) {
            dialog.ControlBox = false;
            dialog.ShowInTaskbar = false;
            dialog.Heading(install ? "Installing RiftDesk" : "Opening RiftDesk", "Preparing local files");
            var track = new Panel { Left = dialog.Px(28), Top = dialog.Px(96), Width = dialog.Px(428),
                Height = dialog.Px(6), BackColor = Edge };
            var bar = new Panel { BackColor = Accent, Height = track.Height, Width = 0 };
            track.Controls.Add(bar);
            dialog.Controls.Add(track);
            var status = dialog.Copy("Checking files", 26, 113, 342, 24, 14, Secondary, false);
            var percent = dialog.Copy("", 388, 113, 70, 24, 14, Primary, true);
            percent.TextAlign = ContentAlignment.MiddleRight;
            Action<int,string> report = delegate(int value, string action) {
                dialog.BeginInvoke((MethodInvoker)delegate {
                    bar.Width = value < 0 ? track.Width : track.Width*value/100;
                    percent.Text = value < 0 ? "" : value + "%";
                    status.Text = action;
                });
            };
            // Keep the window responsive during hashing, extraction and the
            // installer copy. The worker owns the mutex and the shell COM calls.
            Exception failure = null;
            Process child = null;
            bool done = false;
            var worker = new Thread((ThreadStart)delegate {
                try {
                    PrepareFiles(root,build,false,install,update,report);
                    report(100, "Opening workspace…");
                    child = Process.Start(start);
                    if (child == null) throw new IOException("Cannot launch the included runtime.");
                    // Keep the startup message until the desktop window takes over.
                    // Never leave a hung process blocking the installer indefinitely.
                    var waiting = Stopwatch.StartNew();
                    while (waiting.ElapsedMilliseconds < 10000 && !child.WaitForExit(40)) {
                        child.Refresh();
                        if (child.MainWindowHandle != IntPtr.Zero) break;
                    }
                }
                catch (Exception ex) { failure = ex; }
                finally {
                    dialog.BeginInvoke((MethodInvoker)delegate { done = true; dialog.Close(); });
                }
            });
            worker.SetApartmentState(ApartmentState.STA);
            dialog.Shown += delegate { worker.Start(); };
            dialog.FormClosing += delegate(object sender, FormClosingEventArgs e) {
                if (!done && e.CloseReason == CloseReason.UserClosing) e.Cancel = true;
            };
            dialog.ShowDialog();
            worker.Join();
            if (failure != null) {
                if (child != null) child.Dispose();
                throw failure;
            }
            return child;
        }
    }

    [STAThread]
    static int Main(string[] args) {
        bool portable = Array.IndexOf(args, "--portable") >= 0;
#if PRIVATE_TEST
        portable = true;
#endif
        bool postUpdate = Array.IndexOf(args, "--post-update") >= 0;
#if PUBLIC_SETUP
        bool signedUpdate = Array.IndexOf(args, "--signed-update") >= 0;
        bool migration = Array.IndexOf(args, "--legacy-migration") >= 0 || signedUpdate;
        args = Array.FindAll(args, a => a != "--legacy-migration" && a != "--signed-update");
#else
        bool migration = false;
        bool signedUpdate = false;
#endif
        args = Array.FindAll(args, a => a != "--portable" && a != "--post-update");
        bool verify = args.Length > 0 && args[0] == "--verify-bundle";
        bool check = verify || Array.IndexOf(args,"--smoke-test") >= 0 ||
                     Array.IndexOf(args,"--smoke-ui") >= 0 || Array.IndexOf(args,"--launcher-self-test") >= 0;
        try {
            if(migration && (check || postUpdate || Array.IndexOf(args,"--uninstall")>=0))return 2;
            // Stable identity across installed and portable RiftDesk builds.
            // The changing build path of pythonw.exe must never become the app ID.
            string appId = "RiftDesk.Desktop";
            if (!check) {
                SetProcessDPIAware();
                if (SetCurrentProcessExplicitAppUserModelID(appId) < 0) {
                    appId = "RiftDesk.Desktop";
                    SetCurrentProcessExplicitAppUserModelID(appId);
                }
            }
            Application.EnableVisualStyles();
            string build;
            using (var table = Self.GetManifestResourceStream("Files")) build = Hash(table).Substring(0,16);
            string root = Path.Combine(Local, "RiftDesk", CacheFolder, build);
            bool installed = Self.Location.Equals(Installed, StringComparison.OrdinalIgnoreCase);
            bool install = false;
            if (args.Length == 1 && args[0] == "--uninstall") {
                if (!installed) throw new IOException("Uninstall RiftDesk from Windows Installed apps.");
                string pythonw = Path.Combine(root, "runtime", "pythonw.exe");
                if (File.Exists(pythonw))
                    using (File.Open(pythonw, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { }
                Uninstall(root);
                return 0;
            }
#if PUBLIC_SETUP
            if (verify) throw new IOException("Use --smoke-ui for external-tools launcher acceptance.");
            string publicPython = null;
            if (Array.IndexOf(args,"--launcher-self-test") < 0) {
                publicPython=PublicRuntime.Find();
                if (publicPython==null) {
                    if (!check && MessageBox.Show("RiftDesk needs an official signed Python 3.14 x64 installation with Tcl/Tk. Nothing will be installed automatically. Open the Python website?", "Python required",MessageBoxButtons.YesNo,MessageBoxIcon.Information,MessageBoxDefaultButton.Button2)==DialogResult.Yes)
                        Process.Start(new ProcessStartInfo("https://www.python.org/downloads/windows/"){UseShellExecute=true});
                    return 2;
                }
            }
#endif
            if (!installed && !portable && !check && !postUpdate) {
                var choice = Setup(migration);
                if (choice != DialogResult.Yes && choice != DialogResult.No) return migration ? 2 : 0;
                install = choice == DialogResult.Yes;
            }
            if(signedUpdate && install) {
                // Refuse a stale signed offer before opening the new UI, and again at commit.
                using(var archive=new ZipArchive(File.OpenRead(Self.Location),ZipArchiveMode.Read)) {
                    using(var reader=new StreamReader(archive.GetEntry("VERSION").Open()))
                        MayReplaceVersion(Installed,reader.ReadToEnd().Trim());
                }
            }
            if (check) PrepareFiles(root,build,true,false,false,null);
            if (Array.IndexOf(args,"--launcher-self-test") >= 0) return 0;
            string runtime = Path.Combine(root, "runtime");
#if PUBLIC_SETUP
            var start = new ProcessStartInfo(publicPython);
#else
            var start = new ProcessStartInfo(Path.Combine(runtime, "pythonw.exe"));
#endif
            start.CreateNoWindow = true;
            start.UseShellExecute = false;
            start.WorkingDirectory = root;
            start.EnvironmentVariables.Remove("PYTHONPATH");
            start.EnvironmentVariables.Remove("PYTHONHOME");
#if PUBLIC_SETUP
            PublicRuntime.CleanEnvironment(start);
            start.EnvironmentVariables["RIFTDESK_PUBLIC_SETUP"] = "1";
            start.EnvironmentVariables.Remove("RIFTDESK_MIGRATION_READY_EVENT");
#else
            start.EnvironmentVariables["TCL_LIBRARY"] = Path.Combine(runtime,"tcl","tcl8.6");
            start.EnvironmentVariables["TK_LIBRARY"] = Path.Combine(runtime,"tcl","tk8.6");
            start.EnvironmentVariables["PATH"] = Path.Combine(root,"bin") + ";" + Environment.SystemDirectory;
#endif
            start.EnvironmentVariables["RIFTDESK_PORTABLE_EXE"] = install ? Installed : Self.Location;
            start.EnvironmentVariables["RIFTDESK_APP_ID"] = appId;
#if PRIVATE_TEST
            start.EnvironmentVariables["RIFTDESK_TEST_BUILD"] = "1";
#else
            start.EnvironmentVariables.Remove("RIFTDESK_TEST_BUILD");
#endif
#if PUBLIC_SETUP
            start.Arguments = "-I -S -B -X utf8 " + Quote(Path.Combine(root,"RiftDesk.pyw"));
#else
            start.Arguments = "-I -B -X utf8 " + Quote(Path.Combine(root, verify ? "verify_bundle.py" : "RiftDesk.pyw"));
#endif
            for (int i = verify ? 1 : 0; i < args.Length; ++i) start.Arguments += " " + Quote(args[i]);
            if(migration) {
                string name=@"Local\RiftDeskMigrationReady-"+Guid.NewGuid().ToString("N");
                bool created;
                using(var ready=new EventWaitHandle(false,EventResetMode.ManualReset,name,out created)) {
                    if(!created)return 2;
                    start.EnvironmentVariables["RIFTDESK_MIGRATION_READY_EVENT"]=name;
                    // Signed updates verify startup before replacing the installed launcher.
                    using(var child=PrepareAndOpen(root,build,install&&!signedUpdate,false,start)) {
                        if(child==null)return 2;
                        var wait=Stopwatch.StartNew();
                        while(wait.ElapsedMilliseconds<30000) {
                            if(ready.WaitOne(100)) {
                                if(signedUpdate && install) {
                                    try { Install(File.ReadAllText(Path.Combine(root,"VERSION")).Trim(),true); }
                                    catch { try {child.Kill();child.WaitForExit(5000);}catch{} throw; }
                                }
                                return 0;
                            }
                            if(child.HasExited)return 2;
                        }
                        try {child.Kill();child.WaitForExit(5000);}catch{}
                        return 2;
                    }
                }
            }
            using (var child = check ? Process.Start(start) :
                   PrepareAndOpen(root, build, install, postUpdate && installed, start)) {
                if (child == null) throw new IOException("Cannot launch the included runtime.");
                if (check) { child.WaitForExit(); return child.ExitCode; }
                if (postUpdate && child.WaitForExit(5000)) return child.ExitCode;
            }
            return 0;
        } catch (Exception ex) {
            if (!check && !postUpdate) MessageBox.Show("Could not prepare RiftDesk. Close any running renders and check free disk space.\n\n" +
                ex.Message, "RiftDesk", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
