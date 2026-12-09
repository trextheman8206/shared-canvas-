// Which side of the window the AI Command Center panel sits on. Chromium keeps this per profile in
// the setting side_panel.is_right_aligned, which can only change while the browser is closed (or
// in its own settings page). The choice is remembered in <user data>\acc-ui.json and written into
// every account's Preferences before the browser starts; "move it now" restarts the browser.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;

static class PanelSide
{
    static string UiFile { get { return Path.Combine(Launcher.UserData, "acc-ui.json"); } }

    /** "left", "right", or null when never chosen (Chromium's default: right). */
    public static string Saved()
    {
        try
        {
            var m = Regex.Match(File.ReadAllText(UiFile), "\"panelSide\"\\s*:\\s*\"(left|right)\"");
            return m.Success ? m.Groups[1].Value : null;
        }
        catch (Exception) { return null; }
    }

    public static void Save(string side)
    {
        Directory.CreateDirectory(Launcher.UserData);
        File.WriteAllText(UiFile, "{\"panelSide\":\"" + side + "\"}");
    }

    /** Profiles where Chromium has switched this app's built-in extension off (read-only check). Since
     *  Chrome 133 an extension registered as "unpacked" only runs while that profile's developer mode
     *  is on, and developer mode is a protected setting only the person can switch on. */
    public static List<string> ProfilesWithPanelOff()
    {
        var off = new List<string>();
        var json = new System.Web.Script.Serialization.JavaScriptSerializer { MaxJsonLength = int.MaxValue };
        foreach (var dir in ProfileDirs())
        {
            try
            {
                var root = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(Path.Combine(dir, "Secure Preferences")));
                var ext = ((root["extensions"] as Dictionary<string, object>)["settings"] as Dictionary<string, object>)[Launcher.ExtensionId] as Dictionary<string, object>;
                object reasons;
                if (ext != null && ext.TryGetValue("disable_reasons", out reasons) && reasons != null)
                {
                    bool any = reasons is System.Collections.ArrayList ? ((System.Collections.ArrayList)reasons).Count > 0 : Convert.ToInt64(reasons) != 0;
                    if (any) off.Add(Path.GetFileName(dir));
                }
            }
            catch (Exception) { /* no such profile data yet */ }
        }
        return off;
    }

    /** Opens Chromium's Extensions page in each such profile, with a note on the two switches. */
    public static void HelpTurnPanelOn(List<string> profiles)
    {
        if (profiles.Count == 0) return;
        foreach (var p in profiles)
            Launcher.Start(Launcher.Flags() + " " + Launcher.Quote("--profile-directory=" + p) + " " + Launcher.Quote("chrome://extensions/?id=" + Launcher.ExtensionId));
        System.Windows.Forms.MessageBox.Show(
            "Chromium switched off AI Command Center in " + (profiles.Count == 1 ? "one of your accounts" : profiles.Count + " of your accounts") +
            ".\n\nIn the Extensions page that just opened:\n  1. turn on \"Developer mode\" (top right), then\n  2. switch AI Command Center on.\n\nChromium remembers this, so you only do it once.",
            "AI Command Center Browser", System.Windows.Forms.MessageBoxButtons.OK, System.Windows.Forms.MessageBoxIcon.Information,
            System.Windows.Forms.MessageBoxDefaultButton.Button1, System.Windows.Forms.MessageBoxOptions.DefaultDesktopOnly);
    }

    public static IEnumerable<string> ProfileDirs()
    {
        if (!Directory.Exists(Launcher.UserData)) return new string[0];
        return Directory.GetDirectories(Launcher.UserData).Where(d => Regex.IsMatch(Path.GetFileName(d), @"^(Default|Profile \d{1,3})$")).ToList();
    }

    /** Writes the saved side into every account's Preferences (the browser must be closed). */
    public static void Apply()
    {
        string side = Saved();
        if (side == null || !Directory.Exists(Launcher.UserData)) return;
        string value = side == "right" ? "true" : "false";
        foreach (var dir in Directory.GetDirectories(Launcher.UserData).Where(d => Regex.IsMatch(Path.GetFileName(d), @"^(Default|Profile \d{1,3})$")))
        {
            string file = Path.Combine(dir, "Preferences");
            try
            {
                string text = File.Exists(file) ? File.ReadAllText(file) : "{}";
                string next = SetAlignment(text, value);
                if (next != text) File.WriteAllText(file, next);
            }
            catch (Exception) { /* leave that profile as it is */ }
        }
    }

    /** A small text edit of Chromium's JSON (keeps everything else exactly as it was). */
    public static string SetAlignment(string json, string value)
    {
        var existing = new Regex("(\"is_right_aligned\"\\s*:\\s*)(true|false)");
        if (existing.IsMatch(json)) return existing.Replace(json, "${1}" + value, 1);
        var panel = new Regex("\"side_panel\"\\s*:\\s*\\{");
        var m = panel.Match(json);
        if (m.Success)
        {
            int at = m.Index + m.Length;
            bool empty = json.Substring(at).TrimStart().StartsWith("}");
            return json.Insert(at, "\"is_right_aligned\":" + value + (empty ? "" : ","));
        }
        int open = json.IndexOf('{');
        if (open < 0) return json;
        bool emptyRoot = json.Substring(open + 1).TrimStart().StartsWith("}");
        return json.Insert(open + 1, "\"side_panel\":{\"is_right_aligned\":" + value + "}" + (emptyRoot ? "" : ","));
    }

    /* ── Restart the browser so the new side shows (runs as its own process) ── */

    delegate bool EnumProc(IntPtr hwnd, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr hwnd, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd, System.Text.StringBuilder name, int max);
    [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr hwnd);

    /** A real browser window (Chromium also owns small helper windows, e.g. input indicators). */
    static bool IsBrowserWindow(IntPtr h)
    {
        var name = new System.Text.StringBuilder(64);
        GetClassName(h, name, 64);
        return name.ToString() == "Chrome_WidgetWin_1" && GetWindowTextLength(h) > 0;
    }

    /** The --user-data-dir of a command line, in any of its quoting styles:
     *  "--user-data-dir=C:\a b\c"  or  --user-data-dir="C:\a b\c"  or  --user-data-dir=C:\abc */
    public static string UserDataOf(string cmd)
    {
        if (cmd == null) return null;
        const string flag = "--user-data-dir=";
        int i = cmd.IndexOf(flag, StringComparison.OrdinalIgnoreCase);
        if (i < 0) return null;
        int s = i + flag.Length;
        if (i > 0 && cmd[i - 1] == '"')
        {
            int e = cmd.IndexOf('"', s);
            return e < 0 ? cmd.Substring(s) : cmd.Substring(s, e - s);
        }
        if (s < cmd.Length && cmd[s] == '"')
        {
            int e = cmd.IndexOf('"', s + 1);
            return e < 0 ? cmd.Substring(s + 1) : cmd.Substring(s + 1, e - s - 1);
        }
        int space = cmd.IndexOf(' ', s);
        return space < 0 ? cmd.Substring(s) : cmd.Substring(s, space - s);
    }

    /** This app's browser processes: only the ones using this app's user-data folder. */
    static HashSet<uint> Browsers()
    {
        var pids = new HashSet<uint>();
        string data = Path.GetFullPath(Launcher.UserData).TrimEnd('\\');
        using (var q = new System.Management.ManagementObjectSearcher("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='chrome.exe'"))
            foreach (System.Management.ManagementObject o in q.Get())
            {
                string dir = UserDataOf(o["CommandLine"] as string);
                if (dir != null && string.Equals(dir.TrimEnd('\\'), data, StringComparison.OrdinalIgnoreCase))
                    pids.Add(Convert.ToUInt32(o["ProcessId"]));
            }
        return pids;
    }

    const uint WM_CLOSE = 0x0010, WM_SYSCOMMAND = 0x0112;
    const int IDC_EXIT = 34031; // Chromium's own "Exit" command: closes every window and keeps them for next time

    static void SendToWindows(HashSet<uint> pids, uint msg, IntPtr w, bool firstOnly)
    {
        bool sent = false;
        EnumWindows((h, l) =>
        {
            uint pid;
            GetWindowThreadProcessId(h, out pid);
            if (pids.Contains(pid) && IsWindowVisible(h) && !(firstOnly && sent) && IsBrowserWindow(h))
            {
                PostMessage(h, msg, w, IntPtr.Zero);
                sent = true;
            }
            return true;
        }, IntPtr.Zero);
    }

    static bool WaitClosed(int seconds)
    {
        var deadline = DateTime.Now.AddSeconds(seconds);
        while (Browsers().Count > 0)
        {
            if (DateTime.Now > deadline) return false;
            Thread.Sleep(300);
        }
        return true;
    }

    /** Exits the browser like its own Exit menu (it keeps all your windows), applies the side, reopens. */
    public static int Restart()
    {
        Thread.Sleep(600); // let the panel's request finish
        var pids = Browsers();
        if (pids.Count > 0)
        {
            SendToWindows(pids, WM_SYSCOMMAND, new IntPtr(IDC_EXIT), true);
            if (!WaitClosed(12))
            {
                SendToWindows(Browsers(), WM_CLOSE, IntPtr.Zero, false); // fallback: close each window
                if (!WaitClosed(20)) return 4; // still open (a dialog?): it applies at the next start
            }
        }
        Apply();
        // No --profile-directory: Chromium reopens every account that was open.
        Launcher.Start(Launcher.Flags() + " --restore-last-session");
        return 0;
    }

    /** Starts the restart as a process of its own, outside the browser (which is about to close). */
    public static void StartRestart()
    {
        // Through WMI, so the new process isn't tied to the browser that started this helper.
        string exe = Path.Combine(Launcher.AppDir, "AI Command Center Browser.exe");
        string line = Launcher.Quote(exe) + " --restart-browser";
        var env = Environment.GetEnvironmentVariable("ACC_BROWSER_USER_DATA");
        if (!string.IsNullOrEmpty(env))
        {
            // Tests: carry the user-data folder along (WMI processes don't inherit our environment).
            line += " " + Launcher.Quote("--user-data=" + env);
        }
        using (var cls = new System.Management.ManagementClass("Win32_Process"))
        {
            var args = cls.GetMethodParameters("Create");
            args["CommandLine"] = line;
            args["CurrentDirectory"] = Launcher.AppDir;
            cls.InvokeMethod("Create", args, null);
        }
    }
}
