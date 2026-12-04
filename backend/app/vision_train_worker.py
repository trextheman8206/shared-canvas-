"""Teaches a small vision model to use the computer and Shared Canvas's tools, from screenshots. Runs in the training Python.

Each example is a conversation in the app's own format: the task, what's been done so far, the latest screenshot, and
the one action to take next (a `computer` call, or one of the app's tools). Only that answer is learned, not the
prompt. LoRA trains a thin extra layer on the language half while the vision half stays as it is, so it fits on a 6 GB
card; screenshots are shrunk to at most --max-side pixels. Prints one JSON line per update, like train_worker.py.
"""
import argparse
import json
import math
import random
import re
import time
from pathlib import Path


def learning(row: dict) -> str:
    """The example it just learned from, in a line a person can read: the task and the answer it's being taught."""
    task = str(row.get("task") or "")
    if task == "grounding":
        first = next((m for m in row["messages"] if m.get("role") == "user"), {})
        text = next((p.get("text", "") for p in first.get("content", []) if isinstance(p, dict) and p.get("type") == "text"), "")
        task = text.split("\n", 1)[0].removeprefix("Task: ")
    last = row["messages"][-1]
    calls = last.get("tool_calls") or []
    if calls:
        args = calls[0].get("function", {}).get("arguments", {})
        args = json.loads(args) if isinstance(args, str) else args
        action = args.get("action", "")
        if args.get("element") is not None:
            answer = f"{action} box {args['element']}"
        elif "x" in args:
            answer = f"{action} at {args.get('x')},{args.get('y')}"
        elif action == "type":
            answer = f"type \"{args.get('text', '')}\""
        elif action == "key":
            answer = f"press {args.get('keys', '')}"
        elif action == "scroll":
            answer = f"scroll {args.get('direction', 'down')}"
        else:
            answer = action
    else:
        answer = f"say: {str(last.get('content') or '')[:80]}"
    return f"{task[:110]} → {answer}"[:200]


def say(**fields):
    print(json.dumps(fields), flush=True)


