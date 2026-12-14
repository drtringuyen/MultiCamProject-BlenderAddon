"""UV Check: the button, its popup, selecting / stepping through the problem groups, and the
status line other steps show (docs/PLAN_texture_tiles_v2.md 11.3-11.4, 13.5).

Button states (the swatch next to it carries the color - Blender has no amber button):
  grey   "UV Check"                  never checked, or the mesh changed since
  amber  "UV Check · 12 to fix"      Fix items
  blue   "UV Check · 3 notes"        only notes
  green  "UV OK"                     clean (inactive)
"""
import time

import bmesh
import bpy
import numpy as np
from bpy.props import EnumProperty, IntProperty, StringProperty

from . import tiles, uv_check

RED = (0.90, 0.22, 0.20)
GREY, AMBER, BLUE, GREEN = ((0.35, 0.35, 0.35), (0.95, 0.62, 0.15), (0.25, 0.55, 0.95),
                            (0.25, 0.75, 0.30))
_step = {}          # the pinned stepping row: {"obj", "map", "key", "i"}
_open = set()       # objects whose report is shown in the panel (no popup: the view stays free)


OK_AREA_PCT = 5.0    # less of the surface than this wrong: green, nothing to worry about
BAD_AREA_PCT = 20.0  # more than this: red; in between: orange


def fix_area(rep):
    """% of the surface the layout's errors cover (folded, overlapping, ...)."""
    return sum(c.area_pct for _n, c in rep.cats(tiles.UV_FINAL, uv_check.FIX) if c.count())


def state(obj):
    """('NONE' | 'STALE' | 'BAD' | 'FIX' | 'OK', report or None). STALE keeps the last
    report so its counts stay visible - errors never disappear by themselves."""
    hit = uv_check._cache.get(obj.name)
    if hit is None:
        return 'NONE', None
    rep = hit[1]
    if obj.mode != 'EDIT' and uv_check.is_stale(obj):     # Edit Mode: the last counts
        return 'STALE', rep
    # the layout only (uv_normal is kept up to date by Update Paint UV); under 5% of the
    # surface wrong counts as fine - the notes are only notes
    if rep.fix_count(tiles.UV_FINAL):
        a = fix_area(rep)
        if a > BAD_AREA_PCT:
            return 'BAD', rep
        if a >= OK_AREA_PCT:
            return 'FIX', rep
    return 'OK', rep


def _color_get(self):
    obj = bpy.context.active_object
    if obj is None or obj.type != 'MESH':
        return GREY
    st, rep = state(obj)
    if st == 'STALE':
        return AMBER if rep.fix_count(tiles.UV_FINAL) else GREY
    return {'NONE': GREY, 'BAD': RED, 'FIX': AMBER, 'OK': GREEN}[st]


def _ago(t):
    s = int(time.time() - t)
    return f"{s} s ago" if s < 60 else f"{s // 60} min ago"


def button_text(obj):
    st, rep = state(obj)
    if st == 'NONE':
        return "UV Check", 'VIEWZOOM'
    n = rep.fix_count(tiles.UV_FINAL)
    if st == 'STALE':
        return (f"UV Check · {n} to fix · mesh changed, check again" if n
                else "UV Check · mesh changed, check again"), 'FILE_REFRESH'
    if st in ('FIX', 'BAD'):
        return f"UV Check · {n} to fix · {fix_area(rep):.1f}% of the surface", 'ERROR'
    if n:
        return f"UV OK · {fix_area(rep):.1f}% of the surface off", 'CHECKMARK'
    return "UV OK", 'CHECKMARK'


