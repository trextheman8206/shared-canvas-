"""Ready-made code for what tends to stump a small local model, and what the AI has learned from its own mistakes."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .chats import owner_key

CODE_WORDS = re.compile(r"\b(code|coding|html|javascript|js|css|python|rust|three\.?js|threejs|3d|asset|cargo|script|program|website|web ?page|web ?app|game|calculator|snake|tetris|pong|landing page)\b", re.I)
MAX_LESSONS = 80
LESSONS_SHOWN = 4

SNIPPETS: dict[str, tuple[str, str]] = {
    "page": ("A full page that fits phones and laptops", """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>My app</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; font: 16px/1.5 system-ui, sans-serif; background: #111; color: #eee; }
  button { font: inherit; padding: 8px 14px; border-radius: 8px; border: 0; background: #22d3ee; color: #000; cursor: pointer; }
</style>
</head>
<body>
  <main id="app"></main>
  <script>
    const app = document.getElementById("app");
    app.textContent = "Hello";
  </script>
</body>
</html>"""),
    "game_loop": ("A canvas game loop with steady speed, sized to the window", """const canvas = document.querySelector("canvas");
const ctx = canvas.getContext("2d");
function fit() { canvas.width = innerWidth; canvas.height = innerHeight; }
addEventListener("resize", fit); fit();
let last = performance.now();
function frame(now) {
  const dt = Math.min(0.05, (now - last) / 1000);  // seconds since the last frame, capped so a pause can't teleport things
  last = now;
  update(dt);
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  draw(ctx);
  requestAnimationFrame(frame);
}
function update(dt) { /* move things by speed * dt */ }
function draw(ctx) { /* draw things */ }
requestAnimationFrame(frame);"""),
    "keyboard_touch": ("Keyboard and touch controls together", """const held = new Set();
addEventListener("keydown", (e) => { held.add(e.key); if (e.key.startsWith("Arrow") || e.key === " ") e.preventDefault(); });
addEventListener("keyup", (e) => held.delete(e.key));
const pointer = { x: 0, y: 0, down: false };
canvas.style.touchAction = "none";
canvas.addEventListener("pointerdown", (e) => { pointer.down = true; pointer.x = e.offsetX; pointer.y = e.offsetY; canvas.setPointerCapture(e.pointerId); });
canvas.addEventListener("pointermove", (e) => { pointer.x = e.offsetX; pointer.y = e.offsetY; });
canvas.addEventListener("pointerup", () => { pointer.down = false; });
// In update(): if (held.has("ArrowLeft")) player.x -= player.speed * dt;"""),
    "collide": ("Collisions: rectangles and circles", """const rectsHit = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
const circlesHit = (a, b) => Math.hypot(a.x - b.x, a.y - b.y) < a.r + b.r;
const clamp = (v, low, high) => Math.max(low, Math.min(high, v));
function circleHitsRect(c, r) {
  const nx = clamp(c.x, r.x, r.x + r.w), ny = clamp(c.y, r.y, r.y + r.h);
  return Math.hypot(c.x - nx, c.y - ny) < c.r;
}"""),
    "snake": ("A whole working Snake game: a good base for grid games", """<!doctype html><html><body style="margin:0;background:#111;display:grid;place-items:center;height:100vh">
<canvas id="c" width="400" height="400" style="background:#000;max-width:100%"></canvas>
<script>
const c = document.getElementById("c").getContext("2d"), size = 20, cells = 20;
let snake, dir, next, food, timer;
function reset() { snake = [{ x: 10, y: 10 }]; dir = { x: 1, y: 0 }; next = dir; placeFood(); }
function placeFood() {
  do { food = { x: Math.floor(Math.random() * cells), y: Math.floor(Math.random() * cells) }; }
  while (snake.some((s) => s.x === food.x && s.y === food.y));
}
function step() {
  dir = next;
  const head = { x: snake[0].x + dir.x, y: snake[0].y + dir.y };
  if (head.x < 0 || head.y < 0 || head.x >= cells || head.y >= cells || snake.some((s) => s.x === head.x && s.y === head.y)) return reset();
  snake.unshift(head);
  if (head.x === food.x && head.y === food.y) placeFood(); else snake.pop();
  c.clearRect(0, 0, 400, 400);
  c.fillStyle = "#ef4444"; c.fillRect(food.x * size, food.y * size, size - 1, size - 1);
  c.fillStyle = "#22c55e"; for (const s of snake) c.fillRect(s.x * size, s.y * size, size - 1, size - 1);
}
const turns = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };
addEventListener("keydown", (e) => { const t = turns[e.key]; if (t && t[0] !== -dir.x && t[1] !== -dir.y) { next = { x: t[0], y: t[1] }; e.preventDefault(); } });
reset(); setInterval(step, 120);
</script></body></html>"""),
    "storage_safe": ("Saving safely: tools can't always use browser storage", """// Inside a Shared Canvas tool, keep data with CW.set("key", value) and read CW.state.key.
// Anywhere else, storage may be blocked, so never assume it works:
function load(key, fallback) { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } }
function save(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* it just won't be remembered */ } }"""),
    "canvas_tool": ("The bones of a Shared Canvas tool the AI can also use", """<!doctype html><html><head><meta name="cw-icon" content="🧩"><title>My tool</title></head><body>
<input id="note"><script>
const MANIFEST = { name: "My tool", description: "What it's for.", elements: { note: { type: "text", description: "The note" } }, actions: {} };
CW.ready(MANIFEST, { note: "" });
const box = document.getElementById("note");
const show = () => { box.value = CW.state.note ?? ""; };
CW.onApply(show); show();
box.oninput = () => CW.set("note", box.value);
box.onfocus = () => CW.focus("note", true);
box.onblur = () => CW.focus("note", false);
</script></body></html>"""),
    "beep": ("Sound without any files", """let audio;
function beep(frequency = 440, seconds = 0.15) {
  audio ??= new AudioContext();  // browsers only allow this after a tap or click
  const tone = audio.createOscillator(), level = audio.createGain();
  tone.frequency.value = frequency;
  level.gain.setValueAtTime(0.2, audio.currentTime);
  level.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + seconds);
  tone.connect(level).connect(audio.destination);
  tone.start(); tone.stop(audio.currentTime + seconds);
}"""),
    "bar_chart": ("A bar chart with no library", """function barChart(canvas, rows) {  // rows: [{ label, value }]
  const c = canvas.getContext("2d"), top = Math.max(...rows.map((r) => r.value), 1), w = canvas.width / rows.length;
  c.clearRect(0, 0, canvas.width, canvas.height);
  c.font = "12px sans-serif"; c.textAlign = "center";
  rows.forEach((r, i) => {
    const h = (r.value / top) * (canvas.height - 30);
    c.fillStyle = "#22d3ee"; c.fillRect(i * w + 4, canvas.height - 18 - h, w - 8, h);
    c.fillStyle = "#888"; c.fillText(r.label, i * w + w / 2, canvas.height - 4);
  });
}"""),
    "drag": ("Dragging things with a finger or mouse", """function draggable(el) {
  el.style.touchAction = "none"; el.style.position = "absolute";
  let dx = 0, dy = 0;
  el.addEventListener("pointerdown", (e) => { dx = e.clientX - el.offsetLeft; dy = e.clientY - el.offsetTop; el.setPointerCapture(e.pointerId); });
  el.addEventListener("pointermove", (e) => { if (el.hasPointerCapture(e.pointerId)) { el.style.left = `${e.clientX - dx}px`; el.style.top = `${e.clientY - dy}px`; } });
}"""),
    "table_sort": ("A table that sorts when you tap a heading", """function table(root, rows) {  // rows: array of objects with the same keys
  const keys = Object.keys(rows[0] || {});
  let by = keys[0], up = true;
  function draw() {
    const sorted = [...rows].sort((a, b) => (a[by] > b[by] ? 1 : a[by] < b[by] ? -1 : 0) * (up ? 1 : -1));
    const t = document.createElement("table");
    const head = t.insertRow();
    for (const k of keys) { const th = document.createElement("th"); th.textContent = k; th.onclick = () => { up = by === k ? !up : true; by = k; draw(); }; head.append(th); }
    for (const r of sorted) { const tr = t.insertRow(); for (const k of keys) tr.insertCell().textContent = r[k]; }
    root.replaceChildren(t);
  }
  draw();
}"""),
    "gdscript_player": ("Godot 4: a 2D player that moves", """extends CharacterBody2D

@export var speed: float = 200.0

func _physics_process(_delta: float) -> void:
    velocity = Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down") * speed
    move_and_slide()"""),
    "gdscript_fps": ("Godot 4: a 3D walker with mouse look", """extends CharacterBody3D

@export var speed: float = 5.0
@export var jump: float = 4.5
@export var look: float = 0.003
@onready var camera: Camera3D = $Camera3D
var gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity")

func _ready() -> void:
    Input.mouse_mode = Input.MOUSE_MODE_CAPTURED

func _unhandled_input(event: InputEvent) -> void:
    if event is InputEventMouseMotion:
        rotate_y(-event.relative.x * look)
        camera.rotate_x(-event.relative.y * look)
        camera.rotation.x = clamp(camera.rotation.x, -1.4, 1.4)

func _physics_process(delta: float) -> void:
    if not is_on_floor():
        velocity.y -= gravity * delta
    elif Input.is_action_just_pressed("ui_accept"):
        velocity.y = jump
    var input := Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")
    var direction := (transform.basis * Vector3(input.x, 0, input.y)).normalized()
    velocity.x = direction.x * speed
    velocity.z = direction.z * speed
    move_and_slide()"""),
    "blender_cleanup": ("Blender: start with an empty scene, and add a material", """import bpy
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete()
bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1))
thing = bpy.context.active_object
material = bpy.data.materials.new("Red")
material.use_nodes = True
material.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (1, 0, 0, 1)
thing.data.materials.append(material)
result = {"objects": [o.name for o in bpy.data.objects]}"""),
    "threejs_scene": ("Three.js r128 3D scene starter using window.ASSET_KIT sky, terrain, shadows & animation", """<!doctype html><html><head><meta charset="utf-8"><title>3D Scene</title>
<style>html,body{margin:0;height:100%;overflow:hidden;background:#0b1120}</style>
<script crossorigin="anonymous" src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
</head><body><script>
const K = window.ASSET_KIT, scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(44, innerWidth / innerHeight, 0.1, 160);
camera.position.set(2, 4.5, 9.5); camera.lookAt(0, 1.2, 0);
const renderer = new THREE.WebGLRenderer({ antialias: true }); renderer.setSize(innerWidth, innerHeight); document.body.appendChild(renderer.domElement);
const env = K ? K.setupLighting(THREE, renderer, scene, "sunset") : null;
if (K) { scene.add(K.terrain(THREE, 28, 1.2)); const hero = K.pineCanopy(THREE, { trunkH: 4.0, baseR: 1.3 }); scene.add(hero.group); }
let last = performance.now();
function loop(now) { const dt = Math.min(0.05, (now - last) * 0.001); last = now; if (env) env.update(dt, now * 0.001); renderer.render(scene, camera); requestAnimationFrame(loop); }
requestAnimationFrame(loop);
</script></body></html>"""),
    "threejs_asset": ("Modular window.ASSETS 3D character/building/prop component using window.ASSET_KIT", """window.ASSETS = window.ASSETS || {};
window.ASSETS["watchtower"] = {
  meta: { name: "watchtower", kind: "building", mode: "3d" },
  create(THREE) {
    const K = window.ASSET_KIT, g = new THREE.Group();
    const stone = K ? K.mat(THREE, "stone", { color: 0x7c8594 }) : new THREE.MeshStandardMaterial({ color: 0x7c8594 });
    const wood = K ? K.mat(THREE, "wood", { color: 0x563218 }) : new THREE.MeshStandardMaterial({ color: 0x563218 });
    const base = new THREE.Mesh(new THREE.CylinderGeometry(0.95, 1.15, 2.8, 12), stone); base.position.y = 1.4; base.castShadow = base.receiveShadow = true;
    const roof = K ? K.shingledRoof(THREE, 2.2, 1.1, 2.2, 0.25, [0xb45309, 0x9a3412], wood, stone, 12) : new THREE.Mesh(new THREE.ConeGeometry(1.3, 1.1, 12), wood);
    roof.position.y = 2.8;
    g.add(base, roof); g.userData.rot = 0; return g;
  },
  update(obj, dt, t) { obj.rotation.y = Math.sin(t * 0.3) * 0.04; }
};"""),
    "python_script_test": ("Clean typed Python module with dataclass and self-check asserts", """from dataclasses import dataclass

@dataclass
class TaskItem:
    title: str
    done: bool = False

def pending_titles(items: list[TaskItem]) -> list[str]:
    return [item.title for item in items if not item.done]

if __name__ == "__main__":
    sample = [TaskItem("Build"), TaskItem("Ship", True)]
    assert pending_titles(sample) == ["Build"]
    print("ok")"""),
    "rust_struct_tests": ("Idiomatic Rust 2021 struct with Result handling and #[cfg(test)] unit tests", """#[derive(Debug, PartialEq)]
pub struct Counter { value: i32 }

impl Counter {
    pub fn new(start: i32) -> Self { Self { value: start } }
    pub fn step(&mut self, delta: i32) -> Result<i32, &'static str> {
        self.value = self.value.checked_add(delta).ok_or("overflow")?;
        Ok(self.value)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn test_step() {
        let mut c = Counter::new(2);
        assert_eq!(c.step(3), Ok(5));
    }
}"""),
}

