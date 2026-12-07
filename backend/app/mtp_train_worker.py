"""Teaches SC-Coder's built-in guesser (its MTP layer) to guess the way SC-Coder itself writes code.

Qwen3.5 ships one extra layer that guesses the token after next, which llama.cpp uses to draft ahead
(--spec-type draft-mtp, about twice as fast on code). Fine-tuning moves the model but leaves that layer as it was, so
its guesses slowly drift from what the model would write. This retrains only that layer (self-distillation): the
fine-tuned model reads its own training examples, and the layer learns to match the model's own next choices.

EXPERIMENTAL, NOT FOR USE YET. Measured 2026-12-06 on SC-Coder v013 (15 code prompts it never trained on, llama.cpp
draft-mtp, RTX 3050 free): as shipped 62.9 tok/s with 83.1% of guesses kept; the same layer rebuilt by this tool 58.9
and 83.1% (so the rebuild is faithful); after training 53.3 and 71.3%, worse, although the first-guess agreement below
rose from 82.6% to 87.6%. llama.cpp drafts 3-4 tokens in a chain, feeding the layer its own output for every guess
after the first, and that first version trained only the first. It now trains the whole chain (--steps 3), with an
attention mask that gives each guess exactly what it sees while drafting, and keeps the best round by simulated
drafting; --calibrate checks that simulation against llama.cpp first. Still: don't merge its output
(coder_train_worker --mtp-weights) unless real llama.cpp speed improved.

Run with the training environment's Python. Steps, each printing one JSON line per update:
  --collect   the fine-tuned model (4-bit, with its adapter) reads examples; saves its hidden states and top guesses
  --calibrate the original guesser through the drafting simulation, both ways of feeding it its own output
  --train     trains the guesser's whole draft chain on those, reports simulated drafting before/after, saves the weights
  --export    a small Hugging Face folder holding just the guesser and the shared word table, for the GGUF converter
  --splice    copies a GGUF, swapping in another GGUF's guesser tensors (the rest of the file stays byte for byte)
"""
from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # coder_train_worker, next to this file

TOP_K = 20  # how many of the model's top guesses are kept per position


def say(**fields):
    print(json.dumps(fields), flush=True)


def _shards(folder: Path, split: str) -> list[Path]:
    return sorted(folder.glob(f"{split}-*.pt"))


# -- collect -------------------------------------------------------------------------------------------------------
def collect(a) -> None:
    import torch
    from coder_train_worker import encode, load, to_chat

    out = Path(a.cache)
    out.mkdir(parents=True, exist_ok=True)
    say(stage="loading", text="Loading the coder squeezed to 4 bits")
    tokenizer, model = load(a.base, a.adapter_in, False)
    model.eval()
    inner = model.get_base_model() if hasattr(model, "get_base_model") else model
    rows = []
    for path in a.data.split(","):
        for line in Path(path).read_text("utf-8").splitlines():
            try:
                row = json.loads(line)
                chat = to_chat(row)
                got = encode(tokenizer, chat, a.max_length) if chat and row.get("category") != "tools" else None
            except (json.JSONDecodeError, TypeError, ValueError, KeyError):
                got = None
            if got and len(got[0]) >= 64:
                rows.append(got)
    random.Random(a.seed).shuffle(rows)
    rows = rows[: a.limit or len(rows)]
    say(stage="collecting", examples=len(rows))
    buckets: dict[str, list] = {"train": [], "eval": []}
    counts = {"train": 0, "eval": 0}

    def flush(split: str) -> None:
        if buckets[split]:
            torch.save(buckets[split], out / f"{split}-{counts[split]:04d}.pt")
            counts[split] += 1
            buckets[split] = []

    started = time.time()
    for i, (ids, labels) in enumerate(rows):
        x = torch.tensor([ids], device="cuda")
        with torch.no_grad(), torch.autocast("cuda", dtype=torch.bfloat16):
            hidden = inner.model(input_ids=x, use_cache=False).last_hidden_state[0]
            top_ids, top_lp = [], []
            for s in range(0, hidden.shape[0], 256):
                lp = torch.log_softmax(inner.lm_head(hidden[s:s + 256]).float(), -1)
                v, idx = lp.topk(TOP_K, -1)
                top_ids.append(idx.int().cpu())
                top_lp.append(v.half().cpu())
        split = "eval" if i % a.hold_out_every == 0 else "train"
        buckets[split].append({"ids": torch.tensor(ids, dtype=torch.int32), "answer": torch.tensor([y != -100 for y in labels]),
                               "hidden": hidden.to(torch.bfloat16).cpu(), "top_ids": torch.cat(top_ids), "top_lp": torch.cat(top_lp)})
        if len(buckets[split]) >= 16:
            flush(split)
        if (i + 1) % 10 == 0 or i + 1 == len(rows):
            say(stage="collecting", step=i + 1, total=len(rows), seconds=round(time.time() - started))
    flush("train")
    flush("eval")
    say(stage="collected", train_shards=counts["train"], eval_shards=counts["eval"])