def draw_button(layout, context, obj):
    """One box: [v][swatch][UV Check · ...][refresh]; opened, the report and the layout
    tools (Auto Layout Selected, Match Tiles) inside the same box."""
    is_open = obj.name in _open
    box = layout.box()
    row = box.row(align=True)
    row.operator("multicamproject.uv_check", text="", emboss=False,
                 icon='DISCLOSURE_TRI_DOWN' if is_open else 'DISCLOSURE_TRI_RIGHT')
    sw = row.row(align=True)
    sw.ui_units_x = 4           # the colour says the state (Blender cannot tint a button)
    sw.enabled = False
    sw.prop(context.scene, "multicamproject_uvcheck_color", text="")
    text, icon = button_text(obj)
    st, _rep = state(obj)
    b = row.row(align=True)
    b.alert = st == 'BAD'       # red above 20% wrong, never the pressed blue
    b.operator("multicamproject.uv_check", text=text, icon=icon)
    if st != 'NONE':
        row.operator("multicamproject.uv_check_run", text="", icon='FILE_REFRESH')
    if not is_open:
        return
    draw_report(box.column(), obj)
    tools = box.row(align=True)
    sel = tools.row(align=True)
    sel.enabled = obj.mode == 'EDIT'
    sel.operator("multicamproject.uv_auto_layout_selected", text="Auto Layout Selected",
                 icon='UV_ISLANDSEL')
    tools.operator("multicamproject.uv_match_tiles", text="Match Tiles",
                   icon='FULLSCREEN_EXIT')


def draw_report(layout, obj):
    """The layout's report, in the panel under the button: what is wrong (counts), then
    [Fix All] [Heal Torn UVs], and Off its tile with [Select] [Split to Tile]. The paint
    UV (uv_normal) is not shown: Update Paint UV keeps it in step with the layout."""
    hit = uv_check._cache.get(obj.name)
    if hit is None:
        layout.label(text="Not checked")
        return
    rep = hit[1]
    cats = rep.maps.get(tiles.UV_FINAL)
    if cats is None:
        layout.label(text="No uv_tiles")
        return
    box = layout
    locked = obj.multicamproject_bake.locked
    fixable = [c for c in cats if c.kind == uv_check.FIX and c.key != "OFF_TILE"
               and c.count()]
    col = box.column(align=True)
    if not fixable:
        col.label(text="Nothing folded, collapsed or overlapping", icon='CHECKMARK')
    for c in fixable:
        row = col.row()
        row.label(text=c.label, icon='ERROR')
        bits = []
        if c.groups:
            bits.append(f"{len(c.groups)} groups")
        if c.tiny:
            bits.append(f"{len(c.tiny)} tiny")
        row.label(text=" + ".join(bits) + f" · {c.area_pct:.2f}%")
    row = box.row(align=True)
    row.scale_y = 1.3
    row.enabled = not locked
    b = row.row(align=True)
    b.enabled = bool(fixable)
    b.operator("multicamproject.uv_fix_all", text="Fix All", icon='CHECKMARK',
               depress=bool(fixable))
    if hasattr(bpy.types, "MULTICAMPROJECT_OT_heal_torn_uv"):
        row.operator("multicamproject.heal_torn_uv", text="Heal Torn UVs",
                     icon='AUTOMERGE_OFF').layout = True
    hint = box.row()
    hint.active = False
    hint.label(text="What Fix All cannot fix stays selected - delete it (X) and start "
                    "that spot over", icon='INFO')
    off = rep.get(tiles.UV_FINAL, "OFF_TILE")
    if off is not None and off.count():
        r = box.row(align=True)
        r.label(text=f"{off.label}: {off.count()} groups · {off.area_pct:.2f}%", icon='ERROR')
        op = r.operator("multicamproject.uv_check_select", text="Select")
        op.uv, op.key, op.index = tiles.UV_FINAL, "OFF_TILE", -1
        s2 = r.row(align=True)
        s2.enabled = not locked
        s2.operator("multicamproject.uv_split_to_tile", text="Split to Tile",
                    icon='UV_ISLANDSEL')
    # the paint UV follows the layout: its broken faces get a new place, the rest keeps
    # its painting (no categories of its own here)
    paint = [c for c in rep.maps.get(uv_check.PAINT_UV, ()) if c.kind == uv_check.FIX
             and c.count()]
    r = layout.row()
    r.enabled = bool(paint) and not locked
    r.operator("multicamproject.update_paint_uv", icon='BRUSH_DATA',
               text="Update Paint UV" if paint else "Update Paint UV (paint UV is fine)")


