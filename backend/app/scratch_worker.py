"""Makes a brand new AI from nothing but a small transformer and a dataset, and runs the ones it made.
Runs in its own Python with the training libraries, not inside the app. Prints one JSON line per update.

Text is a small GPT, saved so the app's normal model runner can use it. Pictures, video and voice share one small
diffusion transformer: the data is cut into patches, and it learns to remove noise from them, guided by the words that
go with them. These are real models, trained for real, but one this size on one graphics card makes rough results.
"""
import argparse
import json
import math
import random
import subprocess
import tempfile
import time
import wave
from pathlib import Path

SHAPES = {"image": {"channels": 3, "dims": (64, 64), "patch": (8, 8)},
          "video": {"channels": 3, "dims": (8, 32, 32), "patch": (2, 8, 8)},
          "voice": {"channels": 1, "dims": (80, 128), "patch": (8, 8)}}
SIZES = {"tiny": {"dim": 192, "depth": 4, "heads": 4}, "small": {"dim": 256, "depth": 6, "heads": 8}, "medium": {"dim": 384, "depth": 8, "heads": 8}}
TEXT_SIZES = {"tiny": {"n_embd": 192, "n_layer": 4, "n_head": 4}, "small": {"n_embd": 256, "n_layer": 6, "n_head": 8}, "medium": {"n_embd": 384, "n_layer": 8, "n_head": 8}}
WORD_COLUMNS = ("text", "caption", "prompt", "sentence", "transcription", "transcript", "normalized_text", "description", "title", "label", "name", "content")
TOKENIZER = "openai-community/gpt2"  # a known tokenizer, so the model converter can read what's made with it
MAX_WORDS = 32
SAMPLE_RATE, N_FFT, HOP = 16000, 1024, 256
STEPS_T = 1000
MAX_ITEMS = 2000


def say(**fields):
    print(json.dumps(fields), flush=True)


MAX_TOKENS = 150_000_000  # about 600 MB of memory while training; wikitext-103 is about 120 million


def rows_of(path):
    """One row at a time, so a dataset of millions of rows never has to fit in memory."""
    with Path(path).open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def words_of(row):
    for key in WORD_COLUMNS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def text_of(row):
    """All the words of a row, whatever shape it comes in."""
    if isinstance(row.get("messages"), list):  # tool calls written out as text, so a model made from scratch learns them too
        return "\n".join(f"{m.get('role', 'user')}: {m.get('content') or ''}" + "".join(
            f"\n<tool_call>{json.dumps({'name': (c.get('function') or c).get('name'), 'arguments': (c.get('function') or c).get('arguments')}, ensure_ascii=False)}</tool_call>"
            for c in m.get("tool_calls") or [] if isinstance(c, dict)) for m in row["messages"] if isinstance(m, dict))
    if isinstance(row.get("conversations"), list):
        return "\n".join(str(m.get("value") or m.get("content") or "") for m in row["conversations"] if isinstance(m, dict))
    return "\n".join(str(v) for v in row.values() if isinstance(v, str))


def media_path(row):
    for value in row.values():
        if isinstance(value, dict) and value.get("path"):
            return value["path"]
        if isinstance(value, list) and value and isinstance(value[0], dict) and value[0].get("path"):
            return value[0]["path"]
    return None


