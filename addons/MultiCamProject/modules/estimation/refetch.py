"""A work window: its object's budget read again from the main file (it was handed over at
Send Out, the main file's Estimation may have changed since).

The main file is usually open in another Blender with the new budget not saved yet, so its
autosave is read when that is newer than the file itself and that Blender still runs. A
background Blender opens it: linking the scene here would load the whole room."""
import glob
import json
import os
import re
import subprocess
import tempfile
import time

import bpy

from . import core

TIMEOUT = 180.0         # seconds


def _running(pid):
    if os.name != 'nt':
        try:
            os.kill(pid, 0)         # (on Windows this would end the process)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return code.value == 259                        # STILL_ACTIVE


def newest(main):
    """(the file to read, its time, is it an autosave)."""
    best = (main, os.path.getmtime(main), False)
    stem = os.path.splitext(os.path.basename(main))[0]
    folder = os.path.dirname(os.path.normpath(bpy.app.tempdir))
    for path in glob.glob(os.path.join(glob.escape(folder), glob.escape(stem)
                                       + "_*_autosave.blend")):
        m = re.fullmatch(re.escape(stem) + r"_(\d+)_autosave\.blend", os.path.basename(path))
        if m and os.path.getmtime(path) > best[1] and _running(int(m.group(1))):
            best = (path, os.path.getmtime(path), True)
    return best


class MULTICAMPROJECT_OT_EstimationRefetch(bpy.types.Operator):
    """Read this object's triangle budget again from the main file (its autosave when that
    is newer, so an unsaved Calculate there counts too). Takes a few seconds"""
    bl_idname = "multicamproject.estimation_refetch"
    bl_label = "Refetch Budget"
    bl_options = {'INTERNAL'}

    running = False

    @classmethod
    def poll(cls, context):
        if cls.running:
            cls.poll_message_set("Reading the main file...")
            return False
        return True

    def invoke(self, context, event):
        from ..linking import core as lk
        scene = context.scene
        main = lk._abs(scene.get(lk.WORK_KEY, ""))
        if not main or not os.path.isfile(main):
            self.report({'ERROR'}, f"Main file not found: {main or 'not linked'}")
            return {'CANCELLED'}
        path, self._time, self._auto = newest(main)
        names = [scene.get(lk.WORK_OBJECT_KEY, "")]
        obj = lk.work_object(scene)
        if obj is not None:
            from ..remesh import workflow as wf
            src = wf.bake_source_of(obj)
            names += [src.name] if src is not None else []
        fd, self._out = tempfile.mkstemp(suffix=".json", prefix="mcp_budget_")
        os.close(fd)
        script = os.path.join(os.path.dirname(__file__), "read_budget.py")
        self._proc = subprocess.Popen(
            [bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec",
             path, "--python", script, "--", self._out, scene.get(lk.WORK_ID_KEY, ""),
             *[n for n in names if n]],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._start = time.monotonic()
        self._scene = scene.name
        MULTICAMPROJECT_OT_EstimationRefetch.running = True
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.25, window=context.window)
        wm.modal_handler_add(self)
        context.workspace.status_text_set("Reading the budget from the main file...")
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        late = time.monotonic() - self._start > TIMEOUT
        if self._proc.poll() is None and not late:
            return {'PASS_THROUGH'}
        result = None
        try:
            with open(self._out, encoding="utf-8") as f:
                result = json.load(f)
        except (OSError, ValueError):
            pass
        self._end(context)
        if result is None:
            self.report({'ERROR'}, "The main file could not be read"
                        + (" in time" if late else ""))
            return {'CANCELLED'}
        return self._take(context, result.get("budget", 0))

    def cancel(self, context):          # Blender quits or opens another file
        self._end(context)

    def _end(self, context):
        MULTICAMPROJECT_OT_EstimationRefetch.running = False
        context.window_manager.event_timer_remove(self._timer)
        if context.workspace is not None:
            context.workspace.status_text_set(None)
        if self._proc.poll() is None:
            self._proc.kill()
        try:
            os.remove(self._out)
        except OSError:
            pass

    def _take(self, context, budget):
        scene = bpy.data.scenes.get(self._scene)
        source = ("the main file's autosave" if self._auto else "the saved main file") \
            + time.strftime(" of %d %b %H:%M", time.localtime(self._time))
        if scene is None or not budget:
            self.report({'WARNING'}, f"No budget for this object in {source}")
            return {'CANCELLED'}
        old = scene.get(core.TARGET_KEY, 0)
        scene[core.TARGET_KEY] = budget
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
        if old == budget:
            self.report({'INFO'}, f"Budget still {core.short(budget)} tris in {source}")
        else:
            bpy.ops.ed.undo_push(message="Refetch Budget")
            self.report({'INFO'}, f"Budget {core.short(old)} -> {core.short(budget)} tris, "
                                  f"from {source}")
        return {'FINISHED'}


def draw(row):
    """The button: an hourglass while it reads."""
    if hasattr(bpy.types, "MULTICAMPROJECT_OT_estimation_refetch"):
        row.operator(MULTICAMPROJECT_OT_EstimationRefetch.bl_idname, text="",
                     icon='TIME' if MULTICAMPROJECT_OT_EstimationRefetch.running
                     else 'FILE_REFRESH')


def register():
    bpy.utils.register_class(MULTICAMPROJECT_OT_EstimationRefetch)


def unregister():
    MULTICAMPROJECT_OT_EstimationRefetch.running = False
    bpy.utils.unregister_class(MULTICAMPROJECT_OT_EstimationRefetch)
