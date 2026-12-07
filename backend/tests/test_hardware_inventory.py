"""Computer inventory must not depend on a laptop label or NVIDIA driver."""
import os
from types import SimpleNamespace

from app import sysmon


def test_form_factor_trusts_chassis_over_battery_and_uses_neutral_fallback():
    assert sysmon._form_factor([7], 2, True) == "desktop"  # tower plugged into a UPS
    assert sysmon._form_factor([10], None, False) == "laptop"
    assert sysmon._form_factor([30], 2, True) == "tablet"
    assert sysmon._form_factor([2], 1) == "desktop"
    assert sysmon._form_factor(None, None) == "computer"


def test_desktop_inventory_keeps_cpu_and_named_gpus_when_driver_counters_fail(monkeypatch):
    monkeypatch.setattr(sysmon, "os", SimpleNamespace(name="nt", cpu_count=os.cpu_count))
    monkeypatch.setattr(sysmon, "_windows_cpu_name", lambda: "")
    monkeypatch.setattr(sysmon, "_windows_inventory", lambda: {
        "category": 1, "chassis": [7], "cpu": " Desktop CPU ",
        "gpus": ["AMD Radeon RX 7900", "Microsoft Basic Render Driver"],
    })
    sysmon.hardware_info.cache_clear()
    try:
        inventory = sysmon.hardware_info()
        assert inventory["form_factor"] == "desktop"
        assert inventory["device_label"] == "This desktop PC"
        assert inventory["cpu_model"] == "Desktop CPU"
        assert inventory["gpu_names"] == ["AMD Radeon RX 7900"]
        cards = sysmon._fallback_gpu_rows([], inventory["gpu_names"], None)
        assert cards == [{"name": "AMD Radeon RX 7900", "usage": None, "temp_c": None}]
    finally:
        sysmon.hardware_info.cache_clear()


def test_host_row_uses_accurate_label_and_preserves_legacy_host_route(monkeypatch):
    # The companion server is a separate package launched with a different app dir.
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "control_mesh"))
    from backend.devices import host_device
    row = host_device({"hardware": {"form_factor": "desktop", "device_label": "This desktop PC",
                                    "cpu_model": "Desktop CPU", "os": "Windows"}})
    assert row["id"] == "laptop" and row["laptop"] and row["mine"]
    assert row["name"] == "This desktop PC" and row["form_factor"] == "desktop"
    assert row["info"]["cpu"] == "Desktop CPU"
    assert host_device({})["name"] == "This computer"

