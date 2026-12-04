"""Inference on the Colab GPU, shared by infer_colab.ipynb and Shared Canvas's Google Colab provider.

Shared Canvas calls exactly one fixed function, `sorrel_call(<base64 JSON>)`. The request (messages, attachments,
settings) is data inside that JSON; nothing the user or the model wrote is ever turned into code. Replies stream as
lines that start with RECORD_MARK followed by JSON:
    {"id": ..., "type": "delta", "text": "..."}          while generating
    {"type": "heartbeat", "stage": ..., "seconds": n}     while a long load or prompt is still working
    {"id": ..., "type": "done", "content": ..., "tool_calls": [...], "usage": {...}, "timing": {...}}
    {"id": ..., "type": "error", "error": "...", "recover": "..."}

Three kinds of model can be loaded:
    scratch  a Sorrel release (or one of its improvement-experiment children) from the private Hub repo
    adapter  Sorrel Assist: a LoRA adapter on a pinned base model
    hf       any Hugging Face model, by repo id and pinned commit, in 16-bit, 8-bit or 4-bit to fit the GPU
"""
from __future__ import annotations

import base64
import importlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

RECORD_MARK = "\x1eSORREL "
_server = None


def emit(record: dict) -> None:
    sys.stdout.write(RECORD_MARK + json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def gpu_info() -> dict:
    import torch
    if not torch.cuda.is_available():
        return {"gpu": None}
    free, total = torch.cuda.mem_get_info()
    return {"gpu": torch.cuda.get_device_name(0), "vram_total_gb": round(total / 1e9, 2), "vram_free_gb": round(free / 1e9, 2)}


def half_dtype():
    """bf16 only where the GPU does it natively (Ampere and newer). A T4 reports bf16 through slow emulation."""
    import torch
    return torch.bfloat16 if torch.cuda.is_available() and torch.cuda.get_device_capability()[0] >= 8 else torch.float16


class Heartbeat:
    """Tells Shared Canvas the kernel is still working during long silent steps (downloads, loads, prefill)."""

    def __init__(self, stage: str, every: float = 15.0) -> None:
        self.stage, self.every, self.started = stage, every, time.time()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.every):
            emit({"type": "heartbeat", "stage": self.stage, "seconds": round(time.time() - self.started)})

    def __enter__(self) -> "Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join(timeout=2)


def ensure_package(module: str, pip_name: str | None = None) -> bool:
    """Colab's image doesn't ship everything (bitsandbytes, sometimes peft): install it into this VM when needed."""
    if importlib.util.find_spec(module):
        return True
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", pip_name or module], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
    except (subprocess.SubprocessError, OSError):
        return False
    importlib.invalidate_caches()
    return bool(importlib.util.find_spec(module))


def estimate_params(cfg) -> int:
    """Rough parameter count from a transformers config, used only when the Hub didn't report one."""
    c = getattr(cfg, "text_config", None) or cfg
    h, layers = getattr(c, "hidden_size", 0) or 0, getattr(c, "num_hidden_layers", 0) or 0
    ff, vocab = getattr(c, "intermediate_size", 4 * h) or 4 * h, getattr(c, "vocab_size", 32000) or 32000
    return int(layers * (4 * h * h + 3 * h * ff) + 2 * vocab * h)


def choose_quantization(params: int, free_gb: float, wanted: str = "auto") -> str | None:
    """16-bit when it fits, else 8-bit, else 4-bit; None when even 4-bit won't fit this GPU."""
    if wanted in ("16bit", "8bit", "4bit"):
        return wanted
    for mode, bytes_per_param in (("16bit", 2.0), ("8bit", 1.1), ("4bit", 0.62)):
        if params * bytes_per_param / 1e9 * 1.2 + 1.0 <= free_gb:
            return mode
    return None


def _image(data_url: str):
    from PIL import Image
    import io
    raw = data_url.split(",", 1)[1] if data_url.startswith("data:") else data_url
    return Image.open(io.BytesIO(base64.b64decode(raw))).convert("RGB")