def draw_status(layout, obj):
    """04 / 05-06-07: the UV Check button itself (the same as 03's) - always there, its
    colour and count say the state, a click opens the popup."""
    if obj is None or obj.type != 'MESH' or not tiles.is_on(obj):
        return
    if obj.data.uv_layers.get(tiles.UV_FINAL) is None:
        return
    draw_button(layout, bpy.context, obj)


def draw_step_row(layout, obj):
    s = _step
    if not s or s.get("obj") != obj.name:
        return
    hit = uv_check._cache.get(obj.name)
    c = hit[1].get(s["map"], s["key"]) if hit else None
    n = len(c.groups) if c is not None else 0
    box = layout.box().row(align=True)
    label = uv_check.CATEGORIES[s["key"]][1]
    where = "paint UV" if s["map"] == uv_check.PAINT_UV else "layout"
    box.label(text=f"{label} ({where}) {min(s['i'] + 1, n)} / {n}" if n else
              f"{label} ({where}): none left", icon='RESTRICT_SELECT_OFF')
    op = box.operator("multicamproject.uv_check_step", text="", icon='TRIA_LEFT')
    op.uv, op.key, op.delta = s["map"], s["key"], -1
    op = box.operator("multicamproject.uv_check_step", text="", icon='TRIA_RIGHT')
    op.uv, op.key, op.delta = s["map"], s["key"], 1
    box.operator("multicamproject.uv_check_run", text="Re-check", icon='FILE_REFRESH')
    box.operator("multicamproject.uv_check_step_close", text="", icon='X')


# ---------------------------------------------------------------- selecting + framing

def _frame(context):
    win = context.window
    if win is None:
        return
    for area in win.screen.areas:
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is None:
            continue
        try:
            if area.type == 'VIEW_3D':
                with context.temp_override(window=win, area=area, region=region):
                    bpy.ops.view3d.view_selected(use_all_regions=False)
            elif area.type == 'IMAGE_EDITOR' and area.spaces.active.mode == 'UV':
                with context.temp_override(window=win, area=area, region=region,
                                           space_data=area.spaces.active):
                    # sync off: the UV Editor shows only the selected faces, select their UVs;
                    # sync on: Select All would select the whole mesh - the faces are enough
                    if not context.tool_settings.use_uv_select_sync:
                        bpy.ops.uv.select_all(action='SELECT')
                    bpy.ops.image.view_selected()
        except RuntimeError:
            pass


def select_faces(context, obj, faces, frame=True):
    """Edit Mode, face select, exactly `faces` selected (uv_tiles stays the active map)."""
    vl = context.view_layer
    if vl.objects.active is not obj:
        vl.objects.active = obj
    obj.select_set(True)
    if obj.mode != 'EDIT':
        bpy.ops.object.mode_set(mode='EDIT')
    context.tool_settings.mesh_select_mode = (False, False, True)
    me = obj.data
    bm = bmesh.from_edit_mesh(me)
    bm.faces.ensure_lookup_table()
    for v in bm.verts:
        v.select = False
    for e in bm.edges:
        e.select = False
    want = set(int(i) for i in faces)
    n = len(bm.faces)
    for f in bm.faces:
        f.select = False
    for i in want:
        if i < n:
            bm.faces[i].select = True
    bm.select_mode = {'FACE'}
    bm.select_flush_mode()
    bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
    if frame:
        _frame(context)


# ---------------------------------------------------------------- operators