def load_rows(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text("utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row.get("messages"), list) and row["messages"] and row["messages"][-1].get("role") == "assistant":
            rows.append(row)
    return rows


def shrink(image, max_side: int):
    scale = min(1.0, max_side / max(image.size))
    if scale < 1.0:
        image = image.resize((max(32, round(image.width * scale)), max(32, round(image.height * scale))))
    return image


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--steps", type=int, default=300)
    p.add_argument("--rate", type=float, default=1e-4)
    p.add_argument("--rank", type=int, default=16)
    p.add_argument("--accumulate", type=int, default=4)
    p.add_argument("--max-side", type=int, default=1024)
    p.add_argument("--max-length", type=int, default=2048)
    p.add_argument("--check-memory", action="store_true", help="a few steps on the longest examples, then stop")
    p.add_argument("--holdout", type=float, default=0.03, help="share of examples kept aside, never trained on, to measure validation loss")
    p.add_argument("--holdout-max", type=int, default=40)
    p.add_argument("--val-every", type=int, default=50, help="measure validation loss every this many steps (0 = never)")
    a = p.parse_args()

    import torch
    from peft import LoraConfig, get_peft_model
    from PIL import Image
    from transformers import AutoModelForImageTextToText, AutoProcessor

    device = "cuda" if torch.cuda.is_available() else "cpu"
    say(stage="loading", text=f"Loading {a.base} on {device}")
    processor = AutoProcessor.from_pretrained(a.base, trust_remote_code=False)
    model = AutoModelForImageTextToText.from_pretrained(a.base, trust_remote_code=False, use_safetensors=True,
                                                        dtype=torch.bfloat16 if device == "cuda" else torch.float32).to(device)
    model.config.use_cache = False
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.enable_input_require_grads()

    # Every linear layer in the language half (attention, the linear-attention layers and the MLP), never the vision half or the output head.
    targets = sorted({name for name, module in model.named_modules()
                      if isinstance(module, torch.nn.Linear) and "visual" not in name and "vision" not in name and not name.endswith("lm_head")})
    leaf_names = sorted({t.rsplit(".", 1)[-1] for t in targets})
    say(stage="loading", text=f"LoRA on {len(targets)} layers: {', '.join(leaf_names)}")
    pattern = r"^(?!.*(visual|vision|lm_head)).*\.(" + "|".join(map(re.escape, leaf_names)) + r")$"
    model = get_peft_model(model, LoraConfig(r=a.rank, lora_alpha=a.rank * 2, lora_dropout=0.05, target_modules=pattern, task_type="CAUSAL_LM"))
    for param in model.parameters():
        if param.requires_grad:
            param.data = param.data.float()
    trainable = sum(q.numel() for q in model.parameters() if q.requires_grad)
    say(stage="loading", text=f"Training {trainable / 1e6:.1f}M of {sum(q.numel() for q in model.parameters()) / 1e9:.2f}B weights")

    data_dir = Path(a.data).parent
    rows = load_rows(Path(a.data))
    if not rows:
        raise SystemExit("No usable examples: each needs messages ending with the assistant's answer.")

    def encode(row: dict):
        """Token ids, labels (the answer only) and pixels for one example."""
        images = []
        messages = []
        for message in row["messages"]:
            content = message.get("content")
            if isinstance(content, list):
                parts = []
                for part in content:
                    if part.get("type") == "image":
                        image = Image.open(data_dir / part["path"]).convert("RGB")
                        images.append(shrink(image, a.max_side))
                        parts.append({"type": "image"})
                    else:
                        parts.append(part)
                message = {**message, "content": parts}
            messages.append(message)
        tools = row.get("tools")
        prompt = processor.apply_chat_template(messages[:-1], tools=tools, add_generation_prompt=True, tokenize=False)
        full = processor.apply_chat_template(messages, tools=tools, tokenize=False)
        if not full.startswith(prompt):
            raise ValueError("chat template changed the prompt")
        batch = processor(text=[full], images=images or None, return_tensors="pt")
        prompt_len = processor(text=[prompt], images=images or None, return_tensors="pt")["input_ids"].shape[1]
        labels = batch["input_ids"].clone()
        labels[:, :prompt_len] = -100
        if batch["input_ids"].shape[1] > a.max_length:
            raise ValueError(f"too long ({batch['input_ids'].shape[1]} tokens)")
        batch["labels"] = labels
        return batch

    if a.check_memory:  # the biggest examples first: if these fit, everything does
        def size(row):
            return sum(len(json.dumps(m)) for m in row["messages"])
        rows = sorted(rows, key=size, reverse=True)[:6]
        a.steps = len(rows)

    # Validation: a few examples kept aside and never trained on. Their loss says whether it's learning the skill (it goes
    # down) or just memorising its training examples (training loss keeps falling while this one stops or rises).
    held: list[dict] = []
    if not a.check_memory and a.val_every > 0 and a.holdout > 0 and len(rows) >= 50:
        picked = list(range(len(rows)))
        random.Random(0).shuffle(picked)  # the same examples every time for the same data, so runs can be compared
        keep = set(picked[:min(a.holdout_max, max(1, round(len(rows) * a.holdout)))])
        held = [r for i, r in enumerate(rows) if i in keep]
        rows = [r for i, r in enumerate(rows) if i not in keep]

    def validation_loss() -> float | None:
        model.eval()
        total, count = 0.0, 0
        with torch.no_grad():
            for row in held:
                try:
                    batch = {k: v.to(device) for k, v in encode(row).items()}
                except (ValueError, OSError):
                    continue
                labels = batch.pop("labels")
                answer = int((labels[0] != -100).sum())
                with torch.autocast(device, dtype=torch.bfloat16, enabled=device == "cuda"):
                    logits = model(**batch, logits_to_keep=answer + 1).logits[:, :-1].float()
                value = torch.nn.functional.cross_entropy(logits.reshape(-1, logits.shape[-1]), labels[:, -answer:].reshape(-1)).item()
                if math.isfinite(value):
                    total, count = total + value, count + 1
                del batch, labels, logits
        model.train()
        if device == "cuda":
            torch.cuda.empty_cache()
        return round(total / count, 4) if count else None

    say(stage="training", text=f"{len(rows)} examples" + (f", {len(held)} kept aside to check it" if held else ""), total=a.steps,
        examples=len(rows), held_out=len(held))
    val = None
    optimiser = torch.optim.AdamW([q for q in model.parameters() if q.requires_grad], lr=a.rate, weight_decay=0.0)
    model.train()
    started, smooth, skipped, peak = time.time(), None, 0, 0.0
    order = list(range(len(rows)))
    random.shuffle(order)
    for step in range(1, a.steps + 1):
        for micro in range(a.accumulate):
            row = rows[order[((step - 1) * a.accumulate + micro) % len(order)]] if not a.check_memory else rows[step - 1]
            try:
                batch = {k: v.to(device) for k, v in encode(row).items()}
            except (ValueError, OSError) as e:
                skipped += 1
                continue
            labels = batch.pop("labels")
            answer = int((labels[0] != -100).sum())
            with torch.autocast(device, dtype=torch.bfloat16, enabled=device == "cuda"):
                # Scores for the answer only: every word in the vocabulary at every prompt position (screenshot and all)
                # would take more memory than the card has, and the prompt isn't learned anyway.
                logits = model(**batch, logits_to_keep=answer + 1).logits[:, :-1].float()
            targets = labels[:, -answer:]
            loss = torch.nn.functional.cross_entropy(logits.reshape(-1, logits.shape[-1]), targets.reshape(-1)) / a.accumulate
            if not math.isfinite(loss.item()):
                raise SystemExit("Training went wrong (the loss stopped being a number). Try a lower learning rate.")
            loss.backward()
            value = loss.item() * a.accumulate
            smooth = value if smooth is None else smooth * 0.95 + value * 0.05
            if a.check_memory:
                break
        warm = min(1.0, step / 20)  # a gentle start, then a slow fade
        for group in optimiser.param_groups:
            group["lr"] = a.rate * warm * (0.5 * (1 + math.cos(math.pi * step / a.steps)) * 0.9 + 0.1)
        torch.nn.utils.clip_grad_norm_([q for q in model.parameters() if q.requires_grad], 1.0)
        optimiser.step()
        optimiser.zero_grad(set_to_none=True)
        if device == "cuda":
            peak = max(peak, torch.cuda.max_memory_allocated() / 2**30)
        if held and (step == 1 or step % a.val_every == 0 or step == a.steps):
            val = validation_loss()
        if step == 1 or step % 5 == 0 or step == a.steps:
            extra = {"val_loss": val} if val is not None else {}
            say(stage="training", step=step, total=a.steps, loss=round(smooth or 0, 4), seconds=round(time.time() - started),
                peak_gb=round(peak, 2), skipped=skipped, learning=learning(row), **extra)

    if a.check_memory:
        say(stage="checked", peak_gb=round(peak, 2), seconds=round(time.time() - started), skipped=skipped)
        return
    say(stage="saving", text="Merging what it learned into the model")
    merged = model.merge_and_unload()
    merged.save_pretrained(a.out, safe_serialization=True)
    processor.save_pretrained(a.out)
    say(stage="saved", path=a.out, loss=round(smooth or 0, 4), peak_gb=round(peak, 2), **({"val_loss": val} if val is not None else {}))


if __name__ == "__main__":
    main()
