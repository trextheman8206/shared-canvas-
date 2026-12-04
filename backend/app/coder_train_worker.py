"""Teaches a model that's too big for the graphics card at full size (the 4B coder on a 6 GB card), one round at a time.

The model is loaded squeezed to 4 bits (QLoRA) and only a thin extra layer is trained. Each round starts from the layer
the round before left, so rounds build on each other. Only the answers are learned from, not the questions. Merging the
layer into the model is done file by file on the processor, so it never needs the whole model in memory at once.
Prints one JSON line per update. Only plain weight files are read (never a repository's own code).
"""
import argparse
import json
import math
import random
import re
import time
from pathlib import Path

# Attention layers only (full + linear attention); keep MLP frozen so base JS logic is preserved.
TARGETS = r"^.*language_model\.layers\.\d+\.(?:self_attn\.(?:q_proj|k_proj|v_proj|o_proj)|linear_attn\.(?:in_proj_qkv|in_proj_z|out_proj))$"


def say(**fields):
    print(json.dumps(fields), flush=True)


def to_chat(row: dict) -> list[dict] | None:
    if isinstance(row.get("messages"), list):
        chat = []
        for m in row["messages"]:
            kept = {"role": m.get("role", "user"), "content": str(m.get("content") or "")}
            if m.get("tool_calls"):  # the app's own tools, in the model's real tool-call format
                kept["tool_calls"] = m["tool_calls"]
            chat.append(kept)
        return chat
    for ask, answer in (("instruction", "output"), ("prompt", "response"), ("question", "answer"), ("prompt", "completion")):
        if row.get(ask) and row.get(answer):
            return [{"role": "user", "content": str(row[ask])}, {"role": "assistant", "content": str(row[answer])}]
    return None


def encode(tokenizer, chat: list[dict], max_length: int, tools: list | None = None):
    """Token ids, and labels that are -100 everywhere except the AI's own turns (what it should learn to write).
    With tools, every step it takes (each tool call) is learned, not just the last answer."""
    if not chat or chat[-1]["role"] != "assistant":
        return None
    text = tokenizer.apply_chat_template(chat, tokenize=False, **({"tools": tools} if tools else {}))
    enc = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
    ids, offsets = enc["input_ids"], enc["offset_mapping"]
    if len(ids) > max_length:
        return None  # cut-off code would teach it to stop halfway, so a too-long example is skipped, not shortened
    # Where each of the AI's turns sits in the text: after "<|im_start|>assistant\n", up to and including its end mark.
    marker, end_mark = "<|im_start|>assistant\n", "<|im_end|>"
    spans, at = [], 0
    while (start := text.find(marker, at)) != -1:
        start += len(marker)
        end = text.find(end_mark, start)
        end = len(text) if end == -1 else end + len(end_mark)
        spans.append((start, end))
        at = end
    if not spans:
        return None
    if not tools:
        spans = spans[-1:]  # a plain question and answer: learn the answer
    labels = [tok if any(s <= a < e for s, e in spans) else -100 for tok, (a, _b) in zip(ids, offsets)]
    if all(x == -100 for x in labels):
        return None
    return ids, labels


HOLD_OUT_EVERY = 50  # every 50th example of a lesson is never trained on: it's what the language check is measured on


def load(base: str, adapter: str | None, trainable: bool):
    """The model squeezed to 4 bits on the graphics card. The output layer stays as it is (bf16): the usual setup
    helper makes it 32-bit, which alone overflows a 6 GB card for this model's 248k-word vocabulary."""
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model
    from transformers import AutoModelForImageTextToText, AutoTokenizer, BitsAndBytesConfig

    tokenizer = AutoTokenizer.from_pretrained(base, trust_remote_code=False)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16,
                               bnb_4bit_use_double_quant=True, llm_int8_skip_modules=["lm_head"])
    model = AutoModelForImageTextToText.from_pretrained(base, trust_remote_code=False, use_safetensors=True,
                                                        quantization_config=quant, dtype=torch.bfloat16, device_map={"": 0})
    model.config.use_cache = False
    for p in model.parameters():
        p.requires_grad_(False)
    if trainable:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        model.enable_input_require_grads()
    if adapter:
        model = PeftModel.from_pretrained(model, adapter, is_trainable=trainable)
    elif trainable:
        model = get_peft_model(model, LoraConfig(r=16, lora_alpha=32, lora_dropout=0.05, target_modules=TARGETS, task_type="CAUSAL_LM"))
    return tokenizer, model


