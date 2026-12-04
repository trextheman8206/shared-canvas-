"""Builds train_colab.ipynb, infer_colab.ipynb and mini_rsi_colab.ipynb with the Sorrel code embedded, so each one
runs on a brand-new Colab runtime with nothing to upload. Run: python scripts/build_notebooks.py"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "notebooks"


def package_b64() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for py in sorted((ROOT / "sorrel").glob("*.py")):
            z.write(py, f"sorrel/{py.name}")
        for cfg in sorted((ROOT / "configs").glob("*.json")):
            z.write(cfg, f"configs/{cfg.name}")
    return base64.b64encode(buf.getvalue()).decode()


INSTALL = '''# Installs the Sorrel code (embedded in this notebook) into the Colab VM.
import base64, io, sys, zipfile, os
PKG = "{pkg}"
os.makedirs("/content/sorrel_pkg", exist_ok=True)
zipfile.ZipFile(io.BytesIO(base64.b64decode(PKG))).extractall("/content/sorrel_pkg")
sys.path.insert(0, "/content/sorrel_pkg")
from sorrel.hub import configure_vm_cache
print("Sorrel code ready. Hub cache inside the VM:", configure_vm_cache())
'''

TOKENS = '''# Credentials come from Colab Secrets (key icon on the left). Nothing is printed, saved or logged.
from getpass import getpass
def secret(name):
    try:
        from google.colab import userdata
        value = userdata.get(name)
        if value:
            return value
    except Exception:
        pass
    return getpass(f"{name} (input is hidden): ")
'''


def md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip("\n").splitlines(keepends=True)}


def code(text: str) -> dict:
    return {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
            "source": text.strip("\n").splitlines(keepends=True)}


def notebook(cells: list[dict]) -> dict:
    return {"nbformat": 4, "nbformat_minor": 5, "cells": cells,
            "metadata": {"accelerator": "GPU", "colab": {"gpuType": "T4", "provenance": []},
                         "kernelspec": {"display_name": "Python 3", "name": "python3"}, "language_info": {"name": "python"}}}


def train_cells(pkg: str) -> list[dict]:
    return [
        md("""
# Sorrel · train_colab
Trains **Sorrel Tiny (from scratch)**, starting from random weights, and saves it to **your private Hugging Face repo**.
Run the cells in order. Budgets are in cell 1. Weights go from this VM straight to the Hub; nothing is downloaded
to your laptop.
"""),
        code("""
# 1 · Settings you can edit
REPO_NAME = "sorrel"                 # your private repo will be <your-username>/sorrel
VARIANT = "sorrel-tiny-scratch"
RUN = "tiny-001"                     # checkpoint folder name on the `train` branch
TOKEN_BUDGET = 6_000_000             # pretraining tokens: cell 6 turns this into the number of pretraining steps
PRETRAIN_STEPS = 1500                # used only when TOKEN_BUDGET is None
SFT_STEPS = 600
MAX_MINUTES = 25                     # per phase; training stops when reached
RESUME = False                       # True: continue RUN from its newest checkpoint on the Hub (see the recovery note)
USE_MY_DATA = True                   # also read /content/my_data (*.txt, *.jsonl) if present
# Checkpoints: cell 6 schedules 4 per pretraining run (at least 50 steps apart) and prints the plan.
"""),
        code("# 2 · Install the Sorrel code\n" + INSTALL.format(pkg=pkg)),
        code("""
# 3 · Detect the GPU, free VRAM, precision support and disk
import json, torch
from sorrel.train import detect_hardware, precision_for
hw = detect_hardware()
DTYPE = precision_for(hw)
print(json.dumps(hw, indent=1)); print("training precision:", DTYPE)
assert hw["cuda"], "No GPU: Runtime -> Change runtime type -> T4/L4/A100 GPU"
"""),
        code("# 4 · Check your Hub identity and that the repo is PRIVATE before any upload\n" + TOKENS + '''
from sorrel import hub
HF_WRITE_TOKEN = secret("HF_WRITE_TOKEN")
me = hub.token_info(HF_WRITE_TOKEN)
REPO_ID = f"{me['user']}/{REPO_NAME}"
print("account:", me["user"], "| token role:", me["role"], "| scoped to this repo:", REPO_ID in me["entities"])
print(hub.ensure_private_repo(HF_WRITE_TOKEN, REPO_ID))
'''),
        code("""