# -- the guesser ---------------------------------------------------------------------------------------------------
def build_guesser(base: str):
    """Qwen3.5's MTP block from transformers' own Qwen3.5 classes (its attention, norms and position encoding),
    laid out like the checkpoint's mtp.* weights: norm the next token's embedding and the model's last hidden state,
    join them [embedding, hidden], project back to the model width, one full-attention layer, a final norm. The
    model's own word table (tied input/output) turns that into guesses."""
    import torch
    from safetensors import safe_open
    from torch import nn
    from transformers import AutoConfig
    from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5DecoderLayer, Qwen3_5RMSNorm, Qwen3_5TextRotaryEmbedding

    text = AutoConfig.from_pretrained(base).text_config
    text._attn_implementation = "sdpa"
    full = text.layer_types.index("full_attention")
    size, eps = text.hidden_size, text.rms_norm_eps

    class Guesser(nn.Module):
        def __init__(self):
            super().__init__()
            self.pre_fc_norm_embedding = Qwen3_5RMSNorm(size, eps=eps)
            self.pre_fc_norm_hidden = Qwen3_5RMSNorm(size, eps=eps)
            self.fc = nn.Linear(2 * size, size, bias=False)
            self.layers = nn.ModuleList([Qwen3_5DecoderLayer(text, full)])
            self.norm = Qwen3_5RMSNorm(size, eps=eps)

        def forward(self, hidden, next_embeds, position_embeddings, mask):
            x = self.fc(torch.cat([self.pre_fc_norm_embedding(next_embeds), self.pre_fc_norm_hidden(hidden)], -1))
            x = self.layers[0](x, position_embeddings=position_embeddings, attention_mask=mask)
            return self.norm(x)

    weights, embed = {}, None
    index = Path(base) / "model.safetensors.index.json"
    files = sorted(set(json.loads(index.read_text("utf-8"))["weight_map"].values())) if index.exists() else [p.name for p in Path(base).glob("*.safetensors")]
    for name in files:
        with safe_open(str(Path(base) / name), "pt") as f:
            for key in f.keys():
                if key.startswith("mtp."):
                    weights[key[4:]] = f.get_tensor(key)
                elif key == "model.language_model.embed_tokens.weight":
                    embed = f.get_tensor(key)
    if not weights or embed is None:
        raise SystemExit("This model has no MTP layer (or no word table) to train.")
    guesser = Guesser()
    guesser.load_state_dict(weights, strict=True)
    return guesser, embed, Qwen3_5TextRotaryEmbedding(text)


def _crop(ex: dict, window: int) -> dict:
    """The last `window` positions (where the answer ends). The chain's attention costs grow with the square of the
    length, times the chain length squared, so long examples are trimmed; the guesser's inputs stay exact."""
    n = ex["ids"].shape[0]
    if not window or n <= window:
        return ex
    return {k: v[n - window:] for k, v in ex.items()}


def _chain_mask(steps: int, n: int, device):
    """What each guess may look at, as during real drafting. Guess a at position t (fed the token at t+1) sees the
    first-step states up to where its chain started (t-a+1) and its own chain's earlier guesses (step b at t-(a-b)),
    nothing else: no future, and no other chain's guesses."""
    import torch
    t = torch.arange(n, device=device)
    allow = torch.zeros(steps * n, steps * n, dtype=torch.bool, device=device)
    for a in range(1, steps + 1):
        rows = slice((a - 1) * n, a * n)
        allow[rows, :n] = t[None, :] <= (t[:, None] - (a - 1))
        for b in range(2, a + 1):
            allow[rows, (b - 1) * n:b * n] = t[None, :] == (t[:, None] - (a - b))
    return torch.zeros(allow.shape, dtype=torch.bfloat16, device=device).masked_fill(~allow, float("-inf"))[None, None]


