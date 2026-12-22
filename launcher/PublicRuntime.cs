// Locate a user-installed, authenticode-verified CPython 3.14 x64.
// No PATH/venv/py launcher discovery; no download, install or elevation.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using Microsoft.Win32;

internal static class PublicRuntime {
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct FileInfoTrust { public uint cbStruct; public string path; public IntPtr file, knownSubject; }
    [StructLayout(LayoutKind.Sequential)]
    struct TrustData { public uint cbStruct; public IntPtr callback, client; public uint ui, revocation, union;
        public IntPtr info; public uint action; public IntPtr state, url; public uint flags, context; }
    [DllImport("wintrust.dll", ExactSpelling=true, PreserveSig=true)]
    static extern int WinVerifyTrust(IntPtr hwnd, [MarshalAs(UnmanagedType.LPStruct)] Guid action, ref TrustData data);
    static readonly Guid VerifyAction = new Guid("00AAC56B-CD44-11d0-8CC2-00C04FC295EE");

    static bool LocalFile(string file) {
        try {
            if (String.IsNullOrEmpty(file) || file.Length<3 || file[1]!=':' || file[2]!='\\' || file.IndexOf(':',2)>=0) return false;
            string full=Path.GetFullPath(file), root=Path.GetPathRoot(full);
            if(new DriveInfo(root).DriveType!=DriveType.Fixed)return false;
            string p=root;
            if((File.GetAttributes(p)&FileAttributes.ReparsePoint)!=0)return false;
            foreach(string part in full.Substring(root.Length).Split('\\')) {
                p=Path.Combine(p,part);
                if((File.GetAttributes(p)&FileAttributes.ReparsePoint)!=0)return false;
            }
            return File.Exists(full);
        } catch { return false; }
    }
    static bool SignedPython(string file) {
        if (!LocalFile(file)) return false;
        try {
            using (var stream=File.OpenRead(file)) using(var r=new BinaryReader(stream)) {
                if (stream.Length<70 || r.ReadUInt16()!=0x5a4d) return false;
                stream.Position=0x3c; uint offset=r.ReadUInt32();
                if(offset<0x40 || offset>stream.Length-6 || offset>4194304) return false;
                stream.Position=offset;if(r.ReadUInt32()!=0x4550 || r.ReadUInt16()!=0x8664) return false;
            }
            var info=new FileInfoTrust{cbStruct=(uint)Marshal.SizeOf(typeof(FileInfoTrust)),path=file};
            IntPtr ptr=Marshal.AllocHGlobal(Marshal.SizeOf(typeof(FileInfoTrust)));
            try {
                Marshal.StructureToPtr(info,ptr,false);
                var data=new TrustData{cbStruct=(uint)Marshal.SizeOf(typeof(TrustData)),ui=2,revocation=0,union=1,info=ptr,flags=0x1010};
                if (WinVerifyTrust(new IntPtr(-1),VerifyAction,ref data)!=0) return false;
            } finally { Marshal.DestroyStructure(ptr,typeof(FileInfoTrust));Marshal.FreeHGlobal(ptr); }
            using(var cert=new X509Certificate2(X509Certificate.CreateFromSignedFile(file))) {
                if(!String.Equals(cert.GetNameInfo(X509NameType.SimpleName,false),"Python Software Foundation",StringComparison.Ordinal)) return false;
            }
            var v=FileVersionInfo.GetVersionInfo(file);
            return v.FileMajorPart==3 && v.FileMinorPart==14;
        } catch {return false;}
    }
    public static void CleanEnvironment(ProcessStartInfo start) {
        foreach(string k in new[]{"PYTHONPATH","PYTHONHOME","PYTHONSTARTUP","PYTHONUSERBASE","PYTHONINSPECT","PYTHONPYCACHEPREFIX","TCL_LIBRARY","TK_LIBRARY","PYTHON_MANAGER_AUTOMATIC_INSTALL","PYLAUNCHER_ALLOW_INSTALL","PYLAUNCHER_ALWAYS_INSTALL","RIFTDESK_PRIVATE_UPDATES","RIFTDESK_TEST_BUILD"})
            start.EnvironmentVariables.Remove(k);
        start.EnvironmentVariables["PYTHON_MANAGER_AUTOMATIC_INSTALL"]="0";
        start.EnvironmentVariables["PATH"]=Environment.SystemDirectory;
    }
    static bool TclReady(string folder) {
        string exe=Path.Combine(folder,"python.exe");
        if(!SignedPython(exe) || !SignedPython(Path.Combine(folder,"pythonw.exe")) || !SignedPython(Path.Combine(folder,"python314.dll")))return false;
        var p=new ProcessStartInfo(exe,"-I -S -B -c \"import tkinter as t,sys; r=t.Tk(); r.withdraw(); r.destroy(); sys.exit(0 if sys.version_info[:2]==(3,14) else 1)\""){
            UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=folder};
        CleanEnvironment(p);
        try{using(var process=Process.Start(p)){
            if(process==null)return false;
            if(!process.WaitForExit(12000)){try{process.Kill();}catch{}return false;}
            return process.ExitCode==0;
        }}catch{return false;}
    }
    public static string Find() {
        var folders=new List<string>();
        foreach(var hive in new[]{RegistryHive.CurrentUser,RegistryHive.LocalMachine})try {
            using(var root=RegistryKey.OpenBaseKey(hive,RegistryView.Registry64))
            using(var install=root.OpenSubKey(@"SOFTWARE\Python\PythonCore\3.14\InstallPath",false))
                if(install!=null && install.GetValue("") is string)folders.Add((string)install.GetValue(""));
        }catch{}
        string local=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        folders.Add(Path.Combine(local,"Python","pythoncore-3.14-64"));
        folders.Add(Path.Combine(local,"Programs","Python","Python314"));
        folders.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"Python314"));
        foreach(string folder in folders)try { if(TclReady(folder))return Path.Combine(folder,"pythonw.exe"); }catch{}
        return null;
    }
}