# 5 · Data: rights-cleared starter corpus + instructions, plus your own files. Deduplicated, then split.
from sorrel import data
docs = data.starter_corpus()
user_docs, user_records = data.load_user_folder("/content/my_data") if USE_MY_DATA else ([], [])
train_docs, val_docs = data.split_documents(data.dedupe(docs + user_docs, key=lambda d: d["text"]))
ds = data.instruction_dataset()
ds["train"] += user_records                      # your JSONL records (only what you put in /content/my_data)
SOURCES = data.DATA_SOURCES + ([{"id": "my_data", "license": "user-provided", "files": sorted({d["source"] for d in user_docs} | {r["source"].split(":")[0] for r in user_records})}] if user_docs or user_records else [])
print(f"corpus: {len(train_docs)} train docs / {len(val_docs)} validation docs; instructions: {len(ds['train'])} train, {len(ds['test'])} unseen test")
print("worked correction example:", json.dumps(data.correction_to_record(
    "Turn these notes into a checklist: eggs, call dentist", "- [ ] Eggs\\n- [ ] Call dentist",
    "- [ ] Eggs call dentist", "Each note is its own item."), indent=1))
"""),
        code("""
# 6 · Tokenizer trained on the TRAINING split only, then the model from random weights, then the step plan
from sorrel.model import SorrelConfig, estimate_memory
from sorrel.tokenizer import train_tokenizer
from sorrel.train import build_model, pick_batch, plan_pretraining
cfg = SorrelConfig.load("/content/sorrel_pkg/configs/config_tiny.json")
if RESUME:  # downloads the newest checkpoint into this VM, verifies it, and reuses the exact tokenizer stored with it
    from sorrel.tokenizer import SorrelTokenizer
    CKPT = hub.latest_checkpoint(HF_WRITE_TOKEN, REPO_ID, RUN)
    assert CKPT, "no checkpoint found for this RUN"
    if "tokenizer.json" not in json.loads((CKPT / "manifest.json").read_text("utf-8"))["files"]:
        print("note: this older checkpoint's tokenizer.json is not covered by its manifest")
    tok = SorrelTokenizer.load(CKPT / "tokenizer.json")
else:
    tok = train_tokenizer([d["text"] for d in train_docs] + [m["content"] for r in ds["train"] for m in r["messages"] if m.get("content")], cfg.vocab_size)
cfg.vocab_size = tok.vocab_size
model, n_params = build_model(cfg)
batch = pick_batch(cfg, hw, tokens_per_step=16_384)
plan = plan_pretraining(batch, TOKEN_BUDGET, PRETRAIN_STEPS)  # steps = TOKEN_BUDGET // tokens per step
PRETRAIN_STEPS, CHECKPOINT_EVERY = plan["steps"], plan["checkpoint_every"]
print(f"{cfg.name}: {n_params:,} parameters (shared embedding counted once)")
print("batch plan:", batch, "| estimated training memory:", estimate_memory(cfg, batch=batch["micro_batch"])["total_gb"], "GB")
print(f"pretraining plan: {PRETRAIN_STEPS} steps x {plan['tokens_per_step']:,} tokens = {plan['tokens']:,} tokens; "
      f"LR schedule over the same {PRETRAIN_STEPS} steps; checkpoint every {CHECKPOINT_EVERY} steps")
"""),
        code("""
# 7 · Untrained baseline on unseen notes (for the before/after comparison)
from sorrel.train import PackedStream, ChatStream, Trainer, Budget, evaluate_checklist
train_stream = PackedStream(tok, [d["text"] for d in train_docs], cfg.max_seq_len)
val_stream = PackedStream(tok, [d["text"] for d in val_docs], cfg.max_seq_len, seed=1)
trainer = Trainer(model, lr=3e-3, min_lr=3e-4, warmup=100, total_steps=PRETRAIN_STEPS, micro_batch=batch["micro_batch"],
                  grad_accum=batch["grad_accum"], dtype=DTYPE)