def _chain(guesser, rot, embed, ex, steps: int, feed: str) -> list:
    """The guesser's output for each step of a draft chain, at every position, the way llama.cpp drafts: step 1 is
    fed SC-Coder's own hidden state; step a>1 is fed the guesser's step a-1 output from the position before
    (`feed`: its final, normed output or the state before that norm)."""
    import torch
    import torch.nn.functional as F
    ids = ex["ids"].long().cuda()
    hidden = ex["hidden"].cuda()[:-1]
    toks = F.embedding(ids[1:], embed)
    n = toks.shape[0]
    pos = torch.arange(1, n + 1, device="cuda")
    xs, outs = [], []
    with torch.autocast("cuda", dtype=torch.bfloat16):
        for a in range(1, steps + 1):
            if a == 1:
                h_in = hidden
            else:
                prev = outs[-1][0] if feed == "normed" else outs[-1][1]
                h_in = torch.cat([hidden[:1], prev[:-1]], 0)  # position 0 has no earlier guess: never looked at
            xs.append(guesser.fc(torch.cat([guesser.pre_fc_norm_embedding(toks), guesser.pre_fc_norm_hidden(h_in)], -1)))
            packed = torch.cat(xs, 0)[None]
            y = guesser.layers[0](packed, position_embeddings=rot(packed, pos.repeat(a)[None]),
                                  attention_mask=_chain_mask(a, n, "cuda"))[0, -n:]
            outs.append((guesser.norm(y), y))
    return [o[0] for o in outs]


def _picks(out, embed):
    import torch
    return torch.cat([(out[s:s + 256].to(embed.dtype) @ embed.T).argmax(-1) for s in range(0, out.shape[0], 256)])


def chain_acceptance(guesser, rot, embed, shards: list[Path], steps: int, feed: str, window: int) -> dict:
    """Simulated drafting on held-out examples: from every answer position a chain of `steps` guesses is kept up to
    its first miss against SC-Coder's own pick (greedy, as llama.cpp checks). 'kept' is the share of drafted guesses
    kept, the number llama.cpp reports; 'step' is how often step a is right when the steps before it were."""
    import torch
    kept = drafted = 0
    reach = [0] * (steps + 1)
    guesser.eval()
    with torch.no_grad():
        for shard in shards:
            for ex in torch.load(shard, weights_only=True):
                ex = _crop(ex, window)
                outs = _chain(guesser, rot, embed, ex, steps, feed)
                n = outs[0].shape[0]
                top1, ans = ex["top_ids"][:, 0].cuda().long(), ex["answer"].cuda()
                corr = [_picks(o, embed) == top1[1:] for o in outs]  # step a at t guesses what SC-Coder picks at t+1
                roots = n - steps
                if roots <= 0:
                    continue
                r = torch.arange(roots, device="cuda")
                inside = torch.stack([ans[r + a + 1] for a in range(1, steps + 1)]).all(0)
                chain = torch.stack([corr[a - 1][r + a - 1] for a in range(1, steps + 1)])[:, inside].int().cumprod(0)
                kept += int(chain.sum())
                drafted += steps * int(inside.sum())
                reach[0] += int(inside.sum())
                for a in range(steps):
                    reach[a + 1] += int(chain[a].sum())
    return {"kept": round(kept / max(1, drafted), 4),
            "step": [round(reach[a + 1] / max(1, reach[a]), 4) for a in range(steps)]}


def calibrate(a) -> None:
    """The original guesser through the simulation, both ways of feeding it its own output: the faithful one should
    land near what llama.cpp measured (83% kept for v013), and that's the one to train with."""
    import torch
    guesser, embed, rot = build_guesser(a.base)
    guesser, rot = guesser.cuda().float(), rot.cuda()
    embed = embed.cuda().to(torch.bfloat16)
    shards = _shards(Path(a.cache), "eval")
    for feed in ("normed", "prenorm"):
        say(stage="calibrated", feed=feed, **chain_acceptance(guesser, rot, embed, shards, a.steps, feed, a.window))