# -- text ------------------------------------------------------------------------------------------
def train_text(a):
    import torch
    from transformers import AutoTokenizer, GPT2Config, GPT2LMHeadModel
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(TOKENIZER)
    tokenizer.pad_token = tokenizer.eos_token
    say(stage="loading", text="Reading the dataset")
    from array import array
    stream = array("H")  # the tokenizer's 50,257 words each fit in 2 bytes
    texts, cut_short = [], False

    def take(batch):
        for ids in tokenizer(batch)["input_ids"]:
            stream.extend(ids)
            stream.append(tokenizer.eos_token_id)

    for row in rows_of(a.data):
        text = text_of(row)
        if not text.strip():
            continue  # blank rows (wikitext has thousands) teach nothing
        texts.append(text)
        if len(texts) == 2000:
            take(texts)
            texts = []
            say(stage="loading", text=f"Reading the dataset: {len(stream):,} tokens so far")
            if len(stream) >= MAX_TOKENS:
                cut_short = True
                break
    if texts:
        take(texts)
    if len(stream) < 200:
        raise SystemExit("There isn't enough text in that dataset to learn from.")
    context = 256
    model = GPT2LMHeadModel(GPT2Config(vocab_size=tokenizer.vocab_size, n_positions=context, n_ctx=context, bos_token_id=tokenizer.eos_token_id, eos_token_id=tokenizer.eos_token_id, **TEXT_SIZES[a.size])).to(device)
    import numpy as np
    data = torch.from_numpy(np.frombuffer(stream, dtype=np.uint16).astype(np.int32))
    seen = a.steps * 16 * context
    say(stage="training", text=f"{len(stream):,} tokens of text{' (the most it reads)' if cut_short else ''}, a model of {sum(p.numel() for p in model.parameters()):,} numbers. "
                               f"{a.steps:,} steps read about {seen:,} tokens: {'less than once through it' if seen < len(stream) else f'about {seen / len(stream):.1f} times through it'}.",
        total=a.steps, examples=len(stream))
    optimiser = torch.optim.AdamW(model.parameters(), lr=a.rate)
    started, smooth = time.time(), None
    batch_size = 16
    model.train()
    for step in range(1, a.steps + 1):
        picks = torch.randint(0, max(1, len(data) - context - 1), (batch_size,))
        batch = torch.stack([data[i:i + context] for i in picks]).long().to(device)
        loss = model(input_ids=batch, labels=batch).loss
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimiser.step()
        optimiser.zero_grad()
        smooth = loss.item() if smooth is None else smooth * 0.95 + loss.item() * 0.05
        if step == 1 or step % 5 == 0 or step == a.steps:
            say(stage="training", step=step, total=a.steps, loss=round(smooth, 4), seconds=round(time.time() - started))
    model.save_pretrained(a.out, safe_serialization=True)
    tokenizer.save_pretrained(a.out)
    say(stage="saved", path=a.out, loss=round(smooth, 4))


