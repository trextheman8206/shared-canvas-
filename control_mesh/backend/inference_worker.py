from __future__ import annotations

import queue
import threading
import traceback
from typing import Any


class CancelCriteria:
    """Transformers stopping criterion backed by a local threading event."""

    def __init__(self, event: threading.Event):
        self.event = event

    def __call__(self, input_ids: Any, scores: Any, **kwargs: Any) -> bool:
        return self.event.is_set()


def worker_main(model_id: str, quantization: str, cache_dir: str, commands: Any, events: Any, cancel_event: Any) -> None:
    """Long-lived isolated worker; parent owns this process and can terminate it on STOP."""
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available; install a matching PyTorch CUDA build or use a supported backend")
        if quantization not in {"4bit", "8bit"}:
            raise ValueError("quantization must be 4bit or 8bit")

        config = None
        if quantization == "4bit":
            compute = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
            config = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=compute,
            )
        else:
            config = BitsAndBytesConfig(load_in_8bit=True)

        tokenizer = AutoTokenizer.from_pretrained(model_id, cache_dir=cache_dir, trust_remote_code=False)
        model = AutoModelForCausalLM.from_pretrained(
            model_id,
            cache_dir=cache_dir,
            device_map="auto",
            quantization_config=config,
            trust_remote_code=False,
            low_cpu_mem_usage=True,
        )
        events.put({"type": "ready", "model_id": model_id, "quantization": quantization})
    except Exception as exc:
        events.put({"type": "worker_error", "error": f"Model load failed: {exc}"})
        return

    from transformers import StoppingCriteriaList, TextIteratorStreamer

    class CountingStreamer(TextIteratorStreamer):
        def put(self, value: Any) -> None:
            if self.skip_prompt and self.next_tokens_are_prompt:
                self.next_tokens_are_prompt = False
                return
            if value is not None:
                events.put({"type": "token_count", "job_id": active_job_id[0], "count": int(value.shape[-1])})
            super().put(value)

    active_job_id = [None]
    while True:
        command = commands.get()
        if command.get("type") == "shutdown":
            return
        if command.get("type") != "generate":
            continue

        job_id = command["job_id"]
        active_job_id[0] = job_id
        cancel_event.clear()
        stopped = threading.Event()
        monitor_done = threading.Event()

        def monitor_cancel() -> None:
            while not monitor_done.is_set():
                if cancel_event.wait(0.05):
                    stopped.set()
                    return

        prompt = command["prompt"]
        try:
            messages = [{"role": "user", "content": prompt}]
            if getattr(tokenizer, "chat_template", None):
                rendered = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
            else:
                rendered = prompt
            inputs = tokenizer(rendered, return_tensors="pt")
            device = next(model.parameters()).device
            inputs = {key: value.to(device) for key, value in inputs.items()}
            streamer = CountingStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True, timeout=1.0)
            cancel_monitor = threading.Thread(target=monitor_cancel, daemon=True)
            cancel_monitor.start()
            generation = threading.Thread(
                target=model.generate,
                kwargs={
                    **inputs,
                    "streamer": streamer,
                    "max_new_tokens": command["max_new_tokens"],
                    "do_sample": command["temperature"] > 0,
                    "temperature": max(command["temperature"], 0.01),
                    "stopping_criteria": StoppingCriteriaList([CancelCriteria(stopped)]),
                    "pad_token_id": tokenizer.eos_token_id,
                },
                daemon=True,
            )
            generation.start()
            while generation.is_alive():
                try:
                    piece = next(streamer)
                    if piece:
                        events.put({"type": "token", "job_id": job_id, "text": piece})
                except (queue.Empty, StopIteration):
                    if not generation.is_alive():
                        break
            generation.join(timeout=0.2)
            # Drain streamer tail after generation closes it.
            try:
                while True:
                    piece = next(streamer)
                    if piece:
                        events.put({"type": "token", "job_id": job_id, "text": piece})
            except (queue.Empty, StopIteration):
                pass
            monitor_done.set()
            events.put({"type": "done", "job_id": job_id, "cancelled": cancel_event.is_set()})
        except Exception as exc:
            monitor_done.set()
            events.put({"type": "generation_error", "job_id": job_id, "error": f"{exc}\n{traceback.format_exc(limit=2)}"})
