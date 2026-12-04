# Sorrel first run: your private model on your Colab GPU, chatting in Shared Canvas

**Sorrel** is the model family. **Sorrel Tiny (from scratch)** (`sorrel-tiny-scratch`) starts from random weights.
**Sorrel Assist** (`sorrel-ft-qwen2.5-1.5b`) is a separately labeled QLoRA fine-tune of Qwen2.5-1.5B-Instruct (Apache-2.0).
Weights live only in your private Hugging Face repo and in the Colab VM. The laptop keeps release IDs and encrypted sign-ins.

## 1. Hugging Face: private repo and two tokens (once)
1. Go to <https://huggingface.co/new>. Set **Owner** to your account, **Model name** to `sorrel`, and **Visibility** to **Private**, then click **Create model**.
2. Go to <https://huggingface.co/settings/tokens>, click **Create new token**, choose **Fine-grained**, and name it `sorrel-write`.
   Under **Repositories permissions**, select `<you>/sorrel` and tick **Write access to contents/settings of selected repos**.
   Click **Create token** and copy it.
3. Create a second token: **Create new token → Fine-grained**, named `sorrel-read`. Select `<you>/sorrel` and tick only
   **Read access to contents of selected repos**. Click **Create token** and copy it.

## 2. Train in Colab (about 30 minutes on a T4)
1. Go to <https://colab.research.google.com>, choose **File → Upload notebook**, and pick
   `C:\path\to\Shared Canvas\Sorrel\notebooks\train_colab.ipynb`.
2. Choose **Runtime → Change runtime type → T4 GPU** (L4 or A100 if your plan has them), then **Save**.
3. Click the **key icon** (Secrets) on the left, then **+ Add new secret**. Add `HF_WRITE_TOKEN` and `HF_READ_TOKEN`, and switch on **Notebook access** for both.
4. Run cells **1–13** in order. Cell 4 stops before uploading anything unless the repo is private. Cell 11 prints the
   release, and its last line shows `"blocked": true` for an anonymous read. Copy the JSON line that **cell 13** prints.
5. Run **cell 15** (the last cell) to end the training runtime. Cell 14 is the optional fine-tuned Sorrel Assist.
- **Your own data:** in the Files panel, make a folder `/content/my_data` and upload `.txt`/`.md` files (prose) or
  `.jsonl` files (`{"messages":[...]}`, `{"prompt","response"}` or `{"instruction","input","output"}`) before cell 5.
  Shared Canvas chats are used only if you export them and put them there.
- **Resume:** start a fresh runtime, set `RESUME = True` in cell 1, run cells 1–8 (cell 6 must run with RESUME on, to
  fetch the checkpoint and its tokenizer), then continue with cells 9–13. The notebook fetches the newest checkpoint
  from the `train` branch, checks it against its manifest, and continues from the next step. If pretraining had already
  finished, cell 8 says so and trains nothing.

## 3. Connect Shared Canvas (once)
1. **Enable the Colab API** in the Google Cloud project your Gmail sign-in already uses:
   <https://console.cloud.google.com/apis/library/colaboratory.googleapis.com?project=local-ai-computer-use>, then click **Enable**.
2. Restart Shared Canvas so it picks up the new provider. Close the window, choose **Stay signed in** or **Sign out**,
   then open the **Shared Canvas** desktop shortcut. The shortcut runs:
   `"C:\path\to\Shared Canvas\backend\.venv\Scripts\pythonw.exe" "C:\path\to\Shared Canvas\app_window.py"`
3. Type `/colab panel` in Shared Canvas chat. The Colab panel opens in your browser at `http://127.0.0.1:8000/colab`
   (sign in to Shared Canvas there once if it asks; it returns you to the panel).
   - Click **Sign in to Google for Colab** and approve **Colab** access in the browser. It reuses your Gmail OAuth client.
   - Paste the **read** token and click **Save read token**. The **write** token is needed only for improvement experiments.
     Tokens go only in these hidden fields, never in chat.
   - Open **Add release**, paste the JSON from cell 13, and click **Add release**.
   - Everything except tokens also works from chat: `/colab signin`, `/colab add {json}`, `/colab connect`,
     `/colab releases`, `/colab use <id>`, `/colab rollback`, `/colab test`, `/colab experiment 2 20`,
     `/colab experiment stop`, `/colab stop`.
4. In the model picker, under **Google Colab**, choose **Sorrel Tiny (from scratch) · xxxxxxxx**. The status goes through
   Connect → Loading model → Ready. Send a message. Then click **Run capability test** in the panel (or type
   `/colab test`), which switches on tool use in the picker once it passes.

## 4. Any other model
- **On the Colab GPU (any Hugging Face chat or vision model):** type `/colab model Qwen/Qwen3-8B` (or use **Run any
  Hugging Face model** in the panel), then choose it under **Google Colab** in the model list. Colab downloads it into its
  own VM and picks 16-bit, 8-bit or 4-bit to fit the GPU; nothing is downloaded to this laptop. It sees your chat, your
  pictures (vision models) and Shared Canvas's tools. Gated models (Llama, Gemma…) need a read token that is allowed to
  read them. Models that need their own code: `/colab model owner/name --trust` (only if you trust the authors).
  `/colab test` checks reply, tools and vision, and `/colab remove <name>` takes one off the list.
- **On this laptop:** **Models → search** now finds every kind of model. One that isn't published as GGUF is offered as
  its most-downloaded GGUF build (for example Qwen/Qwen3-8B → unsloth/Qwen3-8B-GGUF), so **Download** works for it.
  Vision add-on files (`mmproj`) are recognised however they're named, so they're no longer offered or listed as models.

## 5. Day to day
- **Stop the GPU:** click **Stop GPU runtime** in the panel, or type `/colab stop`. **Reconnect** reloads the same pinned revision.
- **Session ended:** your message stays in the chat. Click **Reconnect** (or type `/colab reconnect`), then retry. A
  retried stopwatch request isn't performed twice.
- **Improvement experiment:** in the panel, choose the skill, rounds and GPU minutes, then click **Run improvement
  experiment**. You can also use `mini_rsi_colab.ipynb`. Accepted children appear under Releases with **Use this
  release**, **Compare** and **Roll back**.
- **Troubleshooting:** `infer_colab.ipynb` loads a release by its commit hash and answers a test message right in Colab.

## Where things are
| What | Where |
|---|---|
| Weights, tokenizer and config (release) | `https://huggingface.co/<you>/sorrel/tree/release/sorrel-tiny-scratch` (branch `release`) |
| Resumable checkpoints | branch `train`, `checkpoints/<run>/step-*` |
| Experiment children and ledgers | branch `rsi`, `experiments/<name>/` |
| Release ID | `sorrel-tiny-scratch@<full 40-character commit hash>` |
| On Windows | `%LOCALAPPDATA%\SharedCanvas\colab.dpapi` (encrypted Google + HF sign-ins) and `...\colab\releases.json` (release IDs, labels, scores). **0 bytes of weights.** |