# -- the diffusion transformer ---------------------------------------------------------------------
def make_model(kind, size, vocab):
    import torch
    from torch import nn
    shape, sizes = SHAPES[kind], SIZES[size]
    counts = [d // p for d, p in zip(shape["dims"], shape["patch"])]
    patches = math.prod(counts)
    patch_values = shape["channels"] * math.prod(shape["patch"])

    class Transformer(nn.Module):
        def __init__(self):
            super().__init__()
            self.dim = sizes["dim"]
            self.patch_in = nn.Linear(patch_values, self.dim)
            self.patch_out = nn.Linear(self.dim, patch_values)
            self.words = nn.Embedding(vocab, self.dim)
            self.place = nn.Parameter(torch.randn(1, patches + MAX_WORDS + 1, self.dim) * 0.02)
            self.time = nn.Sequential(nn.Linear(self.dim, self.dim), nn.SiLU(), nn.Linear(self.dim, self.dim))
            layer = nn.TransformerEncoderLayer(self.dim, sizes["heads"], self.dim * 4, dropout=0.0, activation="gelu", batch_first=True, norm_first=True)
            self.layers = nn.TransformerEncoder(layer, sizes["depth"], enable_nested_tensor=False)

        def time_token(self, t):
            half = self.dim // 2
            scale = torch.exp(-math.log(10000) * torch.arange(half, device=t.device) / half)
            angle = t[:, None].float() * scale[None]
            return self.time(torch.cat([angle.sin(), angle.cos()], dim=1))[:, None]

        def forward(self, x, t, tokens):
            flat = cut(x, shape)
            seq = torch.cat([self.time_token(t), self.words(tokens), self.patch_in(flat)], dim=1) + self.place
            return join(self.patch_out(self.layers(seq)[:, -patches:]), shape)

    return Transformer()


def cut(x, shape):
    """(batch, channels, *dims) to (batch, patches, values)."""
    for axis, size in enumerate(shape["patch"]):
        x = x.unfold(axis + 2, size, size)
    n = len(shape["dims"])
    x = x.permute(0, *range(2, 2 + n), 1, *range(2 + n, 2 + 2 * n))
    return x.reshape(x.shape[0], -1, shape["channels"] * math.prod(shape["patch"]))


def join(x, shape):
    counts = [d // p for d, p in zip(shape["dims"], shape["patch"])]
    n = len(counts)
    x = x.reshape(x.shape[0], *counts, shape["channels"], *shape["patch"])
    order = [0, n + 1]
    for axis in range(n):
        order += [axis + 1, n + 2 + axis]
    x = x.permute(*order)
    return x.reshape(x.shape[0], shape["channels"], *shape["dims"])


def noise_levels(device):
    import torch
    steps = torch.linspace(0, 1, STEPS_T + 1, device=device)
    level = torch.cos((steps + 0.008) / 1.008 * math.pi / 2) ** 2
    return (level / level[0])[1:].clamp(1e-4, 0.9999)


# -- reading media ---------------------------------------------------------------------------------
def load_image(path):
    import numpy as np
    import torch
    from PIL import Image
    with Image.open(path) as picture:
        picture = picture.convert("RGB").resize((64, 64))
    return torch.from_numpy(np.array(picture)).permute(2, 0, 1).float() / 127.5 - 1


def mel_bank():
    import torch
    freq = torch.linspace(0, SAMPLE_RATE / 2, N_FFT // 2 + 1)
    mel = lambda f: 2595 * torch.log10(1 + f / 700)  # noqa: E731
    points = 700 * (10 ** (torch.linspace(mel(torch.tensor(0.0)), mel(torch.tensor(SAMPLE_RATE / 2)), 82) / 2595) - 1)
    bank = torch.zeros(80, freq.numel())
    for i in range(80):
        low, mid, high = points[i], points[i + 1], points[i + 2]
        bank[i] = torch.clamp(torch.min((freq - low) / (mid - low), (high - freq) / (high - mid)), min=0)
    return bank


def load_voice(path, ffmpeg):
    import numpy as np
    import torch
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"], capture_output=True, timeout=120).stdout
    samples = torch.from_numpy(np.frombuffer(raw, dtype=np.int16).astype("float32") / 32768)
    want = (128 - 1) * HOP + N_FFT
    samples = torch.nn.functional.pad(samples, (0, max(0, want - samples.numel())))[:want]
    spectrum = torch.stft(samples, N_FFT, HOP, window=torch.hann_window(N_FFT), center=False, return_complex=True).abs()
    mel = torch.log(torch.clamp(mel_bank() @ spectrum, min=1e-4))
    return ((mel + 4) / 5).clamp(-1, 1)[None, :, :128]


def load_video(path, ffmpeg):
    import numpy as np
    import torch
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-vf", "fps=4,scale=32:32", "-frames:v", "8", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, timeout=120).stdout
    frames = np.frombuffer(raw, dtype=np.uint8)
    count = frames.size // (32 * 32 * 3)
    if not count:
        raise ValueError("no frames")
    frames = frames[:count * 32 * 32 * 3].reshape(count, 32, 32, 3)
    frames = np.concatenate([frames, np.repeat(frames[-1:], 8 - count, axis=0)]) if count < 8 else frames[:8]
    return torch.from_numpy(frames.copy()).permute(3, 0, 1, 2).float() / 127.5 - 1


def kind_needs_pictures(kind):
    return kind in ("image", "video")


def train_media(a):
    import torch
    from transformers import AutoTokenizer
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(TOKENIZER)
    tokenizer.pad_token = tokenizer.eos_token
    loaders = {"image": lambda p: load_image(p), "voice": lambda p: load_voice(p, a.ffmpeg), "video": lambda p: load_video(p, a.ffmpeg)}
    say(stage="loading", text="Reading the dataset")
    items, tokens = [], []
    for row in rows_of(a.data):
        path = media_path(row)
        if not path:
            continue
        try:
            items.append(loaders[a.kind](path))
        except Exception:  # a damaged file shouldn't stop the others
            continue
        tokens.append(tokenizer(words_of(row), max_length=MAX_WORDS, padding="max_length", truncation=True, return_tensors="pt")["input_ids"][0])
        if len(items) >= MAX_ITEMS:
            break
    if not items and kind_needs_pictures(a.kind):
        from PIL import Image  # noqa: F401  # says so plainly, if that's why nothing could be read
    if not items:
        word = {"image": "pictures", "voice": "sound", "video": "video"}[a.kind]
        raise SystemExit(f"That dataset has no {word} in it. Pick one with {word}.")
    data, words = torch.stack(items), torch.stack(tokens)
    model = make_model(a.kind, a.size, tokenizer.vocab_size).to(device)
    out = Path(a.out)
    if (out / "model.pt").exists():  # carrying on with one it made before
        model.load_state_dict(torch.load(out / "model.pt", map_location=device, weights_only=True))
    say(stage="training", text=f"{len(items):,} examples, a model of {sum(p.numel() for p in model.parameters()):,} numbers", total=a.steps, examples=len(items))
    levels = noise_levels(device)
    optimiser = torch.optim.AdamW(model.parameters(), lr=a.rate)
    scaler = torch.amp.GradScaler(device, enabled=device == "cuda")
    started, smooth = time.time(), None
    batch_size = 16 if a.kind != "video" else 8
    model.train()
    for step in range(1, a.steps + 1):
        picks = torch.randint(0, len(items), (batch_size,))
        x, tok = data[picks].to(device), words[picks].to(device)
        tok = torch.where(torch.rand(batch_size, 1, device=device) < 0.1, tokenizer.pad_token_id, tok)  # sometimes without words, so it can be guided later
        t = torch.randint(0, STEPS_T, (batch_size,), device=device)
        noise = torch.randn_like(x)
        keep = levels[t].view(-1, *[1] * (x.dim() - 1))
        with torch.amp.autocast(device, dtype=torch.float16, enabled=device == "cuda"):
            loss = torch.nn.functional.mse_loss(model(keep.sqrt() * x + (1 - keep).sqrt() * noise, t, tok), noise)
        if not math.isfinite(loss.item()):
            raise SystemExit("Training went wrong (the loss stopped being a number). Try a lower learning rate.")
        scaler.scale(loss).backward()
        scaler.step(optimiser)
        scaler.update()
        optimiser.zero_grad()
        smooth = loss.item() if smooth is None else smooth * 0.98 + loss.item() * 0.02
        if step == 1 or step % 5 == 0 or step == a.steps:
            say(stage="training", step=step, total=a.steps, loss=round(smooth, 4), seconds=round(time.time() - started))
    out.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), out / "model.pt")
    tokenizer.save_pretrained(out / "tokenizer")
    (out / "own.json").write_text(json.dumps({"kind": a.kind, "size": a.size, "vocab": tokenizer.vocab_size}), "utf-8")
    say(stage="saved", path=str(out), loss=round(smooth, 4))


# -- making something with one it made --------------------------------------------------------------
def sample(model, kind, tokens, blank, device, steps=40, guide=3.0):
    import torch
    shape = SHAPES[kind]
    levels = noise_levels(device)
    x = torch.randn(1, shape["channels"], *shape["dims"], device=device)
    times = torch.linspace(STEPS_T - 1, 0, steps, device=device).long()
    for i, t in enumerate(times):
        now = t[None]
        with torch.no_grad():
            guided = model(x, now, tokens)
            plain = model(x, now, blank)
        noise = plain + guide * (guided - plain)
        level = levels[t]
        start = ((x - (1 - level).sqrt() * noise) / level.sqrt()).clamp(-1, 1)
        following = levels[times[i + 1]] if i + 1 < steps else torch.tensor(1.0, device=device)
        x = following.sqrt() * start + (1 - following).sqrt() * noise
    return x[0].clamp(-1, 1).cpu()


def griffin_lim(mel):
    """Sound from a spectrogram: it has to guess the part a spectrogram leaves out."""
    import torch
    bank = mel_bank()
    magnitude = torch.linalg.lstsq(bank, torch.exp(mel * 5 - 4)).solution.clamp(min=0)
    window = torch.hann_window(N_FFT)
    angles = torch.exp(2j * math.pi * torch.rand_like(magnitude))
    for _ in range(40):
        sound = torch.istft(magnitude * angles, N_FFT, HOP, window=window)
        angles = torch.exp(1j * torch.stft(sound, N_FFT, HOP, window=window, return_complex=True).angle())
    return torch.istft(magnitude * angles, N_FFT, HOP, window=window)


def write_wav(path, samples, rate):
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype="float32"), -1, 1) * 32767).astype("int16").tobytes()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)