class MULTICAMPROJECT_OT_UVCheckRun(bpy.types.Operator):
    """Check both UV maps again: uv_tiles (your layout) and uv_normal (the paint UV)"""
    bl_idname = "multicamproject.uv_check_run"
    bl_label = "Check UVs"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return tiles.is_on(context.active_object)

    def execute(self, context):
        obj = context.active_object
        rep = uv_check.run(obj, context.scene)
        s = _step
        if s and s.get("obj") == obj.name:
            c = rep.get(s["map"], s["key"])
            s["i"] = min(s["i"], max(len(c.groups) - 1, 0)) if c else 0
        self.report({'INFO'}, f"UV Check: {rep.fix_count()} to fix, {rep.note_count()} notes "
                              f"({rep.seconds:.1f} s)")
        tiles._redraw()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVCheck(bpy.types.Operator):
    """Show / hide what is wrong with the UVs, in the panel (the view stays free to move):
    select the groups, step through them one by one, fix the tiny ones at once, update the
    paint UV"""
    bl_idname = "multicamproject.uv_check"
    bl_label = "UV Check"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return tiles.is_on(context.active_object)

    def invoke(self, context, event):
        obj = context.active_object
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        if obj.name in _open:
            _open.discard(obj.name)
        else:
            _open.add(obj.name)
            if uv_check.is_stale(obj) and obj.mode != 'EDIT':
                uv_check.run(obj, context.scene)
            elif obj.name not in uv_check._cache:
                uv_check.run(obj, context.scene)
        tiles._redraw()
        return {'FINISHED'}

    @staticmethod
    def _draw_cat(box, uv, c):
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text=f"{c.label}", icon='ERROR')
        info = row.row(align=True)
        info.ui_units_x = 9
        bits = []
        if c.groups:
            bits.append(f"{len(c.groups)} groups")
        if c.tiny:
            bits.append(f"{len(c.tiny)} tiny")
        info.label(text=" + ".join(bits) + f" · {c.area_pct:.2f}%")
        op = row.operator("multicamproject.uv_check_select", text="Select all")
        op.uv, op.key, op.index = uv, c.key, -1
        if c.groups:
            op = row.operator("multicamproject.uv_check_step", text="", icon='TRIA_LEFT')
            op.uv, op.key, op.delta = uv, c.key, -1
            op = row.operator("multicamproject.uv_check_step", text="Step", icon='TRIA_RIGHT')
            op.uv, op.key, op.delta = uv, c.key, 0
        if c.key == "OVERLAP":
            # stepping this row: the group shown, else all of them
            here = _step.get("map") == uv and _step.get("key") == c.key
            i = _step.get("i", -1) if here else -1
            op = row.operator("multicamproject.uv_fix_overlap",
                              text=f"Fix {i + 1}" if i >= 0 else "Fix all", icon='MOD_TRIANGULATE')
            op.uv, op.key, op.index = uv, c.key, i
        hint = col.row()
        hint.active = False
        hint.label(text="     " + c.why)
        if c.tiny and uv == tiles.UV_FINAL and c.key in ("FOLDED", "COLLAPSED"):
            r = col.row()
            op = r.operator("multicamproject.uv_fix_tiny",
                            text=f"Fix All Tiny ({len(c.tiny)} groups, border pinned)")
            op.key = c.key

    @staticmethod
    def _draw_note(col, uv, c, obj):
        row = col.row(align=True)
        if c.key == "UNEVEN":
            t = tiles.tiles_of(obj)
            txt = ", ".join(f"{t.tiles[k].name if k < len(t.tiles) else k} "
                            f"{v / 1000:.1f}K px/m" for k, v in c.text)
            row.label(text=f"{c.label}: {txt}", icon='INFO')
            row.operator("multicamproject.uv_match_tiles", text="Match Tiles")
        else:
            row.label(text=f"{c.label}: {len(c.groups)} islands · {c.area_pct:.1f}% - {c.why}",
                      icon='INFO')
            op = row.operator("multicamproject.uv_check_select", text="Select")
            op.uv, op.key, op.index = uv, c.key, -1


