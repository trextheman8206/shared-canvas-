"""Kokoro kept loaded while you're in a call, so each sentence is spoken without loading the voice again.

Runs in Kokoro's own Python (notebook-voice/runtime-…). One JSON request per line on stdin:
{"text": "...", "voice": "af_heart", "speed": 1.0, "out": "path.wav"}  or  {"list": true}
and one JSON answer per line on stdout. It ends when stdin closes.
A voice can also be a mix of two: "mix:af_heart:70:am_michael" is 70% Heart and 30% Michael (the voice studio's own voices).
"""
import json
import sys
import wave
from pathlib import Path

import numpy as np
from kokoro_onnx import Kokoro


def main() -> None:
    pack = Path(sys.argv[1])
    speak = Kokoro(str(pack / "kokoro-v1.0.int8.onnx"), str(pack / "voices-v1.0.bin"))
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        try:
            ask = json.loads(line)
            if ask.get("list"):
                print(json.dumps({"voices": sorted(speak.get_voices())}), flush=True)
                continue
            voice = ask.get("voice") or "af_heart"
            style, base = voice, voice
            if voice.startswith("mix:"):
                _, first, share, second = voice.split(":")
                w = max(0, min(100, int(share))) / 100
                style, base = speak.get_voice_style(first) * w + speak.get_voice_style(second) * (1 - w), first
            samples, rate = speak.create(str(ask["text"])[:600], voice=style, speed=max(0.5, min(2.0, float(ask.get("speed") or 1.0))),
                                         lang="en-gb" if base[:1] == "b" else "en-us")
            pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
            with wave.open(ask["out"], "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(rate)
                out.writeframes(pcm)
            print(json.dumps({"ok": True, "seconds": round(len(samples) / rate, 2)}), flush=True)
        except Exception as e:  # one bad sentence doesn't end the call
            print(json.dumps({"ok": False, "error": str(e)[:300]}), flush=True)


if __name__ == "__main__":
    main()
