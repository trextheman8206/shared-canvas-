// Run calculator.html's script in Node with a fake DOM + CW bridge, then exercise math, units and actions.
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));

const dummy = () => new Proxy(function () {}, {
  get: (t, p) => (p === Symbol.toPrimitive ? () => "" : p === "value" || p === "textContent" || p === "innerHTML" ? "" :
    p === "querySelectorAll" ? () => [] : p === "children" ? [dummy(), dummy()] : p === "classList" ? { add() {}, remove() {}, toggle() {} } : dummy()),
  set: () => true, apply: () => dummy(),
});
global.document = { querySelector: () => dummy(), querySelectorAll: () => [], createElement: () => dummy(), addEventListener() {}, activeElement: null };
global.requestAnimationFrame = () => {};
const actions = {};
global.CW = {
  state: {}, ready(m, s) { this.manifest = m; this.state = JSON.parse(JSON.stringify(s)); },
  set(k, v) { if (v === null) delete this.state[k]; else this.state[k] = v; },
  focus() {}, onApply() {}, onAction(n, f) { actions[n] = f; },
};
eval(script + "\n;global.solve = solve;");

let failed = 0, checks = 0;
const check = (ok, msg) => { checks++; if (!ok) { failed++; console.log("FAIL", msg); } };
const close = (a, b) => Math.abs(a - b) < 1e-9 * Math.max(1, Math.abs(b));

for (const [e, want] of [["2+3*4", 14], ["(2+3)*4", 20], ["2^10", 1024], ["2^3^2", 512], ["-3^2", -9], ["15% of 80", 12],
  ["50%", 0.5], ["sqrt(16)+abs(-2)", 6], ["round(2/3, 3)", 0.667], ["2pi", 2 * Math.PI], ["3(4+1)", 15], ["10 / 4", 2.5],
  ["max(1, 7, 3)", 7], ["1,000 * 3", 3000], ["12 × 3 ÷ 4", 9], ["log(1000) + ln(e)", 4], ["1e3 + 1", 1001]]) {
  try { const r = solve(e); check(close(r.value, want), `${e} -> ${r.value}, want ${want}`); }
  catch (err) { check(false, `${e} threw ${err.message}`); }
}
for (const bad of ["1/0", "2 +", "foo(3)", "(1+2", "sqrt(-1)"]) {
  let threw = false;
  try { solve(bad); } catch (_) { threw = true; }
  check(threw, `${bad} should be an error`);
}
for (const [e, want] of [["10 km in miles", "6.213711922 mi"], ["72 F to C", "22.22222222 C"], ["0 celsius in fahrenheit", "32 F"],
  ["5 kg to lbs", "11.02311311 lb"], ["2 cups in ml", "473.176473 ml"], ["1 GB to MB", "1000 MB"], ["100 km/h in mph", "62.13711922 mph"],
  ["1 acre in square feet", "43560 ft2"], ["90 minutes to hours", "1.5 h"]]) {
  try { check(solve(e).result === want, `${e} -> ${solve(e).result}, want ${want}`); }
  catch (err) { check(false, `${e} threw ${err.message}`); }
}

const a = actions.calculate({ expression: "15% of 80" });
check(a.answer === "15% of 80 = 12", `calculate answer: ${a.answer}`);
const c = actions.convert({ value: 72, from: "fahrenheit", to: "celsius" });
check(c.answer === "72 F → C = 22.22222222 C", `convert answer: ${c.answer}`);
let threw = false;
try { actions.convert({ value: 3, from: "kg", to: "km" }); } catch (err) { threw = /can't convert/.test(err.message); }
check(threw, "mismatched units are rejected");
const entries = Object.keys(CW.state).filter((k) => k.startsWith("calc:"));
check(entries.length === 2, `history has 2 entries, got ${entries.length}`);
check(actions.clear_history().deleted === 2 && !Object.keys(CW.state).some((k) => k.startsWith("calc:")), "clear_history");

console.log(failed ? `${failed} FAILED` : `calculator math + units + actions: all ${checks} checks pass`);
process.exit(failed ? 1 : 0);
