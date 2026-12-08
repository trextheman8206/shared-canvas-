// AI Command Center Browser launcher: starts the bundled Chromium with this app's own browser
// profile and the AI Command Center extension built in. Compiled by scripts/package.mjs with the
// C# compiler that ships with Windows (.NET Framework 4), so it needs no install of its own.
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
    // Windows command-line quoting, so each argument reaches Chromium unchanged.
    static string Quote(string a)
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

    [STAThread]
    static int Main(string[] args)
    {
        // Used by the installer and the Chromium updater, not by people.
        if (args.Length == 3 && args[0] == "--apply-icon")
        {
            try { return IconPatch.Apply(args[1], args[2]); }
            catch (Exception e) { Console.Error.WriteLine(e.Message); return 2; }
        }
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        string chrome = Path.Combine(dir, "chromium", "chrome.exe");
        string extension = Path.Combine(dir, "extension");
        // Tests point this at a throwaway folder; normally it's the user's own profile folder.
        string data = Environment.GetEnvironmentVariable("ACC_BROWSER_USER_DATA");
        if (string.IsNullOrEmpty(data))
            data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AI Command Center Browser", "User Data");
        if (!File.Exists(chrome))
        {
            MessageBox.Show("Chromium is missing from " + Path.Combine(dir, "chromium") + ".\nRun \"Update AI Command Center Browser\" from the Start menu to get it back.", "AI Command Center Browser", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        var flags = new StringBuilder();
        flags.Append(Quote("--user-data-dir=" + data)).Append(' ');
        flags.Append(Quote("--load-extension=" + extension)).Append(' ');
        // Skip Chromium's own welcome and "sign in to Chromium" pages: the app has its own start page.
        flags.Append("--no-default-browser-check --no-first-run");

        var line = new StringBuilder(flags.ToString());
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
        string start = Path.Combine(dir, "start.html");
        if (!opensSomething && File.Exists(start) && !IsRunning(chrome))
            line.Append(' ').Append(Quote(new Uri(start).AbsoluteUri));
        Start(chrome, line.ToString());
        return 0;
    }

    static void Start(string chrome, string arguments)
    {
        var psi = new ProcessStartInfo(chrome, arguments);
        psi.UseShellExecute = false;
        psi.WorkingDirectory = Path.GetDirectoryName(chrome);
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
