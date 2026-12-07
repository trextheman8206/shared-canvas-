// People working together, on the phone (backend: people.py).
// Your users: their credits on the host's AI sign-ins, giving some to someone, teams (a join code, a shared pot of
// credits, tools shared with the team) and the tool store. The host: each person's limits, and approving the store.
(() => {
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const btn = (text, cls, fn) => { const b = el("button", cls || "button", text); b.type = "button"; b.onclick = fn; return b; };
  const ico = (name) => (window.icon ? window.icon(name) : document.createTextNode(""));
  const toast = (t) => { const n = $("toast"); if (!n) return; n.textContent = t; n.classList.add("show"); clearTimeout(toast.t); toast.t = setTimeout(() => n.classList.remove("show"), 2800); };
  async function call(path, opts = {}) {
    const r = await fetch(path, { credentials: "same-origin", ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...(opts.body && typeof opts.body !== "string" ? { body: JSON.stringify(opts.body) } : {}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || "That didn't work");
    return data;
  }
  const num = (value, label) => { const i = el("input", "num-input"); i.type = "number"; i.min = "0"; i.step = "100"; i.value = value; i.setAttribute("aria-label", label); return i; };

  // -- your users -------------------------------------------------------------------------------------
  let mine = { html: [], api: [], mcp: [] };
  async function loadMine() {
    try {
      const data = await call("/api/me/collective");
      mine = { html: data.items.filter((i) => i.kind === "html" && i.mine && !i.builtin), api: data.items.filter((i) => i.kind === "api" && i.mine),
               mcp: data.items.filter((i) => i.kind === "mcp" && i.mine) };
    } catch { /* keep the last */ }
  }
  async function renderTogether() {
    const card = $("together-card"), root = $("together");
    if (!card) return;
    let v;
    try { v = await call("/api/me/together"); } catch { card.hidden = true; return; }
    if (v.host) { card.hidden = true; return; }
    await loadMine();
    card.hidden = false;
    root.replaceChildren();
    const sec = (title) => { const s = el("div", "together-section"); s.append(el("h3", "", title)); root.append(s); return s; };

    const credits = sec("Your credits today");
    if (!v.credits.length) credits.append(el("p", "muted", "The host hasn't turned on any AI sign-ins for you yet."));
    for (const c of v.credits) credits.append(el("p", "", `${c.label}: ${c.left == null ? "no daily cap" : `${c.left.toLocaleString()} left`}${c.pot ? ` · ${c.pot.toLocaleString()} in your teams' pots` : ""}`));

    if (v.rules.can_give && v.credits.length) {
      const give = sec("Give credits to someone");
      const to = el("select"); to.setAttribute("aria-label", "Who to give to");
      v.people.forEach((p) => { const o = el("option", "", p); o.value = p; to.append(o); });
      const acct = el("select"); acct.setAttribute("aria-label", "Which AI's credits");
      v.credits.forEach((c) => { const o = el("option", "", c.label); o.value = c.account; acct.append(o); });
      const amount = num(100, "How many credits");
      give.append(el("div", "form-row", ""), to, acct, amount, btn("Give", "button primary", async () => {
        try { await call("/api/me/give", { method: "POST", body: { to: to.value, account: acct.value, amount: Number(amount.value) } }); toast("Given."); renderTogether(); } catch (e) { toast(e.message); }
      }));
    }

    if (v.rules.can_team) {
      const teams = sec("Projects (teams)");
      for (const t of v.teams) {
        const box = el("div", "team-box");
        const head = el("p", "", ""); head.append(ico("helper"), " ", el("b", "", t.name), ` · ${t.members.join(", ")} · code ${t.code}`);
        box.append(head);
        const pot = Object.entries(t.pot || {}).filter(([, n]) => n).map(([a, n]) => `${(v.credits.find((c) => c.account === a) || {}).label || "an AI"}: ${n.toLocaleString()}`);
        box.append(el("p", "muted", pot.length ? `In the pot today: ${pot.join(", ")}` : "Nothing in the pot today."));
        if (v.credits.length) {
          const acct = el("select"); v.credits.forEach((c) => { const o = el("option", "", c.label); o.value = c.account; acct.append(o); });
          const amount = num(100, `Credits to put into ${t.name}`);
          box.append(acct, amount, btn("Put in", "button", async () => {
            try { await call(`/api/me/teams/${t.id}`, { method: "POST", body: { action: "put", account: acct.value, amount: Number(amount.value) } }); renderTogether(); } catch (e) { toast(e.message); }
          }));
        }
        const shared = t.mine || { html: [], api: [] };
        for (const [kind, items] of [["html", mine.html], ["api", mine.api]]) {
          for (const item of items) {
            const ref = item.ref || String(item.id).split(":").pop();
            const on = (shared[kind] || []).includes(ref);
            const row = el("label", "check-row");
            const box2 = el("input"); box2.type = "checkbox"; box2.checked = on;
            box2.onchange = async () => { try { await call(`/api/me/teams/${t.id}`, { method: "POST", body: { action: "share", kind, ref, on: box2.checked } }); } catch (e) { toast(e.message); box2.checked = !box2.checked; } };
            row.append(box2, ` Share my ${kind === "api" ? "API" : "tool"} “${item.name}” with ${t.name}`);
            box.append(row);
          }
        }
        const cap = num(t.my_cap || 0, `Most of your credits ${t.name} may take a day`);
        box.append(el("small", "muted", `Most of your credits this project may take a day (0: no cap). Put in today: ${(t.my_put || 0).toLocaleString()}`), cap,
          btn("Save cap", "button", async () => { try { await call(`/api/me/teams/${t.id}`, { method: "POST", body: { action: "cap", amount: Number(cap.value) } }); toast("Saved."); renderTogether(); } catch (e) { toast(e.message); } }));
        const keeps = t.starter && t.starter !== "someone" ? ` Copies of what you shared stay with ${t.starter}, who started it.` : "";
        box.append(btn("Leave project", "button deny", async () => { if (!confirm(`Leave ${t.name}?${keeps}`)) return; try { await call(`/api/me/teams/${t.id}`, { method: "POST", body: { action: "leave" } }); renderTogether(); } catch (e) { toast(e.message); } }));
        teams.append(box);
      }
      const name = el("input"); name.placeholder = "New project name"; name.setAttribute("aria-label", "New team name");
      const code = el("input"); code.placeholder = "Join code"; code.setAttribute("aria-label", "Team join code"); code.autocapitalize = "characters";
      teams.append(name, btn("Start a project", "button", async () => { try { await call("/api/me/teams", { method: "POST", body: { name: name.value } }); renderTogether(); } catch (e) { toast(e.message); } }),
        code, btn("Join", "button", async () => { try { await call("/api/me/teams", { method: "POST", body: { code: code.value } }); renderTogether(); } catch (e) { toast(e.message); } }));
    }

    const store = sec("Tool store");
    const approved = v.store.filter((i) => i.status === "approved");
    if (!approved.length) store.append(el("p", "muted", "Nothing in the store yet."));
    for (const i of approved) {
      const row = el("div", "store-row");
      const label = el("span", "", ""); label.append(ico(i.kind === "mcp" ? "plug" : i.kind === "api" ? "globe" : window.toolIconName ? window.toolIconName(i.icon) : "puzzle"), " ", el("b", "", i.name), ` [${i.kind.toUpperCase()}] by ${i.owner_name}`);
      row.append(label, el("small", "muted", i.description || ""), btn("Add to my app", "button", async () => {
        try { const out = await call(`/api/me/store/${i.id}`, { method: "POST", body: { action: "add" } }); toast(out.note || "Added."); } catch (e) { toast(e.message); }
      }));
      store.append(row);
    }
    const mineOffered = v.store.filter((i) => i.owner_name && i.status !== "approved");
    for (const i of mineOffered) store.append(el("p", "muted", `Your “${i.name}”: ${i.status === "pending" ? "waiting for the host" : "turned down"}`));
    const offer = el("select"); offer.setAttribute("aria-label", "What to offer in the store");
    [["html", mine.html], ["api", mine.api], ["mcp", mine.mcp]].forEach(([kind, items]) => items.forEach((it) => { const o = el("option", "", `[${kind.toUpperCase()}] ${it.name}`); o.value = JSON.stringify([kind, it.ref || String(it.id).split(":").pop()]); offer.append(o); }));
    if (offer.options.length) {
      store.append(el("p", "muted", "Offer one of yours to everyone. The host approves it first; keys and settings stay with you."), offer, btn("Offer it", "button", async () => {
        const [kind, ref] = JSON.parse(offer.value);
        try { await call("/api/me/store", { method: "POST", body: { kind, ref } }); toast("Sent to the host to approve."); renderTogether(); } catch (e) { toast(e.message); }
      }));
    }
  }

  // -- the host: one person's limits ------------------------------------------------------------------------
  window.addPersonLimits = (card, user) => {
    const more = el("details", "person-limits"); more.append(el("summary", "", "AI sign-in limits and permissions"));
    const body = el("div", "stack-form"); more.append(body);
    let loaded = false;
    more.ontoggle = async () => { if (more.open && !loaded) { loaded = true; await fill(); } };
    async function change(payload) {
      try { const d = await call(`/api/admin/users/${encodeURIComponent(user.user_id)}/ai`, { method: "POST", body: payload }); await fill(d); } catch (e) { toast(e.message); }
    }
    async function fill(d) {
      if (!d) { try { d = await call(`/api/admin/users/${encodeURIComponent(user.user_id)}/ai`); } catch (e) { body.replaceChildren(el("p", "muted", e.message)); return; } }
      body.replaceChildren();
      const r = d.rules;
      const helpers = el("select"); [0, 1, 2, 3, 4, 5, 6].forEach((n) => { const o = el("option", "", n ? `${n} at once` : "None"); o.value = n; helpers.append(o); });
      helpers.value = r.helpers; helpers.onchange = () => change({ helpers: Number(helpers.value) });
      const hl = el("label", "", "Helper AIs "); hl.append(helpers); body.append(hl);
      const toggle = (label, key, on) => { const l = el("label", "check-row"); const c = el("input"); c.type = "checkbox"; c.checked = on; c.onchange = () => change({ [key]: c.checked }); l.append(c, " " + label); return l; };
      if (user.user_id !== "*") body.append(toggle("Chat Only (no AI tools, browsing, apps or devices)", "chat_only", r.chat_only));
      body.append(toggle("May give credits to others", "can_give", r.can_give));
      if (r.can_give) { const g = num(r.give_max, "Most credits a day"); body.append(el("small", "muted", "Most they can give a day (0: no cap)"), g, btn("Save", "button", () => change({ give_max: Number(g.value) }))); }
      body.append(toggle("May make and join teams", "can_team", r.can_team));
      // agents: which of yours they get, and whether they may make their own (which you never see)
      const agents = el("div", "team-box"); agents.append(el("b", "", "Agents"));
      const all = toggle("All of your agents", "agents", r.agents == null);
      all.querySelector("input").onchange = (e) => change({ agents: e.target.checked ? null : [] });
      agents.append(all);
      if (r.agents != null) {
        for (const a of d.host_agents || []) {
          const l = el("label", "check-row"); const c = el("input"); c.type = "checkbox"; c.checked = r.agents.includes(a.id);
          c.onchange = () => change({ agents: c.checked ? [...new Set([...r.agents, a.id])] : r.agents.filter((x) => x !== a.id) });
          l.append(c, ` ${a.name}`); agents.append(l);
        }
      }
      agents.append(toggle("May make their own agents", "own_agents", r.own_agents));
      if (r.own_agents) { const m = num(r.own_max, "Most agents of their own"); m.step = "1"; m.max = "50"; agents.append(el("small", "muted", "How many of their own"), m, btn("Save", "button", () => change({ own_max: Number(m.value) }))); }
      agents.append(el("small", "muted", "They get your agents' name, look, job and manner, not their standing instructions. What they make is theirs: you won't see it."));
      body.append(agents);
      body.append(el('h3', '', 'AI sign-in token limits'));
      if (!d.accounts.length) body.append(el('p', 'muted', 'No AI sign-ins are configured on the host. There is nothing to set a model limit for yet.'));
      for (const a of d.accounts) {
        const box = el("div", "team-box");
        box.append(toggle(`${a.label}${user.user_id !== "*" && !a.own ? " (same as Everyone)" : ""}`, "on", a.on));
        box.lastChild.querySelector("input").onchange = (e) => change({ account: a.account, on: e.target.checked });
        if (user.user_id !== "*" && a.own) box.append(btn("Same as Everyone", "text-button", () => change({ account: a.account, follow_everyone: true })));
        if (!a.on) box.append(el('small', 'muted', 'Access is off. Saving a limit does not turn it on.'));
        const daily = num(a.daily, 'Daily estimated token credits on ' + a.label);
        daily.step = '1';
        daily.max = '100000000';
        box.append(el('small', 'muted', 'Estimated token credits. 0 means no cap. The account limit applies across all its models. These limits are separate from provider quotas, and the last reply can go over. Resets at midnight UTC.'), el('small', 'muted', 'All models: ' + Number(a.used || 0).toLocaleString() + ' used today'), daily, btn('Save account limit', 'button', () => { if (daily.value !== '' && daily.reportValidity()) return change({ account: a.account, daily: Number(daily.value) }); }));
        const overrides = el('details', 'person-limits');
        overrides.append(el('summary', '', 'Advanced model permissions and existing limits'));
        for (const [id, name] of a.choices) {
          const rule = (a.model_rules || {})[id] || { on: true };
          const l = el('label', 'check-row'); const c = el('input'); c.type = 'checkbox'; c.checked = rule.on !== false;
          c.onchange = () => change({ account: a.account, model: id, model_on: c.checked }); l.append(c, ' ' + name); overrides.append(l);
          const limit = num(rule.daily || 0, 'Daily estimated token credits for ' + name);
          limit.step = '1';
          limit.max = '100000000';
          overrides.append(el('small', 'muted', Number(a.used_models?.[id] || 0).toLocaleString() + ' used today'), limit, btn('Save ' + name + ' limit', 'button', () => { if (limit.value !== '' && limit.reportValidity()) return change({ account: a.account, model: id, model_daily: Number(limit.value) }); }));
        }
        if (a.choices.length) box.append(overrides);
        body.append(box);
      }
    }
    card.append(more);
  };

  // -- the host: the store and teams --------------------------------------------------------------------------
  async function renderReview() {
    const root = $("store-review");
    if (!root) return;
    let v;
    try { v = await call("/api/me/together"); } catch { return; }
    if (!v.host) { $("store-review-card").hidden = true; return; }
    root.replaceChildren();
    if (!v.store.length) root.append(el("p", "muted", "Nothing has been offered yet."));
    for (const i of v.store) {
      const row = el("div", "store-row");
      row.append(el("b", "", `${i.name} [${i.kind.toUpperCase()}]`), el("small", "muted", `from ${i.owner_name} · ${({ pending: "waiting for you", approved: "in the store", rejected: "turned down" })[i.status]}${i.has_secrets_removed ? " · keys left out" : ""}`));
      const act = (action) => async () => { try { await call(`/api/me/store/${i.id}`, { method: "POST", body: { action } }); renderReview(); } catch (e) { toast(e.message); } };
      if (i.status !== "approved") row.append(btn("Approve", "allow", act("approve")));
      if (i.status === "pending") row.append(btn("Turn down", "deny", act("reject")));
      row.append(btn("Remove", "deny", async () => { if (confirm(`Remove “${i.name}” from the store?`)) await act("remove")(); }));
      root.append(row);
    }
    for (const t of v.teams) root.append(el("p", "muted", `Team ${t.name}: ${t.members.join(", ")} · code ${t.code}`));
  }

  document.addEventListener("screen-change", (e) => {
    if (e.detail.name === "tools") renderTogether();
    if (e.detail.name === "users") renderReview();
  });
  if ($("together-refresh")) $("together-refresh").onclick = renderTogether;
  if ($("store-refresh")) $("store-refresh").onclick = renderReview;
})();
