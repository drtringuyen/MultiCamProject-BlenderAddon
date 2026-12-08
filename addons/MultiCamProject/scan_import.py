"""Import Scan Folder (01 Setup): a RealityCapture delivery folder becomes a ready main file
in one go.

  Import Scan Folder   pick the scan's root folder (e.g. 00.3D/14.Rack)
  the popup            what was found (FBX, CSV, photos), what moves, the file it makes
  OK                   a background Blender (scan_import_build.py) moves the files into
                       00.Scan, imports, levels, scales, sets the cameras' photos and runs
                       Project Setup - the status bar shows how far; Esc stops (a new run
                       goes on from there). Then the new file opens
  Rescale              the scale is a guess (camera height rows): set the right one here,
                       before any object is made (EXPORT empty)

The delivery: one FBX (mesh + every camera, named like its photo `00000.jpg`), a CSV of the
same cameras, the undistorted photos `00000.jpg`... in any sub-folders of the root.
"""
import json
import os
import re
import subprocess
import tempfile
import threading

import bpy
from bpy.props import BoolProperty, FloatProperty, StringProperty
from mathutils import Matrix

KEY = "multicamproject_scan_import"     # the scene's import report (JSON), see the build
PHOTO = re.compile(r"^\d+\.(jpe?g|png|tiff?)$", re.I)
SKIP = {"01.bake", "02.overrides", "export"}    # a room's own folders: never searched


# ---------------------------------------------------------------- finding + sorting

