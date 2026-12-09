// Your cloud pool: OneDrive, Dropbox, Google Drive, pCloud and Box accounts (plus Google Drive for
// desktop's drive on this PC) used as one big space, through rclone (https://rclone.org).
//   - Accounts are ordered biggest first. Files the app saves (datasets, downloads) go to the first
//     account with room, so the biggest fills up first, then the next, and so on.
//   - With WinFsp installed, all of them show up together as one drive ("AI Cloud Pool").
//   - Search looks through every account.
// rclone keeps its sign-ins in <user data>\acc-rclone.conf. You sign in to each account yourself, in
// the browser; this code never sees a password.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Management;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

static partial class Cloud
{
    public const string Folder = "AI Command Center";
    const string VolumeName = "AI Cloud Pool";
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
    static readonly Dictionary<string, string> Kinds = new Dictionary<string, string> {
        { "onedrive", "OneDrive" }, { "dropbox", "Dropbox" }, { "drive", "Google Drive" }, { "pcloud", "pCloud" }, { "box", "Box" }, { "mega", "Mega" },
    };
    const long Spare = 64L * 1024 * 1024; // keep a little room free on each account

    static string Conf { get { return Path.Combine(Launcher.UserData, "acc-rclone.conf"); } }
    static string StateDir { get { Directory.CreateDirectory(Path.Combine(Launcher.UserData, "acc-cloud")); return Path.Combine(Launcher.UserData, "acc-cloud"); } }
    static string AutoMountFlag { get { return Path.Combine(StateDir, "auto-mount"); } }

    /* ── Tools ─────────────────────────────────────────────────── */

    public static string Rclone()
    {
        foreach (var dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            try { string p = Path.Combine(dir.Trim(), "rclone.exe"); if (dir.Trim().Length > 0 && File.Exists(p)) return p; }
            catch (Exception) { }
        }
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string link = Path.Combine(local, @"Microsoft\WinGet\Links\rclone.exe");
        if (File.Exists(link)) return link;
        string packages = Path.Combine(local, @"Microsoft\WinGet\Packages");
        if (Directory.Exists(packages))
            foreach (var d in Directory.GetDirectories(packages, "Rclone.Rclone*"))
            {
                var exe = Directory.GetFiles(d, "rclone.exe", SearchOption.AllDirectories).FirstOrDefault();
                if (exe != null) return exe;
            }
        return null;
    }

