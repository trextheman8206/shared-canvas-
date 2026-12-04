"""Pretty views for Colab / Jupyter: the ternary emotion board, the council fight,
coding results, video lessons, deep-thought traces, and a chat widget.

Everything that comes from the model is HTML-escaped before display, so a reply
(or a web page it read) can never inject HTML or scripts into your notebook.
Outside a notebook the ``show_*`` functions print plain text instead.
"""
from __future__ import annotations

import html
import os
import time
from typing import Any

from .textutil import truncate

NEG_COLOR, ZERO_COLOR, POS_COLOR = "#e5484d", "#8b8d98", "#30a46c"
FAMILY_TITLES = {
    "core": "Core feelings",
    "mind": "Mind",
    "energy": "Energy & stress",
    "self": "About myself",
    "social": "About others",
    "time": "Past & future",
}


def esc(text: Any) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def in_notebook() -> bool:
    try:
        from IPython import get_ipython

        shell = get_ipython()
        return shell is not None and shell.__class__.__name__ in ("ZMQInteractiveShell", "Shell", "GoogleShell") or "google.colab" in str(type(shell))
    except Exception:
        return False


def _display_html(markup: str, fallback_text: str) -> None:
    if in_notebook():
        from IPython.display import HTML, display

        display(HTML(markup))
    else:
        print(fallback_text)


def _trit_symbol(t: int) -> str:
    return {-1: "−1", 0: "0", 1: "+1"}.get(int(t), str(t))


# --------------------------------------------------------------------------- emotions
def emotions_html(engine: Any, title: str | None = None) -> str:
    """The full emotion board: every axis with its three cells (−1, 0, +1)."""
    from .emotions import AXES

    trits = list(engine.trits)
    charges = list(getattr(engine, "charges", [0.0] * len(trits)))
    rows_by_family: dict[str, list[str]] = {}
    for i, axis in enumerate(AXES):
        t = trits[i] if i < len(trits) else 0
        c = charges[i] if i < len(charges) else 0.0
        cells = []
        for value, color in ((-1, NEG_COLOR), (0, ZERO_COLOR), (1, POS_COLOR)):
            on = value == t
            style = f"background:{color if on else 'transparent'};color:{'#fff' if on else 'inherit'};border:1px solid {color};opacity:{1 if on else 0.35}"
            cells.append(f'<td style="{style};width:34px;text-align:center;border-radius:6px;font-size:12px;padding:1px 0">{_trit_symbol(value)}</td>')
        neg = f"{esc(axis.neg_emoji)} {esc(axis.neg)}"
        pos = f"{esc(axis.pos)} {esc(axis.pos_emoji)}"
        bold_neg = "font-weight:700" if t == -1 else "opacity:.7"
        bold_pos = "font-weight:700" if t == 1 else "opacity:.7"
        rows_by_family.setdefault(axis.family, []).append(
            f'<tr title="{esc(axis.key)}: charge {c:+.2f}"><td style="text-align:right;padding-right:6px;{bold_neg}">{neg}</td>{"".join(cells)}'
            f'<td style="padding-left:6px;{bold_pos}">{pos}</td></tr>'
        )
    blocks = []
    for family, rows in rows_by_family.items():
        blocks.append(
            f'<div style="display:inline-block;vertical-align:top;margin:0 18px 10px 0"><div style="font-weight:600;margin-bottom:3px">{esc(FAMILY_TITLES.get(family, family))}</div>'
            f'<table style="border-collapse:separate;border-spacing:3px">{"".join(rows)}</table></div>'
        )
    mood = engine.mood()
    mood_color = {-1: NEG_COLOR, 0: ZERO_COLOR, 1: POS_COLOR}[mood]
    head = esc(title or f"{getattr(engine, 'name', 'mind')}'s ternary emotions")
    return (
        '<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;font-size:13px;line-height:1.35">'
        f'<div style="font-size:16px;font-weight:700;margin-bottom:2px">{head}</div>'
        f'<div style="margin-bottom:6px">{esc(engine.describe())}</div>'
        f'<div style="margin-bottom:10px;font-family:monospace">trits <b>{esc(engine.trit_string())}</b> · mood '
        f'<b style="color:{mood_color}">{_trit_symbol(mood)}</b> · mood code {engine.mood_code()}</div>'
        + "".join(blocks)
        + "</div>"
    )