def clean_name(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


def find(root, name=""):
    """The plan for `root`: what is where, where it goes, the file it makes. 'error' when it
    cannot be done."""
    root = os.path.normpath(bpy.path.abspath(root))
    plan = {"root": root}
    if not os.path.isdir(root):
        return {**plan, "error": "Not a folder"}
    fbxs, csvs, photo_dirs = [], [], {}
    for dp, dns, fns in os.walk(root):
        rel = os.path.relpath(dp, root)
        if rel.split(os.sep)[0].lower() in SKIP:
            dns[:] = []
            continue
        for f in fns:
            low = f.lower()
            if low.endswith(".fbx"):
                fbxs.append(os.path.join(dp, f))
            elif low.endswith(".csv"):
                csvs.append(os.path.join(dp, f))
            elif PHOTO.match(f):
                photo_dirs[dp] = photo_dirs.get(dp, 0) + 1
    if not fbxs:
        return {**plan, "error": "No .fbx in the folder"}
    if len(fbxs) > 1:
        rels = ", ".join(os.path.relpath(f, root) for f in fbxs)
        return {**plan, "error": f"{len(fbxs)} FBX files - pick the folder of one: {rels}"}
    if not photo_dirs:
        return {**plan, "error": "No photos named like 00000.jpg"}
    fbx = fbxs[0]
    src_dir = os.path.dirname(fbx)
    csv = next((c for c in csvs if os.path.dirname(c) == src_dir), None) or \
        (csvs[0] if len(csvs) == 1 else None)

    scan = os.path.join(root, "00.Scan")
    fbx_dir = os.path.join(scan, "01.FBX", "fbx")
    photos = os.path.join(scan, "00.Photos")
    moves = []
    if os.path.normcase(src_dir) != os.path.normcase(fbx_dir):
        stem = os.path.splitext(os.path.basename(fbx))[0].lower()
        for f in os.listdir(src_dir):       # the FBX, its textures (<stem>_u1_v1...) + CSV
            p = os.path.join(src_dir, f)
            if os.path.isfile(p) and (f.lower().startswith(stem) or p == csv):
                moves.append((p, os.path.join(fbx_dir, f)))
    for d in photo_dirs:
        if os.path.normcase(d) != os.path.normcase(photos):
            moves += [(os.path.join(d, f), os.path.join(photos, f))
                      for f in os.listdir(d) if PHOTO.match(f)]
    leaving = {os.path.dirname(s) for s, _d in moves}
    cleanup = set()
    for d in leaving:                       # the emptied folders up to the root
        while os.path.normcase(d) != os.path.normcase(root) and d.startswith(root):
            cleanup.add(d)
            d = os.path.dirname(d)
    num, base = "", os.path.basename(root)
    m = re.match(r"^(\d+)[\s._-]*(.+)$", base)
    if m:
        num, base = m.group(1), m.group(2)
    move_fbx = any(s == fbx for s, _d in moves)
    plan.update(number=num, base=base, fbx_found=fbx,
                fbx=os.path.join(fbx_dir, os.path.basename(fbx)) if move_fbx else fbx,
                csv=os.path.join(fbx_dir, os.path.basename(csv)) if csv and
                any(s == csv for s, _d in moves) else csv,
                photos=photos, photo_count=sum(photo_dirs.values()),
                photo_dirs=sorted(photo_dirs), moves=moves,
                cleanup=sorted(cleanup, key=len, reverse=True))
    return named(plan, name or base)


def named(plan, name):
    """The plan's file and object names for `name` (cheap: the popup redraws often)."""
    name = clean_name(name) or clean_name(plan["base"]) or "Scan"     # empty: the folder's
    num = plan["number"]
    blend = os.path.join(plan["root"],
                         f"ENV_{num}_{name}.blend" if num else f"ENV_{name}.blend")
    return {**plan, "name": name, "blend": blend, "exists": os.path.exists(blend),
            "object_name": f"Model_00_{name}"}


_PLANS = {}     # root: plan - found once per popup, the walk is slow on a cloud drive


def cached(root, name):
    plan = _PLANS.get(root)
    if plan is None:
        plan = _PLANS[root] = find(root)
    return plan if plan.get("error") else named(plan, name)


# ---------------------------------------------------------------- the background run

class _Run:
    def __init__(self, plan):
        self.plan = plan
        self.frac, self.text = 0.0, "Starting"
        self.result, self.tail = None, []
        fd, self.plan_path = tempfile.mkstemp(suffix=".json", prefix="mcp_scan_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        script = os.path.join(os.path.dirname(__file__), "scan_import_build.py")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            [bpy.app.binary_path, "-b", "--python-exit-code", "1", "--python", script,
             "--", self.plan_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", cwd=tempfile.gettempdir(), creationflags=flags)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.rstrip()
            if line.startswith("MCPSTEP "):
                _k, frac, text = line.split(" ", 2)
                self.frac, self.text = float(frac), text
            elif line.startswith("MCPRESULT "):
                self.result = json.loads(line[10:])
            elif line:
                self.tail = (self.tail + [line])[-30:]

    def done(self):
        return self.proc.poll() is not None

    def stop(self):
        if not self.done():
            self.proc.terminate()

    def close(self):
        try:
            os.remove(self.plan_path)
        except OSError:
            pass


RUN = None


def busy():
    return RUN is not None


def _open_later(path):
    def go():
        wm = bpy.context.window_manager
        with bpy.context.temp_override(window=wm.windows[0]):
            bpy.ops.wm.open_mainfile(filepath=path)
    bpy.app.timers.register(go, first_interval=0.2)


def _jobs_busy():
    try:
        from .modules.baking import jobs
    except ImportError:
        return False
    return jobs.busy()


class MULTICAMPROJECT_OT_ImportScan(bpy.types.Operator):
    """Import Scan Folder: pick the root folder of one scan delivery (FBX with cameras, CSV,
    undistorted photos). It is sorted into 00.Scan and set up as a new main file"""
    bl_idname = "multicamproject.import_scan"
    bl_label = "Import Scan Folder"

    directory: StringProperty(subtype='DIR_PATH')
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        if busy() or _jobs_busy():
            cls.poll_message_set("Another job is running")
            return False
        return True

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        root = os.path.normpath(bpy.path.abspath(self.directory))
        _PLANS.pop(root, None)              # a fresh look at the folder
        plan = cached(root, "")
        if plan.get("error"):
            self.report({'ERROR'}, f"Import Scan Folder: {plan['error']}")
            return {'CANCELLED'}
        return bpy.ops.multicamproject.import_scan_run('INVOKE_DEFAULT', root=plan["root"],
                                                       name=plan["name"])


class MULTICAMPROJECT_OT_ImportScanRun(bpy.types.Operator):
    """What was found and what will happen - OK runs it in a background Blender, then opens
    the new file"""
    bl_idname = "multicamproject.import_scan_run"
    bl_label = "Import Scan Folder"

    root: StringProperty(options={'HIDDEN'})
    name: StringProperty(name="Name", description="The file is ENV_<number>_<Name>.blend, "
                         "the scan object Model_00_<Name>")
    prefix: StringProperty(name="Name Prefix", default="PROP",
                           description="The add-on's Name Prefix (01 Setup)")
    overwrite: BoolProperty(name="Replace the existing file", default=False)

    _timer = None

    def invoke(self, context, event):
        plan = cached(self.root, self.name)
        if plan.get("error"):
            self.report({'ERROR'}, f"Import Scan Folder: {plan['error']}")
            return {'CANCELLED'}
        return context.window_manager.invoke_props_dialog(self, width=560, confirm_text="Import")

    def draw(self, context):
        plan = cached(self.root, self.name)
        col = self.layout.column(align=True)
        if plan.get("error"):
            col.alert = True
            col.label(text=plan["error"], icon='ERROR')
            return
        rel = lambda p: os.path.relpath(p, plan["root"]) if p else "-"
        col.label(text=f"Folder: {plan['root']}", icon='FILE_FOLDER')
        col.label(text=f"FBX: {rel(plan['fbx_found'])}", icon='MESH_DATA')
        col.label(text=f"CSV: {rel(plan['csv']) if plan['csv'] else 'none (no check)'}",
                  icon='SPREADSHEET')
        col.label(text=f"Photos: {plan['photo_count']} in "
                       f"{', '.join(rel(d) for d in plan['photo_dirs'])}", icon='IMAGE_DATA')
        col.label(text=(f"Moves {len(plan['moves'])} files into 00.Scan" if plan["moves"]
                        else "Files already sorted in 00.Scan"), icon='FORWARD')
        col.separator()
        col.prop(self, "name")
        col.prop(self, "prefix")
        col.label(text=f"Makes {os.path.basename(plan['blend'])} with {plan['object_name']}",
                  icon='BLENDER')
        if plan["exists"]:
            row = col.row()
            row.alert = not self.overwrite
            row.prop(self, "overwrite")
        if bpy.data.is_dirty:
            row = col.row()
            row.alert = True
            row.label(text="This file has unsaved changes: lost when the new file opens",
                      icon='ERROR')
        col.separator()
        hint = col.column(align=True)
        hint.active = False
        hint.label(text="Runs in a background Blender (about a minute, longer while files "
                        "move), then opens the file. Esc stops")
        hint.label(text="The scale is a guess from the camera heights: Rescale in 01 Setup")

    def execute(self, context):
        global RUN
        _PLANS.pop(self.root, None)         # the folder as it is now
        plan = cached(self.root, self.name)
        if plan.get("error"):
            self.report({'ERROR'}, plan["error"])
            return {'CANCELLED'}
        if plan["exists"] and not self.overwrite:
            self.report({'ERROR'}, f"{os.path.basename(plan['blend'])} exists - tick Replace")
            return {'CANCELLED'}
        if not self.prefix.strip():
            self.report({'ERROR'}, "Fill in the Name Prefix")
            return {'CANCELLED'}
        plan["prefix"] = self.prefix.strip()
        RUN = _Run(plan)
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.5, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _status(self, context, text):
        ws = context.workspace
        if ws is not None:
            ws.status_text_set(text)
        for area in context.screen.areas if context.screen else ():
            if area.type == 'VIEW_3D':
                area.tag_redraw()

    def modal(self, context, event):
        global RUN
        if RUN is None:
            return {'CANCELLED'}
        if event.type == 'ESC' and event.value == 'PRESS':
            RUN.stop()
            self.report({'WARNING'}, "Import Scan Folder stopped - run it again to go on")
        if event.type != 'TIMER' and not RUN.done():
            return {'PASS_THROUGH'}
        if not RUN.done():
            self._status(context, f"Import Scan Folder: {RUN.frac:.0%}  {RUN.text}  (Esc stops)")
            return {'PASS_THROUGH'}
        context.window_manager.event_timer_remove(self._timer)
        self._status(context, None)
        run, RUN = RUN, None
        run.close()
        res = run.result or {}
        if res.get("error") or run.proc.returncode:
            msg = res.get("error") or (run.tail[-1] if run.tail else "stopped")
            print("[MultiCamProject] Import Scan Folder:\n  " + "\n  ".join(run.tail))
            self.report({'ERROR'}, f"Import Scan Folder: {msg}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Imported: scale {res.get('scale')} (guess), {res.get('csv')}")
        _open_later(res["blend"])
        return {'FINISHED'}


# ---------------------------------------------------------------- Rescale

def report(scene):
    try:
        return json.loads(scene.get(KEY, "") or "null")
    except ValueError:
        return None


def _made(scene):
    """Objects made already (EXPORT not empty): a rescale would outdate their work."""
    from . import roles
    col = roles.find(scene, 'EXPORT')
    return col is not None and len(col.all_objects) > 0


class MULTICAMPROJECT_OT_ScanRescale(bpy.types.Operator):
    """Rescale the imported scan: the mesh(es) and every camera scale about the origin (all
    stay at scale 1). Only before 02 made any object"""
    bl_idname = "multicamproject.scan_rescale"
    bl_label = "Rescale Scan"
    bl_options = {'REGISTER', 'UNDO'}

    scale: FloatProperty(name="Scale", min=1e-5, precision=4, step=0.1,
                         description="Metres per RealityCapture unit (the imported value is a "
                                     "guess). E.g. measured 2.40 m shown as 2.61 m: x 2.40/2.61")
    measured: FloatProperty(name="Measured (m)", min=0.0, precision=3, default=0.0,
                            description="Optional: a real length, with Shown, sets the scale")
    shown: FloatProperty(name="Shown now (m)", min=0.0, precision=3, default=0.0,
                         description="The same length as it measures in the file now")

    @classmethod
    def poll(cls, context):
        if report(context.scene) is None:
            return False
        if _made(context.scene):
            cls.poll_message_set("Objects are made (EXPORT): rescale only before 02")
            return False
        return True

    def invoke(self, context, event):
        self.scale = report(context.scene).get("scale", 1.0)
        self.measured = self.shown = 0.0
        return context.window_manager.invoke_props_dialog(self, width=360)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "scale")
        col.label(text="or from a length:")
        row = col.row(align=True)
        row.prop(self, "measured")
        row.prop(self, "shown")

    def execute(self, context):
        scene = context.scene
        rep = report(scene)
        old = rep.get("scale", 1.0)
        new = old * self.measured / self.shown if self.measured > 0 and self.shown > 0 \
            else self.scale
        f = new / old
        if abs(f - 1) < 1e-9:
            return {'CANCELLED'}
        S = Matrix.Scale(f, 4)
        done = set()
        for ob in scene.objects:
            if ob.parent is not None:
                continue                    # follows its parent
            if ob.type == 'MESH' and ob.data not in done:
                ob.data.transform(S)        # uniform: commutes with the object's rotation
                done.add(ob.data)
            ob.location = ob.location * f
        for k in ("cam_height_m",):
            if k in rep:
                rep[k] = [round(v * f, 2) for v in rep[k]]
        if "height_m" in rep:
            rep["height_m"] = round(rep["height_m"] * f, 2)
        rep["scale"] = float(f"{new:.4g}")
        rep["rescaled"] = True
        scene[KEY] = json.dumps(rep)
        try:
            from .modules.estimation import core as est
            est.calculate(context)
        except Exception as e:      # the estimation module may be off
            print(f"[MultiCamProject] Rescale: estimation not updated: {e}")
        self.report({'INFO'}, f"Scan scale {old} -> {rep['scale']}")
        return {'FINISHED'}


# ---------------------------------------------------------------- the 01 Setup rows

def draw(layout, context):
    """[Import Scan Folder] (its progress while running) and, after an import, the scale
    line with Rescale."""
    row = layout.row(align=True)
    if RUN is not None:
        row.label(text=f"Importing {RUN.frac:.0%}: {RUN.text}", icon='TIME')
    else:
        row.operator("multicamproject.import_scan", icon='IMPORT')
    # a file made before the import deleted them: RealityCapture's box at every camera
    row.operator("multicamproject.delete_camera_boxes", icon='OUTLINER_OB_CAMERA')
    rep = report(context.scene)
    if not rep:
        return
    box = layout.box().column(align=True)
    row = box.row(align=True)
    word = "set" if rep.get("rescaled") else "guess"
    row.label(text=f"Scan scale {rep.get('scale')} ({word})", icon='EMPTY_ARROWS')
    row.operator("multicamproject.scan_rescale", text="Rescale")
    info = box.column(align=True)
    info.active = False
    h = rep.get("cam_height_m") or [0, 0, 0]
    info.label(text=f"Cameras at {h[0]}-{h[2]} m, top of scan {rep.get('height_m')} m")
    info.label(text=f"{rep.get('csv', '')}, floor was tilted {rep.get('tilt')} deg"
               + (f", {rep['photos_missing']} photos missing" if rep.get("photos_missing")
                  else ""))
    if rep.get("camera_boxes"):
        info.label(text=f"{rep['camera_boxes']} camera boxes deleted from the scan")


_classes = (MULTICAMPROJECT_OT_ImportScan, MULTICAMPROJECT_OT_ImportScanRun,
            MULTICAMPROJECT_OT_ScanRescale)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    global RUN
    if RUN is not None:
        RUN.stop()
        RUN = None
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
