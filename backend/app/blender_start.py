"""Runs inside Blender when Shared Canvas opens it: turns on the MCP add-on and starts its local server."""
import json
import os
import socket
import traceback

import addon_utils
import bpy

ADDON = "bl_ext.user_default.mcp"
USUAL_PORT = 9876
HANDS_PORT_OFFSET = 1000


def listen_for_hands():
    """Your clicks and keys, sent from Shared Canvas with no waiting. Only ever window events, never anything that runs."""
    port = int(os.environ.get("CW_BLENDER_PORT") or USUAL_PORT) + HANDS_PORT_OFFSET
    link = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        link.bind(("127.0.0.1", port))
    except OSError:
        return
    link.setblocking(False)

    def check():
        try:
            for _ in range(64):
                packet = json.loads(link.recv(1 << 16))
                windows = bpy.context.window_manager.windows
                window = next((w for w in windows if (w.width, w.height) == (packet["w"], packet["h"])), windows[0])
                for e in packet["events"]:
                    extra = {"unicode": e["unicode"]} if e.get("unicode") else {}
                    window.event_simulate(type=e["type"], value=e["value"], x=e["x"], y=e["y"], shift=e["shift"], ctrl=e["ctrl"], alt=e["alt"], **extra)
        except BlockingIOError:
            pass
        except Exception:
            traceback.print_exc()
        return 0.005

    bpy.app.timers.register(check, persistent=True)


def quicker_connector():
    """The AI's requests needn't wait a quarter of a second each either."""
    from importlib import import_module
    import_module(ADDON).mcp_to_blender_server.timer_internal_vars_calc(active=0.02, idle=0.1, idle_delay=30.0)


def start():
    listen_for_hands()
    try:
        own_port = os.environ.get("CW_BLENDER_PORT")
        if own_port:  # one person's copy of Blender among several: each listens on its own port
            if ADDON not in bpy.context.preferences.addons:
                addon_utils.enable(ADDON, default_set=False)
            from importlib import import_module
            if import_module(ADDON).mcp_to_blender_server.is_running():  # it may have started by itself, on the laptop's port
                bpy.ops.blmcp.server_stop()
            prefs = bpy.context.preferences.addons[ADDON].preferences
            usual = prefs.port
            prefs.port = int(own_port)
            bpy.ops.blmcp.server_start()
            prefs.port = usual  # only this copy's: Blender remembers its settings for next time
            quicker_connector()
            return None
        if ADDON not in bpy.context.preferences.addons:
            addon_utils.enable(ADDON, default_set=True)
            bpy.ops.blmcp.server_start()
            quicker_connector()
            return None
        # Already on: it may have started its server by itself, and starting it again is only an error.
        from importlib import import_module
        if not import_module(ADDON).mcp_to_blender_server.is_running():
            bpy.ops.blmcp.server_start()
        quicker_connector()
    except Exception:
        traceback.print_exc()
    return None


# The window has to exist first, and timers only run once it does.
bpy.app.timers.register(start, first_interval=3.0 if os.environ.get("CW_BLENDER_PORT") else 1.0, persistent=True)