def emotions_mini_html(engine: Any) -> str:
    """One-line summary used by the chat widget."""
    active = engine.active()[:6]
    chips = []
    for _key, trit, pole in active:
        color = NEG_COLOR if trit < 0 else POS_COLOR
        chips.append(f'<span style="border:1px solid {color};color:{color};border-radius:10px;padding:0 7px;margin-right:4px">{esc(pole)} {_trit_symbol(trit)}</span>')
    return (
        f'<div style="font-family:system-ui,sans-serif;font-size:13px">🎭 {"".join(chips) or "neutral"}'
        f' <span style="font-family:monospace;opacity:.6;margin-left:6px">{esc(engine.trit_string())}</span></div>'
    )


def show_emotions(engine: Any, title: str | None = None) -> None:
    _display_html(emotions_html(engine, title), f"{engine.describe()}\ntrits: {engine.trit_string()}")


def plot_emotion_history(engine: Any, last: int = 60):
    """Heat-map of every axis over time (red −1, grey 0, green +1). Returns the matplotlib figure."""
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap

    from .emotions import AXES
    from .trits import from_symbols

    hist = [h for h in getattr(engine, "history", []) if h.get("trits")][-last:]
    if not hist:
        print("No emotional history yet - talk to me first!")
        return None
    grid = [[from_symbols(h["trits"])[i] for h in hist] for i in range(len(AXES))]
    fig, ax = plt.subplots(figsize=(min(16, 4 + len(hist) * 0.25), 7))
    ax.imshow(grid, cmap=ListedColormap([NEG_COLOR, "#d8d8dc", POS_COLOR]), vmin=-1, vmax=1, aspect="auto")
    ax.set_yticks(range(len(AXES)))
    ax.set_yticklabels([f"{a.neg} / {a.pos}" for a in AXES], fontsize=8)
    ax.set_xticks(range(len(hist)))
    ax.set_xticklabels([h.get("event", "")[:14] for h in hist], rotation=70, fontsize=7)
    ax.set_title("Ternary emotions over time (red = -1, grey = 0, green = +1)")
    fig.tight_layout()
    return fig


