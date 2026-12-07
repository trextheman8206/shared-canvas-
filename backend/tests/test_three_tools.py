"""The 3D coding tools: the r128 checker, scene measurements and framing, and every building block rendered for real."""
from __future__ import annotations

import pytest

from app import three_tools
from app.code_verify import THREE_URL, Verifier
from app.three_blocks import BLOCKS, STARTER, demo_page


def page(body: str) -> str:
    return f'<!doctype html><html><head><script src="{THREE_URL}"></script></head><body><script>\n{body}\n</script></body></html>'


def test_r128_facts_come_from_three_itself():
    assert three_tools.lookup("BufferGeometry")["ok"] and "setAttribute" in three_tools.lookup("BufferGeometry")["methods"]
    miss = three_tools.lookup("CapsuleGeometry")
    assert not miss["ok"] and "r139" in miss["error"]
    assert "BoxGeometry" in three_tools.lookup("BoxGeomtry")["did_you_mean"]


def test_checker_catches_what_small_models_get_wrong():
    code = page("""import * as THREE from 'three';
const scene = new THREE.Scene();
const renderer = new THREE.WebGLRenderer();
renderer.outputColorSpace = THREE.SRGBColorSpace;
const body = new THREE.Mesh(new THREE.CapsuleGeometry(1, 2), new THREE.MeshStandardMaterial());
const controls = new THREE.OrbitControls(camera, renderer.domElement);
scene.add(body);""")
    res = three_tools.check_code(code)
    text = " ".join(e["message"] for e in res["errors"])
    assert not res["ok"]
    for expected in ("can't load here", "CylinderGeometry", "orbit_camera", "outputEncoding", "renders black", "appendChild", "renderer.render"):
        assert expected in text, expected
    capsule = next(e for e in res["errors"] if "CapsuleGeometry" in e["message"] or "r139" in e["message"])
    assert capsule["line"] == 6, "errors point at their line"


def test_invented_methods_are_caught():
    code = page("const pts = new THREE.Points(new THREE.BufferGeometry(), new THREE.PointsMaterial());\n"
                "pts.geometry.addPoints([1, 2, 3]);\nscene.add(pts);\nmesh.position.set(1, 2, 3);\ncamera.lookAt(0, 0, 0);")
    msgs = [e for e in three_tools.check_code(code)["errors"] if e["kind"] == "api"]
    assert len(msgs) == 1 and "setFromPoints" in msgs[0]["message"] and msgs[0]["line"] == 3, msgs


def test_the_starter_is_clean():
    res = three_tools.check_code(BLOCKS["starter"]["code"])
    assert res["ok"] and res["warnings"] == [], res


@pytest.mark.parametrize("name", list(BLOCKS))
def test_no_false_alarms_on_tested_blocks(name):
    res = three_tools.check_code(demo_page(name))
    assert res["errors"] == [], (name, res["errors"])


def test_framing_numbers():
    stats = {"bbox": {"center": [0, 1, 0], "size": [2, 2, 2]}, "camera": {"fov": 50, "aspect": 1.5, "far": 100}}
    frame = three_tools.framing(stats)
    assert frame["look_at"] == [0, 1, 0]
    assert 3 < frame["distance"] < 6
    assert frame["code"].startswith("camera.position.set(") and "camera.lookAt(0.0, 1.0, 0.0)" in frame["code"]
    broken = {"bbox": {"center": [None, 1, 0], "size": [None, None, 2]}, "camera": {"fov": 50}}
    assert three_tools.framing(broken) is None, "a broken scene's nulls give no numbers instead of crashing"


@pytest.fixture(scope="module")
def verifier():
    v = Verifier()
    try:
        v.ready()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"sc-shot unavailable: {exc}")
    yield v
    v.close()


@pytest.mark.parametrize("name", list(BLOCKS))
def test_every_block_renders(name, verifier, tmp_path):
    res = three_tools.inspect_code(demo_page(name), ask="a 3D scene", verifier=verifier, shot_dir=tmp_path)
    assert res["static"]["ok"], res["static"]
    # Blocks are pieces: the strict grader may still want textures, but nothing may break, go blank or stand still.
    craft_only = {"poor_3d_texturing", "flat_untextured_3d_scene"}
    assert all(r.split(" ")[0] in craft_only for r in res["checker"]["reasons"]), (name, res["checker"])
    assert not res["checker"]["errors"], (name, res["checker"]["errors"])
    assert not res["checker"]["blank"] and res["checker"]["animated"]
    assert res["scene"] and res["scene"]["meshes"] >= 1 and res["scene"]["frames"] >= 2
    assert (res["brightness"] or 0) > 18, f"{name} renders too dark"


def test_inspect_finds_a_camera_inside_the_model_and_says_where_to_put_it(verifier, tmp_path):
    code = STARTER.replace("camera.position.set(6, 4.5, 8);", "camera.position.set(0, 1.6, 0);")
    res = three_tools.inspect_code(code, verifier=verifier, shot_dir=tmp_path)
    assert res["scene"]["camera_inside"] is True
    assert any("inside the model" in f and "camera.position.set(" in f for f in res["fixes"]), res["fixes"]


def test_inspect_explains_a_black_scene(verifier, tmp_path):
    code = STARTER.replace("scene.add(new THREE.HemisphereLight(0xdfefff, 0x4a5a3a, 0.7));", "") \
                  .replace("const sun = new THREE.DirectionalLight(0xffffff, 1.0);", "") \
                  .replace("sun.position.set(8, 12, 6); sun.castShadow = true; sun.shadow.mapSize.set(1024, 1024); scene.add(sun);", "") \
                  .replace("scene.background = new THREE.Color(0x87b8e8);", "")
    res = three_tools.inspect_code(code, verifier=verifier, shot_dir=tmp_path)
    assert not res["static"]["ok"] and any("renders black" in e["message"] for e in res["static"]["errors"])
    assert any("lights_day" in f for f in res["fixes"]), res["fixes"]
