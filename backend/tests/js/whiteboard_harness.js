// Run whiteboard.html's script in Node with a fake DOM + CW bridge, then exercise placement and actions.
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));

const dummy = () => new Proxy(function () {}, {
  get: (t, p) => (p === Symbol.toPrimitive ? () => "" : p === "value" || p === "textContent" || p === "innerHTML" ? "" :
    p === "querySelectorAll" ? () => [] : p === "children" ? [] : p === "firstChild" ? dummy() :
    p === "classList" ? { add() {}, remove() {}, toggle() {} } : p === "style" ? {} : dummy()),
  set: () => true, apply: () => dummy(),
});
global.document = { querySelector: () => dummy(), querySelectorAll: () => [], createElement: () => dummy(), createElementNS: () => dummy(),
  addEventListener() {}, elementFromPoint: () => null, activeElement: null };
global.requestAnimationFrame = () => {};
const actions = {};
global.CW = {
  state: {}, ready(m, s) { this.manifest = m; this.state = JSON.parse(JSON.stringify(s)); },
  set(k, v) { if (v === null) delete this.state[k]; else this.state[k] = v; },
  focus() {}, onApply() {}, onAction(n, f) { actions[n] = f; }, editHistory() { return (edit) => edit(); },
};
eval(script);
// Its own data to work on: the tool now starts empty.
Object.assign(CW.state, { "sticky:welcome": { text: "Welcome! Double-click a note to edit it.", x: 120, y: 120, color: "yellow" },
  "sticky:ideas": { text: "Drag notes around, draw arrows between them.", x: 420, y: 220, color: "blue" },
  "shape:link": { type: "arrow", from: "sticky:welcome", to: "sticky:ideas", color: "black" } });

let failed = 0, checks = 0;
const check = (ok, msg) => { checks++; if (!ok) { failed++; console.log("FAIL", msg); } };
const notes = () => Object.entries(CW.state).filter(([k]) => k.startsWith("sticky:"));
const rect = ([, v]) => ({ x: v.x, y: v.y, w: v.w ?? 180, h: v.h ?? 120 });
const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

const r = actions.add_sticky({ items: ["Ideas", "Risks", "Next steps", "Budget", "Launch plan"], color: "pink" });
check(r.added === 5 && notes().length === 7, `add_sticky items: ${JSON.stringify(r)}`);
check(CW.state[r.ids[0]].color === "pink", "color is applied");
const ns = notes();
let clash = false;
for (let i = 0; i < ns.length; i++) for (let j = i + 1; j < ns.length; j++) if (hit(rect(ns[i]), rect(ns[j]))) clash = true;
check(!clash, "auto-placed notes don't overlap");
check(ns.every(([, v]) => v.x >= 0 && v.y >= 0 && v.x + 180 <= 1600 && v.y + 120 <= 1000), "notes stay on the board");

const c = actions.connect({ from: "risks", to: "next", label: "then" });
const arrow = CW.state[c.id];
check(arrow.type === "arrow" && arrow.from === r.ids[1] && arrow.to === r.ids[2] && arrow.text === "then", `connect: ${JSON.stringify(arrow)}`);
let threw = false;
try { actions.connect({ from: "risks", to: "unicorns" }); } catch (e) { threw = /no note matches/.test(e.message); }
check(threw, "connect to a missing note is an error");

const s = actions.add_shape({ type: "circle", text: "Goal", color: "red" });
check(CW.state[s.id].type === "ellipse" && CW.state[s.id].text === "Goal", "circle becomes an ellipse shape");
check(actions.list().some((x) => x.title === "Goal") && actions.list().length === 8, `list: ${actions.list().length}`);

actions.arrange_grid({ columns: 3 });
const xs = new Set(notes().map(([, v]) => v.x));
check(xs.size === 3, `arrange_grid uses 3 columns, got ${xs.size}`);
const blank = actions.add_sticky({ text: "" }).ids[0];
check(CW.state[blank].text === "", "explicit blank notes are kept");
actions.resize_sticky({ note: blank, w: 400, h: 220 });
check(CW.state[blank].w === 400 && CW.state[blank].h === 220, "new dimensions are in shared state");
actions.arrange_grid({ columns: 3 });
check(notes().every((n, i, a) => a.slice(i + 1).every((m) => !hit(rect(n), rect(m)))), "grid accounts for resized notes");

remove(r.ids[1]);
check(!CW.state[c.id], "deleting a note removes its arrows");
check(actions.clear().removed > 0 && !Object.keys(CW.state).some((k) => /^(sticky|shape|stroke):/.test(k)), "clear empties the board");
threw = false;
try { actions.add_sticky({}); } catch (_) { threw = true; }
check(threw, "missing note text is distinct from an explicitly blank note");

console.log(failed ? `${failed} FAILED` : `whiteboard placement + actions: all ${checks} checks pass`);
process.exit(failed ? 1 : 0);
