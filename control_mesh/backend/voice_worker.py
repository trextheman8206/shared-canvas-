from __future__ import annotations

import traceback
from typing import Any


def _decode(path: str):
    """Any phone recording -> 16 kHz mono samples, through the bundled ffmpeg (faster-whisper's own
    PyAV decoding fails on newer PyAV releases, which left phone voice unable to transcribe anything)."""
    import subprocess

    import imageio_ffmpeg
    import numpy as np
    out = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-i", path,
                          "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode(errors="replace").strip() or "couldn't decode the recording")
    return np.frombuffer(out.stdout, dtype=np.float32)


def voice_worker_main(model_size: str, commands: Any, events: Any) -> None:
    """Persistent, separately killable local Whisper worker."""
    try:
        from faster_whisper import WhisperModel

        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        events.put({"type": "ready"})
    except Exception as exc:
        events.put({"type": "worker_error", "error": f"Whisper load failed: {exc}"})
        return

    while True:
        command = commands.get()
        if command.get("type") == "shutdown":
            return
        if command.get("type") != "transcribe":
            continue
        try:
            segments, _ = model.transcribe(_decode(command["path"]), vad_filter=True, beam_size=1)
            text = " ".join(segment.text.strip() for segment in segments).strip()
            events.put({"type": "result", "job_id": command["job_id"], "text": text})
        except Exception as exc:
            events.put({"type": "worker_error", "job_id": command["job_id"], "error": f"{exc}\n{traceback.format_exc(limit=2)}"})
