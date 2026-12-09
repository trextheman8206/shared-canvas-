// Lets an AI on this PC (Gemini CLI, Claude Desktop…) use AI Command Center Browser, only while you
// have "Let AI tools control this browser" on in the panel's Settings.
//
//   AI tool ──stdio MCP──> "AI Command Center Browser.exe --mcp" ──named pipe──> this launcher, as the
//   extension's native messaging helper (kept open while the switch is on) ──> the extension, which
//   does the clicking and typing with Chromium's extension APIs.
//
// No debugging port is opened. The pipe only accepts your own Windows account.
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

static class Bridge
{
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };

    /** One pipe per browser data folder (so a test browser never meets your real one). */
    public static string PipeName
    {
        get
        {
            using (var sha = SHA256.Create())
            {
                var hash = sha.ComputeHash(Encoding.UTF8.GetBytes(Path.GetFullPath(Launcher.UserData).ToLowerInvariant()));
                return "acc-browser-bridge-" + BitConverter.ToString(hash, 0, 8).Replace("-", "").ToLowerInvariant();
            }
        }
    }

    /* ── Helper side: the extension keeps this open while AI control is on ── */

    static void WriteMessage(Stream output, object msg, object gate)
    {
        var bytes = Encoding.UTF8.GetBytes(Json.Serialize(msg));
        lock (gate)
        {
            output.Write(BitConverter.GetBytes(bytes.Length), 0, 4);
            output.Write(bytes, 0, bytes.Length);
            output.Flush();
        }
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

    public static int Serve(Stream input, Stream output)
    {
        var gate = new object();
        var pending = new ConcurrentDictionary<string, TaskCompletionSource<Dictionary<string, object>>>();
        // The extension's answers.
        var reader = new Thread(() =>
        {
            while (true)
            {
                var head = ReadExact(input, 4);
                if (head == null) break;
                var body = ReadExact(input, BitConverter.ToInt32(head, 0));
                if (body == null) break;
                try
                {
                    var msg = Json.Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(body));
                    object id;
                    TaskCompletionSource<Dictionary<string, object>> waiting;
                    if (msg != null && msg.TryGetValue("id", out id) && pending.TryRemove(Convert.ToString(id), out waiting)) waiting.TrySetResult(msg);
                }
                catch (Exception) { }
            }
            Environment.Exit(0); // the browser closed or AI control was switched off
        });
        reader.IsBackground = true;
        reader.Start();

        var security = new PipeSecurity();
        security.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User, PipeAccessRights.FullControl, AccessControlType.Allow));
        while (true)
        {
            var pipe = new NamedPipeServerStream(PipeName, PipeDirection.InOut, NamedPipeServerStream.MaxAllowedServerInstances, PipeTransmissionMode.Byte, PipeOptions.Asynchronous, 0, 0, security);
            pipe.WaitForConnection();
            var client = new Thread(() =>
            {
                using (pipe)
                using (var rd = new StreamReader(pipe, new UTF8Encoding(false)))
                using (var wr = new StreamWriter(pipe, new UTF8Encoding(false)) { AutoFlush = true })
                {
                    try
                    {
                        string line;
                        while ((line = rd.ReadLine()) != null)
                        {
                            Dictionary<string, object> reply;
                            try
                            {
                                var call = Json.Deserialize<Dictionary<string, object>>(line);
                                string id = Guid.NewGuid().ToString("N");
                                var tcs = new TaskCompletionSource<Dictionary<string, object>>();
                                pending[id] = tcs;
                                WriteMessage(output, new Dictionary<string, object> { { "type", "bridge-call" }, { "id", id }, { "tool", call["tool"] }, { "args", call.ContainsKey("args") ? call["args"] : null } }, gate);
                                if (!tcs.Task.Wait(TimeSpan.FromSeconds(90)))
                                {
                                    pending.TryRemove(id, out tcs);
                                    reply = new Dictionary<string, object> { { "ok", false }, { "error", "The browser didn't answer in time." } };
                                }
                                else reply = tcs.Task.Result;
                            }
                            catch (Exception e) { reply = new Dictionary<string, object> { { "ok", false }, { "error", e.Message } }; }
                            wr.WriteLine(Json.Serialize(reply));
                        }
                    }
                    catch (Exception) { /* the AI tool went away */ }
                }
            });
            client.IsBackground = true;
            client.Start();
        }
    }

    /* ── MCP side: what Gemini CLI or Claude Desktop starts ── */

    static object Prop(string type, string description) { return new Dictionary<string, object> { { "type", type }, { "description", description } }; }

    static Dictionary<string, object> Tool(string name, string description, Dictionary<string, object> props, params string[] required)
    {
        return new Dictionary<string, object> {
            { "name", name }, { "description", description },
            { "inputSchema", new Dictionary<string, object> { { "type", "object" }, { "properties", props }, { "required", required } } },
        };
    }

    static readonly object[] Tools = {
        Tool("list_tabs", "List the open tabs in AI Command Center Browser (id, title, address, which is active).", new Dictionary<string, object>()),
        Tool("open_url", "Open a web address, in the active tab or a new one. Waits for it to load.", new Dictionary<string, object> {
            { "url", Prop("string", "The http(s) address to open.") }, { "new_tab", Prop("boolean", "Open in a new tab (default false).") } }, "url"),
        Tool("read_page", "Read the page: its text, plus its buttons, links and fields, each with a ref number to use with click and type.", new Dictionary<string, object> {
            { "tab_id", Prop("number", "Which tab (default: the active one).") } }),
        Tool("click", "Click an element by the ref number read_page gave it.", new Dictionary<string, object> {
            { "ref", Prop("number", "The element's ref from read_page.") }, { "tab_id", Prop("number", "Which tab (default: the active one).") } }, "ref"),
        Tool("type", "Type text into a field by its ref (replaces what's there). Set submit to press Enter after. Password and card fields are refused: the person types those.", new Dictionary<string, object> {
            { "ref", Prop("number", "The field's ref from read_page.") }, { "text", Prop("string", "What to type.") },
            { "submit", Prop("boolean", "Press Enter afterwards (default false).") }, { "tab_id", Prop("number", "Which tab (default: the active one).") } }, "ref", "text"),
        Tool("scroll", "Scroll the page up or down.", new Dictionary<string, object> {
            { "direction", Prop("string", "up or down") }, { "tab_id", Prop("number", "Which tab (default: the active one).") } }, "direction"),
        Tool("go_back", "Go back to the previous page in a tab.", new Dictionary<string, object> { { "tab_id", Prop("number", "Which tab (default: the active one).") } }),
        Tool("switch_tab", "Make a tab the active one.", new Dictionary<string, object> { { "tab_id", Prop("number", "The tab's id from list_tabs.") } }, "tab_id"),
        Tool("close_tab", "Close a tab.", new Dictionary<string, object> { { "tab_id", Prop("number", "The tab's id from list_tabs.") } }, "tab_id"),
        Tool("screenshot", "Take a picture of what the active tab shows.", new Dictionary<string, object> { { "tab_id", Prop("number", "Which tab (default: the active one).") } }),
    };

    static Dictionary<string, object> CallBrowser(string tool, object args)
    {
        using (var pipe = new NamedPipeClientStream(".", PipeName, PipeDirection.InOut))
        {
            try { pipe.Connect(8000); }
            catch (Exception)
            {
                return new Dictionary<string, object> { { "ok", false }, { "error", "AI Command Center Browser isn't letting AI tools in right now. Open it, then in the panel go to Settings → AI control and switch on \"Let AI tools control this browser\"." } };
            }
            var wr = new StreamWriter(pipe, new UTF8Encoding(false)) { AutoFlush = true };
            var rd = new StreamReader(pipe, new UTF8Encoding(false));
            wr.WriteLine(Json.Serialize(new Dictionary<string, object> { { "tool", tool }, { "args", args } }));
            string line = rd.ReadLine();
            return line == null ? new Dictionary<string, object> { { "ok", false }, { "error", "The browser closed." } } : Json.Deserialize<Dictionary<string, object>>(line);
        }
    }

    public static int ServeMcp()
    {
        var input = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false));
        var output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
        string line;
        while ((line = input.ReadLine()) != null)
        {
            if (line.Trim().Length == 0) continue;
            Dictionary<string, object> req;
            try { req = Json.Deserialize<Dictionary<string, object>>(line); }
            catch (Exception) { continue; }
            if (req == null || !req.ContainsKey("id")) continue; // notifications need no answer
            object id = req["id"];
            string method = req.ContainsKey("method") ? Convert.ToString(req["method"]) : "";
            var p = req.ContainsKey("params") ? req["params"] as Dictionary<string, object> : null;
            object result = null;
            Dictionary<string, object> error = null;
            if (method == "initialize")
            {
                string version = p != null && p.ContainsKey("protocolVersion") ? Convert.ToString(p["protocolVersion"]) : "2024-11-05";
                result = new Dictionary<string, object> {
                    { "protocolVersion", version },
                    { "capabilities", new Dictionary<string, object> { { "tools", new Dictionary<string, object>() } } },
                    { "serverInfo", new Dictionary<string, object> { { "name", "ai-command-center-browser" }, { "version", "0.1.0" } } },
                    { "instructions", "Controls the person's AI Command Center Browser (their real, signed-in browser). Use read_page before click/type. Ask the person before anything that sends messages, posts, buys, deletes or changes settings. Never handle passwords or payment details: they type those themselves." },
                };
            }
            else if (method == "ping") result = new Dictionary<string, object>();
            else if (method == "tools/list") result = new Dictionary<string, object> { { "tools", Tools } };
            else if (method == "tools/call")
            {
                string name = p != null && p.ContainsKey("name") ? Convert.ToString(p["name"]) : "";
                object args = p != null && p.ContainsKey("arguments") ? p["arguments"] : new Dictionary<string, object>();
                Dictionary<string, object> r;
                try { r = CallBrowser(name, args); }
                catch (Exception e) { r = new Dictionary<string, object> { { "ok", false }, { "error", e.Message } }; }
                var content = new List<object>();
                bool ok = r.ContainsKey("ok") && r["ok"] is bool && (bool)r["ok"];
                object res = r.ContainsKey("result") ? r["result"] : null;
                var img = res as Dictionary<string, object>;
                if (ok && img != null && img.ContainsKey("image"))
                    content.Add(new Dictionary<string, object> { { "type", "image" }, { "data", img["image"] }, { "mimeType", "image/png" } });
                else
                    content.Add(new Dictionary<string, object> { { "type", "text" }, { "text", ok ? (res as string ?? Json.Serialize(res)) : Convert.ToString(r.ContainsKey("error") ? r["error"] : "Failed.") } });
                result = new Dictionary<string, object> { { "content", content }, { "isError", !ok } };
            }
            else error = new Dictionary<string, object> { { "code", -32601 }, { "message", "Method not found: " + method } };
            var reply = new Dictionary<string, object> { { "jsonrpc", "2.0" }, { "id", id } };
            if (error != null) reply["error"] = error;
            else reply["result"] = result;
            output.WriteLine(Json.Serialize(reply));
        }
        return 0;
    }
}
