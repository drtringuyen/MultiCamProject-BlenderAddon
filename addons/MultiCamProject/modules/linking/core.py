"""Linking: the Work Window. Send one object out of the main file into a second, unsaved Blender -
with its whole setup (MCP_ / MAT_, GN, its cameras and photos, its Bake Source) - model,
paint VCMix and bake there, then receive only its mesh and bakes back.

Main file    -> Send Out (EXPORT row / Cutting & Modelling): the object is written with
                everything it points to into <temp>/mcp_workfile/<id>/open.blend and a new
                Blender opens it (build.py): transforms applied, parents (the
                `transform` empty) gone, bakes into <id>/bakes. The object records the
                send-out (OUT_KEY); the main file is not changed otherwise.
Work window  -> Send Back: the base mesh (modifiers live on both sides), which modifiers
                are left, slot picks and per-object shifts, the bakes made there and which
                of them were up to date -> <id>/mesh.blend + manifest.json.
Main file    -> Receive: Replace (default) swaps the mesh data, removes the modifiers the
                window applied, takes the camera list, slots / shifts and bakes, refreshes
                the materials and stamps what was up to date there. Add joins the window's
                mesh instead (nothing else). The link stays: every new Send Back can be
                received; X ends it. Send Out is blocked while linked.
Saved window -> its bakes move to the main bake folder (the temp folder is
                cleaned) and it tells the main file where it is (window.json): the row's
                open button opens it again, still linked.
The link is the send-out id: on the main object (OUT_KEY) and in the window's scene.
"""
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix

from ..remesh import workflow as wf

OUT_KEY = "multicamproject_out"             # main object: the send-out record (JSON)
WORK_KEY = "multicamproject_work_of"        # work window scene: the main .blend
WORK_OBJECT_KEY = "multicamproject_work_object"     # work window scene: the object's name
WORK_ID_KEY = "multicamproject_work_id"     # work window scene: the send-out id
WORK_SAVE_AS_KEY = "multicamproject_work_save_as"   # work window scene: where Ctrl+S saves it
WORK_BAKES_KEY = "multicamproject_work_bakes"   # work window scene: the main bake folder
WINDOW_FILE = "window.json"     # the saved work file's path, written by the window
FILE_FIELD = "file"     # OUT_KEY record: the work file, relative to the main .blend (remember_files)
LAST_WINDOW_KEY = "multicamproject_out_last"    # main object: its work file after X
WORK_TAKEN_KEY = "multicamproject_work_incoming"    # work window scene: last mesh taken (time)
INCOMING_FILE = "incoming.blend"    # the main file's current mesh for an existing work file
INCOMING_JSON = "incoming.json"
OLD_COLLECTION = "old version"      # work window: the replaced versions (hidden)
WORK_SUBDIR = "_work"           # older work windows baked into <bake folder>/_work(/<object>)
MANIFEST = "manifest.json"
MESH_FILE = "mesh.blend"
OPEN_FILE = "open.blend"
SETTINGS_FILE = "settings.json"
KEEP_DAYS = 30          # unlinked hand-off folders older than this go at the next Send Out
PAINT_POINTERS = ("msk_image", "cmx1_image", "cmx2_image")     # made in the main 01.Bake
# the textures Receive takes: pointer on multicamproject_bake -> name function in common
TEXTURES = (("ba_image", "ba_name", False), ("bn_image", "bn_name", True),
            ("bap_image", "bap_name", False), ("bnp_image", "bnp_name", True),
            ("bng_image", "bng_name", True), ("alb_image", "alb_name", False),
            ("nor_image", "nor_name", True), ("msk_image", "msk_name", True),
            ("cmx1_image", "cmx1_name", True), ("cmx2_image", "cmx2_name", True),
            ("alb_inpaint", "alb_inpaint_name", False))     # an Inpaint Final made there
# route first: Receive re-stamps ALB_ by it (a stamp by this file's route read outdated)
META = ("route", "route_user", "route_prompt", "ba_size", "bp_size", "alb_size", "nor_size", "nor_source_used", "nor_times",
        "last_ba_seconds", "last_bp_seconds", "last_bake_seconds", "last_nor_seconds",
        "ba_far_share", "ba_far_max", "ba_fit_cage", "bn_stale",
        "alb_mode", "nor_mode")     # TexOverride: Bake (01.Bake) or Load (02.Overrides)
SCENE_GROUPS = ("multicamproject_bake_settings", "multicamproject_export",
                "multicamproject_sides", "multicamproject_props")


# ---------------------------------------------------------------- paths

_made = set()


def exchange_dir():
    """<temp>/mcp_workfile: what the two Blenders hand each other (never next to the .blend).
    Made once per session (the panels ask for it on every redraw)."""
    folder = os.path.join(os.path.dirname(os.path.normpath(bpy.app.tempdir)), "mcp_workfile")
    if folder not in _made or not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
        _made.add(folder)
    return folder


def job_dir(job_id):
    return os.path.join(exchange_dir(), job_id)


def bakes_dir(job_id):
    return os.path.join(job_dir(job_id), "bakes")


def _clear_old_jobs():
    """Old hand-off folders go - never one an object of this file is still linked to."""
    now = time.time()
    linked = {r["id"] for r in (out_record(o) for o in bpy.data.objects) if r}
    for name in os.listdir(exchange_dir()):
        p = os.path.join(exchange_dir(), name)
        if name in linked:
            continue
        try:
            if os.path.isdir(p) and now - os.path.getmtime(p) > KEEP_DAYS * 86400:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


def is_work_window(scene):
    return bool(scene.get(WORK_KEY))


# ---------------------------------------------------------------- main file: the record

def out_record(obj):
    """The send-out of obj ({id, time, matrix, sig}), None when it is home."""
    raw = obj.get(OUT_KEY) if obj is not None else None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def sent_back(obj, cached=False):
    """The manifest of what the work window sent back for obj (None = nothing yet).
    `cached` (the panels): memoized - the window writes it from another Blender, so a new
    Send Back shows within steps.MEMO_TTL; Receive always reads the file."""
    rec = out_record(obj)
    if rec is None:
        return None
    if cached:
        from ... import steps
        return steps.memo(("sent_back", rec["id"]), lambda: _read_manifest(rec))
    return _read_manifest(rec)


def _read_manifest(rec):
    path = os.path.join(job_dir(rec["id"]), MANIFEST)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def new_send(obj, cached=False):
    """The manifest when the window sent back something not received yet, else None."""
    man = sent_back(obj, cached)
    if man is None:
        return None
    return man if man.get("time", 0) > out_record(obj).get("received", 0) else None


def saved_window(obj):
    """The linked work window's saved file ('' = not saved / gone). Memoized for the panels
    (a JSON read and a file check on the Drive per row and redraw)."""
    rec = out_record(obj)
    if rec is None:
        return ""
    from ... import steps
    return steps.memo(("saved_window", rec["id"]), lambda: _saved_window(rec))


def _saved_window(rec):
    """The record's own path first (saved in the .blend, relative: it works on every computer
    and after the project folder moved), then this computer's window.json."""
    path = _abs(rec.get(FILE_FIELD, ""))
    if path and os.path.isfile(path):
        return path
    try:
        with open(os.path.join(job_dir(rec["id"]), WINDOW_FILE), encoding="utf-8") as f:
            path = json.load(f).get("path", "")
    except (OSError, ValueError):
        return ""
    return path if path and os.path.isfile(path) else ""


def _rel(path):
    """`path` relative to the main .blend (//01.Bake/Coatrack.blend) - absolute when it can't be
    (another drive, an unsaved file)."""
    if not path or not bpy.data.filepath:
        return path
    try:
        return bpy.path.relpath(path)
    except ValueError:
        return path


def _abs(path):
    if path and path.startswith("//"):      # '//\' is the drive's root to abspath
        path = "//" + path[2:].lstrip("\\/")
    return os.path.normpath(bpy.path.abspath(path)) if path else ""


def _set_file(obj, path):
    """Write the work file's path into obj's record (nothing else of it changes)."""
    rec = out_record(obj)
    if rec is None:
        return False
    rel = _rel(path)
    if rec.get(FILE_FIELD) == rel:
        return False
    rec[FILE_FIELD] = rel
    obj[OUT_KEY] = json.dumps(rec)
    return True


def remember_files():
    """Every linked object of the main file keeps its work file's path in its record (at save:
    window.json only lives in this computer's temp folder). Returns how many changed."""
    n = 0
    for o in linked_objects():
        path = _saved_window(out_record(o))
        if path and _set_file(o, path):
            n += 1
    last_paths = [o for o in bpy.data.objects if not o.library and o.get(LAST_WINDOW_KEY)]
    for o in last_paths:        # the X'd ones too: relative, like the record
        rel = _rel(_abs(o[LAST_WINDOW_KEY]))
        if rel != o[LAST_WINDOW_KEY]:
            o[LAST_WINDOW_KEY] = rel
    return n