def answer_loss(model, ids, labels):
    """The loss on the answer only. The vocabulary is scored just where the answer is, a slice at a time, so a long
    answer never needs its full table of scores in memory."""
    import torch
    import torch.nn.functional as F
    from torch.utils.checkpoint import checkpoint
    inner = model.get_base_model() if hasattr(model, "get_base_model") else model
    x = torch.tensor([ids], device="cuda")
    y = torch.tensor(labels[1:], device="cuda")
    with torch.autocast("cuda", dtype=torch.bfloat16):
        hidden = inner.model(input_ids=x, use_cache=False).last_hidden_state[0, :-1]
    keep = (y != -100).nonzero().squeeze(-1)
    hidden, target = hidden[keep], y[keep]

    def piece(h, t):
        return F.cross_entropy(inner.lm_head(h).float(), t, reduction="sum")
    total = sum(checkpoint(piece, hidden[i:i + 128], target[i:i + 128], use_reentrant=False) for i in range(0, len(target), 128))
    return total / max(1, len(target))


def read_rows(tokenizer, path: str, max_length: int, held_out: bool | None) -> tuple[list, int]:
    """The examples that fit; with held_out=True, only every 50th; False, the rest; None, all rows."""
    rows, skipped = [], 0
    for number, line in enumerate(Path(path).read_text("utf-8").splitlines()):
        if held_out is not None and (number % HOLD_OUT_EVERY == 0) != held_out:
            continue
        try:
            row = json.loads(line)
            chat = to_chat(row)
            got = encode(tokenizer, chat, max_length, row.get("tools")) if chat else None
        except (json.JSONDecodeError, TypeError, ValueError, KeyError):
            got = None
        if got:
            rows.append(got)
        else:
            skipped += 1
    return rows, skipped


def evaluate(a) -> None:
    """The language check: the loss on each lesson's kept-back examples, for one model (lower is better)."""
    import torch
    say(stage="loading", text="Loading the model to check it")
    tokenizer, model = load(a.base, a.adapter_in, False)
    model.eval()
    for data in a.data.split(","):
        rows, _ = read_rows(tokenizer, data, a.max_length, None if a.eval_all else True)
        with torch.no_grad():
            losses = [answer_loss(model, ids, labels).item() for ids, labels in rows[:a.limit or 30]]
        say(stage="checked", dataset=Path(data).stem, loss=round(sum(losses) / max(1, len(losses)), 4), examples=len(losses))


