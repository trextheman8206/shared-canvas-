// A real app shown in a tool: its picture from the laptop, and your mouse, touch and keys sent back to it.
// A tool page sets window.APP = { slug, name, icon, about, tell, drag }, and the tool registry puts this in after it.
(() => {
  const APP = window.APP;
  document.body.innerHTML = `
  <div id="start"><h1>${APP.icon} ${APP.name}</h1><p id="why">${APP.about}</p><div id="choices"></div><div><button id="open" class="main">Open ${APP.name}</button></div></div>
  <div id="live" hidden>
    <div id="bar"><span id="dot"></span><b class="grow">${APP.name}</b>
      <span id="touch" hidden><button id="drag-mode" title="What dragging your finger does"></button><button id="kbd" title="Keyboard">⌨</button><button id="keys-btn" title="The keys this app needs, like Delete, Ctrl and Undo">Keys</button></span>
      <button id="play" hidden title="Play the scene that's open">▶ Play</button><button id="halt" hidden title="Stop playing">■</button><button id="switch" hidden title="Open a different one">📁 Open</button>
      <button id="save" title="Put a copy in your Files, to keep or share">⬇ Download</button><button id="export" hidden title="Build it so it plays on a phone">🎮 For phones</button>
      <button id="screen" hidden title="Put it back on your screen as a normal window">Show on screen</button><button id="close" title="Close it. It asks here if anything isn't saved">Close</button></div>
    <div id="keys" hidden style="display:flex;gap:4px;overflow-x:auto;scrollbar-width:none;padding:4px 6px;background:#0f1424;border-bottom:1px solid #2a3550"></div>
    <div id="view" tabindex="0"><img id="pic" alt="${APP.name}" draggable="false" hidden><span id="wait">Opening…</span><span id="note" hidden></span><input id="typing" aria-label="Type" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"></div>
  </div>`;
  const $ = (id) => document.getElementById(id);
  const call = (op, input) => CW.event("app", { op, source: APP.slug, ...(input ? { input } : {}) });
  const touchScreen = matchMedia("(pointer: coarse)").matches;
  const small = touchScreen || innerWidth < 800;
  const MOVING_MS = 700;
  let live = false, askedOpen = false, paused = false, timer = null, noteTimer = null;
  CW.ready({ name: APP.name, description: APP.tell, suggestions: [], elements: {}, actions: {} }, {});

  // The window on the laptop takes the shape of this screen, so the picture fills it.
  function sendSize() {
    const r = $("view").getBoundingClientRect();
    if (live && r.width > 50 && r.height > 50) call("resize", { w: Math.round(r.width), h: Math.round(r.height) });
  }
  let sizing = null;
  addEventListener("resize", () => { clearTimeout(sizing); sizing = setTimeout(sendSize, 300); });

  function setLive(on) {
    const was = live;
    live = on;
    $("start").hidden = on;
    $("live").hidden = !on;
    if (!on) {
      clearTimeout(timer);
      timer = null;
      waiting = false;
      $("pic").hidden = true;
      $("wait").hidden = false;
    }
    if (on && !was) sendSize();
    if (on && !timer) nextFrame(0);
  }
  // One picture on its way at a time, the next asked for as this one lands. While your hand is moving nothing waits.
  let waiting = false, lastTouch = 0;
  const moving = () => performance.now() - lastTouch < MOVING_MS;
  function nextFrame(wait) {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!live) { timer = null; return; }
      if (document.hidden || paused) return nextFrame(800);
      if (waiting) return;
      waiting = true;
      call("frame", { small, moving: moving(), fresh: $("pic").hidden });
      timer = setTimeout(() => { waiting = false; nextFrame(0); }, 2500);  // an answer got lost
    }, wait);
  }
  function showNote(text) {
    const note = $("note");
    note.textContent = text; note.hidden = false;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => { note.hidden = true; }, 8000);
  }
  CW.onAction("app_note", (n) => { if (n.app === APP.slug) showNote(String(n.text || "")); return { ok: true }; });
  CW.onAction("app_visible", (v) => { paused = !v.visible; if (!paused && live) { sendSize(); nextFrame(0); } return { ok: true }; });
  CW.onAction("app_status", (s) => {
    if (s.app !== APP.slug) return { ok: true };
    $("screen").hidden = !s.laptop;
    $("export").hidden = !s.exports;
    $("play").hidden = $("halt").hidden = !s.exports;
    $("switch").hidden = !(s.choices && s.choices.length > 1);
    known = s.choices || [];
    const choices = $("choices"); choices.replaceChildren();
    if (s.problem && s.open) showNote(s.problem);
    if (s.open && !choosing) { setLive(true); return { ok: true }; }
    if (choosing) { showChoices(); return { ok: true }; }
    setLive(false);
    $("why").textContent = s.problem || (s.elsewhere ? `${APP.name} is already open on your screen. Save and close it there, then open it here.` : s.opening ? "Opening… this can take a minute." : APP.about);
    $("open").disabled = !!s.opening;
    $("open").textContent = s.opening ? "Opening…" : `Open ${APP.name}`;
    if (!s.installed) { $("open").hidden = true; return { ok: true }; }
    if (s.choices && s.choices.length > 1 && !s.opening) {
      for (const c of s.choices) {
        const b = document.createElement("button");
        b.textContent = c.name;
        b.onclick = () => { $("open").disabled = true; call("open", { choice: c.path }); };
        choices.append(b);
      }
      $("open").hidden = true;
      return { ok: true };
    }
    $("open").hidden = false;
    if (!askedOpen && !s.problem && !s.elsewhere && !s.opening) { askedOpen = true; call("open"); }  // tapping the tool is asking for it
    return { ok: true };
  });
  // Open another project or vault in the same copy.
  let known = [], choosing = false;
  function showChoices() {
    setLive(false);
    $("why").textContent = "Which one? What's open now closes first, and it'll ask here if something isn't saved.";
    $("open").hidden = true;
    const box = $("choices"); box.replaceChildren();
    for (const c of known) {
      const b = document.createElement("button");
      b.textContent = c.name;
      b.onclick = () => { choosing = false; call("open", { choice: c.path }); setLive(true); };
      box.append(b);
    }
    const back = document.createElement("button");
    back.textContent = "Back";
    back.onclick = () => { choosing = false; setLive(true); };
    box.append(back);
  }
  $("switch").onclick = () => { choosing = true; showChoices(); };
  CW.onAction("app_frame", (f) => {
    if (f.app !== APP.slug) return { ok: true };
    waiting = false;
    if (!live) return { ok: true };
    if (f.closed) { askedOpen = true; setLive(false); call("status"); return { ok: true }; }
    if (f.data) {
      $("pic").src = `data:image/jpeg;base64,${f.data}`;
      $("pic").hidden = false; $("wait").hidden = true;
      nextFrame(moving() ? 0 : small ? 120 : 50);
    } else nextFrame(moving() ? 15 : small ? 300 : 150);
    return { ok: true };
  });

  // Where on the app a point is, going by the picture as it's fitted on the screen.
  function spot(e) {
    const pic = $("pic"), r = pic.getBoundingClientRect();
    const fit = Math.min(r.width / (pic.naturalWidth || 1), r.height / (pic.naturalHeight || 1));  // bars around it aren't part of the app
    const width = pic.naturalWidth * fit, height = pic.naturalHeight * fit;
    const left = r.left + (r.width - width) / 2, top = r.top + (r.height - height) / 2;
    return { x: Math.round(((e.clientX - left) / width) * 10000) / 10000, y: Math.round(((e.clientY - top) / height) * 10000) / 10000 };
  }
  const queue = []; let flush = null;
  let sendEvent = function (e) {
    if (e.t === "move" && queue.length && queue[queue.length - 1].t === "move") queue[queue.length - 1] = e; else queue.push(e);
    if (!flush) flush = setTimeout(() => { flush = null; if (queue.length) call("input", { events: queue.splice(0, 60) }); }, e.t === "move" ? 12 : 0);
    const idle = !moving();
    lastTouch = performance.now();
    if (idle && !waiting) nextFrame(10);
  };
  const NAMES = ["left", "middle", "right"];
  const pic = $("pic");
  pic.addEventListener("contextmenu", (e) => e.preventDefault());

  // -- a finger --------------------------------------------------------------------------------
  // A tap clicks. Dragging moves the view, in the way the switch says. Hold then drag is a mouse drag, and hold then let go is a right click.
  // Two fingers pinch to zoom.
  const DRAG_MODES = APP.drag === "scroll" ? [["scroll", "↕ Scroll"], ["mouse", "🖱 Select"]] : [["orbit", "🔄 Orbit"], ["pan", "✋ Pan"], ["mouse", "🖱 Drag"]];
  let dragMode = 0, touches = new Map(), gesture = null, holdTimer = null, pinch = null;
  function showDragMode() { $("drag-mode").textContent = DRAG_MODES[dragMode][1]; }
  $("drag-mode").onclick = () => { dragMode = (dragMode + 1) % DRAG_MODES.length; showDragMode(); };
  showDragMode();
  const HOLD_MS = 380, MOVE_PX = 10, SCROLL_PX = 24;
  function startDrag(kind, e) {
    gesture.kind = kind;
    const at = spot(gesture);
    if (kind === "scroll") { gesture.y = e.clientY; return; }
    if (kind === "pan") sendEvent({ t: "keydown", k: "Shift" });
    gesture.button = kind === "mouse" ? "left" : "middle";
    sendEvent({ t: "move", ...at });
    sendEvent({ t: "down", b: gesture.button, ...at });
    sendEvent({ t: "move", ...spot(e) });
  }
  function fingerDown(e) {
    touches.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (touches.size === 2) {  // the second finger: whatever the first had started stops, and it's a pinch
      clearTimeout(holdTimer);
      if (gesture && gesture.button) sendEvent({ t: "up", b: gesture.button, ...spot(e) });
      if (gesture && gesture.kind === "pan") sendEvent({ t: "keyup", k: "Shift" });
      gesture = null;
      const [a, b] = [...touches.values()];
      pinch = Math.hypot(a.x - b.x, a.y - b.y);
      return;
    }
    gesture = { clientX: e.clientX, clientY: e.clientY, kind: "", held: false };
    holdTimer = setTimeout(() => { if (gesture && !gesture.kind) gesture.held = true; }, HOLD_MS);
  }
  function fingerMove(e) {
    if (!touches.has(e.pointerId)) return;
    touches.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (touches.size >= 2 && pinch !== null) {
      const [a, b] = [...touches.values()];
      const apart = Math.hypot(a.x - b.x, a.y - b.y);
      if (Math.abs(apart - pinch) > SCROLL_PX) {
        sendEvent({ t: "wheel", a: apart > pinch ? 120 : -120, ...spot({ clientX: (a.x + b.x) / 2, clientY: (a.y + b.y) / 2 }) });
        pinch = apart;
      }
      return;
    }
    if (!gesture) return;
    if (!gesture.kind) {
      if (Math.hypot(e.clientX - gesture.clientX, e.clientY - gesture.clientY) < MOVE_PX) return;
      clearTimeout(holdTimer);
      startDrag(gesture.held ? "mouse" : DRAG_MODES[dragMode][0], e);
      return;
    }
    if (gesture.kind === "scroll") {
      const moved = e.clientY - gesture.y;
      if (Math.abs(moved) > SCROLL_PX) { sendEvent({ t: "wheel", a: moved > 0 ? 120 : -120, ...spot(e) }); gesture.y = e.clientY; }
      return;
    }
    sendEvent({ t: "move", ...spot(e) });
  }
  function fingerUp(e) {
    touches.delete(e.pointerId);
    if (touches.size < 2) pinch = null;
    clearTimeout(holdTimer);
    if (!gesture) return;
    const done = gesture; gesture = null;
    if (done.button) sendEvent({ t: "up", b: done.button, ...spot(e) });
    if (done.kind === "pan") sendEvent({ t: "keyup", k: "Shift" });
    if (done.kind) return;
    const at = spot(done), button = done.held ? "right" : "left";
    sendEvent({ t: "move", ...at });
    sendEvent({ t: "down", b: button, ...at });
    sendEvent({ t: "up", b: button, ...at });
  }

  // -- a mouse ---------------------------------------------------------------------------------
  let pressed = null;
  pic.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    $("view").focus({ preventScroll: true });
    pic.setPointerCapture(e.pointerId);
    if (e.pointerType === "touch") return fingerDown(e);
    pressed = NAMES[e.button] || "left";
    const at = spot(e);
    sendEvent({ t: "move", ...at });
    sendEvent({ t: "down", b: pressed, ...at });
  });
  pic.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return fingerMove(e);
    sendEvent({ t: "move", ...spot(e) });
  });
  const lift = (e) => {
    if (e.pointerType === "touch") return fingerUp(e);
    if (pressed) sendEvent({ t: "up", b: pressed, ...spot(e) });
    pressed = null;
  };
  pic.addEventListener("pointerup", lift);
  pic.addEventListener("pointercancel", lift);
  pic.addEventListener("wheel", (e) => { e.preventDefault(); sendEvent({ t: "wheel", a: e.deltaY > 0 ? -120 : 120, ...spot(e) }); }, { passive: false });

  addEventListener("keydown", (e) => {
    if (!live || e.target === $("typing")) return;
    e.preventDefault();
    if (!e.repeat || !["Shift", "Control", "Alt"].includes(e.key)) sendEvent({ t: "keydown", k: e.key });
  });
  addEventListener("keyup", (e) => {
    if (!live || e.target === $("typing")) return;
    e.preventDefault();
    sendEvent({ t: "keyup", k: e.key });
  });
  // A phone's keyboard: what's typed goes straight across.
  const typing = $("typing");
  typing.addEventListener("input", () => {
    for (const letter of typing.value) { sendEvent({ t: "keydown", k: letter }); sendEvent({ t: "keyup", k: letter }); }
    typing.value = "";
  });
  typing.addEventListener("keydown", (e) => {
    if (["Enter", "Backspace", "Tab", "Escape"].includes(e.key)) { e.preventDefault(); sendEvent({ t: "keydown", k: e.key }); sendEvent({ t: "keyup", k: e.key }); }
  });

  // -- keys a phone keyboard can't send ---------------------------------------------------------
  // Ctrl, Shift and Alt stay held for the next key or tap, like on a laptop. Each app gets the keys it's used with.
  const COMMON = [["Esc", ["Escape"]], ["Tab", ["Tab"]], ["Del", ["Delete"]], ["⌫", ["Backspace"]], ["Enter", ["Enter"]],
                  ["Undo", ["Control", "z"]], ["Redo", ["Control", "Shift", "z"]], ["Save", ["Control", "s"]], ["Copy", ["Control", "c"]], ["Paste", ["Control", "v"]],
                  ["Select all", ["Control", "a"]], ["←", ["ArrowLeft"]], ["↑", ["ArrowUp"]], ["↓", ["ArrowDown"]], ["→", ["ArrowRight"]]];
  const FOR_APP = {
    blender: [["Grab G", ["g"]], ["Rotate R", ["r"]], ["Scale S", ["s"]], ["Delete X", ["x"]], ["Add ⇧A", ["Shift", "a"]], ["Edit mode", ["Tab"]], ["All A", ["a"]],
              ["Front 1", ["Numpad1"]], ["Side 3", ["Numpad3"]], ["Top 7", ["Numpad7"]], ["Camera 0", ["Numpad0"]], ["Frame .", ["NumpadDecimal"]], ["Duplicate ⇧D", ["Shift", "d"]], ["Panel N", ["n"]]],
    godot: [["Run F5", ["F5"]], ["Run scene F6", ["F6"]], ["Stop F8", ["F8"]], ["Move W", ["w"]], ["Rotate E", ["e"]], ["Scale R", ["r"]], ["Duplicate ^D", ["Control", "d"]], ["Find ^F", ["Control", "f"]]],
    pen: [["Select V", ["v"]], ["Box R", ["r"]], ["Text T", ["t"]], ["Hand H", ["h"]], ["Duplicate ^D", ["Control", "d"]], ["Group ^G", ["Control", "g"]], ["Zoom fit ⇧1", ["Shift", "1"]]],
    obsidian: [["New note ^N", ["Control", "n"]], ["Search ^O", ["Control", "o"]], ["Command ^P", ["Control", "p"]], ["Bold ^B", ["Control", "b"]]],
  };
  const held = new Set();
  function chord(keys) {
    const all = [...held, ...keys.filter((k) => !held.has(k))];
    for (const k of all) sendEvent({ t: "keydown", k });
    for (const k of [...all].reverse()) sendEvent({ t: "keyup", k });
    releaseHeld();
  }
  function releaseHeld() { held.clear(); document.querySelectorAll("#keys .mod").forEach((b) => b.classList.remove("on")); }
  function keyButton(label, onclick, extra = "") {
    const b = document.createElement("button");
    b.textContent = label; b.className = extra; b.onclick = onclick; b.style.flex = "none";
    return b;
  }
  const keysBar = $("keys");
  for (const mod of ["Control", "Shift", "Alt"]) {
    const b = keyButton(mod === "Control" ? "Ctrl" : mod, () => { held.has(mod) ? held.delete(mod) : held.add(mod); b.classList.toggle("on", held.has(mod)); }, "mod");
    b.title = `Hold ${mod} for the next key or tap`;
    keysBar.append(b);
  }
  for (const [label, keys] of [...(FOR_APP[APP.slug] || []), ...COMMON]) keysBar.append(keyButton(label, () => chord(keys)));
  $("keys-btn").onclick = () => { keysBar.hidden = !keysBar.hidden; keysBar.style.display = keysBar.hidden ? "none" : "flex"; sendSize(); };
  keysBar.style.display = "none";
  // A tap while Ctrl or Shift is held is a Ctrl-click or Shift-click (selecting more than one thing).
  const plainSend = sendEvent;
  sendEvent = (e) => {
    if (held.size && e.t === "down") for (const k of held) plainSend({ t: "keydown", k });
    plainSend(e);
    if (held.size && e.t === "up") { for (const k of [...held].reverse()) plainSend({ t: "keyup", k }); releaseHeld(); }
  };
  // Phone keyboards often send Backspace and Enter as text changes rather than keys.
  typing.addEventListener("beforeinput", (e) => {
    if (e.inputType === "deleteContentBackward") { e.preventDefault(); chord(["Backspace"]); }
    else if (e.inputType === "insertLineBreak" || e.inputType === "insertParagraph") { e.preventDefault(); chord(["Enter"]); }
  });

  if (touchScreen) { $("touch").hidden = false; keysBar.hidden = false; keysBar.style.display = "flex"; }
  $("kbd").onclick = () => typing.focus();
  $("open").onclick = () => { $("open").disabled = true; $("open").textContent = "Opening…"; call("open"); };
  $("close").onclick = () => call("close");
  const press = (key) => { sendEvent({ t: "keydown", k: key }); sendEvent({ t: "keyup", k: key }); };
  $("play").onclick = () => press("F6");  // the scene that's open: the whole game asks to pick a main scene first
  $("halt").onclick = () => press("F8");
  $("save").onclick = () => call("download");
  $("export").onclick = () => { if (confirm("Build this so it plays in a phone's browser? The first build gets about 1 GB of parts from Godot's site, and it can take a few minutes.")) call("export"); };
  $("screen").onclick = () => { if (confirm(`Put ${APP.name} back on your screen as a normal window?`)) call("show"); };
  document.addEventListener("visibilitychange", () => { if (!document.hidden && live) nextFrame(0); });
  call("status");
  setInterval(() => { if (!live && !choosing && !document.hidden && !paused) call("status"); }, 3000);
})();