def find_work_files(scene):
    """Look through the Bake Folder's .blend files (not _previous) for the work windows of this
    file's objects: a linked object whose file is not found gets it back (by the send-out id),
    an object with no link at all (and no X) is linked again to the work file made for it
    (by the object's name). Returns (found, relinked, report lines)."""
    from ... import folders
    top = folders.folder(scene, 'ORIGINALS')
    if not top or not os.path.isdir(top):
        return 0, 0, [f"Bake Folder not found: {top or '(empty)'}"]
    from ... import steps
    steps.forget()
    linked = linked_objects()
    by_id = {out_record(o)["id"]: o for o in linked}
    paths = {o: _saved_window(out_record(o)) for o in linked}
    known = {os.path.normcase(p) for p in paths.values() if p}
    missing = [o for o in linked if not paths[o]]
    unlinked = {o.name: o for o in bpy.data.objects
                if not o.library and o.type == 'MESH' and out_record(o) is None
                and not o.get(LAST_WINDOW_KEY)}
    found = relinked = 0
    lines = []
    try:
        names = sorted(n for n in os.listdir(top) if n.lower().endswith(".blend"))
    except OSError as e:
        return 0, 0, [f"Bake Folder not readable: {e}"]
    for name in names:
        if not missing and not unlinked:
            break
        path = os.path.join(top, name)
        if os.path.normcase(path) in known:
            continue
        try:
            job_id, work_name, _main = read_work_file(path)
        except Exception as e:      # not a work window, or unreadable - next one
            print(f"[MultiCamProject] {name} skipped: {e}")
            continue
        obj = by_id.get(job_id)
        if obj is not None and obj in missing:
            _set_file(obj, path)
            missing.remove(obj)
            found += 1
            lines.append(f"{obj.name}: {name} found")
        elif job_id not in by_id and work_name in unlinked:
            obj = unlinked.pop(work_name)
            relink(obj, path)
            relinked += 1
            lines.append(f"{obj.name}: linked again to {name}")
    steps.forget()
    lines += [f"{o.name}: no work file in the Bake Folder" for o in missing]
    return found, relinked, lines


def link_text(obj):
    path = saved_window(obj)
    return (f"Linked to {os.path.basename(path)}" if path
            else "Linked to an unsaved work window")


def forget_copies(new_objs):
    """A copy (Shift+D) of a linked object carries the same record: only the original stays
    linked."""
    new = set(new_objs)
    for o in new_objs:
        rec = out_record(o)
        if rec is None:
            continue
        if any(x not in new and (out_record(x) or {}).get("id") == rec["id"]
               for x in bpy.data.objects):
            del o[OUT_KEY]


def _stamp_record(obj, **extra):
    """The record's placement and mesh signature as they are now (+ extra fields)."""
    rec = out_record(obj) or {}
    rec.update(matrix=_matrix_list(obj.matrix_world), sig=mesh_signature(obj), **extra)
    obj[OUT_KEY] = json.dumps(rec)


def received_ok(obj):
    """Received from its work window and not changed here since: the window's bakes are the
    object's result - the main file reads nothing of it outdated (the window decides)."""
    if obj is None or obj.type != 'MESH':
        return False
    rec = out_record(obj)
    if not rec or not rec.get("received") or not rec.get("sig"):
        return False
    if is_work_window(bpy.context.scene):
        return False
    from ..baking import cache
    return cache.get(obj, "received_sig", mesh_signature) == rec["sig"]


def mesh_signature(obj):
    """The mesh (shape, uv_normal) and its painted VCMix layers: edits in the main file
    while the object is out are noticed at Receive."""
    parts = []
    try:
        from ..baking import fingerprint
        parts += fingerprint._source_parts(obj) + list(fingerprint._checksums(obj))
    except ImportError:
        me = obj.data
        parts += [len(me.vertices), len(me.polygons)]
    return hashlib.sha1(repr(parts).encode()).hexdigest()


def _matrix_list(m):
    return [round(v, 6) for row in m for v in row]


def receive_warnings(obj):
    """What changed in the main file since obj went out or was last received (Receive asks
    first)."""
    rec = out_record(obj)
    if rec is None:
        return []
    out = []
    if max(abs(a - b) for a, b in zip(_matrix_list(obj.matrix_world), rec["matrix"])) > 1e-4:
        out.append("it was moved (the mesh comes where the object is now)")
    if mesh_signature(obj) != rec["sig"]:
        out.append("its mesh or painting was edited here (those edits are replaced)")
    return out


# ---------------------------------------------------------------- main file: Send Out

def _scene_settings(scene):
    """The add-on's scene settings as plain values (pointers / collections left out)."""
    out = {}
    for group in SCENE_GROUPS:
        pg = getattr(scene, group, None)
        if pg is None:
            continue
        vals = {}
        for p in pg.bl_rna.properties:
            if p.identifier == "rna_type" or p.type in {'POINTER', 'COLLECTION'} or p.is_readonly:
                continue
            v = getattr(pg, p.identifier)
            if p.identifier == "texture_override_folder":
                pass    # stays //: a work window reads it against the main file (one per room)
            elif p.subtype in {'DIR_PATH', 'FILE_PATH'} and isinstance(v, str) \
                    and v.startswith("//") and bpy.data.filepath:
                v = bpy.path.abspath(v)     # the work window is saved elsewhere / unsaved
            elif p.type == 'ENUM' and p.is_enum_flag:
                v = sorted(v)
            elif hasattr(v, "__len__") and not isinstance(v, str):
                v = list(v)
            vals[p.identifier] = v
        out[group] = vals
    return out


def _scene_driver_targets():
    """Driver targets that point at a Scene (e.g. a scan material driven by a scene
    property). libraries.write follows them and would write the whole scene - every object,
    camera and image of the file - into the hand-off."""
    out = []
    for scene in bpy.data.scenes:
        for idb in bpy.data.user_map(subset=[scene]).get(scene, ()):
            if isinstance(idb, (bpy.types.Scene, bpy.types.WindowManager, bpy.types.Screen,
                                bpy.types.WorkSpace)):
                continue
            for holder in (idb, getattr(idb, "node_tree", None)):
                ad = getattr(holder, "animation_data", None) if holder is not None else None
                if ad is None:
                    continue
                for fc in ad.drivers:
                    for var in fc.driver.variables:
                        for t in var.targets:
                            if t.id == scene:
                                out.append((t, scene))
    return out


def _write_object(path, obj):
    """obj with what it points to, without any Scene: the scene links of drivers are
    off only while the file is written (put back right after, nothing is evaluated)."""
    cut = _scene_driver_targets()
    try:
        for t, _scene in cut:
            t.id = None
        bpy.data.libraries.write(path, {obj}, path_remap='ABSOLUTE')
    finally:
        for t, scene in cut:
            t.id = scene


def _keep_names(obj):
    """What the work window keeps: the object, its Bake Source and its cameras."""
    names = [obj.name]
    src = wf.bake_source_of(obj)
    if src is not None:
        names.append(src.name)
    cam = getattr(obj, "multicamproject_cam", None)
    if cam is not None:
        cams = [it.camera for it in cam.cameras]
        cams += [getattr(cam, f"slot_{i}") for i in range(1, 7)]
        names += sorted({c.name for c in cams if c is not None})
    return names


def _save_paint():
    """Painted MSK_ / CMX1_ / CMX2_ into their files: the other Blender reads the files."""
    try:
        from ..camera_project import paint_tex
    except ImportError:
        return
    paint_tex.save_dirty()


BUILD_LOG = "build.log"      # a headless build's console output (its error, when it failed)
HEADLESS = {}               # send-out id -> the background Blender building its work file


def send_out(context, obj, start="", save_as="", headless=False):
    """Write obj (with everything it points to) for a new Blender and open it there.
    `start`: 'REMESH' / 'RETOPO' opens the window in the PolyCut tool / the retopo.
    `save_as`: where Ctrl+S / Save in the window saves it.
    `headless` (Automate, needs save_as): a background Blender builds the work file, saves
    it at `save_as` and quits - no window; HEADLESS[id] is its process (headless_result).
    Returns the send-out id."""
    if headless and not save_as:
        raise RuntimeError("A headless Send Out needs the work file's path")
    main = bpy.data.filepath
    if not main:
        raise RuntimeError("Save the main file first (Receive copies the bakes into its folder)")
    if obj.mode != 'OBJECT':
        obj.update_from_editmode()
    _save_paint()
    _clear_old_jobs()
    from . import originals
    loaded = originals.ensure_loaded(obj)       # the window gets the full original
    if ensure_origin(obj):
        print(f"[MultiCamProject] {obj.name}: origin centered before Send Out")
    try:
        return _send_out(context, obj, start, save_as, main, headless)
    finally:
        originals.offload_quiet(loaded, context.scene)


def headless_result(job_id):
    """A headless build: None while it runs, else '' when its work file is saved and the
    main file knows it (window.json), or why not (the end of its log)."""
    proc = HEADLESS.get(job_id)
    if proc is not None and proc.poll() is None:
        return None
    HEADLESS.pop(job_id, None)
    if _saved_window({"id": job_id}):
        return ""
    try:
        with open(os.path.join(job_dir(job_id), BUILD_LOG), encoding="utf-8",
                  errors="replace") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
    except OSError:
        lines = []
    # build.py prints its traceback, then this marker: the exception is the line above it
    # (other add-ons print their own errors at quit - not this build's)
    marks = [i for i, ln in enumerate(lines) if "work file not built" in ln]
    if marks and marks[-1] > 0:
        why = lines[marks[-1] - 1]
    else:
        ours = [ln for ln in lines if "[MultiCamProject]" in ln]
        why = (ours or lines or ["no output"])[-1]
    code = proc.returncode if proc is not None else "?"
    return f"work file not saved (exit {code}): {why[:200]}"


def stop_headless(job_id):
    proc = HEADLESS.pop(job_id, None)
    if proc is not None and proc.poll() is None:
        proc.kill()


