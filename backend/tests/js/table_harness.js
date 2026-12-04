// Run table.html's script in Node with a fake DOM + CW bridge, then exercise formulas and actions.
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));

const dummy = () => new Proxy(function () {}, {
  get: (t, p) => (p === Symbol.toPrimitive ? () => "" : p === "value" || p === "textContent" || p === "innerHTML" ? "" :
    p === "querySelectorAll" ? () => [] : p === "classList" ? { add() {}, remove() {}, toggle() {} } : dummy()),
  set: () => true, apply: () => dummy(),
});
global.document = { querySelector: () => dummy(), querySelectorAll: () => [], addEventListener() {}, activeElement: null };
global.requestAnimationFrame = () => {};
global.alert = (m) => { throw new Error(m); };
const actions = {};
global.CW = {
  state: {}, ready(m, s) { this.manifest = m; this.state = JSON.parse(JSON.stringify(s)); },
  set(k, v) { if (v === null) delete this.state[k]; else this.state[k] = v; },
  focus() {}, onApply() {}, onAction(n, f) { actions[n] = f; },
};
eval(script + "\n;global.evaluate = evaluate; global.show = show;");
// Its own data to work on: the tool now starts empty.
Object.assign(CW.state, { title: "Trip budget", cols: 4, rows: 6,
  "cell:A1": "Item", "cell:B1": "Cost", "cell:C1": "Qty", "cell:D1": "Total",
  "cell:A2": "Train tickets", "cell:B2": "45", "cell:C2": "2", "cell:D2": "=B2*C2",
  "cell:A3": "Hotel (night)", "cell:B3": "120", "cell:C3": "3", "cell:D3": "=B3*C3",
  "cell:A4": "Museum pass", "cell:B4": "25", "cell:C4": "2", "cell:D4": "=B4*C4",
  "cell:A6": "Total", "cell:D6": "=SUM(D2:D5)" });

const cases = [
  ["=B2*C2", 90], ["=SUM(D2:D5)", 90 + 360 + 50], ["=AVERAGE(B2:B4)", (45 + 120 + 25) / 3], ["=MAX(B2:B4)-MIN(B2:B4)", 95],
  ["=ROUND(10/3, 2)", 3.33], ["=2^3+1", 9], ["=-(B2)+5", -40], ["=COUNT(A1:D6)", 10], ["=1/0", "#DIV/0"],
  ["=NOPE(1)", "#NAME"], ["=A2*2", "#VALUE"], ["=(1+2", "#ERR"], ["hello", "hello"], ["42", 42],
];
let failed = 0;
for (const [f, want] of cases) {
  const got = show(evaluate(f));
  const ok = typeof want === "number" ? Math.abs(Number(got) - want) < 1e-6 : got === want;
  if (!ok) { failed++; console.log("FAIL", f, "->", got, "want", want); }
}
CW.set("cell:E1", "=E1+1");
if (show(evaluate("=E1")) !== "#CYCLE") { failed++; console.log("FAIL cycle detection"); }
CW.set("cell:E1", null);

actions.fill({ start: "A5", rows: [["Snacks", "8", "5", "=B5*C5"]] });
if (show(evaluate("=D6")) !== "540") { failed++; console.log("FAIL total after fill:", show(evaluate("=D6"))); }
actions.sort_by({ column: "Total", descending: true });
const order = [2, 3, 4, 5].map((r) => CW.state[`cell:A${r}`]);
if (order.join("|") !== "Hotel (night)|Train tickets|Museum pass|Snacks") { failed++; console.log("FAIL sort order:", order); }
if (CW.state["cell:D2"] !== "=B2*C2" || show(evaluate("=D2")) !== "360") { failed++; console.log("FAIL same-row refs after sort:", CW.state["cell:D2"]); }
if (CW.state["cell:A6"] !== "Total") { failed++; console.log("FAIL total row moved"); }
actions.add_column({ header: "Notes" });
if (CW.state.cols !== 5 || CW.state["cell:E1"] !== "Notes") { failed++; console.log("FAIL add_column"); }
actions.add_row({ values: ["Taxi", "30", "1"] });
if (CW.state.rows !== 7 || CW.state["cell:A7"] !== "Taxi") { failed++; console.log("FAIL add_row"); }
const expectEq = (name, got, want) => { if (JSON.stringify(got) !== JSON.stringify(want)) { failed++; console.log(`FAIL ${name}:`, got); } };
actions.import_csv({ csv: 'Name,Note,Cost\n"Smith, Jo","said ""hi""\nthen left",12\nTea,,=C2*2\n' });
expectEq("import replaces size", [CW.state.cols, CW.state.rows], [3, 3]);
expectEq("import quotes", [CW.state["cell:A2"], CW.state["cell:B2"]], ["Smith, Jo", 'said "hi"\nthen left']);
expectEq("import drops old cells", CW.state["cell:E1"], undefined);
const exported = actions.export_csv().csv;
expectEq("export values", exported, 'Name,Note,Cost\n"Smith, Jo","said ""hi""\nthen left",12\nTea,,24');
expectEq("export formulas", actions.export_csv({ formulas: true }).csv.split("\n").pop(), "Tea,,=C2*2");
actions.import_csv({ csv: exported });
expectEq("export then import round trip", actions.export_csv().csv, exported);
actions.import_csv({ csv: "x\ty\n1\t2", start: "B5" });
expectEq("tabs at a start cell", [CW.state["cell:B5"], CW.state["cell:C6"], CW.state["cell:A1"]], ["x", "2", "Name"]);
let threw = false; try { actions.import_csv({ csv: "" }); } catch { threw = true; }
expectEq("empty import refused", threw, true);
console.log(failed ? `${failed} FAILED` : `table formulas + actions: all ${cases.length + 14} checks pass`);
process.exit(failed ? 1 : 0);
