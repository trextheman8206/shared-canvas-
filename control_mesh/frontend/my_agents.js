// Agents, for the host's users on the phone (backend: user_agents.py).
// Pick who answers you: one of the host's agents they've let you use, one of your own, or just the AI. Make your own
// agents: a name, a colour, a job, a manner and standing instructions. Yours are yours: the host doesn't see them.
(() => {
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const btn = (text, cls, fn) => { const b = el("button", cls || "button", text); b.type = "button"; b.onclick = fn; return b; };
  const toast = (t) => { const n = $("toast"); if (!n) return; n.textContent = t; n.classList.add("show"); clearTimeout(toast.t); toast.t = setTimeout(() => n.classList.remove("show"), 2800); };
  async function call(path, opts = {}) {
    const r = await fetch(path, { credentials: "same-origin", ...opts, headers: { "Content-Type": "application/json" },
      ...(opts.body ? { body: JSON.stringify(opts.body) } : {}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || "That didn't work");
    return data;
  }
  const dot = (color) => { const d = el("span", "agent-dot"); d.style.backgroundColor = color || "#64748b"; return d; };

  let editing = null; // an agent of yours being made or changed: {} for a new one
  async function render(view) {
    const card = $("my-agents-card"), root = $("my-agents");
    if (!card) return;
    if (!view) {
      try { view = await call("/api/me/agents"); } catch { card.hidden = true; return; } // the host: their agents are under Agents
    }
    card.hidden = false;
    root.replaceChildren();
    const use = async (id) => { try { render(await call("/api/me/agents/use", { method: "POST", body: { agent: id } })); toast("Done."); } catch (e) { toast(e.message); } };

    // who answers you
    const pick = el("div", "agent-list");
    const option = (id, name, color, about, own) => {
      const row = el("div", `agent-row${view.chosen === id ? " chosen" : ""}`);
      const label = el("button", "agent-pick", ""); label.type = "button";
      label.append(dot(color), el("b", "", name), about ? el("span", "muted", ` · ${about}`) : "");
      label.setAttribute("aria-pressed", String(view.chosen === id));
      label.onclick = () => use(id);
      row.append(label);
      if (own) {
        row.append(btn("Edit", "text-button", () => { editing = { ...own }; render(view); }),
                   btn("Delete", "text-button danger", async () => {
                     if (!confirm(`Delete ${own.name}?`)) return;
                     try { render(await call(`/api/me/agents/${encodeURIComponent(own.id)}`, { method: "DELETE" })); } catch (e) { toast(e.message); }
                   }));
      }
      pick.append(row);
    };
    option("", "Just the AI", "#94a3b8", "no agent's character");
    view.host.forEach((a) => option(a.id, a.name, a.color, a.role, null));
    view.own.forEach((a) => option(`own:${a.id}`, a.name, a.color, "yours", a));
    root.append(el("h3", "", "Who answers you"), pick);

    // your own
    if (view.can_make) {
      if (editing) root.append(form(view));
      else if (view.own.length < view.max) root.append(btn("＋ Make an agent", "button", () => { editing = {}; render(view); }));
      root.append(el("p", "muted", `You can have ${view.max} of your own (${view.own.length} now). Only you see them: not the host, not anyone else.`));
    } else root.append(el("p", "muted", "The host hasn't turned on making your own agents."));
  }

  function form(view) {
    const box = el("div", "agent-form");
    const field = (key, label, long, max) => {
      const input = el(long ? "textarea" : "input", "text-input"); input.value = editing[key] || ""; input.maxLength = max;
      input.setAttribute("aria-label", label); input.placeholder = label; if (long) input.rows = 3;
      input.oninput = () => { editing[key] = input.value; };
      box.append(input);
    };
    box.append(el("h3", "", editing.id ? `Change ${editing.name}` : "A new agent"));
    field("name", "Name", false, 40);
    field("role", "Its job (what it's for)", true, 1500);
    field("personality", "Its manner (how it talks)", true, 1500);
    field("instructions", "Standing instructions (always follows these)", true, 6000);
    const color = el("input"); color.type = "color"; color.value = editing.color || "#8b5cf6"; color.setAttribute("aria-label", "Colour");
    color.oninput = () => { editing.color = color.value; };
    box.append(el("label", "form-row", "Colour "), color);
    box.append(btn("Save and use it", "button primary", async () => {
      try { const v = await call("/api/me/agents", { method: "POST", body: { ...editing, use: true } }); editing = null; render(v); toast("Saved."); } catch (e) { toast(e.message); }
    }), btn("Cancel", "text-button", () => { editing = null; render(view); }));
    return box;
  }

  window.renderMyAgents = () => render();
  document.addEventListener("DOMContentLoaded", () => { const r = $("my-agents-refresh"); if (r) r.onclick = () => render(); });
  setTimeout(() => render(), 1500); // after sign-in has settled
})();
