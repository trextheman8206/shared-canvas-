// Accounts for AI Command Center Browser. Each account is a Chromium profile inside the app's
// user-data folder ("Default" = Main, "Profile 2" = Account 2, …), so each has its own sign-ins.
// Names live in <user data>\acc-accounts.json. The extension reaches this code through Chromium
// native messaging (helper com.aicommandcenter.browser): 4-byte little-endian length + UTF-8 JSON,
// one reply per request. Requests: accounts, add, rename, open (see src/shared/accounts.ts).
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using Microsoft.Win32;

static class Accounts
{
    public const string HostName = "com.aicommandcenter.browser";
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
    static readonly Regex ProfileDir = new Regex(@"^(Default|Profile \d{1,3})$");

    static string StoreFile { get { return Path.Combine(Launcher.UserData, "acc-accounts.json"); } }

    /** Writes this launcher's helper manifest and points Chromium at it (per user, no admin). */
    public static void Register()
    {
        string manifest = Path.Combine(Launcher.AppDir, "native-host.json");
        var body = new Dictionary<string, object> {
            { "name", HostName },
            { "description", "AI Command Center Browser accounts" },
            { "path", Path.Combine(Launcher.AppDir, "AI Command Center Browser.exe") },
            { "type", "stdio" },
            { "allowed_origins", new[] { "chrome-extension://" + Launcher.ExtensionId + "/" } },
        };
        string text = Json.Serialize(body);
        if (!File.Exists(manifest) || File.ReadAllText(manifest) != text) File.WriteAllText(manifest, text);
        using (var key = Registry.CurrentUser.CreateSubKey(@"Software\Chromium\NativeMessagingHosts\" + HostName))
        {
            if ((key.GetValue("") as string) != manifest) key.SetValue("", manifest);
        }
    }

    static List<Dictionary<string, object>> Load()
    {
        var list = new List<Dictionary<string, object>>();
        try
        {
            var root = Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(StoreFile));
            object raw;
            if (root != null && root.TryGetValue("accounts", out raw) && raw is System.Collections.ArrayList)
                foreach (var item in (System.Collections.ArrayList)raw)
                {
                    var d = item as Dictionary<string, object>;
                    if (d != null && d.ContainsKey("dir") && d.ContainsKey("name") && ProfileDir.IsMatch(Convert.ToString(d["dir"])))
                        list.Add(new Dictionary<string, object> { { "dir", Convert.ToString(d["dir"]) }, { "name", Convert.ToString(d["name"]) } });
                }
        }
        catch (Exception) { /* no file yet */ }
        if (!list.Any(a => (string)a["dir"] == "Default")) list.Insert(0, new Dictionary<string, object> { { "dir", "Default" }, { "name", "Main" } });
        // Profiles made some other way (Chromium's own profile menu) show up too.
        if (Directory.Exists(Launcher.UserData))
            foreach (var d in Directory.GetDirectories(Launcher.UserData).Select(Path.GetFileName).Where(n => ProfileDir.IsMatch(n)))
                if (!list.Any(a => (string)a["dir"] == d))
                    list.Add(new Dictionary<string, object> { { "dir", d }, { "name", d == "Default" ? "Main" : "Account " + d.Substring(8) } });
        return list.OrderBy(a => (string)a["dir"] == "Default" ? 0 : int.Parse(((string)a["dir"]).Substring(8))).ToList();
    }

    static void Save(List<Dictionary<string, object>> list)
    {
        Directory.CreateDirectory(Launcher.UserData);
        File.WriteAllText(StoreFile, Json.Serialize(new Dictionary<string, object> { { "accounts", list } }));
    }

    internal static Dictionary<string, object> Ok() { return new Dictionary<string, object> { { "ok", true } }; }
    internal static Dictionary<string, object> Fail(string error) { return new Dictionary<string, object> { { "ok", false }, { "error", error } }; }
    internal static string Str(Dictionary<string, object> req, string name)
    {
        object v;
        return req.TryGetValue(name, out v) && v is string ? (string)v : null;
    }

    static object Handle(Dictionary<string, object> req)
    {
        string type = Str(req, "type");
        var session = Sessions.Handle(type, req);
        if (session != null) return session;
        var browser = Browsers.Handle(type, req);
        if (browser != null) return browser;
        var cloud = Cloud.Handle(type, req);
        if (cloud != null) return cloud;
        if (type == "accounts")
        {
            var r = Ok();
            r["accounts"] = Load();
            return r;
        }
        if (type == "add")
        {
            var list = Load();
            int next = 2;
            while (list.Any(a => (string)a["dir"] == "Profile " + next) || Directory.Exists(Path.Combine(Launcher.UserData, "Profile " + next))) next++;
            string name = (Str(req, "name") ?? "").Trim();
            var account = new Dictionary<string, object> { { "dir", "Profile " + next }, { "name", name.Length > 0 ? name.Substring(0, Math.Min(40, name.Length)) : "Account " + next } };
            list.Add(account);
            Save(list);
            var r = Ok();
            r["account"] = account;
            return r;
        }
        if (type == "rename")
        {
            string dir = Str(req, "dir"), name = (Str(req, "name") ?? "").Trim();
            var list = Load();
            var account = list.FirstOrDefault(a => (string)a["dir"] == dir);
            if (account == null || name.Length == 0) return Fail("No such account.");
            account["name"] = name.Substring(0, Math.Min(40, name.Length));
            Save(list);
            return Ok();
        }
        if (type == "open")
        {
            string dir = Str(req, "dir"), url = Str(req, "url");
            if (dir == null || !Load().Any(a => (string)a["dir"] == dir)) return Fail("No such account.");
            if (url != null && !Regex.IsMatch(url, "^https?://", RegexOptions.IgnoreCase)) return Fail("Only web pages can be opened.");
            // The automated test only checks what would be opened (its headless browser can't take the hand-off).
            string testLog = Environment.GetEnvironmentVariable("ACC_TEST_OPEN_LOG");
            if (!string.IsNullOrEmpty(testLog))
            {
                File.AppendAllText(testLog, dir + "\t" + (url ?? "") + "\n");
                return Ok();
            }
            // Through the start page, so a brand-new account waits for the extension and learns its name.
            Launcher.Start(Launcher.Flags() + " " + Launcher.Quote("--profile-directory=" + dir) + " " + Launcher.Quote(Launcher.StartPage(dir, url)));
            return Ok();
        }
        if (type == "ui")
        {
            var r = Ok();
            r["panelSide"] = PanelSide.Saved() ?? "right";
            return r;
        }
        if (type == "panel-side")
        {
            string side = Str(req, "side");
            if (side != "left" && side != "right") return Fail("Choose left or right.");
            PanelSide.Save(side);
            object restart;
            if (req.TryGetValue("restart", out restart) && restart is bool && (bool)restart)
            {
                // The automated test only checks that a restart was asked for.
                string testLog = Environment.GetEnvironmentVariable("ACC_TEST_OPEN_LOG");
                if (!string.IsNullOrEmpty(testLog))
                {
                    File.AppendAllText(testLog, "restart\t" + side + "\n");
                    return Ok();
                }
                try { PanelSide.StartRestart(); }
                catch (Exception e) { return Fail("Saved, but couldn't restart the browser: " + e.Message); }
            }
            return Ok();
        }
        return Fail("Unknown request.");
    }

    static byte[] ReadExact(Stream s, int n)
    {
        var buf = new byte[n];
        int got = 0;
        while (got < n)
        {
            int r = s.Read(buf, got, n - got);
            if (r <= 0) return null;
            got += r;
        }
        return buf;
    }

    public static int Serve()
    {
        var input = Console.OpenStandardInput();
        var output = Console.OpenStandardOutput();
        while (true)
        {
            var head = ReadExact(input, 4);
            if (head == null) return 0;
            int len = BitConverter.ToInt32(head, 0);
            if (len <= 0 || len > 64 * 1024 * 1024) return 1;
            var body = ReadExact(input, len);
            if (body == null) return 0;
            object reply;
            try
            {
                var req = Json.Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(body)) ?? new Dictionary<string, object>();
                if (Str(req, "type") == "bridge-open")
                {
                    // AI control switched on: from now on this helper relays AI tools' requests.
                    var ok = Encoding.UTF8.GetBytes(Json.Serialize(Ok()));
                    output.Write(BitConverter.GetBytes(ok.Length), 0, 4);
                    output.Write(ok, 0, ok.Length);
                    output.Flush();
                    return Bridge.Serve(input, output);
                }
                reply = Handle(req);
            }
            catch (Exception e) { reply = Fail(e.Message); }
            var bytes = Encoding.UTF8.GetBytes(Json.Serialize(reply));
            output.Write(BitConverter.GetBytes(bytes.Length), 0, 4);
            output.Write(bytes, 0, bytes.Length);
            output.Flush();
        }
    }
}