untrained = {"val_loss": trainer.evaluate(val_stream), **evaluate_checklist(trainer.model, tok, ds["test"][:40])}
print(json.dumps(untrained, indent=1))
"""),
        code("""
# 8 · Pretraining with resumable checkpoints on your private `train` branch
import shutil
PUSHED = set()                       # steps already on the Hub: a step is never pushed twice
def push_checkpoint(tr, stream):
    if tr.state.step in PUSHED:
        return
    folder = f"/content/ckpt/{RUN}/step-{tr.state.step:07d}"
    tr.save_checkpoint(folder, stream, {"run": RUN}, tokenizer=tok)  # tokenizer.json is covered by the manifest
    sha = hub.upload_checkpoint(HF_WRITE_TOKEN, REPO_ID, folder, tr.state.step, RUN)
    PUSHED.add(tr.state.step)
    print(f"checkpoint step {tr.state.step} -> train@{sha[:12]}")
    shutil.rmtree(folder, ignore_errors=True)
if RESUME:  # manifest verified, then optimizer, scheduler, RNG and data position restored
    resumed = trainer.load_checkpoint(CKPT, train_stream)
    PUSHED.add(resumed["step"])
    print("resumed at step", resumed["step"], "tokens", resumed["tokens"], "data position", resumed["data_position"])
PRE_BUDGET = Budget(max_steps=PRETRAIN_STEPS, max_tokens=TOKEN_BUDGET, max_minutes=MAX_MINUTES, eval_every=250,
                    checkpoint_every=CHECKPOINT_EVERY)
already = trainer.budget_reached(PRE_BUDGET)
if already:
    print(f"PRETRAINING ALREADY COMPLETE at step {trainer.state.step} ({already}): nothing to train and no new "
          "checkpoint pushed. Continue with cell 9.")
    pre = {"phase": "pretrain", "steps": trainer.state.step, "steps_trained": 0, "tokens": 0, "seconds": 0.0,
           "tokens_per_second": 0.0, "peak_vram_gb": trainer.peak_vram_gb, "val_loss": trainer.evaluate(val_stream)}
else:
    pre = trainer.train(train_stream, PRE_BUDGET, val=val_stream, on_checkpoint=push_checkpoint)
    push_checkpoint(trainer, train_stream)  # the final step (skipped when the periodic checkpoint just saved it)
print(json.dumps(pre, indent=1))
"""),
        code("""
# 9 · Instruction tuning (loss on assistant turns only)
sft_stream = ChatStream(tok, ds["train"], cfg.max_seq_len)
sft_val = ChatStream(tok, ds["dev"], cfg.max_seq_len, seed=1)
trainer.set_schedule(lr=1e-3, min_lr=1e-4, warmup=30, steps=SFT_STEPS)
sft = trainer.train(sft_stream, Budget(max_steps=trainer.state.step + SFT_STEPS, max_minutes=MAX_MINUTES, eval_every=200,
                    checkpoint_every=10**9), val=sft_val, phase="sft")
print(json.dumps(sft, indent=1))
"""),
        code("""
# 10 · Compare untrained vs trained on UNSEEN notes; estimate GPU-hours for every preset from the measured speed
trained = {"val_loss": trainer.evaluate(val_stream), **evaluate_checklist(trainer.model, tok, ds["test"])}
report = {"untrained": untrained, "trained": trained, "pretrain": pre, "sft": sft, "peak_vram_gb": trainer.peak_vram_gb,
          "tokens_processed": trainer.state.tokens, "gpu": hw["gpu"]}