def train(a) -> None:
    import torch
    from safetensors.torch import save_file
    from torch.utils.checkpoint import checkpoint

    cache = Path(a.cache)
    train_shards, eval_shards = _shards(cache, "train"), _shards(cache, "eval")
    if not train_shards or not eval_shards:
        raise SystemExit("Nothing collected: run --collect first.")
    say(stage="loading", text="Loading the guesser layer")
    guesser, embed, rot = build_guesser(a.base)
    guesser, rot = guesser.cuda().float(), rot.cuda()
    embed = embed.cuda().to(torch.bfloat16).requires_grad_(False)
    before = chain_acceptance(guesser, rot, embed, eval_shards, a.steps, a.feed, a.window)
    say(stage="checked", when="before", **before)
    if before["kept"] < 0.2:
        raise SystemExit(f"The rebuilt guesser keeps only {before['kept']:.0%} of its guesses in simulation: it doesn't "
                         "match this model's layout, so training it would be meaningless.")
    examples = [ex for s in train_shards for ex in torch.load(s, weights_only=True)]
    params = [p for p in guesser.parameters() if p.requires_grad]
    optimiser = torch.optim.AdamW(params, lr=a.rate, weight_decay=0.0)
    updates = math.ceil(len(examples) * a.epochs / a.accumulate)
    warm = max(1, updates // 20)

    def rate_at(u: int) -> float:
        return a.rate * (u / warm if u < warm else 0.5 * (1 + math.cos(math.pi * (u - warm) / max(1, updates - warm))))

    def piece(h, ids, lp):
        logp = torch.log_softmax((h.to(embed.dtype) @ embed.T).float(), -1)  # never a float copy of the 1.3 GB table
        teacher = torch.softmax(lp, -1)  # SC-Coder's own top guesses, as a distribution
        return -(teacher * logp.gather(-1, ids)).sum()

    best, best_state, update, step, smooth = before["kept"], None, 0, 0, None
    started = time.time()
    for epoch in range(a.epochs):
        random.Random(a.seed + epoch).shuffle(examples)
        guesser.train()
        for ex in examples:
            ex = _crop(ex, a.window)
            answer_t = torch.nonzero(ex["answer"][2:]).squeeze(-1)
            if not len(answer_t):
                continue
            outs = _chain(guesser, rot, embed, ex, a.steps, a.feed)
            total, count = 0.0, 0
            for k, out in enumerate(outs):  # every step of the chain counts, as every drafted token does
                t = answer_t[answer_t >= k]
                tids, tlp, h = ex["top_ids"][t + 1].long().cuda(), ex["top_lp"][t + 1].float().cuda(), out[t.cuda()]
                total = total + sum(checkpoint(piece, h[s:s + 256], tids[s:s + 256], tlp[s:s + 256], use_reentrant=False)
                                    for s in range(0, len(t), 256))
                count += len(t)
            loss = total / max(1, count)
            (loss / a.accumulate).backward()
            step += 1
            smooth = float(loss) if smooth is None else smooth * 0.98 + float(loss) * 0.02
            if step % a.accumulate == 0:
                update += 1
                for g in optimiser.param_groups:
                    g["lr"] = rate_at(update)
                torch.nn.utils.clip_grad_norm_(params, 1.0)
                optimiser.step()
                optimiser.zero_grad(set_to_none=True)
            if step % 25 == 0:
                say(stage="training", epoch=epoch + 1, step=step, total=len(examples) * a.epochs, loss=round(smooth, 4),
                    seconds=round(time.time() - started), peak_gb=round(torch.cuda.max_memory_allocated() / 1e9, 2))
        now = chain_acceptance(guesser, rot, embed, eval_shards, a.steps, a.feed, a.window)
        say(stage="checked", when=f"epoch {epoch + 1}", **now)
        if now["kept"] > best:
            best, best_state = now["kept"], {f"mtp.{k}": v.detach().to(torch.bfloat16).cpu().contiguous() for k, v in guesser.state_dict().items()}
    if best_state is None:
        say(stage="done", improved=False, before=before["kept"], after=best, text="No epoch beat the original layer; nothing saved.")
        return
    save_file(best_state, a.out, metadata={"format": "pt"})
    say(stage="saved", path=a.out, before=before["kept"], after=best, improved=True,
        warning="simulated: check real llama.cpp speed before using it (see the top of this file)")


# -- export / splice -----------------------------------------------------------------------------------------------
def export(a) -> None:
    """A folder the GGUF converter can read with --mtp: the config and tokenizer, the trained guesser, and the shared
    word table (the converter keeps only those for an MTP-only file)."""
    from safetensors import safe_open
    from safetensors.torch import load_file, save_file

    base, out = Path(a.base), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in base.iterdir():
        if f.is_file() and f.suffix != ".safetensors" and f.name != "model.safetensors.index.json":
            shutil.copy2(f, out / f.name)
    index = json.loads((base / "model.safetensors.index.json").read_text("utf-8"))["weight_map"]
    # "original" exports the guesser the model shipped with: the fair control for a before/after comparison.
    keys = [k for k in index if k.startswith("mtp.")] if a.weights == "original" else []
    tensors = {} if keys else load_file(a.weights)
    wanted = [*keys, "model.language_model.embed_tokens.weight", "model.language_model.norm.weight"]
    for shard in sorted({index[k] for k in wanted}):
        with safe_open(str(base / shard), "pt") as f:
            for key in wanted:
                if index[key] == shard:
                    # a real copy: on Windows a tensor still pointing into a closed file crashes when it's saved
                    tensors[key] = f.get_tensor(key).clone()
    save_file(tensors, str(out / "model.safetensors"), metadata={"format": "pt"})
    say(stage="exported", path=str(out), tensors=len(tensors))


def splice(a) -> None:
    sys.path.insert(0, str(Path(a.gguf_py)))
    import gguf

    main, donor = gguf.GGUFReader(a.splice), gguf.GGUFReader(a.donor)
    block = int(main.fields["%s.block_count" % main.fields["general.architecture"].contents()].contents()) - 1
    prefix = f"blk.{block}."
    swap = {t.name: t for t in donor.tensors if t.name.startswith(prefix)}
    mine = {t.name for t in main.tensors if t.name.startswith(prefix)}
    if not swap or set(swap) != mine:
        raise SystemExit(f"The guesser blocks don't match: {sorted(mine ^ set(swap))[:6]}")
    arch = main.fields["general.architecture"].contents()
    writer = gguf.GGUFWriter(a.out, arch=arch, endianess=main.endianess)
    align = main.fields.get("general.alignment")
    if align is not None:
        writer.data_alignment = align.contents()
    for field in main.fields.values():
        if field.name == gguf.Keys.General.ARCHITECTURE or field.name.startswith("GGUF."):
            continue
        kind = field.types[0]
        sub = field.types[-1] if kind == gguf.GGUFValueType.ARRAY else None
        writer.add_key_value(field.name, field.contents(), kind, sub_type=sub)
    chosen = [swap.get(t.name, t) for t in main.tensors]
    for t in chosen:
        writer.add_tensor_info(t.name, t.data.shape, t.data.dtype, t.data.nbytes, t.tensor_type)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_ti_data_to_file()
    for t in chosen:
        writer.write_tensor_data(t.data, tensor_endianess=main.endianess)
    writer.close()
    say(stage="spliced", path=a.out, swapped=len(swap), types=sorted({str(t.tensor_type.name) for t in swap.values()}))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", help="the model folder (Hugging Face format) the adapter was trained on")
    p.add_argument("--adapter-in")
    p.add_argument("--data", help="comma-separated JSONL files of examples")
    p.add_argument("--cache", help="where --collect saves and --train reads")
    p.add_argument("--out")
    p.add_argument("--weights", help="with --export: the trained guesser (.safetensors), or 'original' for the shipped one")
    p.add_argument("--donor", help="with --splice: the GGUF whose guesser tensors go in")
    p.add_argument("--gguf-py", default=str(Path.home() / "SharedCanvasData" / "training" / "converter" / "gguf-py"))
    p.add_argument("--collect", action="store_true")
    p.add_argument("--calibrate", action="store_true")
    p.add_argument("--train", action="store_true")
    p.add_argument("--steps", type=int, default=3, help="guesses per draft chain (llama.cpp drafts 3 by default)")
    p.add_argument("--feed", choices=("normed", "prenorm"), default="normed",
                   help="which of the guesser's own states the next guess in a chain is fed")
    p.add_argument("--window", type=int, default=1024, help="positions per example for the chain (its cost grows fast)")
    p.add_argument("--export", action="store_true")
    p.add_argument("--splice", help="the GGUF to copy with the donor's guesser")
    p.add_argument("--limit", type=int, default=300)
    p.add_argument("--hold-out-every", type=int, default=10)
    p.add_argument("--max-length", type=int, default=2048)
    p.add_argument("--epochs", type=int, default=2)
    p.add_argument("--rate", type=float, default=1e-4)
    p.add_argument("--accumulate", type=int, default=4)
    p.add_argument("--seed", type=int, default=7)
    a = p.parse_args()
    if a.collect:
        collect(a)
    elif a.calibrate:
        calibrate(a)
    elif a.train:
        train(a)
    elif a.export:
        export(a)
    elif a.splice:
        splice(a)
    else:
        p.error("pick --collect, --calibrate, --train, --export or --splice")


if __name__ == "__main__":
    main()
