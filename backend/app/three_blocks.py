"""Tested three.js r128 building blocks for the AI (get_3d_block). 'starter' is a complete page; every other block is
a function to paste into its script, with a line saying how to call it. tests/test_three_tools.py renders each block
inside the starter in the hidden checker, so none of them ships broken."""
from __future__ import annotations

from .code_verify import THREE_URL

STARTER = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Scene</title>
<style>html,body{{margin:0;height:100%;overflow:hidden;background:#0b1020}}</style>
<script src="{THREE_URL}"></script></head>
<body><script>
const renderer = new THREE.WebGLRenderer({{antialias: true}});
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.setSize(innerWidth, innerHeight);
renderer.outputEncoding = THREE.sRGBEncoding;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x87b8e8);
const camera = new THREE.PerspectiveCamera(55, innerWidth / innerHeight, 0.1, 1000);
camera.position.set(6, 4.5, 8);
camera.lookAt(0, 1, 0);
const updates = [];  // anything that moves: push a function (dt, t) and the loop calls it every frame
const clock = new THREE.Clock();
scene.add(new THREE.HemisphereLight(0xdfefff, 0x4a5a3a, 0.7));
const sun = new THREE.DirectionalLight(0xffffff, 1.0);
sun.position.set(8, 12, 6); sun.castShadow = true; sun.shadow.mapSize.set(1024, 1024); scene.add(sun);
const floor = new THREE.Mesh(new THREE.PlaneGeometry(40, 40), new THREE.MeshStandardMaterial({{color: 0x5f8a4a, roughness: 1}}));
floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; scene.add(floor);
// the subject: replace it with your own
const subject = new THREE.Mesh(new THREE.TorusKnotGeometry(1, 0.32, 160, 24), new THREE.MeshStandardMaterial({{color: 0xe0703a, roughness: 0.4, metalness: 0.2}}));
subject.position.y = 1.6; subject.castShadow = true; scene.add(subject);
updates.push((dt) => {{ subject.rotation.y += dt * 0.6; }});
/*BLOCKS*/
addEventListener('resize', () => {{ camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); renderer.setSize(innerWidth, innerHeight); }});
renderer.setAnimationLoop(() => {{
  const dt = Math.min(clock.getDelta(), 0.05), t = clock.elapsedTime;
  for (const f of updates) f(dt, t);
  renderer.render(scene, camera);
}});
</script></body></html>"""

ROUND_SPRITE = """function roundSprite() {
  const c = document.createElement('canvas'); c.width = c.height = 64;
  const g = c.getContext('2d'), grad = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0, 'rgba(255,255,255,1)'); grad.addColorStop(0.4, 'rgba(255,255,255,0.55)'); grad.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = grad; g.fillRect(0, 0, 64, 64);
  return new THREE.CanvasTexture(c);
}"""

BLOCKS: dict[str, dict] = {
    "starter": {
        "about": "a complete working page: renderer, camera, lights, ground, resize and an animation loop",
        "use": "Start every new 3D page from this. Replace `subject`, add more blocks where /*BLOCKS*/ is, and push anything "
               "that moves into `updates` as a function (dt, t).",
        "code": STARTER.replace("/*BLOCKS*/", "// add blocks here"),
        "demo": "",
    },
    "orbit_camera": {
        "about": "drag to orbit, wheel or pinch to zoom (OrbitControls isn't available in r128 here)",
        "use": "const orbit = orbitCamera(camera, renderer.domElement, {target: new THREE.Vector3(0, 1, 0)});",
        "code": """function orbitCamera(camera, dom, {target = new THREE.Vector3(), minDistance = 2, maxDistance = 120} = {}) {
  const sph = new THREE.Spherical().setFromVector3(camera.position.clone().sub(target));
  let drag = null, pinch = 0;
  const apply = () => {
    sph.phi = Math.min(Math.max(sph.phi, 0.1), Math.PI / 2 - 0.02);
    sph.radius = Math.min(Math.max(sph.radius, minDistance), maxDistance);
    camera.position.copy(target).add(new THREE.Vector3().setFromSpherical(sph));
    camera.lookAt(target);
  };
  dom.style.touchAction = 'none';
  dom.addEventListener('pointerdown', (e) => { drag = {x: e.clientX, y: e.clientY}; });
  addEventListener('pointerup', () => { drag = null; });
  dom.addEventListener('pointermove', (e) => {
    if (!drag) return;
    sph.theta -= (e.clientX - drag.x) * 0.006; sph.phi -= (e.clientY - drag.y) * 0.006;
    drag = {x: e.clientX, y: e.clientY}; apply();
  });
  dom.addEventListener('wheel', (e) => { e.preventDefault(); sph.radius *= Math.exp(e.deltaY * 0.001); apply(); }, {passive: false});
  dom.addEventListener('touchmove', (e) => {
    if (e.touches.length !== 2) return;
    const d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
    if (pinch) { sph.radius *= pinch / d; apply(); }
    pinch = d;
  }, {passive: true});
  dom.addEventListener('touchend', () => { pinch = 0; });
  apply();
  return {target, spherical: sph, update: apply};
}""",
        "demo": "orbitCamera(camera, renderer.domElement, {target: new THREE.Vector3(0, 1, 0)});",
    },
    "lights_day": {
        "about": "bright daylight: sky light plus a sun with soft shadows over a 50x50 area",
        "use": "lightsDay(scene);  (remove the starter's own HemisphereLight and sun first)",
        "code": """function lightsDay(scene) {
  const hemi = new THREE.HemisphereLight(0xdfefff, 0x4a5a3a, 0.65);
  const sun = new THREE.DirectionalLight(0xfff4e0, 1.1);
  sun.position.set(10, 16, 8); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, {left: -25, right: 25, top: 25, bottom: -25, near: 1, far: 70});
  sun.shadow.camera.updateProjectionMatrix(); sun.shadow.bias = -0.0005;
  scene.add(hemi, sun);
  return {hemi, sun};
}""",
        "demo": "lightsDay(scene);",
    },
    "lights_sunset": {
        "about": "warm low sun, purple shadows and soft orange fog",
        "use": "lightsSunset(scene);",
        "code": """function lightsSunset(scene) {
  const hemi = new THREE.HemisphereLight(0xffc89a, 0x3b2a4a, 0.55);
  const sun = new THREE.DirectionalLight(0xff9a5a, 1.3);
  sun.position.set(20, 7, -10); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, {left: -25, right: 25, top: 25, bottom: -25, near: 1, far: 80});
  sun.shadow.camera.updateProjectionMatrix();
  scene.add(hemi, sun);
  scene.fog = new THREE.Fog(0xf2a66b, 30, 160);
  scene.background = new THREE.Color(0xf2a66b);
  return {hemi, sun};
}""",
        "demo": "lightsSunset(scene);",
    },
    "lights_night": {
        "about": "moonlight, a deep blue fog and a dark sky (add point lights for lamps)",
        "use": "lightsNight(scene);  then e.g. const lamp = new THREE.PointLight(0xffb060, 1.5, 12); lamp.position.set(0, 2, 0); scene.add(lamp);",
        "code": """function lightsNight(scene) {
  const ambient = new THREE.AmbientLight(0x31406b, 0.7);
  const moon = new THREE.DirectionalLight(0xaac4ff, 0.7);
  moon.position.set(-8, 14, 6); moon.castShadow = true; moon.shadow.mapSize.set(1024, 1024);
  scene.add(ambient, moon);
  scene.fog = new THREE.FogExp2(0x0a1022, 0.025);
  scene.background = new THREE.Color(0x0a1022);
  return {ambient, moon};
}""",
        "demo": "lightsNight(scene); const lamp = new THREE.PointLight(0xffb060, 1.5, 12); lamp.position.set(0, 3, 2); scene.add(lamp);",
    },
    "lights_studio": {
        "about": "three-point product lighting (key, fill, rim) on a neutral background",
        "use": "lightsStudio(scene);",
        "code": """function lightsStudio(scene) {
  const key = new THREE.DirectionalLight(0xffffff, 1.2); key.position.set(5, 8, 6); key.castShadow = true;
  const fill = new THREE.DirectionalLight(0xc8d8ff, 0.45); fill.position.set(-6, 3, 4);
  const rim = new THREE.DirectionalLight(0xffffff, 0.8); rim.position.set(0, 5, -8);
  const ambient = new THREE.AmbientLight(0xffffff, 0.25);
  scene.add(key, fill, rim, ambient);
  scene.background = new THREE.Color(0x2b2f38);
  return {key, fill, rim, ambient};
}""",
        "demo": "lightsStudio(scene);",
    },
    "sky": {
        "about": "a smooth gradient sky dome (top and horizon colours)",
        "use": "skyGradient(scene, {top: 0x3a7bd5, bottom: 0xcfe8ff});  (camera.far must be over 400)",
        "code": """function skyGradient(scene, {top = 0x3a7bd5, bottom = 0xcfe8ff, radius = 400} = {}) {
  const mat = new THREE.ShaderMaterial({
    side: THREE.BackSide, depthWrite: false,
    uniforms: {top: {value: new THREE.Color(top)}, bottom: {value: new THREE.Color(bottom)}},
    vertexShader: 'varying vec3 vDir; void main() { vDir = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: 'uniform vec3 top; uniform vec3 bottom; varying vec3 vDir; void main() { float h = clamp(vDir.y * 0.5 + 0.5, 0.0, 1.0); gl_FragColor = vec4(mix(bottom, top, pow(h, 1.5)), 1.0); }'
  });
  const sky = new THREE.Mesh(new THREE.SphereGeometry(radius, 32, 16), mat);
  scene.add(sky); scene.background = null;
  return sky;
}""",
        "demo": "skyGradient(scene);",
    },
    "ground": {
        "about": "a flat ground that takes shadows, with an optional grid",
        "use": "ground(scene, {size: 60, color: 0x5f8a4a, grid: true});",
        "code": """function ground(scene, {size = 60, color = 0x5f8a4a, grid = false} = {}) {
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(size, size), new THREE.MeshStandardMaterial({color, roughness: 1}));
  mesh.rotation.x = -Math.PI / 2; mesh.receiveShadow = true; scene.add(mesh);
  if (grid) {
    const g = new THREE.GridHelper(size, size, 0x000000, 0x000000);
    g.material.opacity = 0.15; g.material.transparent = true; g.position.y = 0.01; scene.add(g);
  }
  return mesh;
}""",
        "demo": "floor.visible = false; ground(scene, {grid: true});",
    },
    "terrain": {
        "about": "rolling hills with sand, grass, rock and snow colours, plus heightAt(x, z) to stand things on it",
        "use": "const land = terrain(scene, {size: 60, height: 6}); then put objects at y = land.heightAt(x, z).",
        "code": """function terrain(scene, {size = 60, segments = 120, height = 6, seed = 7} = {}) {
  let s = seed;
  const rand = () => (s = (s * 16807) % 2147483647) / 2147483647;
  const grid = 16, lattice = [];
  for (let i = 0; i <= grid; i++) { lattice.push([]); for (let j = 0; j <= grid; j++) lattice[i].push(rand()); }
  const smooth = (a) => a * a * (3 - 2 * a);
  const noise = (x, z) => {
    let total = 0, amp = 1, freq = 1, norm = 0;
    for (let o = 0; o < 3; o++) {
      const u = ((x / size + 0.5) * freq * grid) % grid, v = ((z / size + 0.5) * freq * grid) % grid;
      const i = Math.floor(u), j = Math.floor(v), fu = smooth(u - i), fv = smooth(v - j);
      const a = lattice[i][j], b = lattice[i + 1][j], c = lattice[i][j + 1], d = lattice[i + 1][j + 1];
      total += amp * (a + (b - a) * fu + (c - a) * fv + (a - b - c + d) * fu * fv);
      norm += amp; amp *= 0.5; freq *= 2;
    }
    return total / norm;
  };
  const heightAt = (x, z) => (noise(x, z) - 0.35) * height * 1.6;
  const geo = new THREE.PlaneGeometry(size, size, segments, segments);
  geo.rotateX(-Math.PI / 2);
  const pos = geo.attributes.position, colors = [], col = new THREE.Color();
  for (let k = 0; k < pos.count; k++) {
    const y = heightAt(pos.getX(k), pos.getZ(k));
    pos.setY(k, y);
    const h = y / height;
    col.set(h < 0.05 ? 0xd8c89a : h < 0.45 ? 0x5f8f3e : h < 0.8 ? 0x7a6f62 : 0xf2f4f7);
    colors.push(col.r, col.g, col.b);
  }
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geo.computeVertexNormals();
  const mesh = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({vertexColors: true, roughness: 0.95, flatShading: true}));
  mesh.receiveShadow = true; scene.add(mesh);
  return {mesh, heightAt};
}""",
        "demo": "floor.visible = false; const land = terrain(scene); subject.position.y = land.heightAt(0, 0) + 1.6;",
    },
    "water": {
        "about": "an animated water surface with gentle waves",
        "use": "const sea = water(scene, {size: 60, level: 0}); updates.push(sea.update);",
        "code": """function water(scene, {size = 60, level = 0, color = 0x2a7fb8} = {}) {
  const geo = new THREE.PlaneGeometry(size, size, 48, 48); geo.rotateX(-Math.PI / 2);
  const mat = new THREE.MeshStandardMaterial({color, roughness: 0.25, metalness: 0.1, transparent: true, opacity: 0.85});
  const mesh = new THREE.Mesh(geo, mat); mesh.position.y = level; scene.add(mesh);
  const pos = geo.attributes.position, base = Float32Array.from(pos.array);
  const update = (dt, t) => {
    for (let k = 0; k < pos.count; k++) {
      const x = base[k * 3], z = base[k * 3 + 2];
      pos.setY(k, Math.sin(x * 0.6 + t * 1.4) * 0.12 + Math.cos(z * 0.5 + t) * 0.1);
    }
    pos.needsUpdate = true; geo.computeVertexNormals();
  };
  return {mesh, update};
}""",
        "demo": "const sea = water(scene, {level: 0.05}); updates.push(sea.update);",
    },
    "particles": {
        "about": "soft round glowing particles that drift up (sparks, fireflies, dust, snow)",
        "use": "const sparks = particles(scene, {count: 400, color: 0xfff2c0}); updates.push(sparks.update);",
        "code": ROUND_SPRITE + """