# --------------------------------------------------------------------------- council
def verdict_html(verdict: Any) -> str:
    color = {"approve": POS_COLOR, "revise": "#f5a524", "reject": NEG_COLOR}.get(getattr(verdict, "verdict", ""), ZERO_COLOR)
    votes = []
    names = {}
    for entry in getattr(verdict, "transcript", []) or []:
        names.setdefault(entry.get("critic"), (entry.get("emoji", ""), entry.get("name", entry.get("critic", ""))))
    for critic, trit in (getattr(verdict, "vote_trits", {}) or {}).items():
        emoji, name = names.get(critic, ("", critic))
        word = {1: "approve", 0: "revise", -1: "reject"}.get(trit, "?")
        votes.append(f"<span style='margin-right:10px'>{esc(emoji)} <b>{esc(name)}</b>: {esc(word)} ({_trit_symbol(trit)})</span>")
    bubbles = []
    last_round = None
    for entry in getattr(verdict, "transcript", []) or []:
        rnd = entry.get("round")
        if rnd != last_round:
            label = "Opening statements" if rnd == 1 else f"Round {rnd} - the fight" if isinstance(rnd, int) else str(rnd)
            bubbles.append(f"<div style='margin:10px 0 4px;font-weight:700;opacity:.8'>— {esc(label)} —</div>")
            last_round = rnd
        score = entry.get("score")
        score_txt = f" · {score}/10" if score not in (None, "") else ""
        bubbles.append(
            "<div style='border:1px solid #8884;border-radius:10px;padding:6px 10px;margin:4px 0'>"
            f"<div style='font-weight:600'>{esc(entry.get('emoji', ''))} {esc(entry.get('name', entry.get('critic', '')))}"
            f"<span style='font-weight:400;opacity:.6;font-family:monospace;margin-left:8px'>{esc(entry.get('feelings', ''))}{esc(score_txt)}</span></div>"
            f"<div style='white-space:pre-wrap'>{esc(entry.get('text', ''))}</div></div>"
        )
    issue_rows = []
    for issue in getattr(verdict, "issues", []) or []:
        proof = {1: "✅ proven", -1: "❌ refuted"}.get(getattr(issue, "confirmed", 0), "·")
        support = issue.support() if hasattr(issue, "support") else ""
        issue_rows.append(
            f"<tr><td>{esc(issue.severity)}</td><td><b>{esc(issue.title)}</b><br><span style='opacity:.75'>{esc(truncate(issue.detail, 400, 100))}</span></td>"
            f"<td>{esc(issue.critic)}</td><td style='text-align:center'>{esc(support)}</td><td>{esc(proof)}</td><td>{esc(truncate(issue.fix, 300, 80))}</td></tr>"
        )
    table = ""
    if issue_rows:
        table = (
            "<table style='border-collapse:collapse;margin-top:8px;font-size:12px' border='1' cellpadding='4'>"
            "<tr><th>severity</th><th>issue</th><th>raised by</th><th>support</th><th>proof</th><th>fix</th></tr>"
            + "".join(issue_rows)
            + "</table>"
        )
    return (
        "<div style='font-family:system-ui,sans-serif;font-size:13px;line-height:1.4'>"
        f"<div style='font-size:17px;font-weight:700'>⚔️ The Council has spoken: <span style='color:{color}'>{esc(getattr(verdict, 'verdict', '?')).upper()}</span>"
        f" · {getattr(verdict, 'score', 0):.1f}/10</div>"
        f"<div style='margin:4px 0'>{''.join(votes)}</div>"
        f"<div style='margin:4px 0'>🏅 MVP: <b>{esc(getattr(verdict, 'mvp', ''))}</b></div>"
        f"<div style='margin:6px 0;white-space:pre-wrap'>{esc(getattr(verdict, 'summary', ''))}</div>"
        + "".join(bubbles)
        + table
        + "</div>"
    )


def show_verdict(verdict: Any) -> None:
    lines = [f"COUNCIL: {getattr(verdict, 'verdict', '?')} ({getattr(verdict, 'score', 0):.1f}/10) - MVP {getattr(verdict, 'mvp', '')}", getattr(verdict, "summary", "")]
    for entry in getattr(verdict, "transcript", []) or []:
        lines.append(f"[round {entry.get('round')}] {entry.get('emoji', '')} {entry.get('name', '')}: {entry.get('text', '')}")
    if hasattr(verdict, "fix_list"):
        lines.append(verdict.fix_list())
    _display_html(verdict_html(verdict), "\n".join(lines))


