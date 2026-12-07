"""Trims a model: takes out the parts of it that matter least, then checks how much worse (or not) it got.

Two ways, both well known (this is "pruning", roughly the opposite of fine-tuning, which adds to what a model knows):
  weights  Sets the least useful share of the numbers inside each layer to zero. Which numbers matter is measured
           while the model reads some of your text: a number's size times how strongly its input fires (the "Wanda"
           method). The file stays the same size, but the model often keeps almost all of its quality at 10-30%.
  layers   Takes out whole layers whose output is nearly the same as their input (the ones doing least, measured on
           your text, as in "ShortGPT"). The model really gets smaller and quicker, and usually loses more.
Either way it's scored on text it didn't measure with, before and after. Training it a little afterwards (Train,
using the trimmed model) wins back much of what was lost.

Runs in the training Python. Prints one JSON line per update. Only plain weight files are read (never a repository's code).
"""
import argparse
import json
import math
import shutil
import time
from pathlib import Path

PLAIN = ["The history of the city goes back more than a thousand years, to a small fishing village on the river.",
         "To make bread, mix flour, water, salt and yeast, knead it for ten minutes, and leave it to rise.",
         "Photosynthesis is how plants turn sunlight, water and carbon dioxide into sugar and oxygen.",
         "The meeting was moved to Thursday because half the team was travelling on Wednesday.",
         "def add(a, b):\n    return a + b\n\nprint(add(2, 3))",
         "She opened the window, and the sound of rain filled the quiet room.",
         "Q: What is the capital of France?\nA: The capital of France is Paris.",
         "A list in Python keeps items in order, and you can add to it with append.",
         "The team won the final after extra time, with a goal in the last minute.",
         "Mountains form where the plates of the earth push against each other over millions of years.",
         "Please reply to this email by Friday so we can book the room.",
         "Water boils at 100 degrees Celsius at sea level, and at a lower temperature higher up.",
         "The museum is open every day except Monday, from ten in the morning until six.",
         "He fixed the bug by checking that the list wasn't empty before reading its first item.",
         "Cats sleep for up to sixteen hours a day, more than most other animals.",
         "The recipe needs two eggs, a cup of sugar and a spoon of butter.",
         "In 1969, people walked on the moon for the first time.",
         "To restart the computer, save your work, then choose Restart from the Start menu.",
         "The river floods every spring when the snow in the hills melts.",
         "Learning a language takes practice: a little every day works better than a lot once a week."]


def say(**fields):
    print(json.dumps(fields), flush=True)


def text_of(row, tokenizer):
    if isinstance(row.get("messages"), list):
        chat = [{"role": m.get("role", "user"), "content": str(m.get("content") or "")} for m in row["messages"] if isinstance(m, dict)]
        if tokenizer.chat_template:
            try:
                return tokenizer.apply_chat_template(chat, tokenize=False)
            except Exception:
                pass
        return "\n".join(f"{m['role']}: {m['content']}" for m in chat)
    for ask, answer in (("instruction", "output"), ("question", "answer"), ("prompt", "response"), ("prompt", "completion"), ("input", "output")):
        if row.get(ask) and row.get(answer):
            return f"{row[ask]}\n{row[answer]}"
    return "\n".join(str(v) for v in row.values() if isinstance(v, str))