print(json.dumps(report, indent=1))
from sorrel.model import analytic_param_count
from sorrel.train import estimate_gpu_hours
measured = {"parameters": n_params, "tokens_per_second": pre["tokens_per_second"]}
for name in ["config_tiny.json", "config_dev_150m.json", "config_1b.json", "config_27b.json"]:
    c = SorrelConfig.load(f"/content/sorrel_pkg/configs/{name}")
    n = analytic_param_count(c); est = estimate_memory(c, batch=1, mode="train")
    fits = est["total_gb"] < hw["vram_total_gb"] * 0.9
    hours = estimate_gpu_hours(n, c.plan["train_tokens"], measured)  # None when no pretraining speed was measured
    gpu_h = f"~{hours:,.0f} GPU-h" if hours is not None else "GPU-h n/a"
    print(f"{c.name:16s} {n/1e9:7.3f}B params | {c.plan['train_tokens']/1e9:7.1f}B tokens | {c.plan['precision']:38s} | "
          f"ctx {c.max_seq_len:5d} | train mem ~{est['total_gb']:8.1f} GB ({'fits' if fits else 'too big for this GPU'}) | "
          f"{gpu_h} on {hw['gpu']}")
if measured["tokens_per_second"] <= 0:
    print("GPU-hour estimates: n/a (cell 8 had nothing left to pretrain this session, so no speed was measured)")
"""),
        code("""
# 11 · Publish the release (safetensors + tokenizer + config + chat template + generation settings + pinned deps)
import time
abilities = ["text chat", "notes -> checklist" if trained["success"] >= 0.5 else "notes -> checklist (unreliable)",
             "start_stopwatch tool call (format only; see the improvement experiment)"]
folder = hub.write_release_folder("/content/release/" + VARIANT, model=trainer.model, tokenizer=tok, variant=VARIANT,
    generation={"max_new_tokens": 96, "temperature": 0.0, "top_k": 40, "top_p": 0.95},
    metadata={"kind": "scratch", "init": "random", "config": cfg.to_dict(), "parameters": n_params, "data_sources": SOURCES,
              "eval": report, "abilities": abilities, "training_run": RUN})
print(hub.storage_report(HF_WRITE_TOKEN, REPO_ID, "/content/release"))
REL = hub.publish_release(HF_WRITE_TOKEN, REPO_ID, folder, VARIANT,f"{VARIANT} trained {time.strftime('%Y-%m-%d')}")
print("RELEASE:", json.dumps(REL, indent=1))
print("no-credential read:", hub.unauthenticated_read_blocked(REPO_ID, f"{VARIANT}/model.safetensors", REL["revision"]))
"""),
        md("""
### 12 · Recovery test (run after a fresh Colab start)
Restart the runtime (or end it and start a new one), set `RESUME = True` in cell 1, then run cells 1–8 (cell 6 must
run with `RESUME = True` to fetch the checkpoint and its tokenizer). Cell 6 downloads the newest checkpoint from your
private `train` branch into this VM and verifies every file, tokenizer included, against its manifest. Cell 8 restores
the optimizer, scheduler, random-number state and data position and continues from the next step. If that checkpoint
had already finished pretraining, cell 8 says so and trains nothing; continue with cell 9.
"""),
        code("""
# 13 · Copy this into Shared Canvas (Colab panel -> Add release). Then run cell 14 (optional) or end the runtime with cell 15
print(json.dumps({"repo": REPO_ID, "variant": VARIANT, "revision": REL["revision"], "release_id": REL["release_id"],
                  "label": "Sorrel Tiny (from scratch)", "kind": "scratch", "abilities": abilities}))
"""),
        md("""
## Optional · Sorrel Assist (fine-tuned): a more capable early assistant
A separate variant with its own picker ID, `sorrel-ft-qwen2.5-1.5b`. It QLoRA-tunes **Qwen/Qwen2.5-1.5B-Instruct**
(Apache-2.0) on the same instructions with its own tokenizer. The exact base revision and license are recorded in its
release. This one is **not from scratch**. Run cell 14 before ending the runtime in cell 15, or skip it.
"""),
        code("""