def train(a) -> None:
    import gc
    import torch
    say(stage="loading", text="Loading the coder squeezed to 4 bits")
    tokenizer, model = load(a.base, a.adapter_in, True)
    rows, skipped = read_rows(tokenizer, a.data, a.max_length, False)
    if not rows:
        raise SystemExit("No examples in that dataset fit.")
    random.seed(a.seed)
    random.shuffle(rows)
    if a.limit:
        rows = rows[:a.limit]
    total = len(rows) * a.epochs
    say(stage="training", text=f"{len(rows)} examples ({skipped} too long or unreadable, left out)", total=total, examples=len(rows))

    params = [p for p in model.parameters() if p.requires_grad]
    optimiser = torch.optim.AdamW(params, lr=a.rate, weight_decay=a.weight_decay)
    updates = math.ceil(total / a.accumulate)
    warm = max(1, updates // 20)

    def rate_at(update: int) -> float:  # a short warm-up, then easing down
        return a.rate * (update / warm if update < warm else 0.5 * (1 + math.cos(math.pi * (update - warm) / max(1, updates - warm))))

    model.train()
    started, smooth, peak, update, oom_skips = time.time(), None, 0.0, 0, 0
    torch.cuda.reset_peak_memory_stats()
    order = [r for _ in range(a.epochs) for r in rows]
    for step, (ids, labels) in enumerate(order, 1):
        if len(ids) >= 1200:
            torch.cuda.empty_cache()
        loss = None
        try:
            loss = answer_loss(model, ids, labels)
            loss_val = float(loss.item())
            if not math.isfinite(loss_val):
                raise SystemExit("Training went wrong (the loss stopped being a number). Try a lower learning rate.")
            (loss / a.accumulate).backward()
            del loss
            loss = None
        except RuntimeError as exc:
            is_oom = isinstance(exc, torch.cuda.OutOfMemoryError) or "out of memory" in str(exc).lower()
            if not is_oom:
                raise
            loss = None
            optimiser.zero_grad(set_to_none=True)
            gc.collect()
            torch.cuda.empty_cache()
            oom_skips += 1
            say(stage="skip_oom", step=step, tokens=len(ids), oom_skips=oom_skips)
            if oom_skips > 20:
                raise SystemExit("The graphics card ran out of memory. Close other apps, or pick a smaller model.")
            continue
        if step % a.accumulate == 0 or step == total:
            update += 1
            for group in optimiser.param_groups:
                group["lr"] = rate_at(update)
            torch.nn.utils.clip_grad_norm_(params, 1.0)
            optimiser.step()
            optimiser.zero_grad(set_to_none=True)
            torch.cuda.empty_cache()
        smooth = loss_val if smooth is None else smooth * 0.98 + loss_val * 0.02
        peak = max(peak, torch.cuda.max_memory_allocated() / 1e9)
        if step <= 5 or step % 10 == 0 or step == total:
            say(stage="training", step=step, total=total, loss=round(smooth, 4), seconds=round(time.time() - started), peak_gb=round(peak, 2))
        if a.check and step >= a.check:
            say(stage="checked", peak_gb=round(peak, 2), oom_skips=oom_skips, seconds_per_example=round((time.time() - started) / step, 2))
            return
    model.save_pretrained(a.adapter_out)
    spe = round((time.time() - started) / max(1, len(order)), 3)
    say(stage="saved", path=a.adapter_out, loss=round(smooth, 4), peak_gb=round(peak, 2), seconds_per_example=spe)


def merge(a) -> None:
    """The base's weight files with the trained layer added in, one file at a time."""
    import gc
    import shutil
    import torch
    from safetensors import safe_open
    from safetensors.torch import save_file

    base, out = Path(a.base), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    # Several adapters (one per lesson) are each added in: every lesson's change lands on the same original weights,
    # so no lesson trains over another's.
    lora: dict[str, list[tuple]] = {}
    for adapter in a.adapter_in.split(","):
        config = json.loads((Path(adapter) / "adapter_config.json").read_text("utf-8"))
        scale = config["lora_alpha"] / config["r"]
        pairs: dict[str, dict] = {}
        with safe_open(str(Path(adapter) / "adapter_model.safetensors"), "pt") as f:
            for key in f.keys():
                m = re.match(r"base_model\.model\.(.+)\.lora_([AB])\.weight$", key)
                if m:
                    pairs.setdefault(m.group(1) + ".weight", {})[m.group(2)] = f.get_tensor(key).float()
        for key, pair in pairs.items():
            lora.setdefault(key, []).append((pair["A"], pair["B"], scale))
    done = 0
    for shard in sorted(base.glob("*.safetensors")):
        tensors = {}
        with safe_open(str(shard), "pt") as f:
            meta = f.metadata()
            for key in f.keys():
                t = f.get_tensor(key)
                if key in lora:
                    t = (t.float() + sum(s * (b @ a_) for a_, b, s in lora[key])).to(t.dtype)
                    done += 1
                tensors[key] = t
            save_file(tensors, str(out / shard.name), metadata=meta or {"format": "pt"})
            del tensors
        gc.collect()
        say(stage="saving", text=f"Merged {shard.name}")
    for extra in base.iterdir():
        if extra.is_file() and extra.suffix != ".safetensors":
            shutil.copy2(extra, out / extra.name)
    if done != len(lora):
        raise SystemExit(f"Only {done} of {len(lora)} trained layers matched the model's weights.")
    say(stage="saved", path=str(out), merged=done)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--data")
    p.add_argument("--adapter-in")
    p.add_argument("--adapter-out")
    p.add_argument("--out", help="with --merge: where the merged model goes")
    p.add_argument("--merge", action="store_true", help="add the adapters in --adapter-in (comma-separated) into --base")
    p.add_argument("--evaluate", action="store_true", help="the loss on each --data's kept-back examples (comma-separated)")
    p.add_argument("--eval-all", action="store_true", help="with --evaluate: score every row in --data instead of every 50th")
    p.add_argument("--rate", type=float, default=1e-4)
    p.add_argument("--weight-decay", type=float, default=0.01)
    p.add_argument("--rank", type=int, default=16)
    p.add_argument("--epochs", type=int, default=1)
    p.add_argument("--accumulate", type=int, default=8)
    p.add_argument("--max-length", type=int, default=2048)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--check", type=int, default=0, help="stop after this many examples and report memory and speed")
    a = p.parse_args()
    merge(a) if a.merge else evaluate(a) if a.evaluate else train(a)


if __name__ == "__main__":
    main()
