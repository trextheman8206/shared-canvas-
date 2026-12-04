"""Local Studio media process. Load the model once, write files, then release its memory."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))
from media_worker import pipeline_for, write_wav

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def process(command, timeout=180) -> None:
    subprocess.run(command, check=True, timeout=timeout, creationflags=NO_WINDOW)


def progress(i: int, total: int) -> None:
    print(json.dumps({"done": i, "total": total}), flush=True)


def podcast(job: dict, manifest: Path, output: Path) -> None:
    root = manifest.parent
    if job["model"] == "windows-voices":
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        process([str(powershell), "-NoProfile", "-NonInteractive", "-File", str(Path(__file__).with_name("notebook_voice.ps1")), str(manifest)], timeout=900)
    else:
        from kokoro_onnx import Kokoro
        pack = Path(job["model"])
        speak = Kokoro(str(pack / "kokoro-v1.0.int8.onnx"), str(pack / "voices-v1.0.bin"))
        progress(0, len(job["lines"]))  # loaded: the voice starts now
        for index, line in enumerate(job["lines"]):
            voice = "af_heart" if line["gender"] == "Female" else "am_michael"
            samples, rate = speak.create(line["text"], voice=voice, speed=1.0, lang="en-us")
            write_wav(root / f"voice-{index:03}.wav", samples, rate)
            progress(index + 1, len(job["lines"]))
    with wave.open(str(output), "wb") as merged:
        expected = None
        for index in range(len(job["lines"])):
            with wave.open(str(root / f"voice-{index:03}.wav"), "rb") as track:
                params = track.getnchannels(), track.getsampwidth(), track.getframerate()
                if not expected:
                    merged.setnchannels(params[0]); merged.setsampwidth(params[1]); merged.setframerate(params[2])
                    expected = params
                if params != expected:
                    raise ValueError("The voices returned different audio formats.")
                merged.writeframes(track.readframes(track.getnframes()))
                merged.writeframes(bytes(int(params[2] * .25) * params[0] * params[1]))


def font(size: int, bold: bool = False):
    from PIL import ImageFont
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    font_file = "segoeuib.ttf" if bold else "segoeui.ttf"
    segoe = windir / f"Fonts/{font_file}"
    if segoe.is_file():
        return ImageFont.truetype(str(segoe), size)
    return ImageFont.load_default(size=size)


def card(scene: dict, path: Path, number: int, count: int, gender: str = "") -> None:
    from PIL import Image, ImageDraw
    W, H = 1280, 720
    canvas = Image.new("RGB", (W, H), "#090d1a")
    draw = ImageDraw.Draw(canvas)

    # Main card container
    draw.rounded_rectangle((50, 40, W - 50, H - 40), radius=24, fill="#111c33", outline="#253858", width=2)

    # Brand badge
    draw.rounded_rectangle((85, 70, 295, 108), radius=10, fill="#0284c7")
    draw.text((100, 78), "OMNIBOOK STUDIO", font=font(16, bold=True), fill="white")

    # Section counter
    draw.text((W - 270, 78), f"SECTION {number:02} OF {count:02}", font=font(18, bold=True), fill="#94a3b8")

    # Title
    title = scene.get("title", f"Section {number}")
    wrapped_title = textwrap.wrap(title[:120], width=42)
    draw.multiline_text((85, 145), "\n".join(wrapped_title), font=font(34, bold=True), fill="white", spacing=6)
    title_h = len(wrapped_title) * 44

    # Body narrative
    caption = scene.get("caption", "")
    wrapped_body = textwrap.wrap(caption[:500], width=62)
    draw.multiline_text((85, 165 + title_h), "\n".join(wrapped_body), font=font(22), fill="#cbd5e1", spacing=8)

    # Speaker narration indicator
    if gender:
        draw.text((85, H - 105), f"🎙 NARRATOR: {gender.upper()} VOICE", font=font(14, bold=True), fill="#38bdf8")

    # Progress bar
    draw.rounded_rectangle((85, H - 75, W - 85, H - 69), radius=3, fill="#1e293b")
    fill_w = max(4, int((W - 170) * (number / max(count, 1))))
    draw.rounded_rectangle((85, H - 75, 85 + fill_w, H - 69), radius=3, fill="#38bdf8")

    canvas.save(path)


def frame_clip(ffmpeg: str, path: Path, seconds: float, out: Path, audio: Path | None = None) -> None:
    frames = max(1, int(round(seconds * 24)))
    if audio and audio.is_file():
        process([
            ffmpeg, "-nostdin", "-y", "-v", "error",
            "-loop", "1", "-i", str(path),
            "-i", str(audio),
            "-vf", f"zoompan=z='min(zoom+0.0003,1.05)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=24",
            "-af", f"apad=whole_dur={seconds:.2f}",
            "-t", str(seconds),
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(out)
        ], timeout=180)
    else:
        process([
            ffmpeg, "-nostdin", "-y", "-v", "error",
            "-loop", "1", "-i", str(path),
            "-vf", f"zoompan=z='min(zoom+0.0003,1.05)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=24",
            "-t", str(seconds),
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            str(out)
        ], timeout=180)


def diffusion_clip(pipe, ffmpeg: str, scene: dict, seconds: float, root: Path, out: Path, audio: Path | None = None) -> None:
    from PIL import Image, ImageDraw
    import numpy as np
    frames = pipe(scene["visual"], height=192, width=320, num_frames=16, num_inference_steps=20).frames[0]
    for index, frame in enumerate(frames):
        picture = frame.convert("RGB") if isinstance(frame, Image.Image) else Image.fromarray((np.clip(np.asarray(frame), 0, 1) * 255).astype("uint8"))
        draw = ImageDraw.Draw(picture)
        draw.rectangle((0, 157, 320, 192), fill="#142744")
        caption = "\n".join(textwrap.wrap(scene["title"][:83], width=37)[:2])
        draw.multiline_text((7, 160), caption, font=font(12), fill="white", spacing=0)
        picture.save(root / f"frame-{index:03}.png")
    if audio and audio.is_file():
        process([
            ffmpeg, "-nostdin", "-y", "-v", "error", "-framerate", "8", "-i", str(root / "frame-%03d.png"),
            "-i", str(audio),
            "-frames:v", str(len(frames)), "-af", f"apad=whole_dur={seconds:.2f}", "-t", str(seconds),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(out)
        ])
    else:
        process([
            ffmpeg, "-nostdin", "-y", "-v", "error", "-framerate", "8", "-i", str(root / "frame-%03d.png"),
            "-frames:v", str(len(frames)), "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)
        ])


ACCENTS = ["#38bdf8", "#a78bfa", "#f472b6", "#34d399", "#fbbf24", "#fb7185"]
W, H = 1280, 720
RATE = 24000


def _wrap(draw, text: str, size: int, width: int, bold: bool = False) -> list[str]:
    """Lines that fit width pixels."""
    face, lines, line = font(size, bold), [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=face) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return [*lines, line] if line else lines


def slide(scene: dict, number: int, count: int, shown: int, picture: Path | None, out: Path) -> None:
    """One slide: the section, its title, the first `shown` key points, and its picture (or a drawn panel without one)."""
    from PIL import Image, ImageDraw, ImageFilter
    accent = ACCENTS[(number - 1) % len(ACCENTS)]
    base = Image.new("RGB", (W, H), "#0b1020")
    glow = Image.new("RGB", (W, H), "#0b1020")
    ImageDraw.Draw(glow).ellipse((-200, -260, 700, 520), fill=accent)
    base = Image.blend(base, glow.filter(ImageFilter.GaussianBlur(160)), 0.22)
    draw = ImageDraw.Draw(base)
    text_w = 600
    draw.text((80, 64), f"PART {number} OF {count}", font=font(17, True), fill=accent)
    y = 100
    for line in _wrap(draw, scene.get("title", ""), 44, text_w, True)[:3]:
        draw.text((80, y), line, font=font(44, True), fill="white")
        y += 56
    y += 22
    for point in scene.get("points", [])[:shown]:
        lines = _wrap(draw, point, 27, text_w - 44)[:2]
        draw.ellipse((84, y + 12, 98, y + 26), fill=accent)
        for line in lines:
            draw.text((116, y), line, font=font(27), fill="#e2e8f0")
            y += 38
        y += 18
    # the picture, framed, on the right
    box = (730, 100, 1200, 570)
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).rounded_rectangle((box[0] + 6, box[1] + 12, box[2] + 6, box[3] + 12), radius=28, fill=150)
    base.paste(Image.new("RGB", (W, H), "#000000"), (0, 0), shadow.filter(ImageFilter.GaussianBlur(18)))
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, *mask.size), radius=28, fill=255)
    if picture and picture.is_file():
        art = Image.open(picture).convert("RGB").resize(mask.size, Image.LANCZOS)
    else:  # no picture model: a drawn panel with the part's number
        art = Image.new("RGB", mask.size, "#111a33")
        d = ImageDraw.Draw(art)
        for i in range(6):
            d.ellipse((60 + i * 30, 40 + i * 25, 420 - i * 20, 420 - i * 10), outline=accent, width=2)
        d.text((mask.size[0] // 2, mask.size[1] // 2), f"{number:02}", font=font(150, True), fill=accent, anchor="mm")
    base.paste(art, box[:2], mask)
    draw.rounded_rectangle(box, radius=28, outline=accent, width=3)
    # how far through
    draw.rounded_rectangle((80, H - 70, W - 80, H - 64), radius=3, fill="#1e293b")
    draw.rounded_rectangle((80, H - 70, 80 + max(6, int((W - 160) * number / max(count, 1))), H - 64), radius=3, fill=accent)
    base.save(out)


def _seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / w.getframerate()
    except (OSError, wave.Error, EOFError):
        return 0.0


def scene_clip(ffmpeg: str, root: Path, index: int, scene: dict, count: int, seconds: float, audio: Path | None, out: Path) -> None:
    """The slide's key points come in one by one while the narrator talks over it."""
    points = len(scene.get("points", []))
    stills = []
    for shown in range(points + 1):
        still = root / f"slide-{index:03}-{shown}.png"
        picture = root / scene["picture"] if scene.get("picture") else None
        slide(scene, index + 1, count, shown, picture, still)
        stills.append(still)
    first = min(1.6, seconds * 0.12)
    step = (seconds - first) / max(points, 1)
    timing = [first] + [step] * points
    listing = root / f"slides-{index:03}.txt"
    listing.write_text("".join(f"file '{s.name}'\nduration {d:.3f}\n" for s, d in zip(stills, timing)) + f"file '{stills[-1].name}'\n", "utf-8")
    sound = ["-i", str(audio)] if audio else ["-f", "lavfi", "-t", f"{seconds:.2f}", "-i", f"anullsrc=r={RATE}:cl=mono"]
    process([ffmpeg, "-nostdin", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), *sound,
             "-vf", "fps=24,format=yuv420p", "-af", f"apad=whole_dur={seconds:.2f}", "-t", f"{seconds:.2f}",
             "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "22",
             "-c:a", "aac", "-b:a", "128k", "-ar", str(RATE), "-ac", "1", str(out)], timeout=300)


