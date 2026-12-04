"""Run each sample tool's own script in Node (fake DOM + CW bridge) to check its logic: formulas, actions."""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARNESSES = {"table.html": "table_harness.js", "timer.html": "timer_harness.js", "calculator.html": "calculator_harness.js",
             "whiteboard.html": "whiteboard_harness.js", "planner.html": "planner_harness.js"}


def test_sdk_keeps_overlapping_action_ids_and_relays_android_exports():
    node = shutil.which('node')
    if node:
        subprocess.run([node, str(ROOT/'tests/js/sdk_harness.js'), str(ROOT/'app/sdk/cw-sdk.js')], check=True, timeout=15)


def test_tool_scripts():
    node = shutil.which("node")
    if not node:
        print("tool scripts: skipped (node not installed)")
        return
    for tool, harness in HARNESSES.items():
        out = subprocess.run([node, str(ROOT / "tests" / "js" / harness), str(ROOT / "sample_tools" / tool)],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, f"{tool}:\n{out.stdout}{out.stderr}"
        print(out.stdout.strip())


if __name__ == "__main__":
    test_tool_scripts()