def _send_out(context, obj, start, save_as, main, headless=False):
    job_id = uuid.uuid4().hex[:12]
    os.makedirs(bakes_dir(job_id), exist_ok=True)
    lib = os.path.join(job_dir(job_id), OPEN_FILE)
    # the real object, written with its dependencies (the main file is not changed): its
    # mesh, MCP_ / MAT_ and textures, GN, the cameras of its list with their photos, the
    # Bake Source and the parents. A Scene can't be written (Blender 5.2 crashes)
    _write_object(lib, obj)
    src = wf.bake_source_of(obj)
    scene = context.scene
    settings = {
        "id": job_id, "lib": lib, "object": obj.name, "main": main, "keep": _keep_names(obj),
        "addon": __package__.rsplit(".modules", 1)[0],
        "original": src.name if src is not None else "",
        "bakes": bakes_dir(job_id), "scene": _scene_settings(scene),
        "work_bakes": _work_bakes(scene, obj),
        "render": [scene.render.resolution_x, scene.render.resolution_y,
                   scene.render.pixel_aspect_x, scene.render.pixel_aspect_y],
        "unit_system": scene.unit_settings.system,
        "unit_scale": scene.unit_settings.scale_length, "start": start, "save_as": save_as,
        "target": _target(context, obj), "headless": headless, "color": color_settings(scene),
        "scene_props": driver_scene_props(scene)}
    settings_path = os.path.join(job_dir(job_id), SETTINGS_FILE)
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump(settings, f)
    obj[OUT_KEY] = json.dumps({"id": job_id, "time": time.time(),
                               "matrix": _matrix_list(obj.matrix_world),
                               "sig": mesh_signature(obj)})
    script = os.path.join(os.path.dirname(__file__), "build.py")
    if headless:
        log = open(os.path.join(job_dir(job_id), BUILD_LOG), "w", encoding="utf-8")
        try:
            HEADLESS[job_id] = subprocess.Popen(
                [bpy.app.binary_path, "--background", "--python", script, "--", settings_path],
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        finally:
            log.close()         # the child keeps its own handle
    else:
        subprocess.Popen([bpy.app.binary_path, "--python", script, "--", settings_path])
    return job_id


def color_settings(scene):
    """The main file's color management: a new window opens on Blender's default (AgX),
    which shows the same textures flatter than the main file's Standard."""
    v = scene.view_settings
    return [scene.display_settings.display_device, v.view_transform, v.look, v.exposure,
            v.gamma]


def apply_color(scene, vals):
    if not vals:                # older hand-offs: nothing sent
        return
    d = scene.display_settings
    v = scene.view_settings
    for owner, attr, val in ((d, "display_device", vals[0]), (v, "view_transform", vals[1]),
                             (v, "look", vals[2]), (v, "exposure", vals[3]),
                             (v, "gamma", vals[4])):
        try:
            setattr(owner, attr, val)
        except (TypeError, ValueError) as e:    # a name this Blender doesn't have
            print(f"[MultiCamProject] work window: color {attr} not set: {e}")


def _target(context, obj):
    """obj's triangle budget from the Estimation (0 = none / module off)."""
    try:
        from ..estimation import core as est
        return est.target_of(context, obj)
    except Exception as e:      # never stop a Send Out over the estimate
        print(f"[MultiCamProject] {obj.name}: no Estimation budget: {e}")
        return 0


def _work_bakes(scene, obj):
    """Where a saved work window keeps its bakes: the main file's bake folder itself (the
    same file names as the main file's - only the Export textures matter)."""
    try:
        from ..baking import common
        return common.output_dir(scene)
    except ImportError:
        return os.path.join(os.path.dirname(bpy.data.filepath), "01.Bake")


def paint_dir(scene):
    """Where a work window makes its CMX1_ / CMX2_: the main file's bake folder (01.Bake),
    so both files read the same file - '' outside a work window."""
    return _bakes_dest(scene) if is_work_window(scene) else ""


def _bakes_dest(scene):
    """The work window's bake folder - an older window's _work or _work/<object> moves up
    to the main bake folder (a long object name twice went past Windows' 260 characters).
    Relative (//, the saved window sits in the bake folder) or, when the folder is not there
    (another computer, a moved project), the saved window's own folder."""
    stored = scene.get(WORK_BAKES_KEY, "")
    dest = _abs(stored)
    trimmed = dest
    if trimmed and os.path.basename(os.path.dirname(trimmed)) == WORK_SUBDIR:
        trimmed = os.path.dirname(trimmed)
    if trimmed and os.path.basename(trimmed) == WORK_SUBDIR:
        trimmed = os.path.dirname(trimmed)
    if trimmed != dest:
        scene[WORK_BAKES_KEY] = trimmed
        dest = trimmed
    if bpy.data.filepath and (not dest or not os.path.isdir(dest) or _above_main(scene, dest)):
        dest = os.path.dirname(bpy.data.filepath)
    return dest


def _above_main(scene, dest):
    """dest is a folder ABOVE the main file's (2026-11-03: a key of nine '..' named
    D:\\ggdrive - it exists, so it passed; every bake and _previous went there)."""
    main = _abs(scene.get(WORK_KEY, ""))
    if not main:
        return False
    d = os.path.normcase(os.path.join(os.path.normpath(dest), ""))
    m = os.path.normcase(os.path.join(os.path.dirname(main), ""))
    return m.startswith(d) and m != d


def open_saved(obj):
    path = saved_window(obj)
    if not path:
        raise RuntimeError("The work window was not saved (or its file is gone)")
    subprocess.Popen([bpy.app.binary_path, path])


def cancel(obj):
    """Forget the send-out; the main object stays as it is. Its saved work file is kept as
    the last one (the row's Blender button sends the current mesh into it again)."""
    path = saved_window(obj)
    if path:
        obj[LAST_WINDOW_KEY] = _rel(path)
    if OUT_KEY in obj:
        del obj[OUT_KEY]


def last_window(obj):
    """The work file obj was linked to before its X ('' = none / gone)."""
    path = _abs(obj.get(LAST_WINDOW_KEY, "")) if obj is not None else ""
    return path if path and os.path.isfile(path) else ""


# ---------------------------------------------------------------- an existing work file again

def send_mesh(obj, path):
    """Link obj to the saved work file at `path` and send its current mesh along: the window
    keeps what it has in "old version" and takes this mesh (take_incoming). Opens it.
    Returns the window's object name."""
    _save_paint()
    work_name = relink(obj, path)
    rec = out_record(obj)
    folder = job_dir(rec["id"])
    os.makedirs(folder, exist_ok=True)
    if obj.mode != 'OBJECT':
        obj.update_from_editmode()
    ensure_origin(obj)
    lib = os.path.join(folder, INCOMING_FILE)
    bpy.data.libraries.write(lib, {obj.data}, path_remap='ABSOLUTE')
    applied = bool(obj.get(wf.APPLIED_KEY))
    info = {"time": time.time(), "mesh": obj.data.name, "matrix": _matrix_list(obj.matrix_world),
            "decimate": not wf.is_retopo(obj) and not applied,
            "color": color_settings(bpy.context.scene)}
    tmp = os.path.join(folder, INCOMING_JSON + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(info, f)
    os.replace(tmp, os.path.join(folder, INCOMING_JSON))
    _stamp_record(obj)          # placement + signature as sent now
    if LAST_WINDOW_KEY in obj:
        del obj[LAST_WINDOW_KEY]
    subprocess.Popen([bpy.app.binary_path, path])
    return work_name


def _old_version(scene, obj):
    """A copy of obj as it is now (mesh, materials; no GN, no add-on links) in the hidden
    "old version" collection, named <obj>_v<n>."""
    coll = bpy.data.collections.get(OLD_COLLECTION)
    if coll is None:
        coll = bpy.data.collections.new(OLD_COLLECTION)
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    taken = [int(o.name.rsplit("_v", 1)[1]) for o in coll.objects
             if "_v" in o.name and o.name.rsplit("_v", 1)[1].isdigit()]
    n = max(taken, default=0) + 1
    dup = obj.copy()
    dup.data = obj.data.copy()
    dup.name = dup.data.name = f"{obj.name}_v{n}"
    dup.animation_data_clear()
    for m in [m for m in dup.modifiers if m.type == 'NODES']:
        dup.modifiers.remove(m)
    for group, attrs in (("multicamproject_cam", ("is_setup", "material")),
                         ("multicamproject_bake", ("bake_source", "source", "material"))):
        d = getattr(dup, group, None)
        for a in attrs if d is not None else ():
            try:
                setattr(d, a, False if a == "is_setup" else None)
            except (AttributeError, TypeError):
                pass
    for c in list(dup.users_collection):
        c.objects.unlink(dup)
    coll.objects.link(dup)
    for vl in scene.view_layers:
        lc = vl.layer_collection.children.get(coll.name)
        if lc is not None:
            lc.exclude = True
    return dup


def take_incoming(scene):
    """In a work window: a mesh the main file sent for this window (send_mesh) replaces the
    work object's mesh; what it had goes to "old version" first. The object keeps its
    modifiers, materials and settings; a dense mesh gets the Decimate decision again.
    Returns the old version's name, or '' when nothing was waiting."""
    job_id = scene.get(WORK_ID_KEY, "")
    obj = work_object(scene)
    if not job_id or obj is None:
        return ""
    folder = job_dir(job_id)
    try:
        with open(os.path.join(folder, INCOMING_JSON), encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return ""
    lib = os.path.join(folder, INCOMING_FILE)
    if info.get("time", 0) <= scene.get(WORK_TAKEN_KEY, 0) or not os.path.isfile(lib):
        return ""
    if obj.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    flat = info["matrix"]
    m = Matrix([flat[i:i + 4] for i in range(0, 16, 4)])
    kinds = ("materials", "images", "node_groups", "textures")
    before = {k: set(getattr(bpy.data, k)) for k in kinds}
    with bpy.data.libraries.load(lib, link=False) as (src, dst):
        dst.meshes = [info["mesh"]] if info["mesh"] in src.meshes else src.meshes[:1]
    new = dst.meshes[0] if dst.meshes else None
    if new is None:
        raise RuntimeError(f"no mesh in {lib}")
    old = _old_version(scene, obj)      # only once the new mesh is here
    # the mesh stays in its own local space and the object takes the main file's placement,
    # as Send Out's build does. Transforming the mesh as well moved it twice (2026-11-03:
    # Window_Heater_Curtains 2.64 m off in the work window)
    mats = list(obj.data.materials)
    prev = obj.data
    _carry_split(prev, new)
    obj.data = new
    new.materials.clear()               # the window's own materials, not the copies
    for mat in mats:
        new.materials.append(mat)
    if prev.users == 0:
        bpy.data.meshes.remove(prev)
    new.name = obj.name
    obj.parent = None
    obj.matrix_world = m
    for k in kinds:                     # what came along with the mesh and is unused now
        coll = getattr(bpy.data, k)
        for idb in [i for i in coll if i not in before[k] and i.users == 0]:
            coll.remove(idb)
    if info.get("decimate"):
        if wf.APPLIED_KEY in obj:
            del obj[wf.APPLIED_KEY]
        dec = wf.ensure_stack(obj, applied_ok=False)
        if dec is not None:
            dec.show_viewport = wf.preview_ok(obj)
        wf.set_gn(obj, False)           # decided again first (decimate_pending)
    apply_color(scene, info.get("color"))   # an older window still on AgX
    scene[WORK_TAKEN_KEY] = info["time"]
    for f in (INCOMING_JSON, INCOMING_FILE):
        try:
            os.remove(os.path.join(folder, f))
        except OSError:
            pass
    obj.update_tag()
    return old.name


def _scene_drivers():
    """(variable target, scene prop key) of every material driver that reads a scene's
    custom property - delivery scans drive their Emission Strength from
    scene["scan_emission_strength"]."""
    for mat in bpy.data.materials:
        ad = mat.node_tree.animation_data if mat.node_tree else None
        for fc in (ad.drivers if ad else ()):
            for var in fc.driver.variables:
                for t in var.targets:
                    path = t.data_path
                    if t.id_type == 'SCENE' and path.startswith('["') and path.endswith('"]'):
                        yield t, path[2:-2]


def driver_scene_props(scene):
    """{key: value} of the scene props the materials' drivers read (sent to a work window)."""
    out = {}
    for _t, key in _scene_drivers():
        value = scene.get(key)
        if isinstance(value, (int, float)):
            out[key] = value
    return out


def fix_scene_drivers(scene, values=None):
    """Material drivers whose scene is not in this file (a work window has its own scene):
    they read `scene` again, with the main file's values. Without it Emission Strength is 0
    and Bake from Source comes out black. Returns how many were fixed."""
    values = values or {}
    n = 0
    for t, key in _scene_drivers():
        if key not in scene:        # (unknown: 1.0 - the scan's own colors)
            scene[key] = values.get(key, 1.0)
        if t.id is None or t.id.name not in bpy.data.scenes:
            t.id = scene
            n += 1
    return n


_take_tries = [0]


def _take_later():
    """After a work file opens: take a waiting mesh once the window is up."""
    _take_tries[0] += 1
    wm = bpy.context.window_manager
    if not wm or not wm.windows:
        return None if _take_tries[0] > 40 else 0.25
    scene = bpy.context.scene
    if is_work_window(scene):       # a saved work file (Automate's): its two editors, once
        try:
            from . import layout
            layout.apply_once(scene)
        except Exception as e:
            print(f"[MultiCamProject] work file layout skipped: {e}")
    try:
        name = take_incoming(scene) if is_work_window(scene) else ""
    except Exception as e:      # never break opening the file
        print(f"[MultiCamProject] new mesh from the main file not taken: {e}")
        return None
    if is_work_window(scene):   # Decimate, uv_normal, cameras, projection cleared - once
        from . import prepare  # (a new mesh from the main file gets them too)
        if name:
            scene[prepare.PREPARED_KEY] = False
        with bpy.context.temp_override(window=wm.windows[0]):   # BAo_ bakes as a job
            lines = prepare.run_once(bpy.context, scene)
        if lines and not name:
            win = wm.windows[0]

            def draw_prepared(menu, _context):
                for line in lines:
                    menu.layout.label(text=line)
            with bpy.context.temp_override(window=win):
                wm.popup_menu(draw_prepared, title="Work file prepared", icon='CHECKMARK')
    if name:
        print(f"[MultiCamProject] new mesh from the main file - the previous one is '{name}' "
              f"in '{OLD_COLLECTION}'")
        win = wm.windows[0]

        def draw(menu, _context):
            menu.layout.label(text=f"The previous version is '{name}' in '{OLD_COLLECTION}' "
                                   "(hidden)", icon='INFO')
        with bpy.context.temp_override(window=win):
            wm.popup_menu(draw, title="New mesh from the main file", icon='IMPORT')
        for area in win.screen.areas:
            area.tag_redraw()
    return None


@persistent
def _on_load_incoming(_):
    if bpy.data.filepath:   # paths of another computer / the drive's root: fixed first
        for scene in bpy.data.scenes:
            try:
                rep = repair_paths(scene)
                if rep["paths"] or rep["textures"]:
                    print(f"[MultiCamProject] {scene.name}: paths fixed on load: "
                          f"{rep['paths'] + rep['textures']}")
            except Exception as e:
                print(f"[MultiCamProject] paths not checked on load: {e}")
        try:                # scans that opened empty: their files on this computer
            from . import originals
            found = originals.repair_links(bpy.context.scene or bpy.data.scenes[0])
            if found:
                print(f"[MultiCamProject] scan links repaired on load: {found}")
        except Exception as e:
            print(f"[MultiCamProject] scan links not checked on load: {e}")
    if bpy.data.filepath:   # a saved work window still baking into _work(/<object>)
        try:
            for scene in bpy.data.scenes:
                if is_work_window(scene):
                    _move_bakes_for_save(scene)
        except Exception as e:
            print(f"[MultiCamProject] work window bakes not moved: {e}")
    _take_tries[0] = 0
    bpy.app.timers.register(_take_later, first_interval=0.3)


# ---------------------------------------------------------------- work window: Send Back

def save_target(scene):
    """Where an unsaved work window saves on Ctrl+S / Save ('' = Blender's own Save As)."""
    if bpy.data.filepath or not is_work_window(scene):
        return ""
    return scene.get(WORK_SAVE_AS_KEY, "")


def work_object(scene):
    obj = bpy.data.objects.get(scene.get(WORK_OBJECT_KEY, ""))
    return obj if obj is not None and obj.type == 'MESH' else None


def _fresh(obj):
    """Which bakes are up to date in the work window (its own stamps, read uncached)."""
    try:
        from ..baking import common, fingerprint
    except ImportError:
        return {}
    d = common.data(obj)
    size = common.resolution(obj)
    ba = bool(d.ba_image and d.ba_fingerprint and (not d.ba_size or d.ba_size == size)
              and d.ba_fingerprint.split(":")[0] == fingerprint.source_state(obj))
    bp = bool(d.bap_image and d.bp_fingerprint and (not d.bp_size or d.bp_size == size)
              and d.bp_fingerprint.split(":")[0] == fingerprint.projection_state(obj))
    return {
        "ba": ba, "bp": bp,
        "bng": bool(ba and d.bng_image and d.bng_fingerprint.startswith(d.ba_fingerprint + "|")),
        "bnp": bool(bp and d.bnp_image and d.bnp_fingerprint.startswith(d.bp_fingerprint + "|")),
        "alb": bool(d.alb_image and d.fingerprint and d.fingerprint == fingerprint.compute(obj)),
        "nor": _nor_fresh(obj),
    }


def _nor_fresh(obj):
    """NOR_ is made from this window's current ALB_ and normal settings."""
    try:
        from ..baking import common, normal
    except ImportError:
        return False
    d = common.data(obj)
    return bool(d.nor_image and d.nor_fingerprint and d.nor_fingerprint == normal.state(obj))


ORIGIN_KEY = "multicamproject_origin_centered"     # work object: Finalize centered its origin


def center_origin_kept(obj):
    """Finalize in a work window: the origin to the bottom center (as Export wants it), the
    bakes that were current stay current (only the mesh's local numbers moved, nothing in
    the world). Receive centers the main file's origin the same way."""
    from ..export import fixes
    try:
        from ..baking import common
    except ImportError:
        return
    d = common.data(obj)
    before = {"fresh": _fresh(obj),
              "stamps": {k: getattr(d, k) for k in ("ba_fingerprint", "bng_fingerprint",
                                                    "bp_fingerprint", "bnp_fingerprint",
                                                    "fingerprint", "nor_fingerprint")}}
    fixes.center_origin(obj)
    obj[ORIGIN_KEY] = True
    _restamp(obj, before, [])


def ensure_origin(obj):
    """The origin at the bottom center (as Export wants it) before obj leaves a file: the
    main file's Send Out / Open Existing, the window's build and Send Back. Only when it is
    off (the bakes stay current). Returns True when it moved."""
    if obj is None or obj.type != 'MESH' or obj.library or obj.data.users > 1:
        return False
    try:
        from ..export import checks
    except ImportError:
        return False
    if max(abs(v) for v in checks._bbox_pivot(obj)) <= 0.001:
        return False
    center_origin_kept(obj)
    return True


def send_back(context):
    """The work object's base mesh + manifest into its hand-off folder. Returns faces."""
    scene = context.scene
    obj = work_object(scene)
    job_id = scene.get(WORK_ID_KEY, "")
    if obj is None or not job_id:
        raise RuntimeError("This window's object is gone")
    from ... import module_manager
    if module_manager.is_loaded("remesh"):      # seams an undo of Dyntopo took: back first
        from ..remesh import dyntopo_guard
        dyntopo_guard.settle(leave=True)
    if obj.mode != 'OBJECT':
        obj.update_from_editmode()
    ensure_origin(obj)          # checked once more as it leaves: Receive centers it too
    obj[ORIGIN_KEY] = True
    _save_paint()
    folder = job_dir(job_id)
    os.makedirs(folder, exist_ok=True)
    me = obj.data.copy()
    me.name = obj.name
    me.materials.clear()        # the faces keep their slot index; the main file has the slots
    if obj.matrix_world != Matrix.Identity(4):      # Receive reads world space (a centered origin)
        me.transform(obj.matrix_world)
        if obj.matrix_world.determinant() < 0:
            me.flip_normals()
    try:
        bpy.data.libraries.write(os.path.join(folder, MESH_FILE), {me}, path_remap='ABSOLUTE')
        faces = len(me.polygons)
    finally:
        bpy.data.meshes.remove(me)
    man = {"mesh": obj.name, "time": time.time(),
           "modifiers": [m.name for m in obj.modifiers],
           "applied": bool(obj.get(wf.APPLIED_KEY)),
           "origin_centered": bool(obj.get(ORIGIN_KEY))}
    dec, snap = wf.decimate_modifier(obj), wf.snap_modifier(obj)
    if dec is not None:
        man["decimate"] = {"ratio": dec.ratio, "show_viewport": dec.show_viewport}
    if snap is not None:
        man["snap"] = {"show_viewport": snap.show_viewport}
    cam = getattr(obj, "multicamproject_cam", None)
    if cam is not None and cam.is_setup:
        from ..camera_project import core as cp
        man["slots"] = [getattr(cam, f"slot_{i}").name if getattr(cam, f"slot_{i}") else ""
                        for i in range(1, 7)]
        man["slot_count"] = cam.slot_count
        man["user_picked"] = cam.user_picked
        man["resorted"] = cam.resorted
        man["paint_mode"] = cam.paint_mode
        man["shifts"] = {it.camera.name: list(it.shift) for it in cam.shifts
                         if it.camera is not None and not cp.is_global(it.camera)}
        man["cameras"] = [(it.camera.name, it.score, it.coverage) for it in cam.cameras
                          if it.camera is not None]
        man["removed"] = [r.camera.name for r in cam.removed if r.camera is not None]
        man["coverage_filter"] = cam.coverage_filter
    try:
        from ..baking import common
        d = common.data(obj)
        bakes = os.path.normcase(os.path.abspath(common.output_dir(scene)))
        main = paint_dir(scene)     # the paint textures are made right in the main 01.Bake
        main = os.path.normcase(os.path.abspath(main)) if main else ""
        tex = {}
        for ptr, _fn, _n in TEXTURES:
            path = common.image_file(getattr(d, ptr))
            if not path or not os.path.isfile(path):
                continue
            where = os.path.normcase(os.path.dirname(os.path.abspath(path)))
            if where == bakes or (main and where == main and ptr in PAINT_POINTERS):
                tex[ptr] = path     # baked / painted in this window
        man["textures"] = tex
        man["fresh"] = _fresh(obj)
        man["stamps"] = {k: getattr(d, k) for k in ("ba_fingerprint", "bng_fingerprint",
                                                    "bp_fingerprint", "bnp_fingerprint",
                                                    "fingerprint", "ba_parts", "nor_fingerprint")}
        man["meta"] = {k: getattr(d, k) for k in META}
        man["size"] = {"tex_size": d.tex_size, "resolution": common.resolution(obj, scene)}
        man["final"] = bool(d.locked)       # Bake Final here: Receive locks it in the main file
        from ..baking import tiles_bake
        man["tiles"] = tiles_bake.to_manifest(obj, scene)     # Texture Tiles (or None)
    except ImportError:
        pass
    tmp = os.path.join(folder, MANIFEST + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(man, f)
    os.replace(tmp, os.path.join(folder, MANIFEST))     # Receive never reads half a file
    return faces


# ---------------------------------------------------------------- main file: Receive

def _load_mesh(job_id, name):
    path = os.path.join(job_dir(job_id), MESH_FILE)
    with bpy.data.libraries.load(path, link=False) as (src, dst):
        dst.meshes = [n for n in src.meshes if n == name] or list(src.meshes[:1])
    if not dst.meshes or dst.meshes[0] is None:
        raise RuntimeError("The sent mesh could not be read - Send Back again")
    return dst.meshes[0]


def _to_local(me, obj):
    """The window's mesh is in world space (its transforms applied): into obj's space."""
    m = obj.matrix_world.inverted()
    me.transform(m)
    if m.determinant() < 0:
        me.flip_normals()


def _carry_split(old, new):
    """The export's split parts (face attributes) onto the received mesh."""
    try:
        from ..export import split
    except ImportError:
        return
    split.carry_over(old, new)


def _swap_mesh(obj, me):
    old = obj.data
    _carry_split(old, me)
    for m in old.materials:
        me.materials.append(m)
    name = old.name
    shared = old.users > 1
    obj.data = me
    if shared:
        old.name = name + "_before_work"
    else:
        bpy.data.meshes.remove(old)
    me.name = name


def _take_modifiers(obj, man):
    """Modifiers the window applied or removed go here too, a Snap it added comes too;
    Decimate / Snap take its values."""
    kept = set(man["modifiers"])
    for m in [m for m in obj.modifiers if m.type != 'NODES' and m.name not in kept]:
        obj.modifiers.remove(m)
    dec, snap = wf.decimate_modifier(obj), wf.snap_modifier(obj)
    if snap is None and "snap" in man and wf.bake_source_of(obj) is not None:
        snap = wf.set_snap(obj, True)       # switched on in the window: the same result here
    if dec is not None and "decimate" in man:
        dec.ratio = man["decimate"]["ratio"]
        dec.show_viewport = man["decimate"]["show_viewport"]
    if snap is not None and "snap" in man:
        snap.show_viewport = man["snap"]["show_viewport"]
    if man.get("applied"):
        obj[wf.APPLIED_KEY] = True
        wf.set_gn(obj, True)    # the Decimate was decided in the window (Receive rescores)


def _take_cameras(obj, scene, man):
    """Slot picks and per-object shifts (VCMix's channels mean slots 1/2/3)."""
    cam = getattr(obj, "multicamproject_cam", None)
    if cam is None or not cam.is_setup or "slots" not in man:
        return
    from ..camera_project import core as cp
    for i, name in enumerate(man["slots"], 1):
        c = bpy.data.objects.get(name) if name else None
        setattr(cam, f"slot_{i}", c if c is not None and c.type == 'CAMERA' else None)
    if cam.slot_count != man["slot_count"]:
        cam["slot_count"] = int(man["slot_count"])     # raw: no re-pick from the callback
    cam.user_picked = man["user_picked"]
    if "resorted" in man:           # Resort red only when the window never resorted either
        cam.resorted = man["resorted"]
    if man.get("paint_mode") in {'TEXTURE', 'VERTEX'}:     # Texture Mask / Vertex Sharp-Smooth
        cam.paint_mode = man["paint_mode"]
    if "cameras" in man:            # the list as scored / edited in the window
        cam.cameras.clear()
        for name, score, cov in man["cameras"]:
            c = bpy.data.objects.get(name)
            if c is not None and c.type == 'CAMERA':
                it = cam.cameras.add()
                it.camera, it.score, it.coverage = c, score, cov
        cam.removed.clear()
        for name in man["removed"]:
            c = bpy.data.objects.get(name)
            if c is not None and c.type == 'CAMERA':
                cam.removed.add().camera = c
        cam["cam_index"] = -1           # raw: no solo from the callback
        cam.coverage_filter = man["coverage_filter"]
    for name, shift in man["shifts"].items():
        c = bpy.data.objects.get(name)
        if c is not None and c.type == 'CAMERA' and not cp.is_global(c):
            it = cp.shift_item(obj, c, create=True)
            if tuple(round(v, 6) for v in it.shift) != tuple(round(v, 6) for v in shift):
                it.shift = shift            # the slider's own update: modifier + photo offset
    cp.apply_slots(obj, scene)


def _take_textures(obj, scene, man):
    """The bakes made in the window over the object's own files (the old ones to the Recycle
    Bin), its images pointed at them. Returns (pointers taken, file names sent but gone)."""
    from ..baking import common, engine
    from ..export import fixes
    d = common.data(obj)
    taken, gone = [], []
    for ptr, fn, normal in TEXTURES:
        src = man.get("textures", {}).get(ptr)
        if not src:
            continue
        if not os.path.isfile(src):
            gone.append(os.path.basename(src))
            continue
        name = getattr(common, fn)(obj)
        dst = common.texture_path(scene, name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.normcase(os.path.abspath(src)) != os.path.normcase(os.path.abspath(dst)):
            if os.path.isfile(dst):     # the window baked into the same folder: already there
                fixes.to_recycle_bin([dst])
            shutil.copyfile(src, dst)
        img = getattr(d, ptr) or bpy.data.images.get(name)
        if img is None:
            img = bpy.data.images.load(dst, check_existing=False)
            img.name = name
        if normal:
            img.colorspace_settings.name = 'Non-Color'
        engine.link_file(img, dst)
        if ptr in PAINT_POINTERS:   # the window keeps them in the current format
            from ..camera_project import paint_tex
            paint_tex.mark_current(img)
        setattr(d, ptr, img)
        taken.append(ptr)
    for k, v in man.get("meta", {}).items():
        try:
            setattr(d, k, v)
        except (AttributeError, TypeError):
            pass
    real = _sizes_from_files(d, taken)
    _take_size(obj, scene, man.get("size"), real)
    return taken, gone


# the size each texture records (the window's note can be wrong: the window and this file
# bake into the same folder, so a later bake here may have replaced the window's files)
SIZE_OF = {"ba_image": "ba_size", "bap_image": "bp_size", "alb_image": "alb_size",
           "nor_image": "nor_size"}


def _png_size(path):
    """(width, height) from a PNG's header (no decode), None when it isn't one."""
    import struct
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", head[16:24])


def _sizes_from_files(d, taken):
    """The *_size of every texture taken = its file's real width. Returns that size when
    the files agree on one (else 0)."""
    from ..baking import common
    seen = set()
    for ptr in taken:
        wh = _png_size(common.image_file(getattr(d, ptr)))
        if wh is None:
            continue
        seen.add(wh[0])
        if ptr in SIZE_OF:
            setattr(d, SIZE_OF[ptr], wh[0])
    return seen.pop() if len(seen) == 1 else 0


def _take_size(obj, scene, size, real=0):
    """The texture size the bakes have: the window's own pick, or - on Auto - the size of
    the files taken (`real`, else the window's resolution) when it differs from this file's
    resolution, as the object's own size: bakes up to date in the window don't read
    'baked at 1K, set to 8K' here."""
    from ..baking import common
    if not size and not real:
        return
    d = common.data(obj)
    if real:        # the files decide: Auto when they match this file's resolution
        want = 'AUTO' if common.settings(scene).resolution == real else str(real)
    else:
        want = size.get("tex_size", 'AUTO')
        res = size.get("resolution")
        if want == 'AUTO' and res and common.resolution(obj, scene) != res:
            want = str(res)
    if want != d.tex_size:
        try:
            d.tex_size = want
        except TypeError:       # a resolution this file's list doesn't offer
            pass


TAKEN_LABELS = {"ba_image": "BAo_", "bn_image": "BNo_", "bap_image": "BAp_",
                "bnp_image": "BNp_", "bng_image": "BNoG_", "alb_image": "ALB_",
                "nor_image": "NOR_", "msk_image": "MSK_", "cmx1_image": "CMX1_",
                "cmx2_image": "CMX2_", "alb_inpaint": "ALB_ inpaint"}


def _status_text(obj, scene):
    """The object's stage as the EXPORT list shows it (after Receive), with what is outdated."""
    try:
        from ..baking import fingerprint
        from ..export import status
    except ImportError:
        return ""
    st = status.object_status(obj, scene, {})
    text = status.STAGES[st.stage][0]
    if st.stage == 'OUTDATED':
        why = [n for n, out in (("ALB_", fingerprint.is_outdated(obj)),
                                ("BAo_", fingerprint.original_outdated(obj)),
                                ("BAp_", fingerprint.projection_outdated(obj))) if out]
        text += f" ({', '.join(why)})" if why else ""
    return text


def _restamp(obj, man, taken):
    """What was up to date in the window is up to date here (stamped from this file's own
    state); a bake taken that was not keeps the window's stamp, so it reads outdated."""
    from ..baking import common, fingerprint
    d = common.data(obj)
    fresh, stamps = man.get("fresh", {}), man.get("stamps", {})

    def keep_time(stamp, window):
        """This file's state, the window's bake time: a BAo_ / BAp_ the window did not bake
        again keeps its stamp, so an ALB_ made from it is not read as outdated."""
        t = window.partition(":")[2]
        return f"{stamp.partition(':')[0]}:{t}" if t else stamp
    if fresh.get("ba"):
        d.ba_fingerprint = keep_time(fingerprint.stamp_source(obj), stamps.get("ba_fingerprint", ""))
    elif "ba_image" in taken:
        d.ba_fingerprint, d.ba_parts = stamps.get("ba_fingerprint", ""), stamps.get("ba_parts", "")
    if fresh.get("bng"):
        rest = stamps["bng_fingerprint"][len(stamps["ba_fingerprint"]):]
        d.bng_fingerprint = d.ba_fingerprint + rest
    elif "bng_image" in taken:
        d.bng_fingerprint = stamps.get("bng_fingerprint", "")
    if fresh.get("bp"):
        d.bp_fingerprint = keep_time(fingerprint.stamp_projection(obj),
                                     stamps.get("bp_fingerprint", ""))
    elif "bap_image" in taken:
        d.bp_fingerprint = stamps.get("bp_fingerprint", "")
    if fresh.get("bnp"):
        rest = stamps["bnp_fingerprint"][len(stamps["bp_fingerprint"]):]
        d.bnp_fingerprint = d.bp_fingerprint + rest
    elif "bnp_image" in taken:
        d.bnp_fingerprint = stamps.get("bnp_fingerprint", "")
    if fresh.get("alb"):
        d.fingerprint = fingerprint.compute(obj)
    elif "alb_image" in taken:
        d.fingerprint = stamps.get("fingerprint", "")
    # NOR_ last: its stamp holds the ALB_ stamp (Bake from Scan)
    if fresh.get("nor"):
        from ..baking import normal
        d.nor_fingerprint = normal.state(obj)
    elif "nor_image" in taken:
        d.nor_fingerprint = stamps.get("nor_fingerprint", "")


def _reload_shown(obj):
    """ALB_ (with its inpaint) and NOR_ read again from their files, sent or not: Blender keeps
    the pixels it loaded, and a Load in 02.Overrides is never sent or re-pointed, so the preview
    stayed old when the window changed that file. Lazy, no decode here. An image edited here
    and not saved, or whose file is gone, keeps its pixels. Returns the labels kept unsaved."""
    from ..baking import common
    d = common.data(obj)
    unsaved, seen = [], set()
    for label, img in (("ALB_", d.alb_image), ("ALB_ inpaint", getattr(d, "alb_inpaint", None)),
                       ("NOR_", d.nor_image)):
        if img is None or img.name in seen or img.packed_file:
            continue
        seen.add(img.name)
        path = common.image_file(img)
        if not path or not os.path.isfile(path):
            continue
        if img.is_dirty:
            unsaved.append(label)
            continue
        img.reload()
    return unsaved


def _refresh(obj, scene):
    """The Refresh button for obj: MCP_ / MAT_ rebuilt with the new textures, cameras rewired."""
    try:
        from ..baking import cache, gn_final, matsync
    except ImportError:
        return
    matsync.sync(obj, scene, full=True)
    if gn_final.get_modifier(obj) is not None:
        gn_final.write_inputs(obj, scene)
    cache.clear()


def _keep_window_verdict(obj, man, taken):
    """Receive never makes a bake outdated that was up to date in the window: anything that
    still reads outdated here once Receive is done is stamped again from this file's state,
    and the note says what differed. Returns the notes."""
    from ... import steps
    from ..baking import cache, fingerprint, normal
    fresh = man.get("fresh", {})
    checks = (("ba", "BAo_", fingerprint.ba_outdated, fingerprint.ba_why),
              ("bp", "BAp_", fingerprint.bp_outdated, None),
              ("alb", "ALB_", fingerprint.is_outdated, None),
              ("nor", "NOR_", normal.nor_outdated, None))
    cache.clear()
    off = []
    for key, label, outdated, why in checks:
        if fresh.get(key) and outdated(obj):
            off.append(f"{label} ({why(obj)})" if why else label)
    notes = []
    if off:
        print(f"[MultiCamProject] Receive '{obj.name}': read outdated here, current in the "
              f"window - stamped again: {'; '.join(off)}")
        _restamp(obj, man, taken)
        cache.clear()
        still = [label for key, label, outdated, _w in checks if fresh.get(key) and outdated(obj)]
        notes.append(f"stamped as in the window: {', '.join(off)}"
                     + (f" - still outdated: {', '.join(still)}" if still else ""))
    steps.forget()
    if fresh.get("ba") and 3 not in steps.state(obj, bpy.context.scene, fresh=True).done:
        why = ("02 not done here (Decimate / uv_normal)" if not steps.mesh_done(obj)
               else f"BAo_ {fingerprint.ba_why(obj) or 'missing'}")
        print(f"[MultiCamProject] Receive '{obj.name}': Raw here - {why}")
        notes.append(f"Raw here: {why}")
    return notes


def _lock_received(obj, scene):
    """A Bake Final from the window: Lock Finish (receive dropped the ALB_ inpaint first).
    Returns the note. Locked in the window = Locked here, always: the window decided."""
    from ..baking import operators as bake_ops
    why = bake_ops.lock_final(obj, scene)
    if not why:
        return "Locked Finish (final from the window)"
    from ... import steps
    from ..baking import common
    folder = common.export_textures_dir(scene)
    if folder:          # what lock_final does, without its 07 check
        from ..export import fbx
        fbx.copy_textures([obj], os.path.dirname(folder))
    common.data(obj).locked = True
    steps.forget()
    return f"Locked Finish (final from the window - here: {why})"


def receive(context, obj, action='REPLACE'):
    """Take back what the work window sent. REPLACE: mesh, modifiers, slots / shifts, bakes,
    materials, stamps. ADD: the window's mesh joined into obj, nothing else."""
    man = new_send(obj) if obj is not None and out_record(obj) else None
    rec = out_record(obj)
    if man is None or rec is None:
        raise RuntimeError("Nothing new sent back - press Send Back in the work window")
    if obj.mode != 'OBJECT':
        raise RuntimeError("Object Mode first")
    scene = context.scene
    final = bool(man.get("final")) and action == 'REPLACE'
    bake = getattr(obj, "multicamproject_bake", None)
    if bake is not None and bake.locked and not final:
        raise RuntimeError("Locked Finish here - unlock it in 08 first (or Bake Final in the "
                           "work window)")
    if final:       # the window's final replaces it: unlocked to take it, locked again below
        bake.locked = False
        # its new ALB_ is the final: this file's ALB_ inpaint goes before NOR_ is re-stamped
        # (NOR_'s stamp names the ALB_ it was made from) - unless the window sends its own
        # (an Inpaint Final there): that one is taken below
        if "alb_inpaint" not in man.get("textures", {}):
            from ..baking import operators as bake_ops
            bake_ops.drop_alb_inpaint(obj, scene)
    me = _load_mesh(rec["id"], man["mesh"])
    if action == 'ADD':
        tmp = bpy.data.objects.new(f"{obj.name}_work", me)     # world space, like the window
        scene.collection.objects.link(tmp)
        with context.temp_override(active_object=obj, object=obj,
                                   selected_objects=[obj, tmp],
                                   selected_editable_objects=[obj, tmp]):
            bpy.ops.object.join()
        faces = len(me.polygons)
        if me.users == 0:
            bpy.data.meshes.remove(me)
        try:
            from ..baking import matsync
            matsync.sync(obj, scene)
        except ImportError:
            pass
    else:
        _to_local(me, obj)
        faces = len(me.polygons)
        _swap_mesh(obj, me)
        if man.get("origin_centered"):  # centered in the window: here too (before the stamps)
            from ..export import fixes
            fixes.center_origin(obj)
        _take_modifiers(obj, man)
        _take_cameras(obj, scene, man)
        taken, gone = [], []
        try:
            taken, gone = _take_textures(obj, scene, man)
        except ImportError:
            pass
        _refresh(obj, scene)
        try:
            _restamp(obj, man, taken)
            from ..baking import cache
            cache.clear()
        except ImportError:
            pass
        tile_files = []
        if "tiles" in man:              # Texture Tiles: after the object's own stamps
            try:
                from ..baking import tiles_bake
                tile_files = tiles_bake.from_manifest(obj, scene, man["tiles"])
            except ImportError:
                pass
        try:            # Load: the image at 02.Overrides (never sent, never copied to 01.Bake)
            from ..tex_override import core as tex
            tex.apply_modes(scene, obj)
        except Exception as e:
            print(f"[MultiCamProject] Receive {obj.name}: TexOverride - {e}")
        notes = [("Textures: " + ", ".join(TAKEN_LABELS.get(p, p) for p in taken)) if taken
                 else "No new textures"]
        if tile_files:
            notes.append(f"Texture Tiles: {len(tile_files)} tile textures")
        if gone:
            notes.append("missing (bake again in the window): " + ", ".join(gone))
        try:                        # after apply_modes: wherever the images point by now
            unsaved = _reload_shown(obj)
            if unsaved:
                notes.append("unsaved edits here, not reloaded: " + ", ".join(unsaved))
        except ImportError:
            pass
        try:                        # the Polycount row shows this object, not its scan
            from ..remesh import workflow as wf
            wf.follow_in_estimation(scene, obj)
        except ImportError:
            pass
        try:
            notes += _keep_window_verdict(obj, man, taken)
        except ImportError:
            pass
        _stamp_record(obj, received=man["time"])   # received first: its bakes count as current
        if final:
            notes.append(_lock_received(obj, scene))
        stage = _status_text(obj, scene)
        if stage:
            notes.append(f"status: {stage}")
        return faces, notes
    _stamp_record(obj, received=man["time"])   # linked on: the next Send Back is new
    return faces, []


# ---------------------------------------------------------------- work window: saved

def _move_bakes_for_save(scene):
    """Before a work window is saved: its bake folder (temp) moves to the main file's
    bake folder and its images follow, so the saved file keeps its textures. Also on load
    (an older window still baking into _work or _work/<object>)."""
    dest = _bakes_dest(scene)
    obj = work_object(scene)
    if not dest or obj is None:
        return
    from ..baking import common, engine
    s = common.settings(scene)
    cur = os.path.normcase(os.path.abspath(common.output_dir(scene)))
    if cur == os.path.normcase(os.path.abspath(dest)):
        return
    os.makedirs(dest, exist_ok=True)
    d = common.data(obj)
    for ptr, _fn, _n in TEXTURES:
        img = getattr(d, ptr)
        path = common.image_file(img)
        if path and os.path.normcase(os.path.dirname(os.path.abspath(path))) == cur \
                and os.path.isfile(path):
            new = os.path.join(dest, os.path.basename(path))
            try:
                shutil.copyfile(path, new)
            except OSError as e:    # e.g. a path too long to read - bake it again
                print(f"[MultiCamProject] {os.path.basename(path)} not moved: {e}")
                continue
            engine.link_file(img, new)
    s.output_dir = os.path.join(dest, "")


def rel_to(path, blend):
    """`path` (absolute, or // of the file as it is now) relative to where `blend` is saved:
    '//...'. Unchanged when it can't be (another drive, nothing to save against)."""
    if not path or not blend:
        return path
    if path.startswith("//") and not bpy.data.filepath:
        return path         # no file yet: abspath would leave it relative to the working dir
    full = _abs(path)       # '//\' is the file's own folder, not the drive's root
    try:
        rel = os.path.relpath(full, os.path.dirname(os.path.abspath(blend)))
    except ValueError:      # another drive
        return path
    if rel == ".":          # its own folder: '//' - '//\' reads as the drive's root (D:\),
        return "//"         # the next save made that ten '..' (2026-11-03)
    return "//" + rel + (os.sep if path.endswith(("/", "\\")) else "")


PATH_PREFIXES = ("ALB_", "NOR_", "BAo_", "BAp_", "BNo_", "BNp_", "BNg_", "MSK_", "CMX1_",
                 "CMX2_")      # the add-on's texture files, looked for in the bake folder


def _ancestors(folder):
    out = []
    while folder:
        out.append(folder)
        up = os.path.dirname(folder)
        if up == folder:
            break
        folder = up
    return out


def remap_foreign(path, blend=""):
    """An absolute path from another computer (D:\\ggdrive\\... there, I:\\... here): the same
    file or folder found by the longest end of its path under one of the folders this .blend
    is in. '' when it is not found (never a match on its last name alone)."""
    if not path or path.startswith("//"):
        return ""
    full = os.path.normpath(path)
    if os.path.exists(full):
        return full
    blend = blend or bpy.data.filepath
    if not blend:
        return ""
    parts = [p for p in os.path.splitdrive(full)[1].replace("/", os.sep).split(os.sep) if p]
    here = _ancestors(os.path.dirname(os.path.abspath(blend)))
    for k in range(len(parts) - 1):         # at least two names must match
        tail = parts[k:]
        for folder in here:
            cand = os.path.join(folder, *tail)
            if os.path.exists(cand):
                return cand
    return ""


def _moves(blend):
    """This save writes into another folder than the file's own (Save As, Save Copy)."""
    if not blend or not bpy.data.filepath:
        return False
    folder = lambda p: os.path.normcase(os.path.dirname(os.path.abspath(p)))
    return folder(blend) != folder(bpy.data.filepath)


def _rebase(value, blend):
    """A '//' value of the file as it is now, the same place seen from `blend`: '//...', or
    absolute when `blend` is on another drive (nothing relative can reach it)."""
    rel = rel_to(value, blend)
    if rel != value:
        return rel
    return _abs(value) + (os.sep if value.endswith(("/", "\\")) else "")


def _fix_path(value, blend):
    """value as '//...' relative to `blend` - an absolute one first remapped when it names
    another computer's drive, a relative one moved along when the file is saved into another
    folder (Blender only does that for its own paths). None when it stays as it is."""
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("//"):
        return _rebase(value, blend) if _moves(blend) else None
    full = value if os.path.exists(os.path.normpath(value)) else remap_foreign(value, blend)
    if not full:
        return None
    if value.endswith(("/", "\\")) and not full.endswith(os.sep):
        full += os.sep
    rel = rel_to(full, blend)
    return rel if rel.startswith("//") and rel != value else None


def relative_paths(scene, blend):
    """Every folder / file setting of the add-on relative to `blend` (Photos, Scan Textures,
    Export, the cameras' photo folder ...). Send Out writes them absolute - the drive letter
    of this computer, so the work file broke on the other one (I:\\ here is D:\\ggdrive
    there). The Overrides folder is read against the main file: only remapped here,
    _relative_overrides makes it relative. Returns what changed."""
    changed = []
    if not blend:
        return changed
    for group in SCENE_GROUPS:
        pg = getattr(scene, group, None)
        if pg is None:
            continue
        for p in pg.bl_rna.properties:
            if p.type != 'STRING' or p.subtype not in {'DIR_PATH', 'FILE_PATH'} \
                    or p.is_readonly:
                continue
            value = getattr(pg, p.identifier)
            if p.identifier == "texture_override_folder":
                if value.startswith("//"):
                    if is_work_window(scene):   # against its main file: a Save As changes nothing
                        continue
                    new = _fix_path(value, blend)
                    if new is not None:
                        setattr(pg, p.identifier, new)
                        changed.append(p.identifier)
                elif value and not os.path.isdir(os.path.normpath(value)):
                    full = remap_foreign(value, blend)
                    if full:
                        setattr(pg, p.identifier, os.path.join(full, ""))
                        changed.append(p.identifier)
                continue
            if p.identifier == "output_dir" and value.startswith("//") and is_work_window(scene):
                continue                        # _relative_keys has moved it already
            new = _fix_path(value, blend)
            if new is not None:
                setattr(pg, p.identifier, new)
                changed.append(p.identifier)
    return changed


def _relative_cameras(blend):
    """The cameras' photo folder, as relative_paths does for the settings. Apart from it: the
    objects are the file's, not a scene's, and a save must move each value only once."""
    changed = []
    if not blend:
        return changed
    for obj in bpy.data.objects:
        cam = getattr(obj, "multicamproject_cam", None) if not obj.library else None
        if cam is None:
            continue
        new = _fix_path(cam.image_folder, blend)
        if new is not None:
            cam.image_folder = new
            changed.append(f"{obj.name}.image_folder")
    return changed


def relink_textures(scene, blend):
    """The add-on's textures whose file is gone but sits in the bake folder under the same
    name (a bake folder that once was the drive's root, another computer's drive): linked
    there again, relative. Returns their names."""
    try:
        from ..baking import common
        bake = common.output_dir(scene)
    except Exception:
        return []
    if not bake or not os.path.isdir(bake):
        return []
    out = []
    for img in bpy.data.images:
        if img.library or img.packed_file or img.source != 'FILE' or not img.filepath \
                or not img.name.startswith(PATH_PREFIXES):
            continue
        if os.path.isfile(bpy.path.abspath(img.filepath)):
            continue
        cand = os.path.join(bake, os.path.basename(os.path.normpath(
            bpy.path.abspath(img.filepath))))
        if os.path.isfile(cand):
            img.filepath = rel_to(cand, blend)
            out.append(img.name)
    return out


def repair_paths(scene, blend=""):
    """On load and before each save: the bake folder, the add-on's folders and its textures
    point where they are on THIS computer, all relative. Returns a short report."""
    blend = blend or bpy.data.filepath
    report = {"paths": relative_paths(scene, blend) + _relative_cameras(blend)}
    s = getattr(scene, "multicamproject_bake_settings", None)
    if is_work_window(scene):
        _relative_overrides(scene)
        for key in (WORK_KEY, WORK_BAKES_KEY, WORK_SAVE_AS_KEY):
            value = scene.get(key, "")
            if isinstance(value, str) and value and not value.startswith("//"):
                full = remap_foreign(value, blend)
                if full:
                    scene[key] = full
        # the bake folder before the textures are looked for in it: one that is gone or
        # above the main file (the drive's root of '//..\\..\\..') is this window's folder
        dest = _bakes_dest(scene)
        if dest and s is not None:
            rel = rel_to(os.path.join(dest, ""), blend)
            for value, put in ((s.output_dir, lambda v: setattr(s, "output_dir", v)),
                               (scene.get(WORK_BAKES_KEY, ""),
                                lambda v: scene.__setitem__(WORK_BAKES_KEY, v))):
                cur = _abs(value) if value else ""
                if not cur or not os.path.isdir(cur) or _above_main(scene, cur):
                    put(rel)
                    report["paths"].append("bake folder")
    if s is not None and s.output_dir and not s.output_dir.startswith("//"):
        full = remap_foreign(s.output_dir, blend)
        if full:
            s.output_dir = rel_to(os.path.join(full, ""), blend)
    report["textures"] = relink_textures(scene, blend)
    return report


def _relative_keys(scene, blend):
    """A work window keeps its main file, bake folder and save path relative to itself (an
    absolute one names this computer's drive - I:\\ on another computer is D:\\ggdrive
    here). Before each save, against where it is saved (Save As moves it)."""
    _relative_overrides(scene)      # first: it reads the main file's key as it is now
    s = getattr(scene, "multicamproject_bake_settings", None)
    if s is not None and s.output_dir:  # before relative_paths: this reads it as it is now
        s.output_dir = _rebase(s.output_dir, blend) if s.output_dir.startswith("//") \
            and _moves(blend) else rel_to(s.output_dir, blend)
    relative_paths(scene, blend)    # Photos, Scan Textures, Export
    for key in (WORK_KEY, WORK_BAKES_KEY, WORK_SAVE_AS_KEY):
        value = scene.get(key, "")
        if isinstance(value, str) and value:
            scene[key] = _rebase(value, blend) if value.startswith("//") and _moves(blend) \
                else rel_to(value, blend)


def _relative_overrides(scene):
    """The Overrides folder of a work window: // of the MAIN file (tex_override.folder reads
    it so) - an absolute one from an older Send Out names this computer's drive."""
    from ..tex_override import core as tov
    props = getattr(scene, "multicamproject_props", None)
    main = tov.main_file(scene)
    value = getattr(props, "texture_override_folder", "") if props is not None else ""
    if not main or not value or (value.startswith("//") and not value[2:].startswith("..")):
        return
    rel = rel_to(tov.folder(scene) + os.sep, main)
    if rel.startswith("//"):
        props.texture_override_folder = rel


_paths_before = {}      # a save into another folder: what to put back if the file stays here


def _remember_paths(blend):
    """Before a save into another folder rewrites the add-on's paths for it: Save Copy or a
    failed save leave this file open where it is, and its paths must keep reading from here."""
    values = []
    for scene in bpy.data.scenes:
        for group in SCENE_GROUPS:
            pg = getattr(scene, group, None)
            for p in pg.bl_rna.properties if pg is not None else ():
                if p.type == 'STRING' and p.subtype in {'DIR_PATH', 'FILE_PATH'} \
                        and not p.is_readonly:
                    values.append((pg, p.identifier, getattr(pg, p.identifier)))
        for key in (WORK_KEY, WORK_BAKES_KEY, WORK_SAVE_AS_KEY):
            if key in scene:
                values.append((scene, key, scene[key]))
    for obj in bpy.data.objects:
        cam = getattr(obj, "multicamproject_cam", None) if not obj.library else None
        if cam is not None:
            values.append((cam, "image_folder", cam.image_folder))
    _paths_before.update(blend=blend, values=values)


def _restore_paths(failed=False):
    """After a save: the file did not move to where the save went - its paths back."""
    if not _paths_before:
        return
    blend, values = _paths_before["blend"], _paths_before["values"]
    _paths_before.clear()
    if not failed and bpy.data.filepath and os.path.normcase(os.path.abspath(blend)) \
            == os.path.normcase(os.path.abspath(bpy.data.filepath)):
        return
    for owner, name, value in values:
        if isinstance(owner, bpy.types.Scene):
            owner[name] = value
        else:
            setattr(owner, name, value)


@persistent
def _on_save_pre(*args):
    blend = args[0] if args and isinstance(args[0], str) and args[0] else bpy.data.filepath
    _paths_before.clear()
    try:
        if _moves(blend):
            _remember_paths(blend)
    except Exception as e:
        print(f"[MultiCamProject] paths not remembered: {e}")
    try:
        for scene in bpy.data.scenes:
            if is_work_window(scene):
                _move_bakes_for_save(scene)
                _relative_keys(scene, blend)
    except Exception as e:  # never block a save
        print(f"[MultiCamProject] work window bakes not moved: {e}")
    try:
        for scene in bpy.data.scenes:
            if not is_work_window(scene):
                relative_paths(scene, blend)
        _relative_cameras(blend)
    except Exception as e:
        print(f"[MultiCamProject] paths not made relative: {e}")
    try:
        from . import originals
        originals.relative_links()
    except Exception as e:
        print(f"[MultiCamProject] scan links not made relative: {e}")
    try:
        if not any(is_work_window(s) for s in bpy.data.scenes):
            remember_files()        # the main file: the work files' paths go into the .blend
    except Exception as e:
        print(f"[MultiCamProject] work file paths not recorded: {e}")


@persistent
def _on_save_post(*_args):
    """A saved work window tells the main file where it is (the row's open button)."""
    try:
        _restore_paths()
    except Exception as e:
        print(f"[MultiCamProject] paths not put back: {e}")
    try:
        for scene in bpy.data.scenes:
            job_id = scene.get(WORK_ID_KEY, "")
            if is_work_window(scene) and job_id and bpy.data.filepath:
                os.makedirs(job_dir(job_id), exist_ok=True)
                with open(os.path.join(job_dir(job_id), WINDOW_FILE), "w", encoding="utf-8") as f:
                    json.dump({"path": bpy.data.filepath, "time": time.time()}, f)
    except Exception as e:
        print(f"[MultiCamProject] work window path not recorded: {e}")


# ---------------------------------------------------------------- relink by hand

def read_work_file(path):
    """(send-out id, object name, main file) of a saved work window, read by linking its
    scene for a moment (its objects are not kept)."""
    if not os.path.isfile(path):
        raise RuntimeError(f"No file at {path}")
    with bpy.data.libraries.load(path, link=True) as (src, dst):
        dst.scenes = list(src.scenes[:1])
    scene = dst.scenes[0] if dst.scenes else None
    lib = scene.library if scene is not None else None
    try:
        if scene is None or not scene.get(WORK_ID_KEY):
            raise RuntimeError(f"{os.path.basename(path)} is not a work window "
                               "(saved from Send Out)")
        return scene[WORK_ID_KEY], scene.get(WORK_OBJECT_KEY, ""), scene.get(WORK_KEY, "")
    finally:
        if lib is not None:
            bpy.data.libraries.remove(lib)


def relink(obj, path):
    """Link obj to the saved work window at `path` (moved, renamed or never linked): the
    window's id goes on obj, the main file remembers where the file is. Another object of
    this file linked to the same window lets go. Returns the window's object name."""
    job_id, work_name, _main = read_work_file(path)
    for o in bpy.data.objects:
        if o != obj and (out_record(o) or {}).get("id") == job_id:
            cancel(o)
    rec = out_record(obj) or {}
    if rec.get("id") != job_id:
        rec = {"id": job_id, "time": time.time()}
        obj[OUT_KEY] = json.dumps(rec)
        _stamp_record(obj)
        man = sent_back(obj)        # what was sent before the relink counts as received
        if man is not None:
            _stamp_record(obj, received=man.get("time", 0))
    _set_file(obj, os.path.abspath(path))
    os.makedirs(job_dir(job_id), exist_ok=True)
    with open(os.path.join(job_dir(job_id), WINDOW_FILE), "w", encoding="utf-8") as f:
        json.dump({"path": os.path.abspath(path), "time": time.time()}, f)
    from ... import steps
    steps.forget()
    return work_name


def linked_objects():
    """The objects of this file linked to a work window, by name."""
    return sorted((o for o in bpy.data.objects if not o.library and out_record(o)),
                  key=lambda o: o.name.lower())


@persistent
def _on_save_fail(*_args):
    try:
        _restore_paths(failed=True)
    except Exception as e:
        print(f"[MultiCamProject] paths not put back: {e}")


def register():
    bpy.app.handlers.save_pre.append(_on_save_pre)
    bpy.app.handlers.save_post.append(_on_save_post)
    bpy.app.handlers.save_post_fail.append(_on_save_fail)
    bpy.app.handlers.load_post.append(_on_load_incoming)


def unregister():
    for lst, fn in ((bpy.app.handlers.save_pre, _on_save_pre),
                    (bpy.app.handlers.save_post, _on_save_post),
                    (bpy.app.handlers.save_post_fail, _on_save_fail),
                    (bpy.app.handlers.load_post, _on_load_incoming)):
        if fn in lst:
            lst.remove(fn)
