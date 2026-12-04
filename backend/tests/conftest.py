"""Tests never touch real chats, files or usage, and never grab the real Ctrl+S."""
import os
import tempfile

import pytest

os.environ.setdefault("CW_PEOPLE_DIR", tempfile.mkdtemp(prefix="cw-test-people-"))
os.environ.setdefault("CW_NO_HOTKEY", "1")
os.environ.setdefault("CW_NO_LIVEVIEW", "1")
os.environ.setdefault("CW_LOCALAI_DIR", tempfile.mkdtemp(prefix="cw-test-ai-"))
os.environ.setdefault("CW_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("CW_DEVICES_FILE", os.path.join(tempfile.mkdtemp(prefix="cw-test-devices-"), "devices.json"))
os.environ.setdefault("CW_ONLY_APP_MODELS", "1")  # never load the real models on this PC
os.environ.setdefault("CW_NO_BLENDER", "1")  # a test that mentions Blender must not open the real thing
os.environ.setdefault("CW_BIG_DATA", tempfile.mkdtemp(prefix="cw-test-big-"))


from app import signin  # noqa: E402

signin.REQUIRED = False  # test_security.py turns it on for itself


@pytest.fixture(autouse=True)
def _notes_stay_out_of_real_data(tmp_path, monkeypatch):
    """Handoff notes (auto-compress) and the AIs' work notes go to a throwaway folder, never backend/data."""
    from app import coding_tools, commands
    monkeypatch.setattr(commands, "HANDOFF_DIR", tmp_path / "handoff_notes")
    monkeypatch.setattr(coding_tools, "NOTES_DIR", tmp_path / "work_notes")


@pytest.fixture(scope="session")
def stack(tmp_path_factory):
    """Shared Canvas's real agent (offline mock model) and the real control server, once per run: the
    control server remembers the canvas address when it's first imported."""
    from test_remote_users import HOST_NAME, HOST_PASSWORD, free_port, serve
    canvas_port, control_port = free_port(), free_port()
    os.environ.update(CONTROL_TOKEN="test-owner-token-" + "x" * 32,
                      CANVAS_API_BASE_URL=f"http://127.0.0.1:{canvas_port}", TELEMETRY_INTERVAL_SECONDS="0.25",
                      CW_CONTROL_URL=f"http://127.0.0.1:{control_port}")
    from app.main import app as canvas_app, gateway
    from backend import main as control
    from backend.accounts import AccountStore
    gateway.select_profile("offline-demo")
    control.accounts = AccountStore(tmp_path_factory.mktemp("accounts") / "users.sqlite3")
    control.accounts.set_host(HOST_NAME, HOST_PASSWORD)
    control.firewall.settings["internet"] = True  # these tests pretend to arrive through a tunnel, with made-up addresses
    canvas, server = serve(canvas_app, canvas_port), serve(control.app, control_port)
    yield control, f"http://127.0.0.1:{control_port}", f"ws://127.0.0.1:{control_port}"
    server.should_exit = canvas.should_exit = True
