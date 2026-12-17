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

internal static class Standalone
{
    static readonly Assembly Self = Assembly.GetExecutingAssembly();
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

    [STAThread]
    static int Main(string[] args) {
        bool verify = args.Length > 0 && args[0] == "--verify-bundle";
        bool check = verify || Array.IndexOf(args,"--smoke-test") >= 0 ||
                     Array.IndexOf(args,"--smoke-ui") >= 0 || Array.IndexOf(args,"--launcher-self-test") >= 0;
        try {
            Application.EnableVisualStyles();
            string build;
            using (var table = Self.GetManifestResourceStream("Files")) build = Hash(table).Substring(0,16);
            string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "RiftDesk", "Builds", build);
            using (var guard = new Mutex(false, @"Local\RiftDesk-" + build)) {
                try {
                    try { if (!guard.WaitOne(TimeSpan.FromMinutes(4))) throw new TimeoutException("Another copy is starting."); }
                    catch (AbandonedMutexException) { }
                    Restore(root, check);
                } finally { try { guard.ReleaseMutex(); } catch (ApplicationException) { } }
            }
            if (Array.IndexOf(args,"--launcher-self-test") >= 0) return 0;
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
            start.EnvironmentVariables["RIFTDESK_PORTABLE_EXE"] = Self.Location;
            start.Arguments = "-I -B -X utf8 " + Quote(Path.Combine(root, verify ? "verify_bundle.py" : "RiftDesk.pyw"));
            for (int i = verify ? 1 : 0; i < args.Length; ++i) start.Arguments += " " + Quote(args[i]);
            using (var child = Process.Start(start)) {
                if (child == null) throw new IOException("Cannot launch the included runtime.");
                if (check) { child.WaitForExit(); return child.ExitCode; }
            }
            return 0;
        } catch (Exception ex) {
            if (!check) MessageBox.Show("Could not prepare RiftDesk. Check free disk space or download a fresh copy.\n\n" +
                ex.Message, "RiftDesk", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
