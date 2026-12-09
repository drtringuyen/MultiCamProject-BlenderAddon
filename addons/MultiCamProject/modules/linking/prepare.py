"""A work file gets ready on its own (user request 2026-11-16): 02 finished and 04 ready to
paint, once per file -

  1  the Decimate applied (its ratio is the Estimation's budget)
  2  uv_normal by Smart UV (a mesh that has uv_normal keeps it)
  3  the cameras resorted (the camera list scored on the low poly)
  4  the projection cleared: BAo_ shows everywhere, the Bake Route is Mixed
  5  BAo_ baked from the Bake Source (Cycles)

It runs where a window is (a new MSK_ is drawn on the GPU): at the end of a windowed build,
else on the first open of a headless (Automate) work file. A file that has PREPARED_KEY is
never touched again, so what the user did afterwards stays.

Headless (Automate's Prepare option, the Prepare Work Files button): prepare_run.py does the
same in a background Blender on the saved work file - gpu.init() gives it the GPU - then
Sends Back and saves; the main file's progress bar follows its steps."""
import os

import bpy

from ... import module_manager

PREPARED_KEY = "multicamproject_work_prepared"


def _override(context, obj):
    return context.temp_override(object=obj, active_object=obj, selected_objects=[obj],
                                 selected_editable_objects=[obj])


def prepare(context, obj, say=None):
    """Steps 1-5 on the work window's object. Returns what was done (report lines).
    `say(text)`: told as each step starts (the headless run's progress bar)."""
    say = say or (lambda _text: None)
    done = []
    if obj.mode != 'OBJECT':
        with _override(context, obj):
            bpy.ops.object.mode_set(mode='OBJECT')
    if module_manager.is_loaded("remesh"):
        from ..remesh import workflow as wf
        if wf.decimate_pending(obj):
            say("Applying the Decimate")
            before, after = wf.apply_decimate(context, obj)
            done.append(f"Decimate applied: {before:,} -> {after:,} faces")
    if module_manager.is_loaded("baking") and module_manager.is_loaded("export"):
        from ..baking import common
        from ..export import autofix
        if obj.data.uv_layers.get(common.UV_NORMAL) is None:
            # Smart UV, not the scan's UV renamed: a delivery scan's UV sits in a UDIM tile
            # (u 4-5) and the Decimate tears it - BAo_ came out black (2026-11-16)
            say("Smart UV: uv_normal")
            autofix.make_uv_normal(context, obj)
            done.append("uv_normal: Smart UV")
    cam = getattr(obj, "multicamproject_cam", None)
    if module_manager.is_loaded("camera_project") and cam is not None and cam.is_setup:
        from ..camera_project import paint_tex
        say("Resorting the cameras")
        with _override(context, obj):
            bpy.ops.multicamproject.auto_pick()
            done.append("Cameras resorted")
            say("Clearing the projection")
            bpy.ops.multicamproject.mask_fill(value=0.0)
        paint_tex._flush()          # the queued fill now: the file is saved right after
        done.append("Projection cleared: BAo_ shows")
        if module_manager.is_loaded("baking"):
            from ..baking import route
            d = obj.multicamproject_bake
            if not d.handmade and not d.locked and route.has_original(obj) \
                    and route.get(obj) != route.MIXED:
                route.set_route(obj, route.MIXED, user=True)
            done.append(f"Bake Route: {route.get(obj).title()}")
    if module_manager.is_loaded("baking"):
        say("Baking BAo_ from the original")
        done += bake_bao(context, obj)
    return done


def bake_bao(context, obj):
    """5: BAo_ from the Bake Source, so the cleared object shows it - a job with its progress
    bar in a window, straight through without one (headless)."""
    from ..baking import engine
    from ..baking.operators import source_poll_problem
    from . import core
    core.fix_scene_drivers(context.scene)   # a work file built before 2026-11-16: black else
    why = source_poll_problem(obj)
    if why:
        return [f"BAo_ not baked: {why}"]
    if not engine.needs_source_bake(obj):
        return ["BAo_ is current"]
    with _override(context, obj):
        bpy.ops.multicamproject.bake_from_source()
    return ["BAo_ baked" if bpy.app.background or context.window is None else "BAo_ baking"]


def bake_final(context, obj):
    """Bake Final (ALB_, NOR_, every outdated bake) and the lock - as the work window's Bake
    + Send Back Final. Raises when it did not lock."""
    d = obj.multicamproject_bake
    if d.locked:
        return ["Final already"]
    with _override(context, obj):
        bpy.ops.multicamproject.bake_final()
    if not d.locked:
        raise RuntimeError("Bake Final did not finish (not locked)")
    return ["Baked Final + locked"]


def run_once(context, scene):
    """The work window's object prepared, unless this file was before. Returns the lines
    (None: nothing to do)."""
    from . import core
    if bpy.app.background or not core.is_work_window(scene) or scene.get(PREPARED_KEY):
        return None
    obj = core.work_object(scene)
    if obj is None:
        return None
    scene[PREPARED_KEY] = True      # once, also when a step fails: never again on its own
    try:
        lines = prepare(context, obj)
    except Exception as e:          # never break opening the window
        print(f"[MultiCamProject] work file not prepared: {e}")
        return [f"Not prepared: {e}"]
    for line in lines:
        print(f"[MultiCamProject] {obj.name}: {line}")
    return lines


# ---------------------------------------------------------------- main file: headless

