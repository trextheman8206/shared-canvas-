// Writes the phone app's icons (control_mesh/frontend/icons.js) from the laptop app's (src/icons.js), so both show the
// same drawings. Run: node scripts/sync-icons.mjs
import { writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { ICONS, TOOL_EMOJI } from '../src/icons.js'

const here = dirname(fileURLToPath(import.meta.url))
const out = join(here, '..', '..', 'control_mesh', 'frontend', 'icons.js')
writeFileSync(out, `// Made by frontend/scripts/sync-icons.mjs from frontend/src/icons.js: change that file, then run the script.
// Shared Canvas's line icons on the phone. icon("mic") makes one; <i data-icon="mic"></i> in the page becomes one.
(() => {
  const ICONS = ${JSON.stringify(ICONS)};
  const NS = "http://www.w3.org/2000/svg";
  function icon(name, cls) {
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "ic" + (cls ? " " + cls : "")); svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(NS, "path"); path.setAttribute("d", ICONS[name] || ""); svg.append(path);
    return svg;
  }
  const TOOL_EMOJI = ${JSON.stringify(TOOL_EMOJI)};
  // A tool's icon, whatever it was given: an icon name, an emoji, or nothing (the puzzle piece).
  function toolIconName(value) { const v = String(value || "").replace(/\\uFE0F/g, "").trim(); return ICONS[v] ? v : TOOL_EMOJI[v] || "puzzle"; }
  function fill(root) { (root || document).querySelectorAll("i[data-icon]").forEach((i) => i.replaceWith(icon(i.dataset.icon, i.className))); }
  window.icon = icon; window.fillIcons = fill; window.toolIconName = toolIconName;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => fill()); else fill();
})();
`)
console.log('wrote', out, Object.keys(ICONS).length, 'icons')
