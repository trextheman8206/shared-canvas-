/* Canvas bridge SDK — injected into every tool. Exposes window.CW.
 *
 *   CW.ready(manifest, initialState)  announce the tool + its starting state to the host
 *   CW.state                          current element map (id -> JSON value), kept in sync
 *   CW.set(id, value)                 human edit (value null deletes); applied locally at once
 *   CW.focus(id, active)              human started/stopped editing id (locks it against the AI)
 *   CW.onApply(fn(patch, source))     remote change arrived (source: "ai" | "human" | "action" | "sync")
 *   CW.onAction(name, fn(args))       handle an AI-invoked action; return value is sent back
 *
 * All traffic is structured JSON over postMessage; the host checks event.source on its side.
 */
(function () {
  "use strict";
  var applyListeners = [];
  var actions = {};
  var actionDepth = 0;
  var actionId = null;
  var actionQueue = Promise.resolve();
  var focused = {};
  var focusTimer = null;
  var recording = null;

  function refreshFocus() {
    Object.keys(focused).forEach(function (id) { post({ type: "focus", id: id, active: !document.hidden }); });
  }
  document.addEventListener("visibilitychange", refreshFocus);

  function post(msg) {
    msg.__cw = 1;
    window.parent.postMessage(msg, "*");
  }

  function applyPatch(patch, replace) {
    if (replace) CW.state = {};
    for (var k in patch) {
      if (patch[k] === null) delete CW.state[k];
      else CW.state[k] = patch[k];
    }
  }

  var CW = {
    state: {},
    inAction: function () {
      var e = window.event;
      return actionDepth > 0 && !(e && e.isTrusted && (e instanceof UIEvent || /^(change|submit|drop|paste)$/.test(e.type)));
    },
    ready: function (manifest, initialState) {
      CW.state = JSON.parse(JSON.stringify(initialState || {}));
      post({ type: "ready", manifest: manifest || {}, state: CW.state });
    },
    set: function (id, value) {
      var patch = {};
      patch[id] = value === undefined ? null : value;
      var fromAction = CW.inAction();
      if (!fromAction && recording && !recording.has(id)) recording.set(id, elementJSON(id));
      applyPatch(patch, false);
      post({ type: "patch", patch: patch, source: fromAction ? "action" : "human", callId: fromAction ? actionId : null });
    },
    focus: function (id, active) {
      if (active) focused[String(id)] = true;
      else delete focused[String(id)];
      if (Object.keys(focused).length && !focusTimer) focusTimer = setInterval(refreshFocus, 10000);
      if (!Object.keys(focused).length && focusTimer) { clearInterval(focusTimer); focusTimer = null; }
      post({ type: "focus", id: String(id), active: !!active });
    },
    event: function (name, data) {
      post({ type: "event", name: String(name), data: data || {} });
    },
    onApply: function (fn) { applyListeners.push(fn); },
    onAction: function (name, fn) { actions[name] = fn; },
    download: function (blob, name) {
      if (!blob) return;
      if (window.parent !== window && /SharedCanvasAndroid\//.test(navigator.userAgent)) {
        post({ type: "download", blob: blob, name: String(name) });
        return;
      }
      var link = document.createElement("a"), url = URL.createObjectURL(blob);
      link.href = url; link.download = name;
      document.body.append(link); link.click(); link.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
    },
  };

  function elementJSON(id) {
    return JSON.stringify(CW.state[id] ?? null);
  }

  // A tool records its committed edits, while typing keeps the browser's own history.
  CW.editHistory = function (render, { undo, redo, available = () => true }) {
    var past = [], future = [];
    function controls() {
      undo.disabled = !past.length;
      redo.disabled = !future.length;
    }
    function step(from, to, backwards) {
      if (!available()) return;
      while (from.length) {
        var entry = from.pop();
        if (!entry.changes.every(([id, before, after]) => elementJSON(id) === (backwards ? after : before))) continue;
        var patch = Object.create(null), expected = Object.create(null);
        for (var [id, before, after] of entry.changes) {
          patch[id] = JSON.parse(backwards ? before : after);
          expected[id] = JSON.parse(backwards ? after : before);
        }
        to.push(entry);
        applyPatch(patch, false);
        post({ type: "patch", patch, expected, source: "human" });
        render();
        break;
      }
      controls();
    }
    undo.onclick = () => step(past, future, true);
    redo.onclick = () => step(future, past, false);
    controls();
    document.addEventListener("keydown", function (e) {
      if (e.defaultPrevented || e.isComposing || e.altKey || !(e.ctrlKey || e.metaKey) || !available()) return;
      if (e.target.isContentEditable || e.target.closest?.("textarea, input:not([type=checkbox]), select")) return;
      var key = e.key.toLowerCase();
      if (key !== "z" && key !== "y") return;
      e.preventDefault();
      if (key === "y" || e.shiftKey) step(future, past, false);
      else step(past, future, true);
    });
    return function remember(edit) {
      if (recording) return edit();
      var before = recording = new Map();
      try { return edit(); }
      finally {
        recording = null;
        var changes = Array.from(before, ([id, value]) => [id, value, elementJSON(id)]).filter(([, a, b]) => a !== b);
        if (changes.length) {
          future.length = 0;
          // Bound memory. The largest grouped edits use the server's normal patch size per step.
          for (var i = 0; i < changes.length; i += 500) {
            var group = changes.slice(i, i + 500);
            var size = group.reduce((total, [id, a, b]) => total + id.length + a.length + b.length, 0);
            past.push({ changes: group, size });
          }
          var total = past.reduce((sum, entry) => sum + entry.size, 0);
          while (past.length > 40 || total > 524288) total -= past.shift().size;
          controls();
        }
      }
    };
  };

  window.addEventListener("message", function (e) {
    if (e.source !== window.parent) return;
    var m = e.data;
    if (!m || m.__cw !== 1) return;
    if (m.type === "apply") {
      applyPatch(m.patch || {}, !!m.replace);
      applyListeners.forEach(function (fn) { try { fn(m.patch || {}, m.source); } catch (err) { console.error(err); } });
    } else if (m.type === "action") {
      var handler = actions[m.name];
      if (m.callId == null) {
        // Draft deltas and syntax-check results are UI notifications, not actions waiting for a reply.
        if (handler) {
          try { Promise.resolve(handler(m.args || {})).catch(function (err) { console.error(err); }); }
          catch (err) { console.error(err); }
        }
        return;
      }
      if (!handler) { post({ type: "action_result", callId: m.callId, ok: false, error: "unknown action " + m.name }); return; }
      actionQueue = actionQueue.catch(function () {}).then(function () {
        actionDepth = 1; actionId = m.callId;
        return handler(m.args || {});
      })
        .then(function (r) { post({ type: "action_result", callId: m.callId, ok: true, result: r === undefined ? null : r }); },
              function (err) { post({ type: "action_result", callId: m.callId, ok: false, error: String(err) }); })
        .finally(function () { actionDepth = 0; actionId = null; });
    }
  });

  CW.event = function (name, data) {
    post({ type: "event", name: name, data: data || {} });
  };

  window.CW = CW;
})();
