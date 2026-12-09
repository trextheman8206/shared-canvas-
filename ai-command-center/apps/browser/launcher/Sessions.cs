// Saved sign-ins for "several accounts on one site, in the same window". When you switch account on a
// site, the extension hands the site's cookies and local storage to this launcher, which keeps them
// encrypted with Windows' per-user protection (DPAPI) in <user data>\acc-sessions\, and hands back the
// ones for the account you switch to. Nothing leaves this PC.
using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;

static class Sessions
{
    static readonly byte[] Entropy = Encoding.UTF8.GetBytes("AI Command Center Browser site accounts");
    static string Dir { get { return Path.Combine(Launcher.UserData, "acc-sessions"); } }

    static string FileFor(string key)
    {
        using (var sha = SHA256.Create())
        {
            var hash = sha.ComputeHash(Encoding.UTF8.GetBytes(key));
            return Path.Combine(Dir, BitConverter.ToString(hash).Replace("-", "").ToLowerInvariant() + ".bin");
        }
    }

    /** session-save / session-load / session-delete; null for any other request. */
    public static object Handle(string type, Dictionary<string, object> req)
    {
        if (type != "session-save" && type != "session-load" && type != "session-delete") return null;
        string key = Accounts.Str(req, "key");
        if (string.IsNullOrEmpty(key) || key.Length > 300) return Accounts.Fail("No key.");
        string file = FileFor(key);
        if (type == "session-save")
        {
            string data = Accounts.Str(req, "data");
            if (data == null) return Accounts.Fail("Nothing to save.");
            Directory.CreateDirectory(Dir);
            var sealedBytes = ProtectedData.Protect(Encoding.UTF8.GetBytes(data), Entropy, DataProtectionScope.CurrentUser);
            string temp = file + ".tmp";
            File.WriteAllBytes(temp, sealedBytes);
            if (File.Exists(file)) File.Replace(temp, file, null);
            else File.Move(temp, file);
            return Accounts.Ok();
        }
        if (type == "session-load")
        {
            var r = Accounts.Ok();
            r["data"] = File.Exists(file) ? Encoding.UTF8.GetString(ProtectedData.Unprotect(File.ReadAllBytes(file), Entropy, DataProtectionScope.CurrentUser)) : null;
            return r;
        }
        if (File.Exists(file)) File.Delete(file);
        return Accounts.Ok();
    }
}