function particles(scene, {count = 400, area = 20, height = 8, color = 0xfff2c0, size = 0.25, rise = 0.4} = {}) {
  const pos = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    pos[i * 3] = (Math.random() - 0.5) * area; pos[i * 3 + 1] = Math.random() * height; pos[i * 3 + 2] = (Math.random() - 0.5) * area;
  }
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const mat = new THREE.PointsMaterial({map: roundSprite(), color, size, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending});
  const points = new THREE.Points(geo, mat); scene.add(points);
  const update = (dt) => {
    for (let i = 0; i < count; i++) { pos[i * 3 + 1] += dt * rise; if (pos[i * 3 + 1] > height) pos[i * 3 + 1] = 0; }
    geo.attributes.position.needsUpdate = true;
  };
  return {points, update};
}""",
        "demo": "const sparks = particles(scene); updates.push(sparks.update);",
    },
    "stars": {
        "about": "a round-star sky for space or night scenes",
        "use": "stars(scene, {count: 1500});",
        "code": ROUND_SPRITE + """
function stars(scene, {count = 1500, radius = 300} = {}) {
  const pos = new Float32Array(count * 3), v = new THREE.Vector3();
  for (let i = 0; i < count; i++) {
    const u = Math.random() * 2 - 1, a = Math.random() * Math.PI * 2, r = Math.sqrt(1 - u * u);  // r128 has no randomDirection()
    v.set(r * Math.cos(a), Math.abs(u), r * Math.sin(a)).multiplyScalar(radius * (0.8 + Math.random() * 0.2));
    pos.set([v.x, v.y, v.z], i * 3);
  }
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const mat = new THREE.PointsMaterial({map: roundSprite(), size: 2.2, sizeAttenuation: false, transparent: true, depthWrite: false});
  const points = new THREE.Points(geo, mat); scene.add(points);
  return points;
}""",
        "demo": "scene.background = new THREE.Color(0x050814); stars(scene);",
    },
    "forest": {
        "about": "many low-poly trees drawn in two calls (instanced), optionally standing on terrain",
        "use": "forest(scene, {count: 80, area: 40, heightAt: land.heightAt});  (heightAt is optional)",
        "code": """function forest(scene, {count = 80, area = 40, heightAt = () => 0, avoid = 4} = {}) {
  const trunks = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.12, 0.18, 1, 6), new THREE.MeshStandardMaterial({color: 0x6b4a2b, roughness: 1}), count);
  const crowns = new THREE.InstancedMesh(new THREE.ConeGeometry(0.8, 2.2, 8), new THREE.MeshStandardMaterial({color: 0x2f6b34, roughness: 0.9, flatShading: true}), count);
  const m = new THREE.Matrix4(), q = new THREE.Quaternion(), s = new THREE.Vector3(), p = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
  let n = 0;
  for (let tries = 0; n < count && tries < count * 20; tries++) {
    const x = (Math.random() - 0.5) * area, z = (Math.random() - 0.5) * area;
    if (Math.hypot(x, z) < avoid) continue;
    const y = heightAt(x, z), k = 0.7 + Math.random() * 0.8;
    q.setFromAxisAngle(up, Math.random() * Math.PI * 2);
    m.compose(p.set(x, y + 0.5 * k, z), q, s.set(k, k, k)); trunks.setMatrixAt(n, m);
    m.compose(p.set(x, y + 2.1 * k, z), q, s.set(k, k, k)); crowns.setMatrixAt(n, m);
    n++;
  }
  trunks.count = crowns.count = n; trunks.castShadow = crowns.castShadow = true;
  scene.add(trunks, crowns);
  return {trunks, crowns};
}""",
        "demo": "forest(scene, {count: 60});",
    },
    "canvas_texture": {
        "about": "draw any pattern (bricks, wood, labels) on a 2D canvas and use it as a texture",
        "use": "const tex = canvasTexture(256, 256, (g, w, h) => { g.fillStyle = '#a33'; g.fillRect(0, 0, w, h); }); "
               "new THREE.MeshStandardMaterial({map: tex});",
        "code": """function canvasTexture(width, height, draw) {
  const c = document.createElement('canvas'); c.width = width; c.height = height;
  draw(c.getContext('2d'), width, height);
  const tex = new THREE.CanvasTexture(c); tex.encoding = THREE.sRGBEncoding; tex.anisotropy = 4;
  return tex;
}""",
        "demo": """const bricks = canvasTexture(256, 256, (g, w, h) => {
  g.fillStyle = '#8a3b2a'; g.fillRect(0, 0, w, h); g.strokeStyle = '#d9c9b0'; g.lineWidth = 4;
  for (let y = 0; y < h; y += 32) { g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke();
    for (let x = (y / 32) % 2 ? 0 : 32; x < w; x += 64) { g.beginPath(); g.moveTo(x, y); g.lineTo(x, y + 32); g.stroke(); } }
});
const wall = new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2), new THREE.MeshStandardMaterial({map: bricks})); wall.position.set(-3, 1, 0); wall.castShadow = true; scene.add(wall);""",
    },
    "label": {
        "about": "a text label that always faces the camera (no font files needed)",
        "use": "const tag = label('Hello'); tag.position.set(0, 3, 0); scene.add(tag);",
        "code": """function label(text, {color = '#ffffff', background = 'rgba(0,0,0,0.55)', size = 48, height = 0.6} = {}) {
  const c = document.createElement('canvas'), g = c.getContext('2d');
  g.font = `600 ${size}px system-ui, sans-serif`;
  const w = Math.ceil(g.measureText(text).width) + size, h = Math.ceil(size * 1.6);
  c.width = w; c.height = h;
  g.font = `600 ${size}px system-ui, sans-serif`;
  g.fillStyle = background; g.fillRect(0, 0, w, h);
  g.fillStyle = color; g.textBaseline = 'middle'; g.fillText(text, size / 2, h / 2);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({map: new THREE.CanvasTexture(c), depthTest: false}));
  sprite.scale.set((w / h) * height, height, 1);
  return sprite;
}""",
        "demo": "const tag = label('Hello'); tag.position.set(0, 3.4, 0); scene.add(tag);",
    },
    "picking": {
        "about": "click or tap 3D objects (raycasting)",
        "use": "picking(camera, renderer.domElement, [mesh1, mesh2], (object, point) => { object.material.color.set(0xff0000); });",
        "code": """function picking(camera, dom, objects, onPick) {
  const ray = new THREE.Raycaster(), p = new THREE.Vector2();
  dom.addEventListener('click', (e) => {
    const r = dom.getBoundingClientRect();
    p.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(p, camera);
    const hit = ray.intersectObjects(objects, true)[0];
    if (hit) onPick(hit.object, hit.point);
  });
}""",
        "demo": "picking(camera, renderer.domElement, [subject], (object) => { object.material.color.offsetHSL(0.1, 0, 0); });",
    },
    "follow_camera": {
        "about": "a smooth third-person camera that follows a moving object",
        "use": "updates.push(followCamera(camera, player, {offset: new THREE.Vector3(0, 3, 6)}));",
        "code": """function followCamera(camera, target, {offset = new THREE.Vector3(0, 3, 6), stiffness = 4} = {}) {
  const want = new THREE.Vector3(), look = new THREE.Vector3();
  return (dt) => {
    want.copy(offset).applyQuaternion(target.quaternion).add(target.position);
    camera.position.lerp(want, 1 - Math.exp(-stiffness * dt));
    look.copy(target.position); look.y += 1; camera.lookAt(look);
  };
}""",
        "demo": "updates.push(followCamera(camera, subject));",
    },
    "keyboard_move": {
        "about": "WASD / arrow keys move and turn an object",
        "use": "updates.push(keyboardMove(player, {speed: 5}));",
        "code": """function keyboardMove(object, {speed = 5, turn = 2.5} = {}) {
  const keys = {}, fwd = new THREE.Vector3();
  addEventListener('keydown', (e) => { keys[e.code] = true; });
  addEventListener('keyup', (e) => { keys[e.code] = false; });
  return (dt) => {
    const f = (keys.KeyW || keys.ArrowUp ? 1 : 0) - (keys.KeyS || keys.ArrowDown ? 1 : 0);
    const r = (keys.KeyA || keys.ArrowLeft ? 1 : 0) - (keys.KeyD || keys.ArrowRight ? 1 : 0);
    object.rotation.y += r * turn * dt;
    fwd.set(0, 0, -1).applyQuaternion(object.quaternion);
    object.position.addScaledVector(fwd, f * speed * dt);
  };
}""",
        "demo": "updates.push(keyboardMove(subject));",
    },
    "capsule": {
        "about": "a capsule shape (CapsuleGeometry doesn't exist in r128): bodies, pills, limbs",
        "use": "const body = capsule(0.4, 1.2, new THREE.MeshStandardMaterial({color: 0x3a7bd5})); scene.add(body);",
        "code": """function capsule(radius, length, material) {
  const g = new THREE.Group();
  const body = new THREE.Mesh(new THREE.CylinderGeometry(radius, radius, length, 24, 1, true), material);
  const top = new THREE.Mesh(new THREE.SphereGeometry(radius, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2), material);
  const bottom = new THREE.Mesh(new THREE.SphereGeometry(radius, 24, 12, 0, Math.PI * 2, Math.PI / 2, Math.PI / 2), material);
  top.position.y = length / 2; bottom.position.y = -length / 2;
  g.add(body, top, bottom);
  g.traverse((m) => { if (m.isMesh) m.castShadow = true; });
  return g;
}""",
        "demo": "const pill = capsule(0.4, 1.2, new THREE.MeshStandardMaterial({color: 0x3a7bd5})); pill.position.set(3, 1.4, 0); scene.add(pill);",
    },
    "bounce": {
        "about": "simple gravity: an object falls and bounces on the floor",
        "use": "updates.push(bouncer(ball, {radius: 0.5}));",
        "code": """function bouncer(mesh, {gravity = -9.8, restitution = 0.75, floorY = 0, radius = 0.5, kick = 7} = {}) {
  const v = new THREE.Vector3();
  return (dt) => {
    v.y += gravity * dt;
    mesh.position.addScaledVector(v, dt);
    if (mesh.position.y - radius < floorY) {
      mesh.position.y = floorY + radius;
      v.y = Math.abs(v.y) * restitution;
      if (v.y < 0.8) v.y = kick;
    }
  };
}""",
        "demo": "const ball = new THREE.Mesh(new THREE.SphereGeometry(0.5, 32, 16), new THREE.MeshStandardMaterial({color: 0xffcc33})); ball.position.set(-3, 4, 1); ball.castShadow = true; scene.add(ball); updates.push(bouncer(ball));",
    },
}


def demo_page(name: str) -> str:
    """The starter with a block pasted in and used: what the tests render for each block."""
    block = BLOCKS[name]
    if name == "starter":
        return STARTER.replace("/*BLOCKS*/", "")
    return STARTER.replace("/*BLOCKS*/", block["code"] + "\n" + block["demo"])