def generate(a):
    import numpy as np
    import torch
    from transformers import AutoTokenizer
    folder = Path(a.model)
    info = json.loads((folder / "own.json").read_text("utf-8"))
    kind = info["kind"]
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(folder / "tokenizer", local_files_only=True)
    tokenizer.pad_token = tokenizer.eos_token
    model = make_model(kind, info["size"], info["vocab"]).to(device)
    model.load_state_dict(torch.load(folder / "model.pt", map_location=device, weights_only=True))
    model.eval()
    encode = lambda text: tokenizer(text, max_length=MAX_WORDS, padding="max_length", truncation=True, return_tensors="pt")["input_ids"].to(device)  # noqa: E731
    made = sample(model, kind, encode(a.prompt), encode(""), device)
    if kind != "voice":
        from PIL import Image
    if kind == "image":
        Image.fromarray(((made + 1) * 127.5).permute(1, 2, 0).byte().numpy()).resize((256, 256), Image.Resampling.BICUBIC).save(a.result)
    elif kind == "voice":
        write_wav(a.result, griffin_lim(made[0]).numpy(), SAMPLE_RATE)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            frames = ((made + 1) * 127.5).permute(1, 2, 3, 0).byte().numpy()
            for i, frame in enumerate(frames):
                Image.fromarray(np.asarray(frame)).resize((256, 256), Image.Resampling.BICUBIC).save(Path(tmp) / f"f{i:03d}.png")
            subprocess.run([a.ffmpeg, "-y", "-v", "error", "-framerate", "4", "-i", str(Path(tmp) / "f%03d.png"), "-pix_fmt", "yuv420p", "-c:v", "libx264", str(a.result)], check=True, timeout=120)
    say(stage="made", path=str(a.result))


def halve(a):
    """The same model at half the size: numbers kept to half the precision. It runs the same way, slightly less exactly."""
    import shutil
    import torch
    source, target = Path(a.model), Path(a.out)
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(source, target)
    state = torch.load(source / "model.pt", map_location="cpu", weights_only=True)
    torch.save({k: v.half() if v.is_floating_point() else v for k, v in state.items()}, target / "model.pt")
    say(stage="saved", path=str(target))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--kind", default="text")
    p.add_argument("--data", default="")
    p.add_argument("--out", default="")
    p.add_argument("--steps", type=int, default=500)
    p.add_argument("--size", default="small", choices=list(SIZES))
    p.add_argument("--rate", type=float, default=3e-4)
    p.add_argument("--ffmpeg", default="ffmpeg")
    p.add_argument("--generate", action="store_true")
    p.add_argument("--half", action="store_true")
    p.add_argument("--model", default="")
    p.add_argument("--prompt", default="")
    p.add_argument("--result", default="")
    a = p.parse_args()
    random.seed()
    if a.half:
        halve(a)
    elif a.generate:
        generate(a)
    elif a.kind == "text":
        train_text(a)
    else:
        train_media(a)


if __name__ == "__main__":
    main()
