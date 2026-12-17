// Build with .NET Framework x64 csc: /target:winexe /platform:x64 /optimize+
// Stable launch shim. It makes no HTTP requests and does not replace app files.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

internal static class RiftDeskLauncher
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBoxW(IntPtr hwnd, string body, string title, uint flags);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CommandLineToArgvW(string commandLine, out int argc);
    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr memory);

    private static readonly Regex PythonTag = new Regex(@"^3\.(\d{1,2})(?:\.\d{1,4})?$", RegexOptions.CultureInvariant);

    private sealed class Runtime
    {
        public readonly string Exe;
        public readonly bool IsPythonLauncher;
        public readonly int Minor;
        public Runtime(string exe, bool launcher, int minor)
        {
            Exe = exe;
            IsPythonLauncher = launcher;
            Minor = minor;
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        // Non-interactive, with no third-party dependencies or user files.
        if (args.Length == 1 && args[0] == "--launcher-self-test")
            return SelfTest();

        try {
            string root = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            if (!LocalAbsolute(root))
                return Fail("Extract RiftDesk to a normal local folder before opening it.");
            string entry = Path.Combine(root, "RiftDesk.pyw");
            if (!RegularLocal(entry))
                return Fail("RiftDesk.pyw wasn't found beside RiftDesk.exe. Extract the entire app ZIP, then open RiftDesk.exe from that folder.");

            string updateLock = Path.Combine(root, ".rift-update.lock");
            for (int i = 0; i < 60 && Directory.Exists(updateLock); i++)
                Thread.Sleep(100);
            if (Directory.Exists(updateLock))
                return Fail("RiftDesk is still applying an update. Wait a few seconds and reopen RiftDesk.");

            Runtime runtime = FindRuntime(root);
            if (runtime == null)
                return Fail("RiftDesk needs 64-bit Python 3.10 or newer with Tcl/Tk. Install Python from python.org, then reopen the app. The Start RiftDesk.cmd launcher can show more setup information.");

            ProcessStartInfo start = new ProcessStartInfo(runtime.Exe);
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.WorkingDirectory = root;
            start.Arguments = MakeArguments(runtime.IsPythonLauncher, entry, args);
            // A registered Python launcher must not initiate installing a runtime.
            start.EnvironmentVariables["PYTHON_MANAGER_AUTOMATIC_INSTALL"] = "0";
            start.EnvironmentVariables.Remove("PYLAUNCHER_ALLOW_INSTALL");
            start.EnvironmentVariables.Remove("PYLAUNCHER_ALWAYS_INSTALL");
            using (Process child = Process.Start(start)) {
                if (child == null)
                    return Fail("Python couldn't launch RiftDesk. Check START-HERE.md or use Start RiftDesk.cmd to see diagnostics.");
                foreach (string arg in args) {
                    if (arg == "--smoke-ui" || arg == "--smoke-test") {
                        child.WaitForExit();
                        return child.ExitCode;
                    }
                }
            }
            return 0;
        } catch (InvalidOperationException e) {
            return Fail(e.Message);
        } catch (Exception e) {
            return Fail("Windows couldn't launch RiftDesk. Start RiftDesk.cmd may show more detail.\r\n\r\n" + e.Message);
        }
    }

    private static int Fail(string message)
    {
        MessageBoxW(IntPtr.Zero, message, "RiftDesk", 0x10u);
        return 1;
    }

    private static string MakeArguments(bool viaLauncher, string main, string[] args)
    {
        StringBuilder text = new StringBuilder(viaLauncher ? "-3 " : "");
        text.Append("-E -s -B -X utf8 ").Append(Quote(main));
        foreach (string arg in args)
            text.Append(' ').Append(Quote(arg));
        return text.ToString();
    }

    // Windows CRT semantics: inside quotes, double backslashes before a quote
    // and before the closing delimiter. This never invokes cmd.exe.
    private static string Quote(string arg)
    {
        StringBuilder q = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in arg) {
            if (c == '\\') {
                slashes++;
                continue;
            }
            if (c == '"')
                q.Append('\\', slashes * 2 + 1).Append('"');
            else
                q.Append('\\', slashes).Append(c);
            slashes = 0;
        }
        q.Append('\\', slashes * 2).Append('"');
        return q.ToString();
    }

    private static bool LocalAbsolute(string p)
    {
        return !String.IsNullOrEmpty(p) && p.Length >= 3 &&
               ((p[0] >= 'A' && p[0] <= 'Z') || (p[0] >= 'a' && p[0] <= 'z')) &&
               p[1] == ':' && (p[2] == '\\' || p[2] == '/') &&
               p.IndexOf(':', 2) == -1;
    }

    private static bool RegularLocal(string raw)
    {
        if (!LocalAbsolute(raw))
            return false;
        try {
            string path = Path.GetFullPath(raw);
            FileAttributes f = File.GetAttributes(path);
            if ((f & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
                return false;
            DirectoryInfo parent = Directory.GetParent(path);
            while (parent != null) {
                if ((parent.Attributes & FileAttributes.ReparsePoint) != 0)
                    return false;
                parent = parent.Parent;
            }
            return true;
        } catch (Exception) { return false; }
    }

    private static bool X64Pe(string path)
    {
        if (!RegularLocal(path))
            return false;
        try {
            using (FileStream f = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            using (BinaryReader r = new BinaryReader(f)) {
                if (f.Length < 70 || r.ReadUInt16() != 0x5a4d)
                    return false;
                f.Position = 0x3c;
                uint offset = r.ReadUInt32();
                if (offset < 0x40 || offset > f.Length - 6 || offset > 4 * 1024 * 1024)
                    return false;
                f.Position = offset;
                return r.ReadUInt32() == 0x00004550 && r.ReadUInt16() == 0x8664;
            }
        } catch (Exception) { return false; }
    }

    private static int FileMinor(string path)
    {
        try {
            FileVersionInfo v = FileVersionInfo.GetVersionInfo(path);
            return v.FileMajorPart == 3 ? v.FileMinorPart : -1;
        } catch (Exception) { return -1; }
    }

    private static int TagMinor(string tag)
    {
        Match m = PythonTag.Match(tag ?? "");
        int result;
        return m.Success && Int32.TryParse(m.Groups[1].Value, out result) ? result : -1;
    }

    private static Runtime Candidate(string p, int minor)
    {
        if (minor < 10 || !LocalAbsolute(p) ||
            !String.Equals(Path.GetFileName(p), "pythonw.exe", StringComparison.OrdinalIgnoreCase) || !X64Pe(p))
            return null;
        int actual = FileMinor(p);
        if (actual >= 0 && actual < 10)
            return null;
        return new Runtime(Path.GetFullPath(p), false, Math.Max(minor, actual));
    }

    private static int VenvMinor(string cfg)
    {
        if (!RegularLocal(cfg))
            return -1;
        try {
            if (new FileInfo(cfg).Length > 16384)
                return -1;
            foreach (string line in File.ReadLines(cfg)) {
                string[] parts = line.Split(new char[] {'='}, 2);
                if (parts.Length == 2 && String.Equals(parts[0].Trim(), "version", StringComparison.OrdinalIgnoreCase))
                    return TagMinor(parts[1].Trim());
            }
        } catch (Exception) {}
        return -1;
    }

    private static Runtime FindRuntime(string root)
    {
        string venv = Path.Combine(root, ".venv");
        string venvConfig = Path.Combine(venv, "pyvenv.cfg");
        string venvExe = Path.Combine(venv, "Scripts", "pythonw.exe");
        if (File.Exists(venvConfig) || File.Exists(venvExe)) {
            Runtime found = Candidate(venvExe, VenvMinor(venvConfig));
            if (found == null)
                throw new InvalidOperationException("The RiftDesk .venv isn't a working local 64-bit Python 3.10+ environment. See CUDA-SETUP.md or use Start RiftDesk.cmd to check it.");
            return found;
        }

        Runtime best = null;
        foreach (RegistryHive hive in new RegistryHive[] {RegistryHive.CurrentUser, RegistryHive.LocalMachine}) {
            try {
                using (RegistryKey b = RegistryKey.OpenBaseKey(hive, RegistryView.Registry64))
                using (RegistryKey python = b.OpenSubKey(@"SOFTWARE\Python\PythonCore", false)) {
                    if (python == null)
                        continue;
                    foreach (string tag in python.GetSubKeyNames()) {
                        int minor = TagMinor(tag);
                        if (minor < 10)
                            continue;
                        using (RegistryKey install = python.OpenSubKey(tag + @"\InstallPath", false)) {
                            if (install == null)
                                continue;
                            string registered = install.GetValue("WindowedExecutablePath") as string;
                            string folder = install.GetValue("") as string;
                            Runtime found = Candidate(registered, minor);
                            if (found == null && LocalAbsolute(folder))
                                found = Candidate(Path.Combine(folder, "pythonw.exe"), minor);
                            if (found != null && (best == null || found.Minor > best.Minor))
                                best = found;
                        }
                    }
                }
            } catch (Exception) {}
        }
        if (best != null)
            return best;

        string perUser = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                      "Programs", "Python");
        string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        foreach (string folder in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';')) {
            string parent = folder.Trim().Trim('"');
            if (!LocalAbsolute(parent))
                continue;
            string p;
            try { p = Path.GetFullPath(parent).TrimEnd('\\', '/'); }
            catch (Exception) { continue; }
            // Ignore PATH overrides in random downloads or project folders.
            string approved = perUser.TrimEnd('\\') + "\\";
            string machine = programFiles.TrimEnd('\\') + "\\";
            string tail = p.StartsWith(approved, StringComparison.OrdinalIgnoreCase) ? p.Substring(approved.Length) :
                          p.StartsWith(machine, StringComparison.OrdinalIgnoreCase) ? p.Substring(machine.Length) : "";
            if (!Regex.IsMatch(tail, @"^Python3[0-9]{2}$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant))
                continue;
            string exe = Path.Combine(p, "pythonw.exe");
            Runtime found = Candidate(exe, FileMinor(exe));
            if (found != null && (best == null || found.Minor > best.Minor))
                best = found;
        }
        if (best != null)
            return best;

        string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        foreach (string p in new string[] {Path.Combine(windows, "pyw.exe"),
                                           Path.Combine(perUser, "Launcher", "pyw.exe")}) {
            if (X64Pe(p))
                return new Runtime(Path.GetFullPath(p), true, -1);
        }
        return null;
    }

    private static int SelfTest()
    {
        try {
            string[] values = {"", @"D:\An Edit\", "letter \"quotes\"", @"one\\two", "\u00e9\U0001f9ea", "&whoami|more"};
            string a = MakeArguments(true, @"D:\Rift Desk\RiftDesk.pyw", values);
            int count;
            IntPtr argv = CommandLineToArgvW("probe.exe " + a, out count);
            if (argv == IntPtr.Zero)
                return 2;
            try {
                if (count != 8 + values.Length)
                    return 3;
                string entry = Marshal.PtrToStringUni(Marshal.ReadIntPtr(argv, 7 * IntPtr.Size));
                if (entry != @"D:\Rift Desk\RiftDesk.pyw")
                    return 4;
                for (int i = 0; i < values.Length; i++) {
                    if (Marshal.PtrToStringUni(Marshal.ReadIntPtr(argv, (8 + i) * IntPtr.Size)) != values[i])
                        return 5;
                }
            } finally {
                LocalFree(argv);
            }
            if (LocalAbsolute(@"\\host\share\pythonw.exe") || LocalAbsolute(@"C:relative\pythonw.exe") ||
                LocalAbsolute(@"C:\foo\file:stream") || !LocalAbsolute(@"C:\Python\pythonw.exe"))
                return 6;
            return 0;
        } catch (Exception) { return 7; }
    }
}