def _category(context, uv, key):
    """The category from the last check - checked again first when faces were added or
    removed since (the face numbers would select the faces next door)."""
    obj = context.active_object
    if obj is None or obj.name not in uv_check._cache:
        return None
    rep = uv_check.cached(obj)
    if rep is None:
        _step.clear()
        rep = uv_check.run(obj, context.scene)
    return rep.get(uv, key)


class MULTICAMPROJECT_OT_UVCheckSelect(bpy.types.Operator):
    """Select these faces (Edit Mode) and frame them in the 3D View and the UV Editor"""
    bl_idname = "multicamproject.uv_check_select"
    bl_label = "Select UV Problems"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    uv: StringProperty()
    key: StringProperty()
    index: IntProperty(default=-1)      # -1 = every group, tiny included

    def execute(self, context):
        c = _category(context, self.uv, self.key)
        if c is None:
            self.report({'WARNING'}, "Check again first")
            return {'CANCELLED'}
        faces = c.faces() if self.index < 0 else c.groups[self.index]
        select_faces(context, context.active_object, faces)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVCheckStep(bpy.types.Operator):
    """Select the next / previous group alone and frame it (the row stays in the panel while
    you fix it)"""
    bl_idname = "multicamproject.uv_check_step"
    bl_label = "Step Through UV Problems"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    uv: StringProperty()
    key: StringProperty()
    delta: IntProperty()                # 0: start (or stay), -1 / 1: previous / next

    def execute(self, context):
        obj = context.active_object
        c = _category(context, self.uv, self.key)
        if c is None or not c.groups:
            self.report({'INFO'}, "No groups left here")
            return {'CANCELLED'}
        s = _step
        same = s.get("obj") == obj.name and s.get("map") == self.uv and s.get("key") == self.key
        i = (s["i"] if same else 0) + (self.delta if same else 0)
        i %= len(c.groups)
        _step.clear()
        _step.update(obj=obj.name, map=self.uv, key=self.key, i=i)
        g = c.groups[i]
        select_faces(context, obj, g)
        t = tiles.tiles_of(obj)
        att = obj.data.attributes.get(tiles.TILE_ATTR)
        where = ""
        if att is not None and len(att.data) == len(obj.data.polygons):
            k = att.data[int(g[0])].value
            if 0 <= k < len(t.tiles):
                where = f", tile {t.tiles[k].name}"
        self.report({'INFO'}, f"{c.label} {i + 1} / {len(c.groups)} - {len(g)} faces{where}")
        tiles._redraw()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVCheckClose(bpy.types.Operator):
    """Hide the report"""
    bl_idname = "multicamproject.uv_check_close"
    bl_label = "Hide UV Check"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        obj = context.active_object
        if obj is not None:
            _open.discard(obj.name)
        tiles._redraw()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVCheckStepClose(bpy.types.Operator):
    """Close the stepping row"""
    bl_idname = "multicamproject.uv_check_step_close"
    bl_label = "Close"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        _step.clear()
        tiles._redraw()
        return {'FINISHED'}


_classes = (MULTICAMPROJECT_OT_UVCheckRun, MULTICAMPROJECT_OT_UVCheck,
            MULTICAMPROJECT_OT_UVCheckSelect, MULTICAMPROJECT_OT_UVCheckStep,
            MULTICAMPROJECT_OT_UVCheckStepClose, MULTICAMPROJECT_OT_UVCheckClose)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.multicamproject_uvcheck_color = bpy.props.FloatVectorProperty(
        name="UV Check", subtype='COLOR', size=3, min=0.0, max=1.0, get=_color_get,
        description="Green: clean · amber: to fix · blue: notes only · grey: check again")


def unregister():
    del bpy.types.Scene.multicamproject_uvcheck_color
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
    _step.clear()
    _open.clear()
    uv_check.forget()
