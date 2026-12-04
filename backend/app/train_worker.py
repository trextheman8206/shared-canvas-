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


def to_chat(row: dict) -> list[dict] | None:
    """The shapes datasets usually come in, as a conversation."""
    if isinstance(row.get("messages"), list):
        return row["messages"]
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

    rows = []
    for line in Path(a.data).read_text("utf-8").splitlines():
        try:
            chat = to_chat(json.loads(line))
        except json.JSONDecodeError:
            continue
        if not chat:
            continue
        if tokenizer.chat_template:
            text = tokenizer.apply_chat_template(chat, tokenize=False)
        else:
            text = "\n".join(f"{m['role']}: {m['content']}" for m in chat) + tokenizer.eos_token
        rows.append(text)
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
