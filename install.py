#!/usr/bin/env python3
"""
Install MultiCamProject addon to Blender.
Run from PyCharm terminal or command line after editing source files.

The add-on goes into the add-ons folder of the Blender that is running (asked through the
MCP socket), so a new Blender version needs no edit here. BLENDER_VERSION is only the
fallback when no Blender answers.
"""

import os
import shutil
import sys
import json
import socket
from pathlib import Path
from datetime import datetime

ADDON_NAME = "MultiCamProject"
BLENDER_VERSION = "5.3"     # fallback only: used when no Blender is running
MCP_HOST = "localhost"
MCP_PORT = 9876

SCRIPT_DIR = Path(__file__).parent
ADDON_SRC = SCRIPT_DIR / "addons" / ADDON_NAME
FALLBACK_ADDONS = (
    Path.home() / "AppData" / "Roaming" / "Blender Foundation"
    / "Blender" / BLENDER_VERSION / "scripts" / "addons"
)


def _mcp_exec(code: str, timeout: float = 60.0):
    """Run code in the Blender listening on the MCP socket; returns its `result`."""
    request = json.dumps({"type": "execute", "code": code, "strict_json": False}) + "\0"
    with socket.socket() as sock:
        sock.settimeout(timeout)
        sock.connect((MCP_HOST, MCP_PORT))
        sock.sendall(request.encode("utf-8"))
        buf = bytearray()
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\0" in buf:
                break
    response = json.loads(buf.split(b"\0")[0].decode())
    if response.get("status") == "error":
        raise RuntimeError(response.get("message", "Blender MCP error"))
    return response.get("result")


def _running_blender():
    """(version, add-ons folder) of the running Blender, or None when none answers."""
    try:
        info = _mcp_exec(
            "import bpy\n"
            "result = {'version': bpy.app.version_string,"
            " 'addons': bpy.utils.user_resource('SCRIPTS', path='addons')}",
            timeout=5.0)
        return info["version"], Path(info["addons"])
    except Exception:
        return None


def _git_commit() -> str:
    """Short hash + subject of the checked-out commit ('' outside git), '+ changes' when
    the add-on has uncommitted edits."""
    import subprocess
    try:
        run = lambda *a: subprocess.run(["git", *a], cwd=SCRIPT_DIR, text=True,
                                        capture_output=True, check=True).stdout.strip()
        commit = run("log", "-1", "--format=%h %s")
        if run("status", "--porcelain", "--", str(ADDON_SRC)):
            commit += " + changes"
        return commit
    except Exception:
        return ""


running = _running_blender()
if running:
    blender_version, BLENDER_ADDONS = running
else:
    blender_version, BLENDER_ADDONS = None, FALLBACK_ADDONS

print(f"[*] Installing {ADDON_NAME}...")
print(f"    Source:      {ADDON_SRC}")
print(f"    Destination: {BLENDER_ADDONS}"
      + (f"  (running Blender {blender_version})" if blender_version
         else f"  (no Blender running: fallback {BLENDER_VERSION})"))

if not ADDON_SRC.exists():
    print(f"[ERROR] Addon source not found: {ADDON_SRC}")
    sys.exit(1)

BLENDER_ADDONS.mkdir(parents=True, exist_ok=True)

addon_dest = BLENDER_ADDONS / ADDON_NAME
if addon_dest.exists():
    print(f"[*] Removing old addon...")
    shutil.rmtree(addon_dest)

try:
    shutil.copytree(ADDON_SRC, addon_dest)

    # Write build timestamp — the Build button in Blender reads this
    build_info = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": datetime.now().strftime("%d/%m/%Y"),
        "commit": _git_commit(),
    }
    with open(addon_dest / "build_info.json", "w") as f:
        json.dump(build_info, f)

    print(f"[SUCCESS] Installed at {datetime.now().strftime('%H:%M:%S')}")
except Exception as e:
    print(f"[ERROR] Installation failed: {e}")
    sys.exit(1)

# Reload addon in Blender via MCP socket (requires Blender MCP addon on port 9876)
def reload_via_mcp(addon_name: str) -> dict:
    # A module whose unregister() raises is skipped silently (module_manager.unload_all), so its
    # toolbar tools and key bindings can outlive the disable; the next enable then stops at
    # "Tool '...' already exists!". Everything still carrying the add-on's prefix after the
    # disable is cleared before enabling again.
    code = f"""
import sys, bpy, addon_utils
from bl_ui.space_toolsystem_common import ToolSelectPanelHelper
addon = "{addon_name}"
prefix = addon.lower() + "."
bpy.ops.preferences.addon_disable(module=addon)

def ours(t):
    return str(getattr(t, "idname", "")).startswith(prefix)

def clean(items):
    out = []
    for t in items:
        if ours(t):
            if out and out[-1] is None:     # the separator registered with the tool
                out.pop()
            continue
        if isinstance(t, tuple) and not hasattr(t, "idname"):     # a nested tool group
            t = tuple(clean(list(t)))
            if not t:
                continue
        out.append(t)
    return out

stale_tools = []
for space in ("VIEW_3D", "IMAGE_EDITOR", "NODE_EDITOR", "SEQUENCE_EDITOR"):
    cls = ToolSelectPanelHelper._tool_class_from_space_type(space)
    for mode, items in (cls._tools.items() if cls else ()):
        hits = [t.idname for t in ToolSelectPanelHelper._tools_flatten(items) if t and ours(t)]
        if hits:
            stale_tools += hits
            items[:] = clean(items)

stale_keys = []
kc = bpy.context.window_manager.keyconfigs.addon
for km in (kc.keymaps if kc else ()):
    for kmi in list(km.keymap_items):
        if kmi.idname.startswith(prefix):
            stale_keys.append(km.name + ": " + kmi.idname)
            km.keymap_items.remove(kmi)

for m in [k for k in sys.modules if k == addon or k.startswith(addon + ".")]:
    del sys.modules[m]
bpy.ops.preferences.addon_enable(module=addon)
if not addon_utils.check(addon)[1]:
    raise RuntimeError(addon + " did not enable, see Blender's console")
bpy.ops.wm.save_userpref()      # still enabled after a restart
import json
with open(sys.modules[addon].__file__.replace("__init__.py", "build_info.json")) as f:
    build = json.load(f).get("commit", "")
result = {{"stale_tools": stale_tools, "stale_keys": stale_keys, "build": build}}
"""
    return _mcp_exec(code) or {}

print(f"[*] Reloading {ADDON_NAME} in Blender via MCP...")
try:
    stale = reload_via_mcp(ADDON_NAME)
    for kind in ("stale_tools", "stale_keys"):
        if stale.get(kind):
            print(f"[*] Cleared {kind.replace('_', ' ')} the disable left behind: "
                  + ", ".join(stale[kind]))
    print(f"[OK] {ADDON_NAME} reloaded in Blender: {stale.get('build', '?')}")
except ConnectionRefusedError:
    print(f"[WARN] Blender not running or MCP not active (port {MCP_PORT}) -- skipped reload")
except Exception as e:
    print(f"[WARN] MCP reload failed: {e}")