# 14 · Fine-tuned variant (QLoRA, fits a T4)
!pip -q install peft bitsandbytes accelerate
import torch
from huggingface_hub import HfApi
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
BASE = "Qwen/Qwen2.5-1.5B-Instruct"; FT_VARIANT = "sorrel-ft-qwen2.5-1.5b"
info = HfApi().model_info(BASE)
BASE_REV = info.sha; LICENSE = (info.card_data or {}).get("license")
assert LICENSE in {"apache-2.0", "mit"}, f"unexpected license {LICENSE}"
print("base", BASE, "revision", BASE_REV, "license", LICENSE)
qt = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.float16)
ftok = AutoTokenizer.from_pretrained(BASE, revision=BASE_REV)
fm = AutoModelForCausalLM.from_pretrained(BASE, revision=BASE_REV, quantization_config=qt, device_map="cuda")
fm = get_peft_model(prepare_model_for_kbit_training(fm), LoraConfig(r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
                    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]))
opt = torch.optim.AdamW([p for p in fm.parameters() if p.requires_grad], lr=2e-4)
recs = [r for r in ds["train"] if all(m.get("content") for m in r["messages"])][:800]
fm.train()
for step, r in enumerate(recs):
    # transformers 5 returns a dict (input_ids + attention_mask) by default; ask for it explicitly on every version
    enc = ftok.apply_chat_template(r["messages"], return_tensors="pt", return_dict=True).to("cuda")
    loss = fm(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], labels=enc["input_ids"]).loss
    loss.backward(); opt.step(); opt.zero_grad()
    if step % 100 == 0: print(step, float(loss))
out = f"/content/release_ft/{FT_VARIANT}"
fm.save_pretrained(out + "/adapter")
with open(out + "/release.json", "w") as f:
    json.dump({"family": "Sorrel", "variant": FT_VARIANT, "kind": "adapter", "base_model": BASE, "base_revision": BASE_REV,
               "license": LICENSE, "adapter": "LoRA r=16 (QLoRA 4-bit)", "inference_quantization": "4bit",
               "abilities": ["text chat (pretrained base)"], "data_sources": SOURCES}, f, indent=1)
FT_REL = hub.publish_release(HF_WRITE_TOKEN, REPO_ID, out, FT_VARIANT)
print(json.dumps(FT_REL, indent=1))
print("Add to Shared Canvas:", json.dumps({"repo": REPO_ID, "variant": FT_VARIANT, "revision": FT_REL["revision"],
                                            "release_id": FT_REL["release_id"], "label": "Sorrel Assist (fine-tuned)",
                                            "kind": "adapter", "abilities": ["text chat (pretrained base)"]}))
"""),
        code("""
# 15 · End this training runtime (frees the GPU and stops compute use). Always the last cell.
from google.colab import runtime
runtime.unassign()
"""),
    ]


def infer_cells(pkg: str) -> list[dict]:
    return [
        md("""
# Sorrel · infer_colab
Loads one exact release from your private Hub repo into this GPU and answers messages. Shared Canvas runs the same
module (`sorrel.serve`) through its Google Colab connection. Use this notebook to troubleshoot that connection.
"""),
        code("""
# 1 · Which release (full 40-character commit hash from train_colab cell 11)
REPO_ID = "YOUR_HF_USERNAME/sorrel"
VARIANT = "sorrel-tiny-scratch"
REVISION = "paste-the-full-commit-hash"
"""),
        code("# 2 · Install the Sorrel code\n" + INSTALL.format(pkg=pkg)),
        code("# 3 · Read-only inference token (separate from the write token)\n" + TOKENS + '''
from sorrel import hub
HF_READ_TOKEN = secret("HF_READ_TOKEN")
print(hub.check_read_token(HF_READ_TOKEN, REPO_ID) | {"user": "(hidden)"})
'''),
        code("""
# 4 · Load once per session, in inference mode, from the pinned commit
import json, os
from sorrel.serve import server
os.environ["HF_READ_TOKEN"] = HF_READ_TOKEN
print(json.dumps(server().load(REPO_ID, REVISION, VARIANT), indent=1))
"""),
        code("""
# 5 · Test a reply directly
import uuid
r = server().chat({"id": str(uuid.uuid4()), "messages": [{"role": "user", "content": "Turn these notes into a checklist: buy batteries, call the vet"}]})
print(r["content"] or r["tool_calls"]); print(r["timing"], r.get("gpu"))
"""),
    ]


def rsi_cells(pkg: str) -> list[dict]:
    return [
        md("""
