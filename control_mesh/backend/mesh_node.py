"""Optional laptop node: hosts a complete small model and accepts bounded inference tasks."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import uuid

import websockets


class StopCriteria:
    def __init__(self, stopped: threading.Event):
        self.stopped = stopped

    def __call__(self, input_ids, scores, **kwargs):
        return self.stopped.is_set()


async def serve() -> None:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    host = os.environ["MESH_HOST"].rstrip("/")
    if not host.startswith("wss://"):
        raise ValueError("MESH_HOST must use wss://")
    node_token = os.environ["MESH_NODE_TOKEN"]
    model_id = os.environ["MESH_MODEL_ID"]
    node_id = os.getenv("MESH_NODE_ID", f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}")
    if not torch.cuda.is_available():
        raise RuntimeError("This sample mesh inference node requires a CUDA GPU")
    quant = os.getenv("MESH_QUANTIZATION", "4bit")
    if quant not in {"4bit", "8bit"}:
        raise ValueError("MESH_QUANTIZATION must be 4bit or 8bit")
    qconfig = BitsAndBytesConfig(
        load_in_4bit=(quant == "4bit"),
        load_in_8bit=(quant == "8bit"),
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.float16,
    )
    tokenizer = AutoTokenizer.from_pretrained(model_id, trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        model_id, device_map="auto", quantization_config=qconfig,
        trust_remote_code=False, low_cpu_mem_usage=True,
    )

    async with websockets.connect(
        f"{host}/ws/mesh",
        additional_headers={"Authorization": f"Bearer {node_token}"},
        max_size=1024 * 1024,
        ping_interval=20,
    ) as ws:
        await ws.send(json.dumps({
            "type": "hello", "node_id": node_id,
            "capabilities": {"tasks": ["inference"], "model_id": model_id, "quantization": quant},
        }))
        active: dict[str, tuple[threading.Event, asyncio.Task]] = {}

        async def handle_task(message: dict) -> None:
            task_id = str(message.get("task_id", ""))
            stopped = active[task_id][0]
            try:
                if message.get("kind") != "inference":
                    raise ValueError("This node supports inference tasks only")
                payload = message.get("payload", {})
                prompt = str(payload.get("prompt", ""))
                max_tokens = min(max(int(payload.get("max_new_tokens", 256)), 1), 1024)
                if not prompt or len(prompt) > 12000:
                    raise ValueError("prompt must be 1 to 12000 characters")
                answer = await asyncio.to_thread(generate, model, tokenizer, prompt, max_tokens, torch, stopped)
                response = {"type": "task_result", "task_id": task_id, "result": {"text": answer, "model_id": model_id}}
            except Exception as exc:
                response = {"type": "task_result", "task_id": task_id, "error": str(exc)[:500]}
            try:
                await ws.send(json.dumps(response))
            finally:
                active.pop(task_id, None)

        async for raw in ws:
            message = json.loads(raw)
            if message.get("type") == "task":
                task_id = str(message.get("task_id", ""))
                if active:
                    await ws.send(json.dumps({"type": "task_result", "task_id": task_id, "error": "node busy"}))
                    continue
                stopped = threading.Event()
                task = asyncio.create_task(handle_task(message))
                active[task_id] = (stopped, task)
            elif message.get("type") == "cancel_task":
                task_id = str(message.get("task_id", ""))
                job = active.get(task_id)
                if job:
                    job[0].set()
                    try:
                        await asyncio.wait_for(asyncio.shield(job[1]), timeout=2)
                    except asyncio.TimeoutError:
                        # The process supervisor should restart this peer after an emergency CUDA hang.
                        os._exit(130)
        for stopped, task in tuple(active.values()):
            stopped.set()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2)
            except asyncio.TimeoutError:
                os._exit(130)


def generate(model, tokenizer, prompt: str, max_tokens: int, torch, stopped: threading.Event) -> str:
    from transformers import StoppingCriteriaList

    messages = [{"role": "user", "content": prompt}]
    rendered = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True) if tokenizer.chat_template else prompt
    inputs = tokenizer(rendered, return_tensors="pt")
    inputs = {key: value.to(next(model.parameters()).device) for key, value in inputs.items()}
    with torch.inference_mode():
        output = model.generate(
            **inputs,
            max_new_tokens=max_tokens,
            do_sample=False,
            pad_token_id=tokenizer.eos_token_id,
            stopping_criteria=StoppingCriteriaList([StopCriteria(stopped)]),
        )
    return tokenizer.decode(output[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True)


if __name__ == "__main__":
    asyncio.run(serve())
