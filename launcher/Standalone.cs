// The release EXE contains a ZIP payload and a compiled-in SHA-256 inventory.
// No Python discovery, shell invocation, PATH dependency, or startup download.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Standalone
{
    static readonly Assembly Self = Assembly.GetExecutingAssembly();
    const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\RiftDesk";
    static readonly string Local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
    static readonly string Installed = Path.Combine(Local, "Programs", "RiftDesk", "RiftDesk.exe");
    static readonly string Shortcut = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.Programs), "RiftDesk.lnk");

    static void NoLinks(string path) {
        for (; path != null; path = Path.GetDirectoryName(path)) {
            if ((Directory.Exists(path) || File.Exists(path)) &&
                    (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("RiftDesk cannot install through a symbolic link or junction.");
        }
    }

    static void Register(string version) {
        NoLinks(Shortcut);
        Directory.CreateDirectory(Path.GetDirectoryName(Shortcut));
        var shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        object link = shell.GetType().InvokeMember("CreateShortcut", BindingFlags.InvokeMethod,
            null, shell, new object[] { Shortcut });
        var type = link.GetType();
        type.InvokeMember("TargetPath", BindingFlags.SetProperty, null, link, new object[] { Installed });
        type.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, link,
            new object[] { Path.GetDirectoryName(Installed) });
        type.InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
        using (var key = Registry.CurrentUser.CreateSubKey(UninstallKey)) {
            key.SetValue("DisplayName", "RiftDesk");
            key.SetValue("DisplayVersion", version);
            key.SetValue("InstallLocation", Path.GetDirectoryName(Installed));
            key.SetValue("DisplayIcon", Installed);
            key.SetValue("UninstallString", Quote(Installed) + " --uninstall");
            key.SetValue("NoModify", 1);
            key.SetValue("NoRepair", 1);
        }
    }

    static void Install(string version) {
        NoLinks(Installed);
        Directory.CreateDirectory(Path.GetDirectoryName(Installed));
        string tmp = Installed + "." + Guid.NewGuid().ToString("N");
        string backup = tmp + ".previous";
        bool copied = false;
        try {
            File.Copy(Self.Location, tmp);
            using (var input = File.OpenRead(Self.Location))
                if (!Matches(tmp, input.Length, Hash(input))) throw new IOException("Incomplete installer copy.");
            if (File.Exists(Installed)) File.Replace(tmp, Installed, backup);
            else File.Move(tmp, Installed);
            copied = true;
            Register(version);
        } catch {
            if (copied) {
                if (File.Exists(backup)) File.Replace(backup, Installed, null);
                else { File.Delete(Installed); File.Delete(Shortcut); Registry.CurrentUser.DeleteSubKey(UninstallKey, false); }
            }
            throw;
        } finally { File.Delete(tmp); }
        if (File.Exists(backup)) File.Delete(backup);
    }

    static void Uninstall(string root) {
        NoLinks(Installed);
        NoLinks(Shortcut);
        NoLinks(root);
        if (MessageBox.Show("Remove RiftDesk and this version's bundled files?\n\n" +
                "Close RiftDesk first. Your videos, settings and optional CUDA runtime will be kept.",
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
            @"$p = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\RiftDesk\RiftDesk.exe'; " +
            @"Remove-Item -LiteralPath $p -ErrorAction Stop; " +
            @"Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\RiftDesk' -ErrorAction Stop; " +
            @"$d = Split-Path -Parent $p; if (![IO.Directory]::GetFileSystemEntries($d).Length) { [IO.Directory]::Delete($d) }";
        var cleanup = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            "-NoProfile -NonInteractive -WindowStyle Hidden -Command " + Quote(command)) {
            WorkingDirectory = Environment.SystemDirectory, UseShellExecute = false, CreateNoWindow = true
        };
        File.Delete(Shortcut);
        using (Process.Start(cleanup)) { }
    }
    static string Hash(Stream source) {
        using (var sha = new SHA256Cng())
            return BitConverter.ToString(sha.ComputeHash(source)).Replace("-", "").ToLowerInvariant();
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
        using (var input = File.OpenRead(file)) return Hash(input) == expected;
    }

    static void Restore(string root, bool quiet) {
        Directory.CreateDirectory(root);
        using (var input = File.OpenRead(Self.Location))
        using (var archive = new ZipArchive(input, ZipArchiveMode.Read))
        using (var reader = new StreamReader(Self.GetManifestResourceStream("Files")))
        using (var dialog = new Form()) {
            var bar = new ProgressBar { Left = 22, Top = 63, Width = 380, Height = 12 };
            if (!quiet) {
                dialog.ClientSize = new Size(425, 103);
                dialog.StartPosition = FormStartPosition.CenterScreen;
                dialog.FormBorderStyle = FormBorderStyle.FixedDialog;
                dialog.ControlBox = false;
                dialog.BackColor = Color.FromArgb(17,20,25);
                dialog.Text = "RiftDesk";
                dialog.Controls.Add(new Label { Text = "Preparing RiftDesk and its models…", Left = 20,
                    Top = 20, AutoSize = true, Font = new Font("Segoe UI", 12), ForeColor = Color.White });
                dialog.Controls.Add(bar);
                dialog.Show();
                Application.DoEvents();
            }
            long total = long.Parse(reader.ReadLine()), done = 0;
            var lastRefresh = Stopwatch.StartNew();
            string line;
            while ((line = reader.ReadLine()) != null) {
                string[] fields = line.Split('\t');
                string expected = fields[0], name = fields[2];
                long size = long.Parse(fields[1]);
                string target = Path.GetFullPath(Path.Combine(root, name));
                if (!target.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Unexpected package path.");
                if (!Matches(target, size, expected)) {
                    var entry = archive.GetEntry(name);
                    if (entry == null || entry.Length != size) throw new InvalidDataException(name);
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    string tmp = target + "." + Guid.NewGuid().ToString("N") + ".part";
                    try {
                        using (var output = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        using (var src = entry.Open()) src.CopyTo(output, 262144);
                        if (!Matches(tmp, size, expected)) throw new InvalidDataException("Damaged asset: " + name);
                        if (File.Exists(target)) File.Replace(tmp, target, null);
                        else File.Move(tmp, target);
                    } finally { if (File.Exists(tmp)) File.Delete(tmp); }
                }
                done += size;
                if (!quiet && lastRefresh.ElapsedMilliseconds >= 50) {
                    lastRefresh.Restart();
                    bar.Value = (int)(100L * done / total);
                    Application.DoEvents();
                }
            }
            if (done != total) throw new InvalidDataException("Incomplete app package.");
        }
    }

    static DialogResult Setup() {
        using (var dialog = new Form()) {
            Color mint = Color.FromArgb(164,233,196), slate = Color.FromArgb(37,44,55);
            dialog.Text = "RiftDesk Setup";
            dialog.Font = new Font("Segoe UI", 10);
            dialog.ClientSize = new Size(544, 288);
            dialog.StartPosition = FormStartPosition.CenterScreen;
            dialog.FormBorderStyle = FormBorderStyle.FixedDialog;
            dialog.MaximizeBox = dialog.MinimizeBox = false;
            dialog.BackColor = Color.FromArgb(17,20,25);
            dialog.ForeColor = Color.FromArgb(240,245,251);
            dialog.Controls.Add(new Label { Left = 26, Top = 20, Width = 490, Height = 43,
                Font = new Font("Segoe UI", 21, FontStyle.Bold), Text = "RiftDesk" });
            dialog.Controls.Add(new Label { Left = 28, Top = 70, Width = 490, Height = 52,
                Text = "Install for your Windows account to open RiftDesk from Start, manage it in Installed apps and update it from Setup." });
            dialog.Controls.Add(new Label { Left = 28, Top = 125, Width = 488, Height = 28,
                Text = Path.GetDirectoryName(Installed), AutoEllipsis = true, ForeColor = mint });
            dialog.Controls.Add(new Label { Left = 28, Top = 157, Width = 488, Height = 60,
                ForeColor = Color.FromArgb(182,195,208),
                Text = "Both options include all 36 Vulkan models and unpack about 1.1 GB to your app cache. Installation also saves a copy of this EXE." });
            string[] labels = { File.Exists(Installed) ? "Replace installed app" : "Install RiftDesk", "Run portable", "Cancel" };
            int[] xs = {28,226,394}, widths = {186,156,122};
            DialogResult[] choices = {DialogResult.Yes,DialogResult.No,DialogResult.Cancel};
            for (int i = 0; i < 3; i++) {
                var button = new Button { Left = xs[i], Width = widths[i], Top = 221, Height = 42,
                    BackColor = i == 0 ? mint : slate, ForeColor = i == 0 ? Color.FromArgb(21,45,36) : dialog.ForeColor,
                    FlatStyle = FlatStyle.Flat, Text = labels[i], DialogResult = choices[i],
                    UseVisualStyleBackColor = false };
                button.FlatAppearance.BorderSize = 0;
                dialog.Controls.Add(button);
                if (i == 0) dialog.AcceptButton = button;
                if (i == 2) dialog.CancelButton = button;
            }
            return dialog.ShowDialog();
        }
    }


    [STAThread]
    static int Main(string[] args) {
        bool portable = Array.IndexOf(args, "--portable") >= 0;
        bool postUpdate = Array.IndexOf(args, "--post-update") >= 0;
        args = Array.FindAll(args, a => a != "--portable" && a != "--post-update");
        bool verify = args.Length > 0 && args[0] == "--verify-bundle";
        bool check = verify || Array.IndexOf(args,"--smoke-test") >= 0 ||
                     Array.IndexOf(args,"--smoke-ui") >= 0 || Array.IndexOf(args,"--launcher-self-test") >= 0;
        try {
            Application.EnableVisualStyles();
            string build;
            using (var table = Self.GetManifestResourceStream("Files")) build = Hash(table).Substring(0,16);
            string root = Path.Combine(Local, "RiftDesk", "Builds", build);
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
            if (!installed && !portable && !check && !postUpdate) {
                var choice = Setup();
                if (choice == DialogResult.Cancel) return 0;
                install = choice == DialogResult.Yes;
            }
            NoLinks(root);
            using (var guard = new Mutex(false, @"Local\RiftDesk-" + build)) {
                try {
                    try { if (!guard.WaitOne(TimeSpan.FromMinutes(4))) throw new TimeoutException("Another copy is starting."); }
                    catch (AbandonedMutexException) { }
                    Restore(root, check);
                } finally { try { guard.ReleaseMutex(); } catch (ApplicationException) { } }
            }
            if (Array.IndexOf(args,"--launcher-self-test") >= 0) return 0;
            if (!check && (install || (postUpdate && installed))) {
                string version = File.ReadAllText(Path.Combine(root, "VERSION")).Trim();
                if (install) Install(version);
                else Register(version);
            }
            string runtime = Path.Combine(root, "runtime");
            var start = new ProcessStartInfo(Path.Combine(runtime, "pythonw.exe"));
            start.CreateNoWindow = true;
            start.UseShellExecute = false;
            start.WorkingDirectory = root;
            start.EnvironmentVariables.Remove("PYTHONPATH");
            start.EnvironmentVariables.Remove("PYTHONHOME");
            start.EnvironmentVariables["TCL_LIBRARY"] = Path.Combine(runtime,"tcl","tcl8.6");
            start.EnvironmentVariables["TK_LIBRARY"] = Path.Combine(runtime,"tcl","tk8.6");
            start.EnvironmentVariables["PATH"] = Path.Combine(root,"bin") + ";" + Environment.SystemDirectory;
            start.EnvironmentVariables["RIFTDESK_PORTABLE_EXE"] = install ? Installed : Self.Location;
            start.Arguments = "-I -B -X utf8 " + Quote(Path.Combine(root, verify ? "verify_bundle.py" : "RiftDesk.pyw"));
            for (int i = verify ? 1 : 0; i < args.Length; ++i) start.Arguments += " " + Quote(args[i]);
            using (var child = Process.Start(start)) {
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