# --------------------------------------------------------------------------- coding
def code_result_html(result: Any) -> str:
    ok = getattr(result, "passed", False)
    color = POS_COLOR if ok else NEG_COLOR
    facts = [
        f"attempts: <b>{getattr(result, 'attempts', 0)}</b>",
        f"lessons recalled: <b>{len(getattr(result, 'lessons_used', []) or [])}</b>",
        f"new lessons: <b>{len(getattr(result, 'lessons_learned', []) or [])}</b>",
    ]
    if getattr(result, "gut_risk", None) is not None:
        facts.append(f"gut risk: <b>{result.gut_risk:.0%}</b>")
    if getattr(result, "verdict", None) is not None:
        facts.append(f"council: <b>{esc(result.verdict.verdict)}</b> ({result.verdict.score:.1f}/10)")
    prevented = "".join(f"<li>{esc(w)}</li>" for w in getattr(result, "warnings_prevented", []) or [])
    steps = "".join(f"<div><span style='opacity:.6'>{s.get('t', '')}s</span> {esc(s.get('text', ''))}</div>" for s in getattr(result, "log", []) or [])
    output = ""
    if not ok:
        output = f"<div style='margin-top:6px;font-weight:600'>Last output</div><pre style='white-space:pre-wrap'>{esc(truncate(result.output, 3000, 1000))}</pre>"
    return (
        "<div style='font-family:system-ui,sans-serif;font-size:13px'>"
        f"<div style='font-size:16px;font-weight:700;color:{color}'>{'✅ Tests pass' if ok else '❌ Not passing yet'}</div>"
        f"<div style='margin:4px 0'>{' · '.join(facts)}</div>"
        f"<div style='margin:4px 0'>tags: {esc(', '.join(getattr(result, 'tags', []) or []))}</div>"
        + (f"<div style='margin-top:6px'>🛡️ <b>Bugs prevented before running (from memory):</b><ul>{prevented}</ul></div>" if prevented else "")
        + f"<pre style='white-space:pre-wrap;border:1px solid #8884;border-radius:8px;padding:8px'>{esc(result.code)}</pre>"
        + f"<details><summary>Tests</summary><pre style='white-space:pre-wrap'>{esc(result.tests)}</pre></details>"
        + (f"<details><summary>What happened, step by step</summary>{steps}</details>" if steps else "")
        + output
        + (f"<div style='margin-top:6px'>🎭 {esc(result.feelings)}</div>" if getattr(result, "feelings", "") else "")
        + "</div>"
    )


def show_code_result(result: Any) -> None:
    _display_html(code_result_html(result), result.report() if hasattr(result, "report") else str(result))


# --------------------------------------------------------------------------- video
def video_lesson_html(lesson: Any) -> str:
    def items(xs: Any) -> str:
        return "".join(f"<li>{esc(x)}</li>" for x in xs or [])

    src = str(getattr(lesson, "source", ""))
    link = f"<a href='{esc(src)}' target='_blank' rel='noopener'>{esc(src)}</a>" if src.startswith(("http://", "https://")) else esc(src)
    snippets = []
    for snip in getattr(lesson, "code_snippets", []) or []:
        badge = {1: "✅ ran fine", -1: "❌ failed", 0: "· not run"}.get(snip.get("verified", 0), "·")
        snippets.append(f"<div style='margin-top:6px'>{esc(badge)}</div><pre style='white-space:pre-wrap;border:1px solid #8884;border-radius:6px;padding:6px'>{esc(snip.get('code', ''))}</pre>")
    quiz = "".join(f"<li><b>{esc(q.get('q', ''))}</b><br>{esc(q.get('a', ''))}</li>" for q in getattr(lesson, "quiz", []) or [])
    warnings = items(getattr(lesson, "warnings", []))
    return (
        "<div style='font-family:system-ui,sans-serif;font-size:13px;line-height:1.4'>"
        f"<div style='font-size:16px;font-weight:700'>📺 {esc(getattr(lesson, 'title', 'Video lesson'))}</div><div>{link}</div>"
        f"<p style='white-space:pre-wrap'>{esc(getattr(lesson, 'summary', ''))}</p>"
        f"<b>Key takeaways</b><ul>{items(getattr(lesson, 'takeaways', []))}</ul>"
        + (f"<b>Pitfalls to avoid</b><ul>{items(getattr(lesson, 'pitfalls', []))}</ul>" if getattr(lesson, "pitfalls", None) else "")
        + ("<b>Code from the video</b>" + "".join(snippets) if snippets else "")
        + (f"<details><summary>Cheat sheet</summary><pre style='white-space:pre-wrap'>{esc(getattr(lesson, 'cheat_sheet', ''))}</pre></details>" if getattr(lesson, "cheat_sheet", "") else "")
        + (f"<details><summary>Self-quiz</summary><ol>{quiz}</ol></details>" if quiz else "")
        + f"<div style='opacity:.7;margin-top:6px'>stored {len(getattr(lesson, 'memory_ids', []) or [])} memories · {getattr(lesson, 'transcript_chars', 0)} transcript chars · {getattr(lesson, 'frames_analyzed', 0)} frames looked at</div>"
        + (f"<div style='color:#f5a524'>⚠️ Notes:<ul>{warnings}</ul></div>" if warnings else "")
        + "</div>"
    )


