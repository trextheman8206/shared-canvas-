// Your other web browsers (Edge, Firefox, Brave, Tor Browser, Chrome…): found the way Windows lists
// them (Clients\StartMenuInternet), plus Tor Browser's usual folders, and opened with a page you choose.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using Microsoft.Win32;

static class Browsers
{
    class Found { public string Id, Name, Exe; }

    static string ExeOf(string command)
    {
        if (string.IsNullOrWhiteSpace(command)) return null;
        command = Environment.ExpandEnvironmentVariables(command.Trim());
        string exe = command.StartsWith("\"") ? command.Substring(1, Math.Max(0, command.IndexOf('"', 1) - 1)) : Regex.Match(command, @"^.*?\.exe", RegexOptions.IgnoreCase).Value;
        return exe.Length > 0 && File.Exists(exe) ? exe : null;
    }

    static string ShortcutTarget(string lnk)
    {
        try
        {
            var shellType = Type.GetTypeFromProgID("WScript.Shell");
            object shell = Activator.CreateInstance(shellType);
            object sc = shellType.InvokeMember("CreateShortcut", System.Reflection.BindingFlags.InvokeMethod, null, shell, new object[] { lnk });
            return (string)sc.GetType().InvokeMember("TargetPath", System.Reflection.BindingFlags.GetProperty, null, sc, null);
        }
        catch (Exception) { return null; }
    }

    static List<Found> All()
    {
        var list = new List<Found>();
        string test = Environment.GetEnvironmentVariable("ACC_TEST_BROWSERS");
        if (!string.IsNullOrEmpty(test))
        {
            foreach (var entry in test.Split(';'))
            {
                var p = entry.Split('|');
                if (p.Length == 3) list.Add(new Found { Id = p[0], Name = p[1], Exe = p[2] });
            }
            return list;
        }
        var roots = new[] {
            Tuple.Create(Registry.CurrentUser, @"SOFTWARE\Clients\StartMenuInternet"),
            Tuple.Create(Registry.LocalMachine, @"SOFTWARE\Clients\StartMenuInternet"),
            Tuple.Create(Registry.LocalMachine, @"SOFTWARE\WOW6432Node\Clients\StartMenuInternet"),
        };
        foreach (var root in roots)
        {
            using (var key = root.Item1.OpenSubKey(root.Item2))
            {
                if (key == null) continue;
                foreach (string sub in key.GetSubKeyNames())
                {
                    using (var b = key.OpenSubKey(sub))
                    using (var cmd = key.OpenSubKey(sub + @"\shell\open\command"))
                    {
                        string exe = ExeOf(cmd == null ? null : cmd.GetValue("") as string);
                        if (exe == null || sub.Equals("IEXPLORE.EXE", StringComparison.OrdinalIgnoreCase)) continue;
                        if (exe.StartsWith(Launcher.AppDir, StringComparison.OrdinalIgnoreCase)) continue; // this browser
                        if (list.Any(f => string.Equals(f.Exe, exe, StringComparison.OrdinalIgnoreCase))) continue;
                        string name = (b == null ? null : b.GetValue("") as string) ?? sub;
                        list.Add(new Found { Id = sub, Name = name.Length > 0 ? name : sub, Exe = exe });
                    }
                }
            }
        }
        // Tor Browser doesn't register itself: look where its installer puts it, and for its shortcut.
        string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var desktops = new[] { Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), Path.Combine(home, "Desktop"), Path.Combine(home, "OneDrive", "Desktop") };
        var candidates = desktops.Select(d => Path.Combine(d, @"Tor Browser\Browser\firefox.exe")).ToList();
        candidates.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Tor Browser\Browser\firefox.exe"));
        candidates.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"Tor Browser\Browser\firefox.exe"));
        foreach (var d in desktops.Where(Directory.Exists))
            foreach (var lnk in Directory.GetFiles(d, "Tor Browser*.lnk"))
            {
                string target = ShortcutTarget(lnk);
                if (target != null) candidates.Insert(0, target);
            }
        string tor = candidates.FirstOrDefault(File.Exists);
        if (tor != null) list.Add(new Found { Id = "tor-browser", Name = "Tor Browser", Exe = tor });
        return list;
    }

    public static object Handle(string type, Dictionary<string, object> req)
    {
        if (type == "browsers")
        {
            var r = Accounts.Ok();
            r["browsers"] = All().Select(b => new Dictionary<string, object> { { "id", b.Id }, { "name", b.Name } }).ToList();
            return r;
        }
        if (type == "browser-open")
        {
            string id = Accounts.Str(req, "id"), url = Accounts.Str(req, "url");
            var b = All().FirstOrDefault(f => f.Id == id);
            if (b == null) return Accounts.Fail("That browser isn't installed any more.");
            if (url != null && !Regex.IsMatch(url, "^https?://", RegexOptions.IgnoreCase)) return Accounts.Fail("Only web pages can be opened in another browser.");
            string testLog = Environment.GetEnvironmentVariable("ACC_TEST_OPEN_LOG");
            if (!string.IsNullOrEmpty(testLog))
            {
                File.AppendAllText(testLog, "browser\t" + b.Id + "\t" + (url ?? "") + "\n");
                return Accounts.Ok();
            }
            var psi = new ProcessStartInfo(b.Exe, url == null ? "" : Launcher.Quote(url)) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(b.Exe) };
            Process.Start(psi);
            return Accounts.Ok();
        }
        return null;
    }
}