def texts_from(path, tokenizer, want=64):
    found = []
    if path:
        with Path(path).open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    text = text_of(json.loads(line), tokenizer)
                except (ValueError, AttributeError):
                    continue
                if len(text.strip()) > 40:
                    found.append(text)
                if len(found) >= want * 20:
                    break
    if len(found) < 8:
        return PLAIN[:14], PLAIN[14:]
    step = max(1, len(found) // want)
    found = found[::step][:want]
    cut = max(4, len(found) // 4)
    return found[cut:], found[:cut]  # measured with, then checked on: never the same text


def load(folder):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(folder, trust_remote_code=False)
    size = sum(f.stat().st_size for f in Path(folder).glob("*.safetensors")) if Path(folder).is_dir() else 0
    device = "cpu"
    if torch.cuda.is_available():
        free, _ = torch.cuda.mem_get_info()
        if size and size * (1.0 if size > 1e9 else 2.0) < free * 0.8:
            device = "cuda"
    dtype = torch.float16 if device == "cuda" else (torch.float32 if size and size < 2e9 else torch.bfloat16)
    kwargs = dict(trust_remote_code=False, use_safetensors=True, dtype=dtype)
    try:
        model = AutoModelForCausalLM.from_pretrained(folder, **kwargs)
    except (ValueError, KeyError):
        from transformers import AutoModelForImageTextToText  # models that also see pictures, like Qwen 3.5
        model = AutoModelForImageTextToText.from_pretrained(folder, **kwargs)
    model.to(device).eval()
    return tokenizer, model, device


def decoder_layers(model):
    """The model's stack of layers, whatever it's called in this design."""
    import torch
    best = None
    for name, module in model.named_modules():
        if isinstance(module, torch.nn.ModuleList) and len(module) > 1 and name.split(".")[-1] in ("layers", "h", "blocks", "layer"):
            if "vision" in name or "visual" in name or "audio" in name:
                continue
            if best is None or len(module) > len(best[1]):
                best = (name, module)
    if best is None:
        raise SystemExit("This model's layers couldn't be found, so it can't be trimmed here.")
    return best


def batches(tokenizer, texts, device, length=256):
    import torch
    for text in texts:
        ids = tokenizer(text, return_tensors="pt", truncation=True, max_length=length)["input_ids"]
        if ids.shape[1] >= 4:
            yield ids.to(device)


def score(model, tokenizer, texts, device):
    """How surprised the model is by text it hasn't been measured on (lower is better), as a loss and a perplexity."""
    import torch
    total, count = 0.0, 0
    with torch.no_grad():
        for ids in batches(tokenizer, texts, device):
            out = model(input_ids=ids, labels=ids, use_cache=False)
            if math.isfinite(out.loss.item()):
                total += out.loss.item() * (ids.shape[1] - 1)
                count += ids.shape[1] - 1
    loss = total / max(1, count)
    return round(loss, 4), round(math.exp(min(loss, 50)), 2)


def trim_weights(model, tokenizer, texts, device, share, layers):
    """Wanda: in each row of each layer's weights, zero the share with the smallest |weight| x input strength."""
    import torch
    linears = {name: m for name, m in layers.named_modules() if isinstance(m, torch.nn.Linear)}
    strength = {name: torch.zeros(m.in_features, device=device, dtype=torch.float32) for name, m in linears.items()}
    seen = {name: 0 for name in linears}

    def hook(name):
        def run(_module, inputs, _output):
            x = inputs[0].detach().float().reshape(-1, inputs[0].shape[-1])
            strength[name] += (x * x).sum(0)
            seen[name] += x.shape[0]
        return run
    handles = [m.register_forward_hook(hook(n)) for n, m in linears.items()]
    with torch.no_grad():
        for n, ids in enumerate(batches(tokenizer, texts, device), 1):
            model(input_ids=ids, use_cache=False)
            if n % 8 == 0:
                say(stage="measuring", text=f"Measuring which weights matter: {n} of {len(texts)} texts")
    for h in handles:
        h.remove()
    zeroed = total = 0
    with torch.no_grad():
        for i, (name, m) in enumerate(linears.items(), 1):
            w = m.weight.data
            norm = (strength[name] / max(1, seen[name])).sqrt().to(w.device)
            if not seen[name]:
                norm = torch.ones_like(norm)
            k = int(w.shape[1] * share)
            if k < 1:
                continue
            for start in range(0, w.shape[0], 1024):  # a slice of rows at a time, to keep memory low on big layers
                part = w[start:start + 1024]
                metric = part.abs().float() * norm
                cut = torch.topk(metric, k, dim=1, largest=False).indices
                part.scatter_(1, cut, 0)
            zeroed += k * w.shape[0]
            total += w.numel()
            if i % 20 == 0:
                say(stage="trimming", text=f"Trimming weights: layer part {i} of {len(linears)}")
    return zeroed, total


def drop_layers(model, tokenizer, texts, device, count, name, stack):
    """ShortGPT: a layer whose output is nearly its input does little. The `count` doing least are taken out (never the first or last)."""
    import torch
    sums = torch.zeros(len(stack))
    n = 0
    with torch.no_grad():
        for ids in batches(tokenizer, texts, device):
            states = model(input_ids=ids, output_hidden_states=True, use_cache=False).hidden_states
            if len(states) != len(stack) + 1:
                raise SystemExit("This model's layers couldn't be measured, so whole layers can't be taken out. Trim weights instead.")
            for i in range(len(stack)):
                a, b = states[i][0].float(), states[i + 1][0].float()
                sums[i] += torch.nn.functional.cosine_similarity(a, b, dim=-1).mean().item()
            n += 1
    sameness = sums / max(1, n)
    order = [i for i in sorted(range(len(stack)), key=lambda i: -sameness[i]) if 0 < i < len(stack) - 1]
    gone = sorted(order[:count])
    kept = [i for i in range(len(stack)) if i not in gone]
    parent = model.get_submodule(name.rsplit(".", 1)[0]) if "." in name else model
    setattr(parent, name.rsplit(".", 1)[-1], torch.nn.ModuleList([stack[i] for i in kept]))
    for new, layer in enumerate(parent.get_submodule(name.rsplit(".", 1)[-1])):  # the cache counts layers by number
        for module in layer.modules():
            if hasattr(module, "layer_idx"):
                module.layer_idx = new
    for config in {id(c): c for c in (model.config, getattr(model.config, "text_config", None)) if c is not None}.values():
        for key in ("num_hidden_layers", "n_layer", "num_layers"):
            if getattr(config, key, None) == len(stack):
                setattr(config, key, len(kept))
        for key in ("layer_types",):
            value = getattr(config, key, None)
            if isinstance(value, list) and len(value) == len(stack):
                setattr(config, key, [value[i] for i in kept])
    return gone, [round(float(sameness[i]), 4) for i in gone]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--method", choices=["weights", "layers"], default="weights")
    p.add_argument("--amount", type=float, default=20)
    p.add_argument("--data", default="")
    a = p.parse_args()

    started = time.time()
    say(stage="loading", text="Loading the model")
    tokenizer, model, device = load(a.model)
    measure, check = texts_from(a.data, tokenizer)
    name, stack = decoder_layers(model)
    say(stage="checking", text=f"Scoring it before trimming ({device})")
    before = score(model, tokenizer, check, device)
    if a.method == "weights":
        share = max(0.01, min(0.9, a.amount / 100))
        zeroed, total = trim_weights(model, tokenizer, measure, device, share, stack)
        what = f"{zeroed:,} of {total:,} numbers in its layers set to zero ({share:.0%})"
    else:
        count = max(1, min(len(stack) - 2, int(a.amount)))
        gone, sameness = drop_layers(model, tokenizer, measure, device, count, name, stack)
        what = f"layers {', '.join(str(i + 1) for i in gone)} of {len(stack)} taken out (they changed their input least)"
    say(stage="checking", text="Scoring it after trimming")
    after = score(model, tokenizer, check, device)
    say(stage="saving", text="Saving the trimmed model")
    out = Path(a.out)
    model.save_pretrained(out, safe_serialization=True)
    tokenizer.save_pretrained(out)
    if Path(a.model).is_dir():  # what the converter needs that the model doesn't save itself
        for extra in Path(a.model).iterdir():
            if extra.is_file() and not extra.name.endswith((".safetensors", ".bin", ".pt", ".pth")) and not (out / extra.name).exists() and extra.name != "model.safetensors.index.json":
                shutil.copy2(extra, out / extra.name)
    say(stage="checked", what=what, before={"loss": before[0], "perplexity": before[1]}, after={"loss": after[0], "perplexity": after[1]},
        seconds=round(time.time() - started), text=f"Trimmed: {what}. Score before {before[1]}, after {after[1]} (lower is better).")


if __name__ == "__main__":
    main()