def video(job: dict, manifest: Path, output: Path) -> None:
    ffmpeg, root = job["ffmpeg"], manifest.parent
    seconds, scenes = job["seconds"], job["scenes"]
    local_cards = job["model"] == "storyboard"
    pipe = None if local_cards else pipeline_for(job["model"])
    count = len(scenes) if local_cards else math.ceil(seconds / 2)
    voiced = bool(job.get("narrated"))  # the narration was recorded first, by the right voice's own Python
    clips = []
    for index in range(count):
        scene = scenes[min(len(scenes) - 1, index * len(scenes) // count)]
        clip = root / f"clip-{index:03}.mp4"
        audio = root / f"voice-{index:03}.wav" if local_cards else None
        audio = audio if voiced and audio and audio.is_file() else None
        if local_cards:
            spoken = _seconds(audio) if audio else 0.0
            length = spoken + 0.9 if spoken else max(4.0, seconds / count)
            scene_clip(ffmpeg, root, index, scene, len(scenes), length, audio, clip)
        else:
            line = root / f"voice-{min(index, len(scenes) - 1):03}.wav"
            diffusion_clip(pipe, ffmpeg, scene, min(2, seconds - 2 * index), root, clip, audio=line if voiced and line.is_file() else None)
        clips.append(f"file '{clip.name}'\n")
        progress(index + 1, count)
    concat = root / "clips.txt"
    concat.write_text("".join(clips), encoding="ascii")
    process([ffmpeg, "-nostdin", "-y", "-v", "error", "-f", "concat", "-safe", "1", "-i", str(concat), "-c", "copy",
             "-movflags", "+faststart", str(output)], timeout=900)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    job = json.loads(args.manifest.read_text("utf-8"))
    {"voice": podcast, "video": video}[job["kind"]](job, args.manifest, args.output)


if __name__ == "__main__":
    main()
