"""Run by linking.prepare.start_headless in a background Blender on a saved work file (never
imported): the work file prepared without a window, then sent back and saved.

blender --background <work.blend> --python prepare_run.py -- <args.json>

args.json: {"addon", "progress", "send_back"}. The progress file is rewritten at each step
({"step", "n", "of", "time"}), then once more at the end with "done": True and "ok" /
"error" / "lines" - the main file's progress bar reads it."""
import importlib
import json
import os
import sys
import time

import bpy

with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as _f:
    args = json.load(_f)

STEPS = 7       # Decimate, Smart UV, Resort, Clear, BAo_, Send Back, Save
_n = [0]


def _write(info):
    tmp = args["progress"] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(info, f)
    os.replace(tmp, args["progress"])      # the main file never reads half a file


def say(text):
    _n[0] += 1
    print(f"[MultiCamProject] prepare: {text}", flush=True)
    _write({"step": text, "n": _n[0], "of": STEPS, "time": time.time()})


def _run():
    import gpu
    gpu.init()          # the MSK_ raster draws on the GPU: background Blender has none else
    addon = args["addon"]
    core = importlib.import_module(f"{addon}.modules.linking.core")
    prepare = importlib.import_module(f"{addon}.modules.linking.prepare")
    ctx = bpy.context
    scene = ctx.scene
    if not core.is_work_window(scene):
        raise RuntimeError("not a work file")
    if scene.get(prepare.PREPARED_KEY):
        return ["skipped: prepared already (opened and worked in)"], False
    obj = core.work_object(scene)
    if obj is None:
        raise RuntimeError("its object is gone")
    for o in ctx.view_layer.objects:
        o.select_set(False)
    ctx.view_layer.objects.active = obj
    obj.select_set(True)
    scene[prepare.PREPARED_KEY] = True     # opening it later: nothing runs again
    lines = prepare.prepare(ctx, obj, say=say)
    if args.get("send_back"):
        say("Sending back to the main file")
        faces = core.send_back(ctx)
        lines.append(f"Sent back: {faces:,} faces")
    say("Saving the work file")
    bpy.ops.wm.save_mainfile()
    return lines, True


try:
    _lines, _did = _run()
    _write({"done": True, "ok": True, "prepared": _did, "lines": _lines, "time": time.time()})
except Exception as e:
    import traceback
    traceback.print_exc()
    _write({"done": True, "ok": False, "error": f"{type(e).__name__}: {e}"[:300],
            "time": time.time()})
    sys.stdout.flush()
    os._exit(1)