    public static bool HaveWinFsp()
    {
        return File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), @"WinFsp\bin\winfsp-x64.dll"));
    }

    static string Q(string s) { return Launcher.Quote(s); }
    static string Base { get { return "--config " + Q(Conf) + " "; } }

    class Result { public int Exit = -1; public string Out = "", Err = ""; public bool TimedOut; }

    static Result Run(string args, int timeoutMs)
    {
        var res = new Result();
        string exe = Rclone();
        if (exe == null) { res.Err = "rclone isn't installed."; return res; }
        var psi = new ProcessStartInfo(exe, Base + args)
        {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, RedirectStandardInput = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
        };
        using (var p = Process.Start(psi))
        {
            p.StandardInput.Close(); // never wait for typed answers
            var o = p.StandardOutput.ReadToEndAsync();
            var e = p.StandardError.ReadToEndAsync();
            if (!p.WaitForExit(timeoutMs))
            {
                try { p.Kill(); } catch (Exception) { }
                res.TimedOut = true;
                return res;
            }
            res.Exit = p.ExitCode; res.Out = o.Result; res.Err = e.Result;
        }
        return res;
    }

    /** Starts a process on its own (it keeps running after this helper exits), hidden. */
    static void Detach(string commandLine)
    {
        using (var startup = new ManagementClass("Win32_ProcessStartup").CreateInstance())
        using (var cls = new ManagementClass("Win32_Process"))
        {
            startup["ShowWindow"] = (ushort)0;
            var args = cls.GetMethodParameters("Create");
            args["CommandLine"] = commandLine;
            args["CurrentDirectory"] = StateDir;
            args["ProcessStartupInformation"] = startup;
            cls.InvokeMethod("Create", args, null);
        }
    }

    static string Shell(string rcloneArgs, string log)
    {
        return "cmd.exe /s /c \"" + Q(Rclone()) + " " + Base + rcloneArgs + " > " + Q(log) + " 2>&1\"";
    }

    /* ── Accounts ──────────────────────────────────────────────── */

    class Account
    {
        public string Name, Kind, Label, LocalPath;
        public bool SizeUnknown;
        public long Total = -1, Used = -1, Free = -1;
        public Dictionary<string, object> ToJson()
        {
            var d = new Dictionary<string, object> { { "name", Name }, { "kind", Kind }, { "label", Label }, { "total", Total }, { "used", Used }, { "free", Free } };
            if (LocalPath != null && Kind == "local") d["path"] = LocalPath; // a folder on this PC (not a cloud with a website)
            return d;
        }
    }

    static List<Account> Remotes()
    {
        var list = new List<Account>();
        if (Rclone() == null || !File.Exists(Conf)) return list;
        var r = Run("listremotes --long", 15000);
        foreach (var line in r.Out.Split('\n'))
        {
            var m = Regex.Match(line.Trim(), @"^([^:\s]+):\s+(\S+)$");
            if (!m.Success || !Kinds.ContainsKey(m.Groups[2].Value)) continue; // the pool itself, aliases…
            list.Add(new Account { Name = m.Groups[1].Value, Kind = m.Groups[2].Value, Label = Kinds[m.Groups[2].Value] });
        }
        return list;
    }

    /** Folders on this PC that sync to a cloud: Google Drive for desktop (tests use their own). */
    static List<Account> LocalOnes()
    {
        var list = new List<Account>();
        string test = Environment.GetEnvironmentVariable("ACC_TEST_CLOUD_DIRS");
        if (!string.IsNullOrEmpty(test))
        {
            int n = 1;
            // "C:\dir" is a plain folder; "onedrive=C:\dir" pretends to be that kind of cloud (kept in a folder).
            foreach (var entry in test.Split(';').Where(d => d.Length > 0))
            {
                var m = Regex.Match(entry, "^([a-z]+)=(.+)$");
                string kind = m.Success && Kinds.ContainsKey(m.Groups[1].Value) ? m.Groups[1].Value : "local";
                list.Add(new Account { Name = "test" + n++, Kind = kind, Label = kind == "local" ? "Test folder" : Kinds[kind], LocalPath = m.Success ? m.Groups[2].Value : entry });
            }
            return list;
        }
        foreach (var drive in DriveInfo.GetDrives())
        {
            try
            {
                string myDrive = Path.Combine(drive.RootDirectory.FullName, "My Drive");
                // Google Drive for desktop reports this PC's disk size, not your Google storage, so its
                // size counts as unknown (it's used last).
                if (drive.IsReady && Directory.Exists(myDrive))
                    list.Add(new Account { Name = "google-drive-desktop", Kind = "local", Label = "Google Drive (on this PC, " + drive.Name.TrimEnd('\\') + ")", LocalPath = myDrive, SizeUnknown = true });
            }
            catch (Exception) { }
        }
        return list;
    }

    static void Measure(Account a)
    {
        try
        {
            if (a.SizeUnknown) return;
            if (a.LocalPath != null)
            {
                var d = new DriveInfo(Path.GetPathRoot(a.LocalPath));
                a.Total = d.TotalSize; a.Free = d.AvailableFreeSpace; a.Used = a.Total - a.Free;
                return;
            }
            var r = Run("about " + Q(a.Name + ":") + " --json", 20000);
            if (r.Exit != 0) return;
            var j = Json.Deserialize<Dictionary<string, object>>(r.Out);
            object v;
            if (j.TryGetValue("total", out v)) a.Total = Convert.ToInt64(v);
            if (j.TryGetValue("used", out v)) a.Used = Convert.ToInt64(v);
            if (j.TryGetValue("free", out v)) a.Free = Convert.ToInt64(v);
            if (a.Free < 0 && a.Total >= 0 && a.Used >= 0) a.Free = a.Total - a.Used;
        }
        catch (Exception) { }
    }

    /** Every account with its size, biggest first. */
    static List<Account> Pool()
    {
        var all = Remotes().Concat(LocalOnes()).ToList();
        Task.WaitAll(all.Select(a => Task.Run(() => Measure(a))).ToArray(), 30000);
        return all.OrderByDescending(a => a.Total).ThenBy(a => a.Name).ToList();
    }

    /** The account a file of this size goes to: the first (biggest) one with room. */
    static Account Place(List<Account> pool, long size)
    {
        return pool.FirstOrDefault(a => a.Free < 0 || a.Free > size + Spare);
    }

    static string SafeRelative(string path)
    {
        if (string.IsNullOrEmpty(path)) return null;
        var parts = path.Replace('\\', '/').Split('/').Where(p => p.Length > 0 && p != "." && p != "..").Select(p => Regex.Replace(p, "[<>:\"|?*\\x00-\\x1f]", "_"));
        string rel = string.Join("/", parts);
        return rel.Length > 0 ? rel : null;
    }

    static string FreeName(string dir, string name)
    {
        string target = Path.Combine(dir, name);
        for (int n = 2; File.Exists(target); n++)
            target = Path.Combine(dir, Path.GetFileNameWithoutExtension(name) + " (" + n + ")" + Path.GetExtension(name));
        return target;
    }

    /* ── The drive ─────────────────────────────────────────────── */

    static IEnumerable<ManagementObject> MountProcesses()
    {
        using (var q = new ManagementObjectSearcher("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='rclone.exe'"))
            foreach (ManagementObject o in q.Get())
            {
                string cmd = o["CommandLine"] as string ?? "";
                if (cmd.Contains(" mount pool: ") && cmd.IndexOf(Conf, StringComparison.OrdinalIgnoreCase) >= 0) yield return o;
            }
    }

    public static string MountedLetter()
    {
        foreach (var o in MountProcesses())
        {
            var m = Regex.Match(o["CommandLine"] as string ?? "", @" mount pool: ([A-Z]):");
            if (m.Success && Directory.Exists(m.Groups[1].Value + @":\")) return m.Groups[1].Value + ":";
        }
        return null;
    }

    static string Mount(List<Account> pool)
    {
        if (!HaveWinFsp()) throw new Exception("WinFsp isn't installed yet.");
        if (!pool.Any()) throw new Exception("Connect a cloud account first.");
        string letter = MountedLetter();
        if (letter != null) return letter;
        // The pool: every account (whole drives), biggest first. Files you drop on the drive yourself
        // go where there's most room; files the app saves are placed biggest-first by this code.
        var upstreams = new List<string>();
        foreach (var a in pool)
        {
            if (a.LocalPath == null) { upstreams.Add(a.Name + ":"); continue; }
            string alias = "local-" + a.Name;
            Run("config delete " + Q(alias), 10000);
            Run("config create " + Q(alias) + " alias remote " + Q(a.LocalPath), 10000);
            upstreams.Add(alias + ":");
        }
        Run("config delete pool", 10000);
        var made = Run("config create pool union upstreams " + Q(string.Join(" ", upstreams)) + " create_policy mfs action_policy epall search_policy ff", 15000);
        if (made.Exit != 0) throw new Exception("Couldn't set up the pool: " + made.Err.Trim());
        string free = new[] { "X", "Y", "Z", "W", "V", "U", "T" }.FirstOrDefault(l => !Directory.Exists(l + @":\"));
        if (free == null) throw new Exception("No free drive letter.");
        Detach(Shell("mount pool: " + free + ": --vfs-cache-mode full --vfs-cache-max-size 2G --dir-cache-time 1m --network-mode --volname " + Q(VolumeName), Path.Combine(StateDir, "mount.log")));
        for (int i = 0; i < 40; i++)
        {
            Thread.Sleep(500);
            if (Directory.Exists(free + @":\")) break;
        }
        File.WriteAllText(AutoMountFlag, "1");
        return Directory.Exists(free + @":\") ? free + ":" : null;
    }

    /** At browser start: bring the drive back if you had it on. */
    public static void EnsureMounted()
    {
        if (!File.Exists(AutoMountFlag) || MountedLetter() != null || Rclone() == null || !HaveWinFsp()) return;
        try { Mount(Pool()); } catch (Exception) { }
    }

    /** After you signed in: saves the new account with the access rclone printed (runs on its own). */
    public static int Finish(string name, string kind, string log)
    {
        if (!Kinds.ContainsKey(kind) || !Regex.IsMatch(name, "^[a-z]+[0-9]+$")) return 2;
        string text = File.Exists(log) ? File.ReadAllText(log) : "";
        var m = Regex.Match(text, @"--->\s*(\{.*?\})\s*<---End paste", RegexOptions.Singleline);
        string result = Path.Combine(StateDir, "finish-" + name + ".log");
        if (!m.Success)
        {
            File.WriteAllText(result, "No sign-in came back (closed tab or timed out).");
            return 3;
        }
        // config_refresh_token false: we already have the sign-in, so rclone mustn't start another one.
        var r = Run("config create " + name + " " + kind + " token " + Q(m.Groups[1].Value) + " config_refresh_token false --non-interactive", 120000);
        // Questions rclone still has get answered: for OneDrive's "which drive", the one called
        // "OneDrive" (your main drive) first; if a choice is refused, the next one.
        var tried = new HashSet<string>();
        for (int round = 0; round < 12 && r.Exit == 0; round++)
        {
            Dictionary<string, object> q;
            try
            {
                int start = r.Out.IndexOf('{'), end = r.Out.LastIndexOf('}');
                q = start >= 0 && end > start ? Json.Deserialize<Dictionary<string, object>>(r.Out.Substring(start, end - start + 1)) : null;
            }
            catch (Exception) { break; }
            string state = q != null && q.ContainsKey("State") ? Convert.ToString(q["State"]) : "";
            if (string.IsNullOrEmpty(state)) break;
            var option = q.ContainsKey("Option") ? q["Option"] as Dictionary<string, object> : null;
            var choices = new List<string>();
            var examples = option != null && option.ContainsKey("Examples") ? option["Examples"] as System.Collections.ArrayList : null;
            if (examples != null)
                foreach (Dictionary<string, object> ex in examples)
                    if (Convert.ToString(ex.ContainsKey("Help") ? ex["Help"] : "").StartsWith("OneDrive", StringComparison.OrdinalIgnoreCase)) choices.Add(Convert.ToString(ex["Value"]));
            if (option != null && option.ContainsKey("Default") && option["Default"] != null)
                choices.Add(option["Default"] is bool ? ((bool)option["Default"] ? "true" : "false") : Convert.ToString(option["Default"]));
            if (examples != null)
                foreach (Dictionary<string, object> ex in examples) choices.Add(Convert.ToString(ex["Value"]));
            string answer = choices.FirstOrDefault(c => !tried.Contains(state + "|" + c)) ?? "";
            tried.Add(state + "|" + answer);
            r = Run("config update " + name + " --continue --state " + Q(state) + " --result " + Q(answer) + " --non-interactive", 120000);
        }
        File.Delete(log); // it held the access token
        // Signed in to an account that's already here (e.g. the browser was still signed in)? Don't keep a copy.
        string same = r.Exit == 0 ? SameAccountAs(name) : null;
        if (same != null)
        {
            Run("config delete " + Q(name), 30000);
            File.WriteAllText(result, "duplicate " + same);
            return 6;
        }
        File.WriteAllText(result, "exit " + r.Exit + "\n" + r.Out + "\n" + r.Err);
        return r.Exit == 0 ? 0 : 4;
    }

    /** The settings rclone saved for each account (sign-in tokens left out). */
    static Dictionary<string, Dictionary<string, string>> ConfSections()
    {
        var all = new Dictionary<string, Dictionary<string, string>>();
        if (!File.Exists(Conf)) return all;
        Dictionary<string, string> cur = null;
        foreach (var line in File.ReadAllLines(Conf))
        {
            var sec = Regex.Match(line, @"^\[(.+)\]\s*$");
            if (sec.Success) { all[sec.Groups[1].Value] = cur = new Dictionary<string, string>(); continue; }
            var kv = Regex.Match(line, @"^\s*([a-z_]+)\s*=\s*(.*)$");
            if (cur != null && kv.Success && kv.Groups[1].Value != "token") cur[kv.Groups[1].Value] = kv.Groups[2].Value.Trim();
        }
        return all;
    }

    /** Another account of the same kind with the same drive (OneDrive's drive id), or null. */
    static string SameAccountAs(string name)
    {
        var all = ConfSections();
        Dictionary<string, string> mine;
        if (!all.TryGetValue(name, out mine)) return null;
        string type, drive;
        if (!mine.TryGetValue("type", out type) || !mine.TryGetValue("drive_id", out drive) || drive.Length == 0) return null;
        foreach (var other in all)
        {
            string t2, d2;
            if (other.Key != name && other.Value.TryGetValue("type", out t2) && t2 == type && other.Value.TryGetValue("drive_id", out d2) && d2 == drive) return other.Key;
        }
        return null;
    }

    /* ── Requests from the panel ───────────────────────────────── */

    public static object Handle(string type, Dictionary<string, object> req)
    {
        if (type == null || !(type.StartsWith("cloud-") || type.StartsWith("code-") || type == "make-pdf")) return null;
        try { return HandleCloud(type, req); }
        catch (Exception e) { return Accounts.Fail(e.Message); }
    }

    static object HandleCloud(string type, Dictionary<string, object> req)
    {
        if (type == "cloud-status")
        {
            var r = Accounts.Ok();
            r["rclone"] = Rclone() != null;
            r["winfsp"] = HaveWinFsp();
            r["mounted"] = MountedLetter();
            r["accounts"] = Pool().Select(a => a.ToJson()).ToList();
            return r;
        }
        if (type == "cloud-add")
        {
            string kind = Accounts.Str(req, "kind");
            if (kind == null || !Kinds.ContainsKey(kind)) return Accounts.Fail("Unknown cloud.");
            if (Rclone() == null) return Accounts.Fail("rclone isn't installed yet.");
            var taken = new HashSet<string>(Remotes().Select(a => a.Name));
            int n = 1;
            while (taken.Contains(kind + n)) n++;
            string name = kind + n;
            string log = Path.Combine(StateDir, "add-" + name + ".log");
            if (File.Exists(log)) File.Delete(log);
            // rclone waits for you to sign in at the address it prints (the panel opens it in a tab), then
            // this launcher saves the account with the access rclone got (--cloud-finish).
            string finish = Q(Path.Combine(Launcher.AppDir, "AI Command Center Browser.exe")) + " --cloud-finish " + name + " " + kind + " " + Q(log);
            string testData = Environment.GetEnvironmentVariable("ACC_BROWSER_USER_DATA");
            if (!string.IsNullOrEmpty(testData)) finish += " " + Q("--user-data=" + testData);
            Detach("cmd.exe /s /c \"" + Q(Rclone()) + " " + Base + "authorize " + kind + " --auth-no-open-browser > " + Q(log) + " 2>&1 & " + finish + "\"");
            for (int i = 0; i < 60; i++)
            {
                Thread.Sleep(250);
                string text = "";
                try { using (var s = new FileStream(log, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)) using (var rd = new StreamReader(s)) text = rd.ReadToEnd(); }
                catch (Exception) { continue; }
                var m = Regex.Match(text, @"http://127\.0\.0\.1:53682/auth\?state=[A-Za-z0-9_\-]+");
                if (m.Success)
                {
                    var ok = Accounts.Ok();
                    ok["name"] = name;
                    ok["url"] = m.Value;
                    return ok;
                }
            }
            return Accounts.Fail("rclone didn't start the sign-in. Is another sign-in still open? Close that tab and try again.");
        }
        if (type == "cloud-add-mega")
        {
            // Mega has no sign-in page for apps: you type your Mega email and password in the panel. The
            // password goes to rclone's "obscure" through its input (not the command line) and is saved
            // only in rclone's settings file, never logged.
            string user = (Accounts.Str(req, "user") ?? "").Trim(), pass = Accounts.Str(req, "pass") ?? "";
            if (Rclone() == null) return Accounts.Fail("rclone isn't installed yet.");
            if (!Regex.IsMatch(user, @"^[^@\s\]\[]+@[^@\s\]\[]+$") || pass.Length == 0) return Accounts.Fail("Type your Mega email and password.");
            var sections = ConfSections();
            var same = sections.FirstOrDefault(s => s.Value.ContainsKey("type") && s.Value["type"] == "mega" && s.Value.ContainsKey("user") && string.Equals(s.Value["user"], user, StringComparison.OrdinalIgnoreCase));
            if (same.Key != null) return Accounts.Fail("That Mega account is already in your clouds.");
            int n = 1;
            while (sections.ContainsKey("mega" + n)) n++;
            string name = "mega" + n;
            string obscured;
            var psi = new ProcessStartInfo(Rclone(), "obscure -") { UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true };
            using (var p = Process.Start(psi))
            {
                p.StandardInput.Write(pass);
                p.StandardInput.Close();
                obscured = p.StandardOutput.ReadToEnd().Trim();
                p.WaitForExit(15000);
                if (p.ExitCode != 0 || obscured.Length == 0) return Accounts.Fail("rclone couldn't store the password.");
            }
            File.AppendAllText(Conf, "\n[" + name + "]\ntype = mega\nuser = " + user + "\npass = " + obscured + "\n");
            var check = Run("about " + Q(name + ":") + " --json", 90000);
            if (check.Exit != 0)
            {
                Run("config delete " + Q(name), 30000);
                string why = check.TimedOut ? "it took too long" : (check.Err.Split('\n').FirstOrDefault(l => l.Contains("ERROR") || l.Contains("CRITICAL")) ?? "sign-in failed").Trim();
                return Accounts.Fail("Mega didn't accept that sign-in (" + why + "). Accounts with two-step sign-in may not work through rclone.");
            }
            var ok = Accounts.Ok();
            ok["name"] = name;
            return ok;
        }
        if (type == "cloud-add-result")
        {
            string name = Accounts.Str(req, "name") ?? "";
            if (!Regex.IsMatch(name, "^[a-z]+[0-9]+$")) return Accounts.Fail("No such sign-in.");
            string finished = Path.Combine(StateDir, "finish-" + name + ".log");
            var r = Accounts.Ok();
            if (!File.Exists(finished)) { r["state"] = "waiting"; return r; }
            string text = File.ReadAllText(finished);
            if (text.StartsWith("duplicate ")) { r["state"] = "duplicate"; r["same"] = text.Substring(10).Trim(); }
            else if (text.StartsWith("exit 0") && Remotes().Any(a => a.Name == name)) r["state"] = "done";
            else { r["state"] = "failed"; r["message"] = text.StartsWith("No sign-in") ? "No sign-in came back (the tab was closed or it timed out)." : "rclone couldn't save it."; }
            return r;
        }
        if (type == "cloud-remove")
        {
            string name = Accounts.Str(req, "name");
            if (name == null || !Remotes().Any(a => a.Name == name)) return Accounts.Fail("No such account.");
            Run("config delete " + Q(name), 10000);
            return Accounts.Ok();
        }
        if (type == "cloud-save")
        {
            string rel = SafeRelative(Accounts.Str(req, "path"));
            string data = Accounts.Str(req, "data");
            if (rel == null || data == null) return Accounts.Fail("Nothing to save.");
            var bytes = Encoding.UTF8.GetBytes(data);
            var pool = Pool();
            var a = Place(pool, bytes.Length);
            if (a == null) return Accounts.Fail(pool.Any() ? "Every cloud account is full." : "Connect a cloud account first (Settings → Cloud pool).");
            if (a.LocalPath != null)
            {
                string target = Path.Combine(a.LocalPath, Folder, rel.Replace('/', '\\'));
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                File.WriteAllBytes(target, bytes);
            }
            else
            {
                string temp = Path.Combine(StateDir, Guid.NewGuid().ToString("N") + ".tmp");
                File.WriteAllBytes(temp, bytes);
                var r = Run("copyto " + Q(temp) + " " + Q(a.Name + ":" + Folder + "/" + rel), 300000);
                File.Delete(temp);
                if (r.Exit != 0) return Accounts.Fail("Upload failed: " + (r.TimedOut ? "it took too long" : r.Err.Trim()));
            }
            var ok = Accounts.Ok();
            ok["account"] = a.Label + (a.LocalPath == null ? " (" + a.Name + ")" : "");
            return ok;
        }
        if (type == "cloud-move")
        {
            // A finished download: moved to the pool so it doesn't fill up this PC.
            string file = Accounts.Str(req, "file");
            if (file == null || !File.Exists(file)) return Accounts.Fail("No such file.");
            long size = new FileInfo(file).Length;
            var pool = Pool();
            var a = Place(pool, size);
            if (a == null) return Accounts.Fail(pool.Any() ? "Every cloud account is full." : "No cloud account connected.");
            string name = Path.GetFileName(file);
            if (a.LocalPath != null)
            {
                string dir = Path.Combine(a.LocalPath, Folder, "Downloads");
                Directory.CreateDirectory(dir);
                File.Move(file, FreeName(dir, name));
            }
            else
            {
                // Uploads in the background; the file is removed from this PC once it's up.
                Detach(Shell("moveto " + Q(file) + " " + Q(a.Name + ":" + Folder + "/Downloads/" + name), Path.Combine(StateDir, "move.log")));
            }
            var ok = Accounts.Ok();
            ok["account"] = a.Label + (a.LocalPath == null ? " (" + a.Name + ")" : "");
            return ok;
        }
        if (type == "cloud-search")
        {
            string q = Regex.Replace(Accounts.Str(req, "q") ?? "", @"[*?\[\]{}\\""]", "").Trim();
            if (q.Length < 2) return Accounts.Fail("Type at least two letters.");
            var results = new List<Dictionary<string, object>>();
            var pool = Pool();
            var tasks = pool.Select(a => Task.Run(() => SearchOne(a, q))).ToArray();
            Task.WaitAll(tasks, 45000);
            foreach (var t in tasks.Where(t => t.IsCompleted && !t.IsFaulted)) results.AddRange(t.Result);
            var ok = Accounts.Ok();
            ok["results"] = results.Take(300).ToList();
            return ok;
        }
        if (type == "cloud-open")
        {
            string account = Accounts.Str(req, "account"), path = Accounts.Str(req, "path");
            string rel = SafeRelative(path);
            var local = LocalOnes().FirstOrDefault(a => a.Name == account);
            if (rel == null && local != null)
            {
                Process.Start("explorer.exe", Q(local.LocalPath)); // the folder itself (e.g. G:\My Drive)
                return Accounts.Ok();
            }
            if (rel == null) return Accounts.Fail("No file.");
            string letter = MountedLetter();
            string full = local != null ? Path.Combine(local.LocalPath, rel.Replace('/', '\\')) : letter != null ? letter + "\\" + rel.Replace('/', '\\') : null;
            if (full == null) return Accounts.Fail("Start the cloud drive first (Settings → Cloud pool), then it opens there.");
            Process.Start("explorer.exe", "/select," + Q(full));
            return Accounts.Ok();
        }
        if (type == "cloud-mount")
        {
            var ok = Accounts.Ok();
            ok["mounted"] = Mount(Pool());
            return ok;
        }
        if (type == "cloud-unmount")
        {
            foreach (var o in MountProcesses())
            {
                try { Process.GetProcessById(Convert.ToInt32(o["ProcessId"])).Kill(); } catch (Exception) { }
            }
            if (File.Exists(AutoMountFlag)) File.Delete(AutoMountFlag);
            return Accounts.Ok();
        }
        if (type == "cloud-open-drive")
        {
            string letter = MountedLetter();
            if (letter == null) return Accounts.Fail("The drive isn't running.");
            Process.Start("explorer.exe", letter + "\\");
            return Accounts.Ok();
        }
        var more = HandleFiles(type, req);
        return more ?? Accounts.Fail("Unknown request.");
    }

    static List<Dictionary<string, object>> SearchOne(Account a, string q)
    {
        var found = new List<Dictionary<string, object>>();
        if (a.LocalPath != null)
        {
            var until = DateTime.Now.AddSeconds(15);
            try
            {
                foreach (var f in Directory.EnumerateFiles(a.LocalPath, "*" + q + "*", SearchOption.AllDirectories))
                {
                    if (found.Count >= 150 || DateTime.Now > until) break;
                    var info = new FileInfo(f);
                    found.Add(new Dictionary<string, object> { { "account", a.Name }, { "label", a.Label }, { "path", f.Substring(a.LocalPath.Length).TrimStart('\\').Replace('\\', '/') }, { "size", info.Length }, { "modified", info.LastWriteTimeUtc.ToString("o") } });
                }
            }
            catch (Exception) { }
            return found;
        }
        var r = Run("lsjson " + Q(a.Name + ":") + " -R --files-only --fast-list --ignore-case --include " + Q("*" + q + "*"), 40000);
        if (r.Exit != 0) return found;
        try
        {
            foreach (var item in Json.Deserialize<List<Dictionary<string, object>>>(r.Out).Take(150))
                found.Add(new Dictionary<string, object> { { "account", a.Name }, { "label", a.Label }, { "path", Convert.ToString(item["Path"]) }, { "size", Convert.ToInt64(item["Size"]) }, { "modified", Convert.ToString(item["ModTime"]) } });
        }
        catch (Exception) { }
        return found;
    }
}
