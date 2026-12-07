"""The AI's own dataset tool: with it, a model running in the app (local or not) can make training datasets.

It can list the datasets here, look inside one, make a new one, write examples into it (questions and answers, or whole
conversations with tool calls), take a row out, and find and download datasets from Hugging Face. The host only: these
are the laptop's datasets. Downloads happen in the background and show in Models and training → Datasets.
"""
from __future__ import annotations

import asyncio
import re

trainer = None  # set by main.py: the app's Trainer

WORDS = re.compile(r"\bdata ?sets?\b|training (?:data|examples|rows)|\bexamples? (?:to|for) (?:train|teach)|\bfine.?tun|\btrain (?:an? |the |my )?(?:ai|model)", re.I)

TOOL = {
    "name": "datasets",
    "description": ("Make and fill training datasets on this computer (Models and training → Datasets), and find or download others. "
                    "Actions: list; look (name); make (name, purpose); add (name, rows): rows are [{\"ask\": ..., \"answer\": ...}], or whole "
                    "conversations [{\"messages\": [...], \"tools\": [...]}] for teaching tool calling, up to 50 per call; remove_row (name, index); "
                    "find (query): searches Hugging Face; download (id, rows: how many from the start, 0 for all of it). "
                    "Write varied, correct, self-contained examples: a model learns exactly what it's shown, mistakes too."),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "look", "make", "add", "remove_row", "find", "download"]},
        "name": {"type": "string", "description": "The dataset's name (list shows them)"},
        "purpose": {"type": "string", "description": "make: what it's for, in a few words"},
        "rows": {"type": "array", "items": {"type": "object"}, "description": "add: the examples"},
        "index": {"type": "integer", "description": "remove_row: the row's number, from look"},
        "query": {"type": "string", "description": "find: words to search for"},
        "id": {"type": "string", "description": "download: a Hugging Face dataset id like Salesforce/wikitext"},
        "count": {"type": "integer", "description": "download: rows from the start, or 0 for the whole dataset"}},
        "required": ["action"]},
}


async def run(args: dict) -> dict:
    if trainer is None:
        return {"ok": False, "error": "Datasets aren't available here."}
    action = str(args.get("action") or "")
    name = str(args.get("name") or "").strip()
    try:
        if action == "list":
            found = await asyncio.to_thread(trainer.local_datasets)
            return {"ok": True, "datasets": [{"name": d["name"], "rows": d["rows"], "kinds": d["kinds"], "yours": d["mine"], "for": d.get("for", "")} for d in found],
                    **({"downloading": trainer.dataset_note} if trainer.dataset_note else {})}
        if action == "look":
            path = _path(name)
            rows = await asyncio.to_thread(_peek, path)
            return {"ok": True, "name": path.stem, "first_rows": rows}
        if action == "make":
            made = trainer.make_dataset(name, str(args.get("purpose") or ""), "text")
            return {"ok": True, "made": made["name"], "next": "Add examples with action add."}
        if action == "add":
            rows = args.get("rows")
            if not isinstance(rows, list) or not rows:
                return {"ok": False, "error": "Give rows: a list of {ask, answer}, or of {messages, tools}."}
            rows = rows[:50]
            chats = [r for r in rows if isinstance(r, dict) and isinstance(r.get("messages"), list)]
            pairs = [r for r in rows if isinstance(r, dict) and r.get("ask") and r.get("answer")]
            total, skipped = None, len(rows) - len(chats) - len(pairs)
            for r in pairs:
                total = trainer.add_text_row(_path(name).name, str(r["ask"]), str(r["answer"]))
            if chats:
                total = trainer.add_chat_rows(_path(name).name, chats)
            if total is None:
                return {"ok": False, "error": "No usable rows: each needs ask and answer, or messages."}
            return {"ok": True, "added": len(rows) - skipped, "skipped": skipped, "rows_now": total}
        if action == "remove_row":
            trainer.remove_row(_path(name).name, int(args.get("index")))
            return {"ok": True}
        if action == "find":
            found = await trainer.search(str(args.get("query") or ""), 10)
            return {"ok": True, "found": [{"id": d["id"], "downloads": d["downloads"], "about": d["about"][:160], "tags": d["tags"]} for d in found]}
        if action == "download":
            ident = str(args.get("id") or "").strip()
            preview = await trainer.preview(ident)
            count = int(args.get("count") if args.get("count") is not None else 1000)
            trainer.start_dataset(ident, preview["config"], preview["split"], max(0, count))
            return {"ok": True, "started": f"Downloading {ident} ({preview['config']}, {preview['split']}): {'all of it' if count <= 0 else f'the first {count:,} rows'}. "
                                           "It shows in Models and training → Datasets when it's done.", "columns": preview["columns"]}
        return {"ok": False, "error": f"Unknown action {action!r}."}
    except Exception as e:  # the trainer says what's wrong in words meant for people
        return {"ok": False, "error": str(e)[:300]}


def _path(name: str):
    from pathlib import Path
    clean = Path(name).name
    clean = clean if clean.endswith(".jsonl") else f"{clean}.jsonl"
    path = trainer.root / "datasets" / clean
    if not path.exists():
        raise FileNotFoundError(f"There's no dataset called {name!r}. Use action list to see them.")
    return path


def _peek(path, limit: int = 12) -> list:
    import json
    rows = []
    with path.open(encoding="utf-8", errors="replace") as lines:
        for n, line in enumerate(lines):
            if n >= limit:
                break
            try:
                rows.append({"index": n, "row": json.dumps(json.loads(line), ensure_ascii=False)[:600]})
            except ValueError:
                continue
    return rows