def show_video_lesson(lesson: Any) -> None:
    _display_html(video_lesson_html(lesson), lesson.report() if hasattr(lesson, "report") else str(lesson))


# --------------------------------------------------------------------------- thinking
def thought_html(thought: Any) -> str:
    conf = getattr(thought, "confidence", 0)
    conf_color = {-1: NEG_COLOR, 0: ZERO_COLOR, 1: POS_COLOR}.get(conf, ZERO_COLOR)
    cands = "".join(
        f"<li>{esc(c.get('approach', ''))} <b>({esc(c.get('score', ''))}/10)</b><br><span style='opacity:.7'>{esc(c.get('critique', ''))}</span></li>"
        for c in getattr(thought, "candidates", []) or []
    )
    steps = "".join(
        f"<div style='margin-top:6px'><b>{esc(s.get('stage', ''))}</b><div style='white-space:pre-wrap'>{esc(truncate(s.get('content', ''), 4000, 800))}</div></div>"
        for s in getattr(thought, "steps", []) or []
    )
    return (
        "<div style='font-family:system-ui,sans-serif;font-size:13px;line-height:1.4'>"
        f"<div style='font-size:16px;font-weight:700'>🧠 Deep thought (depth {getattr(thought, 'depth', '?')}, {esc(getattr(thought, 'strategy', ''))})</div>"
        f"<div>confidence: <b style='color:{conf_color}'>{_trit_symbol(conf)}</b></div>"
        + (f"<b>Approaches considered</b><ol>{cands}</ol>" if cands else "")
        + (f"<details><summary>Full thinking trace</summary>{steps}</details>" if steps else "")
        + f"<div style='margin-top:8px;font-weight:600'>Answer</div><div style='white-space:pre-wrap'>{esc(getattr(thought, 'answer', ''))}</div></div>"
    )


def show_thought(thought: Any) -> None:
    _display_html(thought_html(thought), thought.trace() if hasattr(thought, "trace") else getattr(thought, "answer", str(thought)))


# --------------------------------------------------------------------------- chat widget
def _bubble(who: str, text: str, mine: bool = False, error: bool = False) -> str:
    border = NEG_COLOR if error else ("#3e63dd" if mine else "#8884")
    align = "margin-left:auto" if mine else ""
    return (
        f"<div style='max-width:85%;{align};border:1px solid {border};border-radius:12px;padding:6px 10px;margin:6px 0;"
        f"font-family:system-ui,sans-serif;font-size:13px'><div style='font-weight:600;opacity:.75'>{esc(who)}</div>"
        f"<div style='white-space:pre-wrap'>{esc(text)}</div></div>"
    )


def _uploaded_images(upload: Any, folder: str) -> list[str]:
    """Save images from an ipywidgets FileUpload (v7 or v8 format) and return their paths."""
    value = getattr(upload, "value", None)
    if not value:
        return []
    entries = []
    if isinstance(value, dict):  # ipywidgets 7: {name: {"content": bytes, ...}}
        entries = [(name, info.get("content", b"")) for name, info in value.items()]
    else:  # ipywidgets 8: tuple of {"name", "content" (memoryview), ...}
        entries = [(item.get("name", "image.png"), item.get("content", b"")) for item in value]
    os.makedirs(folder, exist_ok=True)
    paths = []
    for name, content in entries:
        safe = "".join(ch for ch in os.path.basename(str(name)) if ch.isalnum() or ch in "._-") or "image.png"
        path = os.path.join(folder, f"{int(time.time())}-{safe}")
        with open(path, "wb") as fh:
            fh.write(bytes(content))
        paths.append(path)
    try:  # clear the widget for the next message
        upload.value = () if not isinstance(value, dict) else {}
    except Exception:
        pass
    return paths