PREPARED_FIELD = "prepared"     # the out record: when a headless run prepared its work file
PROGRESS_FILE = "prepare.json"
RUN_LOG = "prepare.log"
ARGS_FILE = "prepare_args.json"


def is_prepared(obj):
    """obj's work file was prepared by a headless run (its record says when)."""
    from . import core
    rec = core.out_record(obj)
    return bool(rec and rec.get(PREPARED_FIELD))


def _mark_prepared(obj):
    import json
    import time
    from . import core
    rec = core.out_record(obj)
    if rec is not None:
        rec[PREPARED_FIELD] = time.time()
        obj[core.OUT_KEY] = json.dumps(rec)


def open_blend_files():
    """The .blend files open in a Blender on this computer now (normcased) - by the window
    titles, which hold the full path. A headless run must never save over one."""
    import re
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/v", "/fo", "csv", "/fi", "imagename eq blender.exe"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {os.path.normcase(os.path.normpath(m))
            for m in re.findall(r"\[([A-Za-z]:[\\/][^\]]+?\.blend)\]", out)}


def is_final(obj):
    return bool(obj.multicamproject_bake.locked)


def why_not(obj, open_files=None):
    """'' when obj's work file can be prepared headless now, else why not. A work file a
    headless run prepared before gets its Bake Final (finish_only)."""
    from . import core
    rec = core.out_record(obj)
    if rec is None:
        return "Not linked to a work file"
    if is_final(obj):
        return "Final already"
    path = core.saved_window(obj)
    if not path:
        return "Its work file is not saved"
    if not is_prepared(obj) and (core.new_send(obj, cached=True) is not None
                                 or rec.get("received")):
        return "Sent back already (worked on in its window)"
    if open_files is not None and os.path.normcase(os.path.normpath(path)) in open_files:
        return "Open in a Blender - close it first"
    return ""


def candidates(scene, open_files=None):
    """[(obj, why)] of the linked objects not prepared yet; why '' = it can run."""
    from . import core
    out = []
    for obj in core.linked_objects():
        if obj.name not in scene.objects or is_final(obj):
            continue
        out.append((obj, why_not(obj, open_files)))
    return out


def start_headless(obj, send_back=True, finish=False):
    """A background Blender opens obj's work file, prepares it, sends it back and saves it.
    Returns (process, progress file)."""
    import json
    import subprocess
    from . import core
    rec = core.out_record(obj)
    path = core.saved_window(obj)
    if rec is None or not path:
        raise RuntimeError(f"'{obj.name}': no saved work file")
    folder = core.job_dir(rec["id"])
    os.makedirs(folder, exist_ok=True)
    progress = os.path.join(folder, PROGRESS_FILE)
    try:
        os.remove(progress)
    except OSError:
        pass
    args = {"addon": __package__.rsplit(".modules", 1)[0], "progress": progress,
            "send_back": send_back, "finish": finish}
    args_path = os.path.join(folder, ARGS_FILE)
    with open(args_path, "w", encoding="utf-8") as f:
        json.dump(args, f)
    script = os.path.join(os.path.dirname(__file__), "prepare_run.py")
    log = open(os.path.join(folder, RUN_LOG), "w", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [bpy.app.binary_path, "--background", path, "--python", script, "--", args_path],
            stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        log.close()             # the child keeps its own handle
    return proc, progress


def read_progress(progress):
    import json
    try:
        with open(progress, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def run_headless(obj, lines, send_back=True):
    """The job part (a generator for jobs.start): obj's work file prepared and baked Final by
    a background Blender (its steps in the progress bar), then received here - Final and
    locked, its textures in place. Raises when it failed."""
    import time
    from . import core
    from ..baking import jobs
    name = obj.name
    finish = is_prepared(obj)       # prepared before: only its Bake Final now
    proc, progress = start_headless(obj, send_back, finish)
    t0 = time.perf_counter()
    while proc.poll() is None:
        if jobs.stop_requested():
            proc.kill()
            raise RuntimeError("stopped - its work file was not saved")
        if bpy.app.background:      # run_sync: no timer between the steps
            time.sleep(0.5)
        info = read_progress(progress)
        step = f"{info['n']}/{info['of']} {info['step']}" if info.get("step") else \
            "opening the work file"
        yield jobs.Step(f"{name}: {step} (background, {int(time.perf_counter() - t0)} s)")
    info = read_progress(progress)
    if not info.get("done") or not info.get("ok"):
        why = info.get("error") or f"Blender quit (exit {proc.returncode}) - see " \
            f"{os.path.join(os.path.dirname(progress), RUN_LOG)}"
        raise RuntimeError(f"work file not prepared: {why}")
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise RuntimeError("the object is gone")
    _mark_prepared(obj)
    from ... import steps
    steps.forget()
    for line in info.get("lines", []):
        lines.append(('INFO', f"{name}: {line}"))
    if send_back and info.get("prepared"):
        yield jobs.Step(f"{name}: receiving")
        if core.new_send(obj) is None:
            raise RuntimeError("nothing was sent back")
        faces, notes = core.receive(bpy.context, obj, 'REPLACE')
        steps.forget()
        for n in notes:
            lines.append(('WARNING' if n.startswith(("missing", "NOT locked")) else 'INFO',
                          f"{name}: {n}"))
        if not is_final(obj):
            raise RuntimeError("received, but not locked here")
        lines.append(('INFO', f"{name}: received Final + locked ({faces:,} faces)"))
    lines.append(('INFO', f"{name}: prepared in {int(time.perf_counter() - t0)} s"))
    return core.saved_window(obj)
