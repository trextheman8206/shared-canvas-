// Files the app makes and keeps: PDFs (made by this app's own Chromium, so every language, emoji and
// code block prints right), and the Code Hub's projects, kept in your cloud pool under
// "AI Command Center/Code/<project>/" on the biggest account with room.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

static partial class Cloud
{
    const string CodeFolder = "Code";
    const long MaxFile = 5L * 1024 * 1024;
    static readonly HashSet<string> SkipDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
        ".git", "node_modules", ".chromium", ".ublock", "release", "dist", "out", "bin", "obj", ".venv", "venv", "__pycache__", ".next", ".cache", "coverage", "target", ".gradle", ".idea", ".vs",
    };

    [DllImport("shell32.dll")]
    static extern int SHGetKnownFolderPath([MarshalAs(UnmanagedType.LPStruct)] Guid id, uint flags, IntPtr token, out IntPtr path);

    static string DownloadsFolder()
    {
        IntPtr p;
        if (SHGetKnownFolderPath(new Guid("374DE290-123F-4565-9164-39C4925E467B"), 0, IntPtr.Zero, out p) == 0)
        {
            string s = Marshal.PtrToStringUni(p);
            Marshal.FreeCoTaskMem(p);
            return s;
        }
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
    }

    static string SafeName(string name, string fallback)
    {
        string n = Regex.Replace(name ?? "", "[<>:\"/\\\\|?*\\x00-\\x1f]", "_").Trim().TrimEnd('.');
        return n.Length == 0 ? fallback : (n.Length > 120 ? n.Substring(0, 120) : n);
    }

    /** Makes a PDF of an HTML page with this app's Chromium (headless, its own throwaway profile). */
    static string MakePdf(string html, string work)
    {
        string page = Path.Combine(work, "page.html");
        File.WriteAllText(page, html, new UTF8Encoding(false));
        string pdf = Path.Combine(work, "out.pdf");
        var psi = new ProcessStartInfo(Launcher.Chrome,
            "--headless=new --disable-gpu --no-first-run --no-default-browser-check --disable-extensions --no-pdf-header-footer " +
            Q("--user-data-dir=" + Path.Combine(work, "profile")) + " " + Q("--print-to-pdf=" + pdf) + " " + Q(new Uri(page).AbsoluteUri))
        { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true };
        using (var p = Process.Start(psi))
        {
            p.StandardOutput.ReadToEndAsync();
            p.StandardError.ReadToEndAsync();
            if (!p.WaitForExit(180000)) { try { p.Kill(); } catch (Exception) { } }
        }
        if (!File.Exists(pdf)) throw new Exception("Chromium couldn't make the PDF.");
        return pdf;
    }

    /** Puts a finished file in Downloads or in the cloud pool ("AI Command Center/<folder>/"). */
    static string Deliver(string file, string name, string dest, string folder)
    {
        if (dest == "cloud")
        {
            var pool = Pool();
            var a = Place(pool, new FileInfo(file).Length);
            if (a == null) throw new Exception(pool.Any() ? "Every cloud account is full." : "Connect a cloud account first.");
            if (a.LocalPath != null)
            {
                string dir = Path.Combine(a.LocalPath, Folder, folder);
                Directory.CreateDirectory(dir);
                File.Copy(file, FreeName(dir, name));
            }
            else
            {
                var r = Run("copyto " + Q(file) + " " + Q(a.Name + ":" + Folder + "/" + folder + "/" + name), 600000);
                if (r.Exit != 0) throw new Exception("Upload failed: " + (r.TimedOut ? "it took too long" : r.Err.Trim()));
            }
            return a.Label + (a.LocalPath == null ? " (" + a.Name + ")" : "");
        }
        string target = FreeName(DownloadsFolder(), name);
        File.Copy(file, target);
        return target;
    }

    /* ── Code Hub ─────────────────────────────────────────────── */

    static IEnumerable<string> ProjectFiles(string root)
    {
        var stack = new Stack<string>();
        stack.Push(root);
        int count = 0;
        while (stack.Count > 0 && count < 20000)
        {
            string dir = stack.Pop();
            string[] subs, files;
            try { subs = Directory.GetDirectories(dir); files = Directory.GetFiles(dir); }
            catch (Exception) { continue; }
            foreach (var s in subs) if (!SkipDirs.Contains(Path.GetFileName(s)) && !IsLink(s)) stack.Push(s);
            foreach (var f in files)
            {
                long len;
                try { len = new FileInfo(f).Length; } catch (Exception) { continue; }
                if (len > MaxFile) continue;
                count++;
                yield return f;
            }
        }
    }

    static bool IsLink(string dir)
    {
        try { return (new DirectoryInfo(dir).Attributes & FileAttributes.ReparsePoint) != 0; }
        catch (Exception) { return true; }
    }

    static string Git(string folder, string args)
    {
        try
        {
            var psi = new ProcessStartInfo("git", "-C " + Q(folder) + " " + args) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8 };
            using (var p = Process.Start(psi))
            {
                var o = p.StandardOutput.ReadToEndAsync();
                p.StandardError.ReadToEndAsync();
                if (!p.WaitForExit(15000)) { p.Kill(); return null; }
                return p.ExitCode == 0 ? o.Result : null;
            }
        }
        catch (Exception) { return null; }
    }

    static Dictionary<string, object> ProjectMeta(string name, string source, int files, long bytes)
    {
        var meta = new Dictionary<string, object> { { "name", name }, { "source", source }, { "updatedAt", DateTime.UtcNow.ToString("o") }, { "files", files }, { "bytes", bytes } };
        string branch = source == null ? null : Git(source, "rev-parse --abbrev-ref HEAD");
        if (branch != null)
        {
            // Only commits that touch this folder (a folder inside a bigger repository, even your user
            // folder, would otherwise show that repository's history).
            var commits = new List<object>();
            foreach (var line in (Git(source, "log -60 --date=short --pretty=format:%h%x09%ad%x09%an%x09%s -- .") ?? "").Split('\n'))
            {
                var parts = line.TrimEnd('\r').Split(new[] { '\t' }, 4);
                if (parts.Length == 4) commits.Add(new Dictionary<string, object> { { "hash", parts[0] }, { "date", parts[1] }, { "author", parts[2] }, { "subject", parts[3] } });
            }
            if (commits.Count > 0) meta["git"] = new Dictionary<string, object> { { "branch", branch.Trim() }, { "commits", commits } };
        }
        return meta;
    }

    /** Copies files into a project (replacing it) on the account chosen for its size. */
    static string StoreProject(string name, List<KeyValuePair<string, string>> files, Dictionary<string, object> meta, string sourceFolder)
    {
        // files: relative path (with /) → full path of a file on this PC
        long size = files.Sum(f => new FileInfo(f.Value).Length);
        var pool = Pool();
        // Keep a project where it already is, if that account still has room.
        var existing = FindProject(pool, name);
        var a = existing != null && (existing.Free < 0 || existing.Free > size + Spare) ? existing : Place(pool, size);
        if (a == null) throw new Exception(pool.Any() ? "Every cloud account is full." : "Connect a cloud account first (Settings → Cloud pool).");
        string metaJson = Json.Serialize(meta);
        if (a.LocalPath != null)
        {
            string root = Path.Combine(a.LocalPath, Folder, CodeFolder, name);
            if (Directory.Exists(root)) Directory.Delete(root, true);
            foreach (var f in files)
            {
                string target = Path.Combine(root, f.Key.Replace('/', '\\'));
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                File.Copy(f.Value, target, true);
            }
            File.WriteAllText(Path.Combine(root, ".acc-project.json"), metaJson, new UTF8Encoding(false));
        }
        else
        {
            string list = Path.Combine(StateDir, "files-" + Guid.NewGuid().ToString("N") + ".txt");
            string metaFile = Path.Combine(StateDir, "meta-" + Guid.NewGuid().ToString("N") + ".json");
            try
            {
                // rclone wants one source folder: the files' common root is the project folder itself.
                string source = sourceFolder;
                File.WriteAllLines(list, files.Select(f => f.Key), new UTF8Encoding(false));
                var r = Run("sync " + Q(source) + " " + Q(a.Name + ":" + Folder + "/" + CodeFolder + "/" + name) + " --files-from " + Q(list) + " --exclude .acc-project.json", 1800000);
                if (r.Exit != 0) throw new Exception("Upload failed: " + (r.TimedOut ? "it took too long" : r.Err.Trim()));
                File.WriteAllText(metaFile, metaJson, new UTF8Encoding(false));
                Run("copyto " + Q(metaFile) + " " + Q(a.Name + ":" + Folder + "/" + CodeFolder + "/" + name + "/.acc-project.json"), 120000);
            }
            finally { try { File.Delete(list); File.Delete(metaFile); } catch (Exception) { } }
        }
        return a.Label + (a.LocalPath == null ? " (" + a.Name + ")" : "");
    }

    static Account FindProject(List<Account> pool, string name)
    {
        foreach (var a in pool)
        {
            if (a.LocalPath != null) { if (Directory.Exists(Path.Combine(a.LocalPath, Folder, CodeFolder, name))) return a; continue; }
            var r = Run("lsjson " + Q(a.Name + ":" + Folder + "/" + CodeFolder) + " --dirs-only", 30000);
            if (r.Exit == 0 && r.Out.Contains("\"Name\":\"" + name + "\"")) return a;
        }
        return null;
    }

    static List<Dictionary<string, object>> Projects(Account a)
    {
        var list = new List<Dictionary<string, object>>();
        if (a.LocalPath != null)
        {
            string dir = Path.Combine(a.LocalPath, Folder, CodeFolder);
            if (!Directory.Exists(dir)) return list;
            foreach (var d in Directory.GetDirectories(dir))
            {
                var p = new Dictionary<string, object> { { "name", Path.GetFileName(d) }, { "account", a.Name }, { "label", a.Label } };
                string meta = Path.Combine(d, ".acc-project.json");
                if (File.Exists(meta)) try { p["meta"] = Json.DeserializeObject(File.ReadAllText(meta)); } catch (Exception) { }
                list.Add(p);
            }
            return list;
        }
        var r = Run("lsjson " + Q(a.Name + ":" + Folder + "/" + CodeFolder) + " --dirs-only", 30000);
        if (r.Exit != 0) return list;
        try
        {
            foreach (var item in Json.Deserialize<List<Dictionary<string, object>>>(r.Out))
                list.Add(new Dictionary<string, object> { { "name", Convert.ToString(item["Name"]) }, { "account", a.Name }, { "label", a.Label } });
        }
        catch (Exception) { }
        return list;
    }

    static Account AccountNamed(string name)
    {
        return Remotes().Concat(LocalOnes()).FirstOrDefault(a => a.Name == name);
    }

    static string PickFolder()
    {
        string picked = null;
        var t = new Thread(() =>
        {
            using (var dlg = new System.Windows.Forms.FolderBrowserDialog { Description = "Pick a project folder for the Code Hub", ShowNewFolderButton = false })
            using (var owner = new System.Windows.Forms.Form { TopMost = true, ShowInTaskbar = false, Width = 0, Height = 0, StartPosition = System.Windows.Forms.FormStartPosition.CenterScreen })
            {
                owner.Show();
                owner.Activate();
                if (dlg.ShowDialog(owner) == System.Windows.Forms.DialogResult.OK) picked = dlg.SelectedPath;
            }
        });
        t.SetApartmentState(ApartmentState.STA);
        t.Start();
        t.Join();
        return picked;
    }

    static object HandleFiles(string type, Dictionary<string, object> req)
    {
        if (type == "make-pdf")
        {
            string html = Accounts.Str(req, "html");
            string name = SafeName(Accounts.Str(req, "name"), "export") + ".pdf";
            string dest = Accounts.Str(req, "dest") == "cloud" ? "cloud" : "downloads";
            string folder = SafeRelative(Accounts.Str(req, "folder")) ?? "Exports";
            if (html == null) return Accounts.Fail("Nothing to print.");
            string work = Path.Combine(StateDir, "pdf-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(work);
            try
            {
                string pdf = MakePdf(html, work);
                var ok = Accounts.Ok();
                ok["where"] = Deliver(pdf, name, dest, folder);
                ok["bytes"] = new FileInfo(pdf).Length;
                return ok;
            }
            finally { try { Directory.Delete(work, true); } catch (Exception) { } }
        }
        if (type == "code-pick-folder")
        {
            var ok = Accounts.Ok();
            ok["folder"] = PickFolder();
            return ok;
        }
        if (type == "code-projects")
        {
            var pool = Pool();
            var tasks = pool.Select(a => Task.Run(() => Projects(a))).ToArray();
            Task.WaitAll(tasks, 45000);
            var ok = Accounts.Ok();
            ok["projects"] = tasks.Where(t => t.IsCompleted && !t.IsFaulted).SelectMany(t => t.Result).ToList();
            return ok;
        }
        if (type == "code-add-folder")
        {
            string folder = Accounts.Str(req, "folder");
            if (folder == null || !Directory.Exists(folder)) return Accounts.Fail("That folder doesn't exist.");
            folder = Path.GetFullPath(folder).TrimEnd('\\');
            string name = SafeName(Accounts.Str(req, "name") ?? Path.GetFileName(folder), "project");
            var files = ProjectFiles(folder).Select(f => new KeyValuePair<string, string>(f.Substring(folder.Length + 1).Replace('\\', '/'), f)).ToList();
            if (!files.Any()) return Accounts.Fail("No files to add in that folder.");
            var meta = ProjectMeta(name, folder, files.Count, files.Sum(f => new FileInfo(f.Value).Length));
            var ok = Accounts.Ok();
            ok["name"] = name;
            ok["files"] = files.Count;
            ok["account"] = StoreProject(name, files, meta, folder);
            return ok;
        }
        if (type == "code-save-files")
        {
            // Code from chats: files given as text, saved as a project.
            string name = SafeName(Accounts.Str(req, "project"), "from-chats");
            var given = req.ContainsKey("files") ? req["files"] as System.Collections.ArrayList : null;
            if (given == null || given.Count == 0) return Accounts.Fail("No code to save.");
            string temp = Path.Combine(StateDir, "code-" + Guid.NewGuid().ToString("N"));
            try
            {
                var files = new List<KeyValuePair<string, string>>();
                foreach (Dictionary<string, object> f in given)
                {
                    string rel = SafeRelative(Convert.ToString(f["path"]));
                    if (rel == null) continue;
                    string full = Path.Combine(temp, rel.Replace('/', '\\'));
                    Directory.CreateDirectory(Path.GetDirectoryName(full));
                    File.WriteAllText(full, Convert.ToString(f["text"]), new UTF8Encoding(false));
                    files.Add(new KeyValuePair<string, string>(rel, full));
                }
                var meta = ProjectMeta(name, null, files.Count, files.Sum(f => new FileInfo(f.Value).Length));
                meta["source"] = null; // from chats, not a folder on this PC
                string account = StoreProject(name, files, meta, temp);
                var ok = Accounts.Ok();
                ok["account"] = account;
                ok["files"] = files.Count;
                return ok;
            }
            finally { try { Directory.Delete(temp, true); } catch (Exception) { } }
        }
        if (type == "code-tree")
        {
            var a = AccountNamed(Accounts.Str(req, "account") ?? "");
            string project = SafeName(Accounts.Str(req, "project"), "");
            if (a == null || project.Length == 0) return Accounts.Fail("No such project.");
            var files = new List<Dictionary<string, object>>();
            object meta = null;
            if (a.LocalPath != null)
            {
                string root = Path.Combine(a.LocalPath, Folder, CodeFolder, project);
                if (!Directory.Exists(root)) return Accounts.Fail("No such project.");
                foreach (var f in Directory.EnumerateFiles(root, "*", SearchOption.AllDirectories).Take(8000))
                {
                    string rel = f.Substring(root.Length + 1).Replace('\\', '/');
                    if (rel == ".acc-project.json") { try { meta = Json.DeserializeObject(File.ReadAllText(f)); } catch (Exception) { } continue; }
                    files.Add(new Dictionary<string, object> { { "path", rel }, { "size", new FileInfo(f).Length } });
                }
            }
            else
            {
                string remote = a.Name + ":" + Folder + "/" + CodeFolder + "/" + project;
                var r = Run("lsjson " + Q(remote) + " -R --files-only --fast-list", 60000);
                if (r.Exit != 0) return Accounts.Fail("Couldn't list it: " + r.Err.Trim());
                foreach (var item in Json.Deserialize<List<Dictionary<string, object>>>(r.Out).Take(8000))
                {
                    string rel = Convert.ToString(item["Path"]);
                    if (rel == ".acc-project.json") continue;
                    files.Add(new Dictionary<string, object> { { "path", rel }, { "size", Convert.ToInt64(item["Size"]) } });
                }
                var m = Run("cat " + Q(remote + "/.acc-project.json"), 30000);
                if (m.Exit == 0) try { meta = Json.DeserializeObject(m.Out); } catch (Exception) { }
            }
            var ok = Accounts.Ok();
            ok["files"] = files.OrderBy(f => Convert.ToString(f["path"]), StringComparer.OrdinalIgnoreCase).ToList();
            ok["meta"] = meta;
            return ok;
        }
        if (type == "code-read")
        {
            var a = AccountNamed(Accounts.Str(req, "account") ?? "");
            string project = SafeName(Accounts.Str(req, "project"), "");
            string rel = SafeRelative(Accounts.Str(req, "path"));
            if (a == null || project.Length == 0 || rel == null) return Accounts.Fail("No such file.");
            const int Max = 700000;
            byte[] bytes;
            if (a.LocalPath != null)
            {
                string full = Path.Combine(a.LocalPath, Folder, CodeFolder, project, rel.Replace('/', '\\'));
                if (!File.Exists(full)) return Accounts.Fail("No such file.");
                using (var s = File.OpenRead(full))
                {
                    bytes = new byte[Math.Min(s.Length, Max)];
                    int got = 0;
                    while (got < bytes.Length) { int n = s.Read(bytes, got, bytes.Length - got); if (n <= 0) break; got += n; }
                }
            }
            else
            {
                var r = Run("cat " + Q(a.Name + ":" + Folder + "/" + CodeFolder + "/" + project + "/" + rel) + " --count " + Max, 60000);
                if (r.Exit != 0) return Accounts.Fail("Couldn't read it: " + r.Err.Trim());
                bytes = Encoding.UTF8.GetBytes(r.Out);
            }
            var ok = Accounts.Ok();
            if (Array.IndexOf(bytes, (byte)0) >= 0) ok["binary"] = true;
            else ok["text"] = Encoding.UTF8.GetString(bytes);
            ok["truncated"] = bytes.Length >= Max;
            return ok;
        }
        return null;
    }
}