SNIPPET_TOOL = {
    "name": "get_snippet",
    "description": "Get a piece of ready-made code that's known to work, to copy into what you're writing. Use one whenever you're unsure how to write something. Names: " + ", ".join(f"{name} ({about})" for name, (about, _) in SNIPPETS.items()),
    "parameters": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string", "enum": list(SNIPPETS)}}},
}


def get_snippet(name: str) -> dict:
    found = SNIPPETS.get(name)
    return {"ok": True, "code": found[1]} if found else {"ok": False, "error": f"No snippet called {name}. They are: {', '.join(SNIPPETS)}"}


class CodeLessons:
    """Mistakes the AI made and fixed, per person, brought up again when something similar comes along."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, actor: str | None) -> Path:
        return self.root / f"{owner_key(actor)}.json"

    def read(self, actor: str | None) -> list[str]:
        try:
            return json.loads(self._path(actor).read_text("utf-8"))
        except (OSError, ValueError):
            return []

    def add(self, actor: str | None, lesson: str) -> None:
        lesson = " ".join(str(lesson).split())[:500]
        if not lesson:
            return
        kept = [item for item in self.read(actor) if item != lesson]
        kept.append(lesson)
        self.root.mkdir(parents=True, exist_ok=True)
        self._path(actor).write_text(json.dumps(kept[-MAX_LESSONS:]), "utf-8")

    def relevant(self, actor: str | None, text: str) -> list[str]:
        """The ones sharing the most words with what's asked, and otherwise the latest."""
        words = {w for w in re.findall(r"[a-z]{4,}", text.lower())}
        lessons = self.read(actor)
        ranked = sorted(enumerate(lessons), key=lambda pair: (len(words & set(re.findall(r"[a-z]{4,}", pair[1].lower()))), pair[0]), reverse=True)
        return [lesson for _, lesson in ranked[:LESSONS_SHOWN]]


def coding_note(lessons: list[str]) -> str:
    note = ("\n\nWhen writing or debugging code in Shared Canvas:\n"
            "- Inspect & edit surgically with `inspect_project`, `read_code_lines`, `search_code`, and `patch_code`.\n"
            "- Validate before claiming done: use `run_python` for Python, `check_rust` for Rust, `run_js_check` + preview `run_code` for HTML/JS/Three.js.\n"
            "- For 3D worlds/characters/buildings/trees, call `list_asset_kit`, build focused parts with `write_asset`, and assemble with `build_scene`.\n"
            "- Use `get_snippet` whenever unsure of a verified pattern. Never say code works without running/checking it cleanly.")
    if lessons:
        note += "\nMistakes you made before and how you fixed them, so you don't repeat them:\n" + "\n".join(f"- {item}" for item in lessons)
    return note


def check_python(code: str) -> list[dict]:
    """Looks for mistakes without running anything."""
    try:
        compile(code, "code", "exec", dont_inherit=True)
    except SyntaxError as e:
        return [{"line": e.lineno or 0, "column": e.offset or 0, "message": e.msg or "Syntax error"}]
    except ValueError as e:
        return [{"line": 0, "column": 0, "message": str(e)}]
    return []
