// Run planner.html's script in Node with a fake DOM, CW bridge and a pinned "today", then exercise dates and actions.
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));

const dummy = () => new Proxy(function () {}, {
  get: (t, p) => (p === Symbol.toPrimitive ? () => "" : p === "value" || p === "textContent" || p === "innerHTML" ? "" :
    p === "querySelectorAll" ? () => [] : p === "children" ? [dummy(), dummy()] : p === "dataset" ? {} : p === "style" ? {} :
    p === "classList" ? { add() {}, remove() {}, toggle() {} } : dummy()),
  set: () => true, apply: () => dummy(),
});
global.document = { querySelector: () => dummy(), querySelectorAll: () => [], createElement: () => dummy(), addEventListener() {}, elementFromPoint: () => null };
global.requestAnimationFrame = () => {};
global.setInterval = () => 0;
global.innerWidth = 800; global.innerHeight = 600;
const RealDate = Date, FIXED = new RealDate(2026, 9, 28, 10, 0).getTime();  // Wednesday 28 Oct 2026, 10:00 local
global.Date = class extends RealDate { constructor(...a) { super(...(a.length ? a : [FIXED])); } static now() { return FIXED; } };
const actions = {};
global.CW = {
  state: {}, ready(m, s) { this.manifest = m; this.state = JSON.parse(JSON.stringify(s)); },
  set(k, v) { if (v === null) delete this.state[k]; else this.state[k] = v; },
  focus() {}, onApply() {}, onAction(n, f) { actions[n] = f; },
};
eval(script + "\n;global.parseDate = parseDate; global.parseTime = parseTime;");
// Its own data to work on: the tool now starts empty.
Object.assign(CW.state, { "event:standup": { title: "Team stand-up", date: "2026-10-28", start: "09:30", end: "09:45", color: "blue" },
  "event:review": { title: "Project review", date: "2026-10-30", start: "15:00", end: "16:00", color: "purple" } });

let failed = 0, checks = 0;
const check = (ok, msg) => { checks++; if (!ok) { failed++; console.log("FAIL", msg); } };

for (const [d, want] of [["today", "2026-10-28"], ["tomorrow", "2026-10-29"], ["friday", "2026-10-30"], ["wednesday", "2026-10-28"],
  ["next wednesday", "2026-11-04"], ["Monday", "2026-11-02"], ["on Nov 3", "2026-11-03"], ["3rd November", "2026-11-03"],
  ["jan 5", "2027-01-05"], ["2026-12-24", "2026-12-24"], ["12/24", "2026-12-24"], ["in 2 weeks", "2026-11-11"], ["", "2026-10-28"]]) {
  try { check(parseDate(d) === want, `parseDate(${JSON.stringify(d)}) = ${parseDate(d)}, want ${want}`); }
  catch (e) { check(false, `parseDate(${d}) threw ${e.message}`); }
}
for (const [t, want] of [["3pm", "15:00"], ["3:30 pm", "15:30"], ["15:45", "15:45"], ["9am", "09:00"], ["12am", "00:00"], ["noon", "12:00"],
  ["at 3".replace("at ", ""), "15:00"], ["930", "09:30"], ["", ""]]) {
  try { check(parseTime(t) === want, `parseTime(${JSON.stringify(t)}) = ${parseTime(t)}, want ${want}`); }
  catch (e) { check(false, `parseTime(${t}) threw ${e.message}`); }
}
let threw = false;
try { parseDate("whenever"); } catch (_) { threw = true; }
check(threw, "unreadable date is an error");

const a = actions.add_event({ title: "Dentist", date: "friday", start: "3pm" });
const ev = CW.state[a.id];
check(ev.date === "2026-10-30" && ev.start === "15:00" && ev.end === "16:00", `add_event: ${JSON.stringify(ev)}`);
const b = actions.add_event({ title: "Gym", date: "tomorrow", start: "7am", duration: "90m" });
check(CW.state[b.id].end === "08:30", `duration: ${JSON.stringify(CW.state[b.id])}`);
const c = actions.add_event({ title: "Holiday", date: "Nov 9" });
check(CW.state[c.id].start === "" && CW.state.week === "2026-11-09", "all-day event in a later week shows that week");

const day = actions.list_day({ date: "friday" });
check(day.length === 2 && day.some((x) => x.title === "Dentist 3pm–4pm"), `list_day: ${JSON.stringify(day)}`);  // + the sample review
check(actions.list_day({}).some((x) => x.title.startsWith("Team stand-up")), "list_day defaults to today");

actions.move_event({ event: "the dentist appointment", date: "monday", start: "10:30" });
check(CW.state[a.id].date === "2026-11-02" && CW.state[a.id].start === "10:30" && CW.state[a.id].end === "11:30", `move keeps length: ${JSON.stringify(CW.state[a.id])}`);
actions.move_event({ event: "gym", start: "6pm" });
check(CW.state[b.id].date === "2026-10-29" && CW.state[b.id].end === "19:30", "move time only keeps the day");
threw = false;
try { actions.move_event({ event: "skydiving", date: "today" }); } catch (e) { threw = /no event matches/.test(e.message); }
check(threw, "moving an unknown event is an error");
check(actions.delete_event({ event: "holiday" }).deleted.startsWith("Holiday") && !CW.state[c.id], "delete_event");
check(actions.show_week({ date: "2026-12-24" }).week_of === "2026-12-21", "show_week jumps to that Monday");
threw = false;
try { actions.add_event({ date: "today" }); } catch (_) { threw = true; }
check(threw, "an event without a title is rejected");

console.log(failed ? `${failed} FAILED` : `planner dates + actions: all ${checks} checks pass`);
process.exit(failed ? 1 : 0);
