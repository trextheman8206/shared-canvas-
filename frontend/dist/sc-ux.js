// Shared Canvas UX layer (2026-12-06), loaded by sc-extras.js. The app's React source isn't in this folder, so this
// never inserts anything into React's own tree: it uses CSS (including :has()), data attributes on existing elements,
// and a few controls of its own on <body>.
//  • Phones (≤ 760 px): a compact sticky header with Chat | Canvas tabs (instead of two squashed columns) and a ☰
//    menu for the toolbar, the message box pinned at the bottom, 40 px tap targets, 16 px inputs (no zoom-on-focus on
//    iPhone), safe-area padding, and no sideways scrolling.
//  • Desktop: the toolbar in groups with quiet dividers, "Close app" at the end and toned down, a narrower
//    computer-control picker, visible keyboard focus, and "/" to jump to the message box.
(() => {
  if (window.__scUx) return;
  window.__scUx = true;
  const PHONE = 760;

  const css = `
:focus-visible { outline: 2px solid #6366f1 !important; outline-offset: 2px; }
#computer-mode { width: auto !important; max-width: 13rem; }
#model-picker { max-width: 16rem; }
header > div.ml-auto > :is(div:has(> #model-picker), div:has(> #computer-mode)) { position: relative; padding-left: 12px; }
header > div.ml-auto > :is(div:has(> #model-picker), div:has(> #computer-mode))::before {
  content: ""; position: absolute; left: 0; top: 15%; bottom: 15%; width: 1px; background: currentColor; opacity: .14; }
[data-sc-ux="close-app"] { margin-left: auto; color: #b91c1c !important; }
[data-sc-ux="close-app"]:not(:hover):not(:focus-visible) { border-color: transparent !important; }
.dark [data-sc-ux="close-app"] { color: #f87171 !important; }
.sc-ux-float { display: none; }
@media (min-width: ${PHONE + 1}px) {
  /* The title shares the toolbar's first row instead of taking a row of its own. The toolbar wraps beside it, every
     row starting at the same left edge, and the title sits centred on the first row (as tall as the gauges). */
  #root header { flex-wrap: nowrap; align-items: flex-start; row-gap: 0; }
  #root header > div:first-child { flex: none; align-self: flex-start; min-height: var(--sc-ux-row1, 56px); }
  /* the status dot is its own item next to the title: keep it beside the title, centred on the first row */
  #root header > span { flex: none; align-self: flex-start; margin-top: calc(var(--sc-ux-row1, 56px) / 2 - 4px); }
  #root header > div.ml-auto { flex: 1 1 auto; min-width: 0; justify-content: flex-start; row-gap: 8px; }
}
@media (max-width: ${PHONE}px) {
  html, body, #root { overflow-x: hidden; max-width: 100vw; }
  header { position: sticky; top: 0; z-index: 40; padding: 6px 56px 6px 12px !important; min-height: 48px; background: var(--sc-ux-bg); }
  header > div.ml-auto { display: none !important; }
  html.sc-ux-menu header > div.ml-auto {
    display: flex !important; flex-direction: column; align-items: stretch; flex-wrap: nowrap; gap: 8px;
    position: fixed; left: 0; right: 0; top: var(--sc-ux-header, 48px); z-index: 60; margin: 0;
    max-height: calc(100dvh - var(--sc-ux-header, 48px)); overflow-y: auto; padding: 12px 12px max(16px, env(safe-area-inset-bottom));
    background: var(--sc-ux-bg); box-shadow: 0 16px 32px rgb(0 0 0 / .22); }
  html.sc-ux-menu header > div.ml-auto > * { width: 100%; margin-left: 0 !important; }
  html.sc-ux-menu header > div.ml-auto > div { flex-wrap: wrap; }
  html.sc-ux-menu header > div.ml-auto select { flex: 1 1 auto; width: auto !important; max-width: none !important; }
  html.sc-ux-menu header > div.ml-auto :is(div:has(> #model-picker), div:has(> #computer-mode)) { padding-left: 0; }
  html.sc-ux-menu header > div.ml-auto :is(div:has(> #model-picker), div:has(> #computer-mode))::before { display: none; }
  main { padding-bottom: 0; }
  main > section { width: 100% !important; max-width: 100vw; flex: 1 1 auto; }
  html:not(.sc-ux-canvas) main > section:last-of-type { display: none !important; }
  html.sc-ux-canvas main > section:first-of-type { display: none !important; }
  main > div.group { display: none !important; }
  :is(button, select, [role=button]) { min-height: 40px; }
  :is(input, select, textarea) { font-size: 16px !important; }
  form.sc-composer { position: sticky; bottom: 0; z-index: 5; background: var(--sc-ux-bg); padding-bottom: max(8px, env(safe-area-inset-bottom)) !important; }
  .sc-ux-float { display: flex; }
  #sc-ux-menu-btn { position: fixed; top: 6px; right: 10px; z-index: 70; width: 40px; height: 36px; align-items: center; justify-content: center;
    border-radius: 10px; border: 1px solid rgb(127 127 127 / .35); background: var(--sc-ux-bg); color: inherit; font: 600 18px system-ui; cursor: pointer; }
  header > div:first-child { font-size: 0; }
  #sc-ux-tabs { position: fixed; left: 50%; transform: translateX(-50%); top: 6px; z-index: 70; gap: 2px; padding: 3px;
    border-radius: 999px; background: var(--sc-ux-bg); border: 1px solid rgb(127 127 127 / .3); }
  #sc-ux-tabs button { min-height: 30px; padding: 0 14px; border-radius: 999px; border: 0; background: transparent; color: inherit; font: 600 13px system-ui; cursor: pointer; }
  #sc-ux-tabs button[aria-selected="true"] { background: #6366f1; color: #fff; }
}`;
  const style = document.createElement("style");
  style.id = "sc-ux-style";
  style.textContent = css;
  document.head.append(style);

  const root = document.documentElement;
  const phone = () => window.innerWidth <= PHONE;

  // Controls of our own, outside React's tree.
  const menuBtn = document.createElement("button");
  menuBtn.id = "sc-ux-menu-btn";
  menuBtn.className = "sc-ux-float";
  menuBtn.type = "button";
  menuBtn.setAttribute("aria-label", "Menu");
  menuBtn.setAttribute("aria-expanded", "false");
  menuBtn.textContent = "☰";
  const setMenu = (open) => {
    root.classList.toggle("sc-ux-menu", open);
    menuBtn.setAttribute("aria-expanded", String(open));
    menuBtn.textContent = open ? "✕" : "☰";
  };
  menuBtn.onclick = () => setMenu(!root.classList.contains("sc-ux-menu"));

  const tabs = document.createElement("div");
  tabs.id = "sc-ux-tabs";
  tabs.className = "sc-ux-float";
  tabs.setAttribute("role", "tablist");
  const tab = (label, canvas) => {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("role", "tab");
    b.textContent = label;
    b.onclick = () => { root.classList.toggle("sc-ux-canvas", canvas); paintTabs(); };
    return b;
  };
  const chatTab = tab("💬 Chat", false);
  const canvasTab = tab("🖼️ Canvas", true);
  tabs.append(chatTab, canvasTab);
  const paintTabs = () => {
    const c = root.classList.contains("sc-ux-canvas");
    chatTab.setAttribute("aria-selected", String(!c));
    canvasTab.setAttribute("aria-selected", String(c));
  };
  paintTabs();

  function measure() {
    const header = document.querySelector("#root header");
    if (header) root.style.setProperty("--sc-ux-header", `${Math.round(header.getBoundingClientRect().height)}px`);
    // The toolbar's first row is as tall as its tallest item (the gauges, taller when temperatures show).
    const bar = document.querySelector("#root header > div.ml-auto");
    if (bar && bar.children.length) {
      const top = bar.children[0].getBoundingClientRect().top;
      const row1 = [...bar.children].filter((c) => Math.abs(c.getBoundingClientRect().top - top) < 30);
      const tallest = Math.max(...row1.map((c) => c.getBoundingClientRect().bottom)) - top;
      if (tallest > 0) root.style.setProperty("--sc-ux-row1", `${Math.round(tallest)}px`);
    }
    // The page's own background, so our floating pieces match light and dark themes.
    let bg = "";
    for (let el = header || document.body; el && !bg; el = el.parentElement) {
      const c = getComputedStyle(el).backgroundColor;
      if (c && c !== "transparent" && !/rgba?\(0, 0, 0, 0\)/.test(c)) bg = c;
    }
    root.style.setProperty("--sc-ux-bg", bg || (root.classList.contains("dark") ? "#09090b" : "#ffffff"));
  }

  // Mark the existing elements CSS can't find by their text alone.
  function tag() {
    for (const b of document.querySelectorAll("#root header button")) {
      if (/^\s*close app\s*$/i.test(b.textContent || "") && b.dataset.scUx !== "close-app") b.dataset.scUx = "close-app";
    }
  }

  function scan() {
    if (!document.body.contains(menuBtn)) document.body.append(menuBtn);
    if (!document.body.contains(tabs)) document.body.append(tabs);
    tag();
    measure();
    if (!phone() && root.classList.contains("sc-ux-menu")) setMenu(false);
  }

  // Close the phone menu after choosing something in it, or tapping outside it.
  document.addEventListener("click", (e) => {
    if (!phone() || !root.classList.contains("sc-ux-menu") || e.target === menuBtn) return;
    const panel = document.querySelector("#root header > div.ml-auto");
    if (!panel || !panel.contains(e.target)) setMenu(false);
    else if (e.target.closest("button") && !e.target.closest("select")) setTimeout(() => setMenu(false), 150);
  }, true);

  // "/" jumps to the message box (unless you're already typing somewhere).
  document.addEventListener("keydown", (e) => {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(input|textarea|select)$/i.test(t.tagName))) return;
    const box = document.querySelector("form.sc-composer textarea, form textarea");
    if (box) { e.preventDefault(); box.focus(); }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && root.classList.contains("sc-ux-menu")) setMenu(false); });

  let queued = false;
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; scan(); }); } };
  new MutationObserver(later).observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener("resize", later);
  scan();
})();