def hf_messages(messages: list[dict], vision: bool) -> list[dict]:
    """OpenAI-style messages from Shared Canvas -> the shape Hugging Face chat templates expect."""
    out = []
    for m in messages:
        role = m.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            continue
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if p.get("type") == "text":
                    parts.append({"type": "text", "text": p.get("text", "")})
                elif p.get("type") == "image_url" and vision:
                    parts.append({"type": "image", "image": _image((p.get("image_url") or {}).get("url", ""))})
            content = parts if vision else " ".join(p["text"] for p in parts if p["type"] == "text")
        elif vision and role in ("user", "system"):
            content = [{"type": "text", "text": str(content or "")}]
        item = {"role": role, "content": content if content is not None else ""}
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                fn = c.get("function") or c
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                calls.append({"type": "function", "function": {"name": fn.get("name", ""), "arguments": args}})
            item["tool_calls"] = calls
        if role == "tool":
            item["tool_call_id"] = m.get("tool_call_id", "")
            if m.get("name"):
                item["name"] = m["name"]
        out.append(item)
    return out


class Server:
    def __init__(self) -> None:
        self.model = None  # a Sorrel network (scratch releases)
        self.tok = None
        self.hf: dict | None = None  # {model, tok, proc, vision, ctx} for adapter and hf models
        self.release: dict | None = None
        self.done: dict[str, dict] = {}  # request id -> finished result: retries never generate (or act) twice
        self.generation = {"max_new_tokens": 160, "temperature": 0.0, "top_k": 40, "top_p": 0.95}
        self.loaded_at = 0.0

    def unload(self) -> None:
        """Give the GPU back before loading something else."""
        import gc
        self.model = self.tok = self.hf = self.release = None
        gc.collect()
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass

    # -- loading -------------------------------------------------------------------------------------------------
    def load(self, repo_id: str, revision: str, variant: str, token: str | None = None, quantize: str = "auto",
             max_context: int | None = None, kind: str | None = None, params: int | None = None,
             pipeline_tag: str | None = None, trust_remote_code: bool = False) -> dict:
        import torch
        from .hub import FULL_SHA, configure_vm_cache, fetch_release
        if self.release and self.release["revision"] == revision and self.release["variant"] == (variant or ""):
            return {"type": "loaded", "already": True, **self.release, **gpu_info()}
        if not FULL_SHA.fullmatch(revision or ""):
            return {"type": "error", "error": "Models are loaded by full 40-character commit hash only.", "recover": "Add the release again"}
        token = token or os.environ.get("HF_READ_TOKEN") or None
        if not torch.cuda.is_available():
            return {"type": "error", "error": "This Colab runtime has no GPU.",
                    "recover": "Runtime → Change runtime type → choose a GPU, or reconnect Shared Canvas to a GPU runtime."}
        configure_vm_cache()
        self.unload()
        started = time.time()
        self.generation = {"max_new_tokens": 160, "temperature": 0.0, "top_k": 40, "top_p": 0.95}
        with Heartbeat("loading"):
            if kind == "hf":
                meta = {"kind": "hf", "abilities": [pipeline_tag or "text-generation"]}
                info = self._load_transformers(repo_id, revision, token, quantize, params, pipeline_tag, trust_remote_code)
                self.generation = {"max_new_tokens": 1024}
            else:
                folder = fetch_release(token, repo_id, revision, variant)
                meta = json.loads((folder / "release.json").read_text("utf-8"))
                gen = folder / "generation_config.json"
                if gen.exists():
                    self.generation.update(json.loads(gen.read_text("utf-8")))
                if meta.get("kind") == "adapter":
                    info = self._load_transformers(meta["base_model"], meta["base_revision"], token,
                                                   quantize if quantize != "auto" else meta.get("inference_quantization", "auto"),
                                                   None, None, False, adapter=folder / "adapter")
                    self.generation = {"max_new_tokens": 512}
                else:
                    info = self._load_scratch(folder, max_context)
        if info.get("type") == "error":
            self.unload()
            return info
        self.release = {"repo": repo_id, "revision": revision, "variant": variant or "",
                        "release_id": f"{variant}@{revision}" if variant else f"{repo_id}@{revision}",
                        "kind": meta.get("kind", "scratch"), "abilities": meta.get("abilities", [])}
        self.done.clear()
        self.loaded_at = time.time()
        return {"type": "loaded", "seconds": round(time.time() - started, 2), **self.release, **info, **gpu_info()}

    def _load_scratch(self, folder: Path, max_context: int | None) -> dict:
        from safetensors.torch import load_model
        from .model import Sorrel, SorrelConfig, estimate_memory
        from .tokenizer import SorrelTokenizer
        cfg = SorrelConfig.load(folder / "config.json")
        if max_context:
            cfg.max_seq_len = min(cfg.max_seq_len, int(max_context))
        need = estimate_memory(cfg, mode="infer")["total_gb"]
        free = gpu_info()["vram_free_gb"]
        if need > free * 0.9:
            fit = cfg.max_seq_len
            while fit > 64 and estimate_memory(cfg, seq=fit, mode="infer")["total_gb"] > free * 0.9:
                fit //= 2
            return {"type": "error", "error": f"{cfg.name} needs about {need:.1f} GB, {free:.1f} GB is free.",
                    "recover": f"Choose a shorter context ({fit} tokens) or a smaller preset, then reconnect."}
        dtype = half_dtype()
        model = Sorrel(cfg)
        load_model(model, str(folder / "model.safetensors"))
        self.model = model.to("cuda", dtype=dtype).eval()
        self.tok = SorrelTokenizer.load(folder / "tokenizer.json")
        note = "a tiny model is served in half precision; 8/4-bit is used for bigger Hugging Face models"
        return {"precision": str(dtype).replace("torch.", ""), "quantization": "none", "note": note,
                "context": cfg.max_seq_len, "vision": False}

    def _load_transformers(self, repo: str, revision: str, token: str | None, quantize: str, params: int | None,
                           pipeline_tag: str | None, trust_remote_code: bool, adapter: Path | None = None) -> dict:
        import torch
        from transformers import AutoConfig, AutoModelForCausalLM, AutoProcessor, AutoTokenizer, BitsAndBytesConfig
        try:
            cfg = AutoConfig.from_pretrained(repo, revision=revision, token=token, trust_remote_code=trust_remote_code)
        except ValueError as e:
            if "trust_remote_code" in str(e) and not trust_remote_code:
                return {"type": "error", "error": f"{repo} needs its own Python code to load (trust_remote_code).",
                        "recover": f"Only if you trust its authors: add it again with /colab model {repo} --trust"}
            return {"type": "error", "error": f"{repo} can't be loaded with transformers: {str(e)[:200]}",
                    "recover": "Pick a different model (one tagged 'transformers' on Hugging Face)"}
        params = int(params or 0) or estimate_params(cfg)
        free = gpu_info()["vram_free_gb"]
        mode = choose_quantization(params, free, quantize or "auto")
        if mode is None:
            return {"type": "error", "error": f"{repo} has about {params / 1e9:.1f}B parameters: even 4-bit needs about "
                                              f"{params * 0.62 / 1e9 * 1.2 + 1:.0f} GB, and this GPU has {free:.0f} GB free.",
                    "recover": "Choose a bigger GPU (A100 or H100) in the Colab panel, or a smaller model"}
        if mode in ("8bit", "4bit") and not ensure_package("bitsandbytes"):
            if params * 2 / 1e9 * 1.2 + 1 > free:
                return {"type": "error", "error": "8-bit/4-bit loading needs bitsandbytes, which could not be installed on this runtime.",
                        "recover": "Reconnect to retry, or choose a bigger GPU"}
            mode = "16bit"
        dtype = half_dtype()
        kwargs = {"revision": revision, "token": token, "trust_remote_code": trust_remote_code, "device_map": {"": 0}, "dtype": dtype}
        if mode == "4bit":
            kwargs["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=dtype)
        elif mode == "8bit":
            kwargs["quantization_config"] = BitsAndBytesConfig(load_in_8bit=True)
        vision = pipeline_tag == "image-text-to-text"

        def from_pretrained(cls):
            try:
                return cls.from_pretrained(repo, **kwargs)
            except TypeError:  # transformers before `dtype` replaced `torch_dtype`
                return cls.from_pretrained(repo, **{**{k: v for k, v in kwargs.items() if k != "dtype"}, "torch_dtype": dtype})

        if vision:
            from transformers import AutoModelForImageTextToText
            model = from_pretrained(AutoModelForImageTextToText)
            proc = AutoProcessor.from_pretrained(repo, revision=revision, token=token, trust_remote_code=trust_remote_code)
            tok = getattr(proc, "tokenizer", proc)
        else:
            model = from_pretrained(AutoModelForCausalLM)
            tok = AutoTokenizer.from_pretrained(repo, revision=revision, token=token, trust_remote_code=trust_remote_code)
            proc = None
        if adapter is not None:
            if not ensure_package("peft"):
                return {"type": "error", "error": "Loading the adapter needs peft, which could not be installed.", "recover": "Reconnect to retry"}
            from peft import PeftModel
            model = PeftModel.from_pretrained(model, str(adapter))
        model.eval()
        text_cfg = getattr(cfg, "text_config", None) or cfg
        ctx = int(getattr(text_cfg, "max_position_embeddings", 0) or getattr(cfg, "max_position_embeddings", 0) or 4096)
        self.hf = {"model": model, "tok": tok, "proc": proc, "vision": vision, "ctx": min(ctx, 32768)}
        return {"precision": str(dtype).replace("torch.", ""), "quantization": mode, "vision": vision,
                "context": self.hf["ctx"], "parameters": params}

    # -- chat ----------------------------------------------------------------------------------------------------
    def chat(self, req: dict) -> dict:
        rid = str(req.get("id") or "")
        if not rid:
            return {"type": "error", "error": "request has no id"}
        if rid in self.done:
            return {**self.done[rid], "duplicate": True}
        if not self.release:
            return {"id": rid, "type": "error", "error": "No model is loaded.", "recover": "reload"}
        if req.get("revision") and req["revision"] != self.release["revision"]:
            return {"id": rid, "type": "error", "error": "A different model is loaded on this runtime.", "recover": "reload"}
        started = time.time()
        if self.hf:
            result, first = self._chat_transformers(req, started)
        else:
            result, first = self._chat_scratch(req, started)
        elapsed = time.time() - started
        result.update(id=rid, type="done", release_id=self.release["release_id"],
                      timing={"seconds": round(elapsed, 3), "first_token_seconds": round(first, 3) if first else None},
                      **gpu_info())
        self.done[rid] = result
        if len(self.done) > 500:
            self.done.pop(next(iter(self.done)))
        return result

    def _chat_scratch(self, req: dict, started: float) -> tuple[dict, float | None]:
        import torch
        rid = req["id"]
        g = {**self.generation, **{k: v for k, v in (req.get("generation") or {}).items() if k in self.generation}}
        # Same prompt shape as training, the checklist evaluation and the improvement experiments: no system turn.
        convo = [m for m in req.get("messages", []) if m.get("role") in ("user", "assistant", "tool")]
        budget = self.model.cfg.max_seq_len - int(g["max_new_tokens"])
        ids, _ = self.tok.encode_chat(convo, add_generation_prompt=True)
        while len(ids) > budget and len(convo) > 1:  # keep the newest turns that fit
            convo = convo[1:]
            ids, _ = self.tok.encode_chat(convo, add_generation_prompt=True)
        emotions = req.get("emotions")
        em = torch.tensor([emotions], device="cuda") if emotions and self.model.cfg.n_emotions else None
        out: list[int] = []
        first: list[float] = []
        sent = [0]

        def on_token(t: int):
            out.append(t)
            if not first:
                first.append(time.time() - started)
            if out[0] != self.tok.sp("<|tool_call|>"):
                text = self.tok.decode(out)
                if len(text) > sent[0]:
                    emit({"id": rid, "type": "delta", "text": text[sent[0]:]})
                    sent[0] = len(text)
            return False

        self.model.generate(ids[-budget:], max_new_tokens=int(g["max_new_tokens"]), temperature=float(g["temperature"]),
                            top_k=int(g["top_k"]), top_p=float(g["top_p"]), stop=self.tok.stop_ids, emotions=em,
                            on_token=on_token)
        parsed = self.tok.parse_reply(out)
        parsed["usage"] = {"prompt_tokens": len(ids), "completion_tokens": len(out)}
        return parsed, (first[0] if first else None)

    def _chat_transformers(self, req: dict, started: float) -> tuple[dict, float | None]:
        """Any Hugging Face chat model. Tools go to the model through its own chat template; Shared Canvas reads the
        tool calls back out of the text the same way it does for local models (calls_from_text)."""
        from transformers import TextIteratorStreamer
        h = self.hf
        model, tok = h["model"], h["tok"]
        renderer = h["proc"] or tok
        max_new = int((req.get("generation") or {}).get("max_new_tokens") or self.generation.get("max_new_tokens", 1024))
        msgs = hf_messages(req.get("messages", []), h["vision"])
        tools = req.get("tools") or None

        def render(ms):
            options = {"add_generation_prompt": True, "tokenize": True, "return_dict": True, "return_tensors": "pt"}
            if tools:
                try:
                    return renderer.apply_chat_template(ms, tools=tools, **options)
                except Exception:
                    pass  # a template without tool support: the laptop also describes the tools in the system prompt
            return renderer.apply_chat_template(ms, **options)

        enc = render(msgs)
        while enc["input_ids"].shape[1] > h["ctx"] - max_new and len(msgs) > 2:
            keep_system = 1 if msgs and msgs[0]["role"] == "system" else 0
            msgs = msgs[:keep_system] + msgs[keep_system + 1:]
            while len(msgs) > keep_system + 1 and msgs[keep_system]["role"] != "user":
                msgs = msgs[:keep_system] + msgs[keep_system + 1:]  # never start with an orphaned tool result
            enc = render(msgs)
        inputs = {k: v.to(model.device) for k, v in enc.items() if hasattr(v, "to")}
        streamer = TextIteratorStreamer(tok, skip_prompt=True, skip_special_tokens=True, timeout=900)
        failure: list[BaseException] = []

        def run() -> None:
            try:
                model.generate(**inputs, max_new_tokens=max_new, streamer=streamer)
            except BaseException as e:  # surface it instead of leaving the streamer waiting
                failure.append(e)
                streamer.on_finalized_text("", stream_end=True)

        worker = threading.Thread(target=run, daemon=True)
        text, first = "", None
        with Heartbeat("generating", every=20):
            worker.start()
            for piece in streamer:
                if not piece:
                    continue
                if first is None:
                    first = time.time() - started
                text += piece
                emit({"id": req["id"], "type": "delta", "text": piece})
            worker.join(timeout=30)
        if failure:
            raise failure[0]
        prompt_tokens = int(inputs["input_ids"].shape[1])
        return {"content": text, "tool_calls": [], "usage": {"prompt_tokens": prompt_tokens,
                                                             "completion_tokens": len(tok.encode(text, add_special_tokens=False))}}, first

    def status(self) -> dict:
        return {"type": "status", "release": self.release, "loaded_seconds_ago": round(time.time() - self.loaded_at, 1) if self.release else None,
                "weights_on": "colab-gpu", **gpu_info()}


def server() -> Server:
    global _server
    if _server is None:
        _server = Server()
    return _server


def sorrel_call(payload_b64: str) -> None:
    """The one entry point Shared Canvas runs. Input is base64 JSON; output is RECORD_MARK lines."""
    req = {}
    try:
        req = json.loads(base64.b64decode(payload_b64).decode("utf-8"))
        op = req.get("op")
        s = server()
        if op == "load":
            token = req.pop("hf_read_token", None)  # sent over the authenticated kernel channel; never echoed or stored
            if token:
                os.environ["HF_READ_TOKEN"] = token
            result = s.load(req["repo"], req["revision"], req.get("variant", ""), quantize=req.get("quantize", "auto"),
                            max_context=req.get("max_context"), kind=req.get("kind"), params=req.get("params"),
                            pipeline_tag=req.get("pipeline_tag"), trust_remote_code=bool(req.get("trust_remote_code")))
        elif op == "chat":
            result = s.chat(req)
        elif op == "status":
            result = s.status()
        elif op == "unload":
            s.unload()
            result = {"type": "unloaded"}
        elif op == "rsi":
            from .rsi import app_entry
            result = app_entry(req, emit)
        else:
            result = {"type": "error", "error": f"unknown op {op!r}"}
    except KeyboardInterrupt:
        result = {"type": "cancelled"}
    except Exception as e:  # report, never crash the kernel loop
        result = {"type": "error", "error": f"{type(e).__name__}: {str(e)[:400]}"}
    result.setdefault("id", req.get("id"))
    emit(result)
