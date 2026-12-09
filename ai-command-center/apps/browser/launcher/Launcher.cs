// AI Command Center Browser launcher: starts the bundled Chromium with this app's own browser
// profile and the AI Command Center extension built in. Compiled by scripts/package.mjs with the
// C# compiler that ships with Windows (.NET Framework 4), so it needs no install of its own.
//
// It has three jobs:
//   (no args / web addresses)          open the browser (Main account) or a new window of it
//   --apply-icon <file> <icon.ico>     put the app icon into Chromium (installer, updater)
//   chrome-extension://<id>/ …         Chromium starts it as the extension's native messaging
//                                      helper for accounts (see Accounts.cs)
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("AI Command Center Browser")]
[assembly: System.Reflection.AssemblyProduct("AI Command Center Browser")]
[assembly: System.Reflection.AssemblyDescription("AI Command Center Browser")]
[assembly: System.Reflection.AssemblyVersion("0.1.0.0")]
[assembly: System.Reflection.AssemblyFileVersion("0.1.0.0")]

static class Launcher
{
    public const string ExtensionId = "adkclcpjhikhcjohjlbkjcokimnebhgo";

    // Windows command-line quoting, so each argument reaches Chromium unchanged.
    public static string Quote(string a)
    {
        if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return a;
        var sb = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in a)
        {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') { sb.Append('\\', slashes * 2 + 1); sb.Append('"'); slashes = 0; continue; }
            sb.Append('\\', slashes); slashes = 0; sb.Append(c);
        }
        sb.Append('\\', slashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    public static string AppDir { get { return AppDomain.CurrentDomain.BaseDirectory; } }
    public static string Chrome { get { return Path.Combine(AppDir, "chromium", "chrome.exe"); } }

    /** The browser's user-data folder (tests point ACC_BROWSER_USER_DATA at a throwaway one). */
    public static string UserData
    {
        get
        {
            string data = Environment.GetEnvironmentVariable("ACC_BROWSER_USER_DATA");
            if (string.IsNullOrEmpty(data))
                data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AI Command Center Browser", "User Data");
            return data;
        }
    }

    /** The switches every start uses: this app's profile folder, the built-in extension, no first-run pages. */
    public static string Flags()
    {
        var flags = new StringBuilder();
        flags.Append(Quote("--user-data-dir=" + UserData)).Append(' ');
        // This app's extension, plus the ad blocker (uBlock Origin Lite) when it's installed alongside.
        string extensions = Path.Combine(AppDir, "extension");
        string ublock = Path.Combine(AppDir, "ublock");
        if (File.Exists(Path.Combine(ublock, "manifest.json"))) extensions += "," + ublock;
        flags.Append(Quote("--load-extension=" + extensions)).Append(' ');
        flags.Append("--no-default-browser-check --no-first-run");
        return flags.ToString();
    }

    /** The local start page that waits for the extension, then opens `then` (or a new tab) in that account. */
    public static string StartPage(string profileDir, string then)
    {
        string start = Path.Combine(AppDir, "start.html");
        if (!File.Exists(start)) return then;
        string url = new Uri(start).AbsoluteUri + "?profile=" + Uri.EscapeDataString(profileDir);
        if (!string.IsNullOrEmpty(then)) url += "&then=" + Uri.EscapeDataString(then);
        return url;
    }

    [STAThread]
    static int Main(string[] args)
    {
        // Used by the installer and the Chromium updater, not by people.
        if (args.Length == 3 && args[0] == "--apply-icon")
        {
            try { return IconPatch.Apply(args[1], args[2]); }
            catch (Exception e) { Console.Error.WriteLine(e.Message); return 2; }
        }
        // Restart the browser so a new panel side shows (started by the helper below, on its own).
        if (args.Length >= 1 && args[0] == "--restart-browser")
        {
            foreach (string a in args)
                if (a.StartsWith("--user-data=")) Environment.SetEnvironmentVariable("ACC_BROWSER_USER_DATA", a.Substring(12));
            try { return PanelSide.Restart(); }
            catch (Exception) { return 5; }
        }
        // The MCP server an AI tool (Gemini CLI, Claude Desktop) starts to use this browser.
        if (args.Length >= 1 && args[0] == "--mcp")
        {
            try { return Bridge.ServeMcp(); }
            catch (Exception) { return 6; }
        }
        // Saves a cloud account after you signed in (started by the cloud pool, on its own).
        if (args.Length >= 4 && args[0] == "--cloud-finish")
        {
            foreach (string a in args)
                if (a.StartsWith("--user-data=")) Environment.SetEnvironmentVariable("ACC_BROWSER_USER_DATA", a.Substring(12));
            try { return Cloud.Finish(args[1], args[2], args[3]); }
            catch (Exception) { return 5; }
        }
        // Chromium starts native messaging helpers with the calling extension's origin first.
        if (args.Length >= 1 && args[0].StartsWith("chrome-extension://", StringComparison.OrdinalIgnoreCase))
        {
            if (args[0].TrimEnd('/') != "chrome-extension://" + ExtensionId) return 3;
            return Accounts.Serve();
        }

        if (!File.Exists(Chrome))
        {
            MessageBox.Show("Chromium is missing from " + Path.Combine(AppDir, "chromium") + ".\nRun \"Update AI Command Center Browser\" from the Start menu to get it back.", "AI Command Center Browser", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        // Let the extension reach this launcher for accounts (refreshed on every start, so it
        // survives moves and reinstalls).
        try { Accounts.Register(); } catch (Exception) { /* accounts just won't be available */ }

        var line = new StringBuilder(Flags()).Append(" --profile-directory=Default");
        // Only web addresses are passed on (e.g. a link opened with this browser), plus the one switch
        // the updater uses to bring your tabs back after it restarts the browser.
        bool opensSomething = false;
        foreach (string a in args)
        {
            if (a.StartsWith("http://", StringComparison.OrdinalIgnoreCase) || a.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
            {
                line.Append(' ').Append(Quote(a));
                opensSomething = true;
            }
            else if (a == "--restore-last-session")
            {
                line.Append(" --restore-last-session");
                opensSomething = true;
            }
        }
        // Chromium opens its first tab a moment before it has loaded the built-in extension, so that
        // tab would show Chromium's own new-tab page. On a fresh start, open a small local page
        // instead: it waits until the extension has loaded, then hands over to the AI Command Center page.
        bool running = IsRunning(Chrome);
        var panelOff = running ? new System.Collections.Generic.List<string>() : PanelSide.ProfilesWithPanelOff();
        if (!opensSomething && !running)
            line.Append(' ').Append(Quote(StartPage("Default", null)));
        // The panel side you chose, written into each account while the browser is closed.
        if (!running)
        {
            try { PanelSide.Apply(); } catch (Exception) { }
        }
        Start(line.ToString());
        // An account where Chromium switched this app's panel off: show how to switch it back on.
        if (panelOff.Count > 0) { System.Threading.Thread.Sleep(2500); try { PanelSide.HelpTurnPanelOn(panelOff); } catch (Exception) { } }
        // Your cloud pool's drive, if you turned it on (it stays up after the browser closes).
        try { Cloud.EnsureMounted(); } catch (Exception) { }
        return 0;
    }

    public static void Start(string arguments)
    {
        var psi = new ProcessStartInfo(Chrome, arguments);
        psi.UseShellExecute = false;
        psi.WorkingDirectory = Path.GetDirectoryName(Chrome);
        // Chromium builds carry no Google API keys; "no" stops the warning bar about it.
        // (Website sign-in, Google's included, doesn't use these keys.)
        psi.EnvironmentVariables["GOOGLE_API_KEY"] = "no";
        psi.EnvironmentVariables["GOOGLE_DEFAULT_CLIENT_ID"] = "no";
        psi.EnvironmentVariables["GOOGLE_DEFAULT_CLIENT_SECRET"] = "no";
        Process.Start(psi);
    }

    /** Whether this app's own Chromium is already running (then it just opens a new window). */
    static bool IsRunning(string chrome)
    {
        foreach (var p in Process.GetProcessesByName("chrome"))
        {
            try
            {
                if (string.Equals(p.MainModule.FileName, chrome, StringComparison.OrdinalIgnoreCase)) return true;
            }
            catch (Exception) { /* a process we may not inspect */ }
            finally { p.Dispose(); }
        }
        return false;
    }
}
