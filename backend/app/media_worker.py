"""Runs one downloaded picture, video or voice model once, in its own Python, then exits, which gives all its memory
back. Only plain weight files are read: never a repository's own code."""
import argparse
import json
import re
import subprocess
import tempfile
import wave
from pathlib import Path


def say(**fields):
    print(json.dumps(fields), flush=True)


def write_wav(path, samples, rate):
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype="float32").reshape(-1), -1, 1) * 32767).astype("int16").tobytes()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(rate))
        out.writeframes(pcm)


def pipeline_for(model):
    import torch
    from diffusers import DiffusionPipeline
    cuda = torch.cuda.is_available()
    variant = {"variant": "fp16"} if any(Path(model).glob("*/*.fp16.safetensors")) else {}
    pipe = DiffusionPipeline.from_pretrained(model, torch_dtype=torch.float16 if cuda else torch.float32, use_safetensors=True,
                                            local_files_only=True, trust_remote_code=False, **variant)
    if cuda:
        pipe.enable_model_cpu_offload()  # only the part in use sits in the graphics card
        for slim in ("enable_vae_slicing", "enable_attention_slicing"):
            if hasattr(pipe, slim):
                getattr(pipe, slim)()
    return pipe


def make_image(a):
    pipe = pipeline_for(a.model)
    pipe(a.prompt, width=a.width or None, height=a.height or None).images[0].save(a.result)


def make_video(a):
    pipe = pipeline_for(a.model)
    if hasattr(pipe, "enable_vae_tiling"):
        pipe.enable_vae_tiling()
    import inspect
    takes = inspect.signature(pipe.__call__).parameters
    if a.image and "image" in takes:  # an image-to-video model: the video starts from their picture
        from PIL import Image
        options = {"image": Image.open(a.image).convert("RGB"), "num_frames": a.frames}
        if "prompt" in takes:
            options["prompt"] = a.prompt
        frames = pipe(**options).frames[0]
    else:
        if a.image:
            say(stage="working", note="this video model makes videos from words only, so it used the description")
        frames = pipe(a.prompt, num_frames=a.frames).frames[0]
    with tempfile.TemporaryDirectory() as tmp:
        from PIL import Image
        import numpy as np
        for i, frame in enumerate(frames):
            picture = frame if isinstance(frame, Image.Image) else Image.fromarray((np.clip(np.asarray(frame), 0, 1) * 255).astype("uint8"))
            picture.save(Path(tmp) / f"f{i:04d}.png")
        subprocess.run([a.ffmpeg, "-y", "-v", "error", "-framerate", "8", "-i", str(Path(tmp) / "f%04d.png"), "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p", "-c:v", "libx264", a.result], check=True, timeout=300)


def make_voice(a):
    import numpy as np
    import torch
    from transformers import pipeline
    speak = pipeline("text-to-speech", model=a.model, device=0 if torch.cuda.is_available() else -1, trust_remote_code=False, model_kwargs={"use_safetensors": True})
    pieces, rate, part, parts = [], 16000, "", []
    for sentence in re.split(r"(?<=[.!?])\s+", a.prompt):
        if len(part) + len(sentence) > 300 and part:
            parts.append(part)
            part = ""
        part += " " + sentence
    parts.append(part)
    for i, text in enumerate(p for p in parts if p.strip()):
        said = speak(text.strip())
        rate = said["sampling_rate"]
        pieces += [np.asarray(said["audio"], dtype="float32").reshape(-1), np.zeros(int(rate * 0.2), dtype="float32")]
        say(stage="working", done=i + 1, total=len(parts))
    write_wav(a.result, np.concatenate(pieces), rate)


def safe_weights(model):
    """Some 3D models (Shap-E's renderer) only come as PyTorch .bin files. Those are read once here in PyTorch's
    weights-only mode, which can't run code, saved as .safetensors next to them, and the .bin goes. After that only
    .safetensors are ever loaded."""
    import torch
    from safetensors.torch import save_file
    half = any(Path(model).glob("*/*.fp16.safetensors"))  # the rest is a half-size (fp16) copy: match it, so it loads as one set
    for part in Path(model).iterdir():
        if not part.is_dir() or any(part.glob("*.safetensors")):
            continue
        for old in part.glob("*.bin"):
            weights = torch.load(old, map_location="cpu", weights_only=True)
            weights = {k: (v.half() if half and v.is_floating_point() else v).contiguous() for k, v in weights.items() if hasattr(v, "contiguous")}
            save_file(weights, str(old.with_name(old.stem + (".fp16" if half else "") + ".safetensors")), metadata={"format": "pt"})
            old.unlink()
            say(stage="working", note=f"made {part.name} safe to load")


def make_3d(a):
    """A 3D model from a picture (image-to-3D) or from words (text-to-3D), saved as an .obj mesh. The parts take turns in
    the graphics card and wait in normal memory, so it fits a 6 GB card."""
    import torch
    from diffusers.utils import export_to_obj
    safe_weights(a.model)
    pipe = pipeline_for(a.model)
    steps = 64
    if a.image:
        from PIL import Image
        picture = Image.open(a.image).convert("RGB")
        found = pipe(picture, guidance_scale=3.0, num_inference_steps=steps, frame_size=256, output_type="mesh")
    else:
        found = pipe(a.prompt, guidance_scale=15.0, num_inference_steps=steps, frame_size=256, output_type="mesh")
    export_to_obj(found.images[0], a.result)
    if torch.cuda.is_available():
        say(stage="working", note=f"peak graphics memory {torch.cuda.max_memory_allocated() / 2**30:.2f} GB")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--kind", required=True, choices=["image", "video", "voice", "3d"])
    p.add_argument("--image", default="")
    p.add_argument("--model", required=True)
    p.add_argument("--prompt", required=True)
    p.add_argument("--result", required=True)
    p.add_argument("--width", type=int, default=0)
    p.add_argument("--height", type=int, default=0)
    p.add_argument("--frames", type=int, default=16)
    p.add_argument("--ffmpeg", default="ffmpeg")
    a = p.parse_args()
    {"image": make_image, "video": make_video, "voice": make_voice, "3d": make_3d}[a.kind](a)
    say(stage="made", path=a.result)


if __name__ == "__main__":
    main()
