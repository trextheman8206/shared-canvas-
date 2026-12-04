// Run timer.html's script in Node with a fake DOM, CW bridge and clock, then exercise durations and actions.
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));

const dummy = () => new Proxy(function () {}, {
  get: (t, p) => (p === Symbol.toPrimitive ? () => "" : p === "value" || p === "textContent" || p === "innerHTML" ? "" :
    p === "querySelectorAll" ? () => [] : p === "children" ? [] : p === "classList" ? { add() {}, remove() {}, toggle() {} } : dummy()),
  set: () => true, apply: () => dummy(),
});
global.document = { querySelector: () => dummy(), querySelectorAll: () => [], createElement: () => dummy(), addEventListener() {}, activeElement: null };
global.requestAnimationFrame = () => {};
global.setInterval = () => 0;
global.alert = (m) => { throw new Error(m); };
let clock = 1_000_000;
Date.now = () => clock;
const actions = {};
global.CW = {
  state: {}, ready(m, s) { this.manifest = m; this.state = JSON.parse(JSON.stringify(s)); },
  set(k, v) { if (v === null) delete this.state[k]; else this.state[k] = v; },
  focus() {}, onApply() {}, onAction(n, f) { actions[n] = f; },
};
eval(script + "\n;global.parseDuration = parseDuration; global.tick = tick;");

let failed = 0, checks = 0;
const check = (ok, msg) => { checks++; if (!ok) { failed++; console.log("FAIL", msg); } };

for (const [d, want] of [["10m", 600], ["1h30m", 5400], ["90s", 90], ["25:00", 1500], ["1:00:05", 3605], [5, 300],
  ["2 minutes", 120], ["1.5h", 5400], ["", 0], ["soon", 0]]) {
  check(parseDuration(d) === want, `parseDuration(${JSON.stringify(d)}) = ${parseDuration(d)}, want ${want}`);
}

const tea = actions.add_timer({ label: "Pasta", duration: "10m" });
check(tea.time === "10:00" && CW.state[tea.id].running, `add_timer: ${JSON.stringify(tea)}`);
clock += 4 * 60_000;
check(actions.pause({ timer: "pasta" }).left === "6:00", "pause leaves 6:00");
clock += 60 * 60_000;  // paused time doesn't count
check(actions.start({ timer: "Pasta timer" }).left === "6:00", "resume keeps 6:00");
clock += 6 * 60_000 + 1;
tick();
const t = CW.state[tea.id];
check(!t.running && t.finished, "countdown finishes and stops");
check(actions.start({ timer: "pasta" }).left === "10:00", "start after finishing restarts from full");
check(actions.reset({ timer: "pasta" }).left === "10:00" && !CW.state[tea.id].running, "reset stops at full time");

const pomo = actions.add_timer({ kind: "pomodoro" });
check(pomo.label === "Focus" && pomo.time === "25:00", `pomodoro: ${JSON.stringify(pomo)}`);
clock += 25 * 60_000 + 1;
tick();
const p = CW.state[pomo.id];
check(p.phase === "rest" && p.rounds === 1 && p.running, `pomodoro switches to break: ${JSON.stringify(p)}`);

const sw = actions.add_timer({ kind: "stopwatch" });
clock += 75_000;
check(actions.list().some((x) => x.title === "Stopwatch 1:15"), `stopwatch in list: ${JSON.stringify(actions.list())}`);
check(actions.pause({ timer: sw.id }).left === "1:15" && !CW.state[sw.id].running, "action can use the exact timer ID");
check(actions.pause({}).paused === "Focus", "empty name picks a running timer");
let threw = false;
try { actions.add_timer({ duration: "whenever" }); } catch (_) { threw = true; }
check(threw, "bad duration is rejected");
try { actions.pause({ timer: "nonexistent" }); check(false, "unknown timer should throw"); } catch (_) { checks++; }

console.log(failed ? `${failed} FAILED` : `timer durations + actions: all ${checks} checks pass`);
process.exit(failed ? 1 : 0);