def chat_widget(agent: Any):
    """An in-notebook chat box with modes: chat, code, think, watch a video, council debate, teach."""
    import ipywidgets as W
    from IPython.display import HTML, display

    name = agent.config.name
    log_area = W.Output(layout=W.Layout(border="1px solid #8884", padding="6px", max_height="560px", overflow_y="auto"))
    live = W.Output(layout=W.Layout(max_height="220px", overflow_y="auto"))
    feelings = W.HTML(emotions_mini_html(agent.emotions))
    mode = W.Dropdown(
        options=[
            ("💬 Chat", "chat"),
            ("👨‍💻 Code (describe a program)", "code"),
            ("🧠 Think deeply", "think"),
            ("📺 Watch a video (paste a URL or file path)", "watch"),
            ("⚔️ Council debate (paste code)", "debate"),
            ("📚 Teach me something", "teach"),
        ],
        value="chat",
        layout=W.Layout(width="320px"),
    )
    upload = W.FileUpload(accept="image/*", multiple=False, description="🖼️ Image")
    box = W.Textarea(placeholder=f"Talk to {name}...", layout=W.Layout(width="100%", height="80px"))
    send = W.Button(description="Send", button_style="primary", icon="paper-plane")

    def on_send(_: Any) -> None:
        text = box.value.strip()
        if not text:
            return
        box.value = ""
        images = _uploaded_images(upload, agent.config.path("workspace", "uploads"))
        with log_area:
            display(HTML(_bubble("you" + (f" (+{len(images)} image)" if images else ""), text, mine=True)))
        send.disabled = True
        try:
            with live:
                live.clear_output()
                if mode.value == "chat":
                    answer = agent.chat(text, images=images)
                elif mode.value == "code":
                    answer = agent.code(text)
                elif mode.value == "think":
                    answer = agent.think(text, depth=3)
                elif mode.value == "watch":
                    answer = agent.watch(text)
                elif mode.value == "debate":
                    answer = agent.debate(text)
                else:
                    agent.teach(text)
                    answer = "Got it - I'll remember that. 📚"
            live.clear_output()
            with log_area:
                if mode.value == "code":
                    display(HTML(code_result_html(answer)))
                elif mode.value == "think":
                    display(HTML(thought_html(answer)))
                elif mode.value == "watch":
                    display(HTML(video_lesson_html(answer)))
                elif mode.value == "debate":
                    display(HTML(verdict_html(answer)))
                else:
                    display(HTML(_bubble(name, str(answer))))
        except Exception as exc:  # show the problem instead of a stack trace wall
            with log_area:
                display(HTML(_bubble(name, f"Something went wrong: {type(exc).__name__}: {exc}", error=True)))
        finally:
            send.disabled = False
            feelings.value = emotions_mini_html(agent.emotions)

    send.on_click(on_send)
    ui = W.VBox([feelings, log_area, live, W.HBox([mode, upload]), box, send])
    display(ui)
    return ui


def launch_gradio(agent: Any, share: bool = False):
    """A Gradio chat page. ``share=True`` makes a PUBLIC link: anyone with it can make the AI run code. Be careful."""
    import gradio as gr

    if share:
        print("⚠️  share=True creates a public URL. Anyone who has it can talk to the AI and make it run code on this machine.")

    def respond(message: Any, history: Any) -> str:
        text = message.get("text", "") if isinstance(message, dict) else str(message)
        files = message.get("files", []) if isinstance(message, dict) else []
        return agent.chat(text, images=[f if isinstance(f, str) else f.get("path") for f in files] or None)

    demo = gr.ChatInterface(fn=respond, multimodal=True, title=f"{agent.config.name} - TritMind")
    demo.launch(share=share)
    return demo