# Sorrel · mini_rsi_colab
Runs the improvement experiment with the same runner as Shared Canvas's **Run improvement experiment** button.
Skill: *"start my stopwatch"* (act) vs *"how do I start my stopwatch?"* (explain). Two short rounds by default.
A measured tie or loss is a valid result. Chat in Shared Canvas stays pinned to its own release.
"""),
        code("""
# 1 · Settings
REPO_ID = "YOUR_HF_USERNAME/sorrel"
VARIANT = "sorrel-tiny-scratch"
REVISION = "paste-the-release-commit-hash"   # the parent for round 1
EXPERIMENT = "stopwatch-1"
MAX_ROUNDS, GPU_MINUTES = 2, 20
"""),
        code("# 2 · Install the Sorrel code\n" + INSTALL.format(pkg=pkg)),
        code("# 3 · Tokens: read for loading, write for saving accepted children to the private `rsi` branch\n" + TOKENS + '''
from sorrel import hub
HF_READ_TOKEN, HF_WRITE_TOKEN = secret("HF_READ_TOKEN"), secret("HF_WRITE_TOKEN")
hub.check_write_token(HF_WRITE_TOKEN, REPO_ID); hub.ensure_private_repo(HF_WRITE_TOKEN, REPO_ID)
print("tokens checked; repo is private")
'''),
        code("""
# 4 · Run (resumes from the last completed round if interrupted). To stop early WHILE it runs, create the file
#     /content/sorrel_rsi/STOP (or /content/sorrel_rsi/<EXPERIMENT>.STOP) in the Files panel; an unfinished round is
#     discarded. The run clears both files when it starts, so a leftover STOP never ends a new run.
import json
from sorrel.rsi import app_entry
def show(rec):  # heartbeats only tell Shared Canvas the kernel is alive; this notebook skips them
    if rec.get("stage") != "heartbeat":
        print(json.dumps(rec, default=str)[:400])
result = app_entry({"op": "rsi", "sub": "run", "repo": REPO_ID, "revision": REVISION, "variant": VARIANT, "experiment": EXPERIMENT,
                    "max_rounds": MAX_ROUNDS, "gpu_minutes": GPU_MINUTES, "hf_read_token": HF_READ_TOKEN,
                    "hf_write_token": HF_WRITE_TOKEN}, show)
"""),
        code("""
# 5 · What happened: parent and child revisions, proposals, scores, decisions, and the policy round two inherited
import pandas as pd
rows = result["summary"]
display(pd.DataFrame([{k: v for k, v in r.items() if k not in ("next_policy", "policy_test")} for r in rows]))
for r in rows:
    print(f"round {r['round']}: next round starts from {r['child'] or r['parent']} with policy {json.dumps(r['next_policy'])}")
    if r["policy_test"]: print("   inherited vs original policy:", r["policy_test"])
print(result["status"], "-", result["stop_reason"], "| GPU minutes:", result["gpu_minutes"])
"""),
        code("""
# 6 · LABELED DETERMINISTIC FIXTURE: the branch a real run may not take (a losing candidate is rejected)
from sorrel import rsi
store = rsi.MemoryStore()
ctl = rsi.Controller(rsi.FixtureBackend(retention_cost=0.5), store, rsi.Limits(max_rounds=1), log=lambda r: None)
led = ctl.run("fixture-reject", {"kind": "release", "revision": "a" * 40}, [])
r = led["rounds"][0]
print("FIXTURE decision:", r["decision"], "|", r["reason"]); print("parent kept:", r["next_parent"]["ref"]); print("revisions saved:", len(store.revisions))
"""),
    ]


def main() -> None:
    OUT.mkdir(exist_ok=True)
    pkg = package_b64()
    for name, cells in (("train_colab", train_cells(pkg)), ("infer_colab", infer_cells(pkg)), ("mini_rsi_colab", rsi_cells(pkg))):
        (OUT / f"{name}.ipynb").write_text(json.dumps(notebook(cells), indent=1), "utf-8")
        print("wrote", OUT / f"{name}.ipynb")


if __name__ == "__main__":
    main()
