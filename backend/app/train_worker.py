"""Teaches a small model from a dataset. Runs in its own Python with the training libraries, not inside the app.

Uses LoRA: only a thin extra layer of the model is trained, so it fits on a small graphics card, then that layer is
merged in. Prints one JSON line per update. Only plain weight files are read (never a repository's own code).
"""
import argparse
import json
import math
import random
import time
from pathlib import Path


def say(**fields):
    print(json.dumps(fields), flush=True)


MAX_ROWS = 200_000  # training picks examples at random, so a few hundred thousand is plenty, and it keeps memory low


def to_chat(row: dict) -> list[dict] | None:
    """The shapes datasets usually come in, as a conversation."""
    if isinstance(row.get("messages"), list):
        chat = []
        for m in row["messages"]:
            if not isinstance(m, dict):
                continue
            kept = {"role": m.get("role", "user"), "content": str(m.get("content") or "")}
            if m.get("tool_calls"):  # tool calling: kept in the model's own tool-call format
                kept["tool_calls"] = [{"type": "function", "function": {"name": (c.get("function") or c).get("name"),
                                                                        "arguments": _args((c.get("function") or c).get("arguments"))}}
                                      for c in m["tool_calls"] if isinstance(c, dict)]
            if m.get("name"):
                kept["name"] = m["name"]
            chat.append(kept)
        return chat
    if isinstance(row.get("conversations"), list):
        names = {"human": "user", "gpt": "assistant", "system": "system", "user": "user", "assistant": "assistant"}
        return [{"role": names.get(m.get("from") or m.get("role"), "user"), "content": m.get("value") or m.get("content") or ""} for m in row["conversations"]]
    for ask, answer in (("instruction", "output"), ("instruction", "response"), ("question", "answer"), ("prompt", "response"), ("prompt", "completion"),
                        ("input", "output"), ("question", "response"), ("query", "response"), ("context", "response")):
        if row.get(ask) and row.get(answer):
            question = str(row[ask])
            if ask == "instruction" and row.get("input"):
                question += "\n\n" + str(row["input"])
            return [{"role": "user", "content": question}, {"role": "assistant", "content": str(row[answer])}]
    return None


def _args(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--steps", type=int, default=200)
    p.add_argument("--rate", type=float, default=2e-4)
    p.add_argument("--max-length", type=int, default=384)
    a = p.parse_args()

    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    device = "cuda" if torch.cuda.is_available() else "cpu"
    say(stage="loading", text=f"Loading {a.base} on {device}")
    tokenizer = AutoTokenizer.from_pretrained(a.base, trust_remote_code=False)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    model = AutoModelForCausalLM.from_pretrained(a.base, trust_remote_code=False, use_safetensors=True,
                                                 torch_dtype=torch.float16 if device == "cuda" else torch.float32).to(device)
    model.gradient_checkpointing_enable()
    model.enable_input_require_grads()
    base = model
    # The usual names for the parts that get trained. Other designs name them differently, and the library knows most of those.
    names = {n.rsplit(".", 1)[-1] for n, _ in model.named_modules()}
    usual = [n for n in ("q_proj", "k_proj", "v_proj", "o_proj") if n in names]
    model = get_peft_model(model, LoraConfig(r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM", target_modules=usual or None))
    for param in model.parameters():
        if param.requires_grad:
            param.data = param.data.float()

    # Some chat templates (SmolLM2's, for one) quietly drop tool calls, which would teach the model to answer with
    # nothing. For those, a call is written into the reply as <tool_call>{...}</tool_call>, the usual plain-text form.
    shows_calls = False
    if tokenizer.chat_template:
        try:
            probe = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {"name": "zz_probe_tool", "arguments": {}}}]}]
            shows_calls = "zz_probe_tool" in tokenizer.apply_chat_template(probe, tokenize=False)
        except Exception:
            shows_calls = False

    def as_text(chat):
        out = []
        for m in chat:
            m = dict(m)
            calls = m.pop("tool_calls", None)
            if calls:
                m["content"] = (m.get("content") or "") + "".join(f"<tool_call>\n{json.dumps(c['function'], ensure_ascii=False)}\n</tool_call>" for c in calls)
            if m["role"] == "tool":
                m = {"role": "user", "content": f"<tool_response>\n{m['content']}\n</tool_response>"}
            out.append(m)
        return out

    rows = []
    with Path(a.data).open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                row = json.loads(line)
                chat = to_chat(row)
            except (json.JSONDecodeError, AttributeError):
                continue
            if not chat:
                continue
            tools = row.get("tools") if isinstance(row.get("tools"), list) else None
            text = None
            has_calls = any(m.get("tool_calls") or m["role"] == "tool" for m in chat)
            if tokenizer.chat_template:
                try:
                    if has_calls and not shows_calls:
                        listing = "\n".join(json.dumps(t.get("function", t), ensure_ascii=False) for t in tools or [])
                        plain = as_text(chat)
                        if listing:  # the tools it may call, told to it the usual way
                            note = f"You can call these tools, one per <tool_call></tool_call> block, as JSON with name and arguments:\n<tools>\n{listing}\n</tools>"
                            plain = ([{**plain[0], "content": plain[0]["content"] + "\n\n" + note}] + plain[1:]) if plain[0]["role"] == "system" else [{"role": "system", "content": note}, *plain]
                        text = tokenizer.apply_chat_template(plain, tokenize=False)
                    else:
                        text = tokenizer.apply_chat_template(chat, tokenize=False, **({"tools": tools} if tools else {}))
                except Exception:
                    text = None  # a template that can't show tools: written out plainly below
            if text is None:
                text = "\n".join(f"{m['role']}: {m['content']}" + "".join(f"\n<tool_call>{json.dumps(c['function'], ensure_ascii=False)}</tool_call>" for c in m.get("tool_calls") or [])
                                 for m in chat) + tokenizer.eos_token
            rows.append(text)
            if len(rows) >= MAX_ROWS:
                break
    if not rows:
        raise SystemExit("No examples in that dataset have a question and answer the trainer can read.")
    say(stage="training", text=f"{len(rows)} examples", total=a.steps, examples=len(rows))

    optimiser = torch.optim.AdamW([q for q in model.parameters() if q.requires_grad], lr=a.rate)
    scaler = torch.amp.GradScaler(device, enabled=device == "cuda")
    model.train()
    started, smooth = time.time(), None
    for step in range(1, a.steps + 1):
        batch = tokenizer([random.choice(rows)], return_tensors="pt", truncation=True, max_length=a.max_length).to(device)
        with torch.amp.autocast(device, dtype=torch.float16, enabled=device == "cuda"):
            loss = model(**batch, labels=batch["input_ids"]).loss
        if not math.isfinite(loss.item()):
            raise SystemExit("Training went wrong (the loss stopped being a number). Try a lower learning rate.")
        scaler.scale(loss).backward()
        scaler.step(optimiser)
        scaler.update()
        optimiser.zero_grad()
        smooth = loss.item() if smooth is None else smooth * 0.95 + loss.item() * 0.05
        if step == 1 or step % 5 == 0 or step == a.steps:
            say(stage="training", step=step, total=a.steps, loss=round(smooth, 4), seconds=round(time.time() - started))

    say(stage="saving", text="Merging what it learned into the model")
    merged = model.merge_and_unload()
    merged.save_pretrained(a.out, safe_serialization=True)
    tokenizer.save_pretrained(a.out)
    say(stage="saved", path=a.out, loss=round(smooth, 4))
    del base


if __name__ == "__main__":
    main()
