"""Project Pin Border (Edit Mode): the seam islands of the selected faces projected from the
view, their borders pinned there, and the inside unwrapped again between the pins.

Inside = Blender's Angle Based unwrap, then its Minimize Stretch. (Its Minimum Stretch unwrap
collapses whole islands when the border is pinned, so it is not used.) Minimize Stretch knows
islands only by their UVs, not by seams: right after a projection, neighbours share their
border coordinates and would move as one, so the islands are spread out while it runs."""
import math

import bmesh
import bpy
from bpy.props import FloatVectorProperty, IntProperty
from mathutils import Quaternion

from ..baking.common import UV_NORMAL

_EDITABLE = (UV_NORMAL, "uv_tiles", "uv_final")     # the maps that may be laid out again
_STEP = 3.0                             # distance between the spread-out islands


def seam_islands(faces):
    """`faces` grouped into islands: connected through edges that are no seam and have
    exactly two faces."""
    left, out = set(faces), []
    while left:
        stack = [left.pop()]
        island = list(stack)
        while stack:
            for e in stack.pop().edges:
                if e.seam or len(e.link_faces) != 2:
                    continue
                for g in e.link_faces:
                    if g in left:
                        left.remove(g)
                        stack.append(g)
                        island.append(g)
        out.append(island)
    return out


def border_verts(island):
    """The vertices on the island's border: seams, open edges and hidden neighbours."""
    inside = set(island)
    return {v for f in island for e in f.edges
            if e.seam or len(e.link_faces) != 2 or any(g not in inside for g in e.link_faces)
            for v in e.verts}


def _area(points):
    """Signed area of a UV polygon."""
    return sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(points, points[1:] + points[:1])) / 2.0


class _Mesh:
    """One object in Edit Mode: its selection, and the islands worked on (as face indices,
    which stay the same: nothing here changes the topology)."""

    def __init__(self, obj):
        self.obj = obj
        bm = self.bm()
        self.sel = [[x.select for x in seq] for seq in (bm.verts, bm.edges, bm.faces)]
        visible = [f for f in bm.faces if not f.hide]
        islands = seam_islands(visible)
        if any(f.select for f in visible):
            islands = [i for i in islands if any(f.select for f in i)]
        self.closed = 0
        self.islands, self.pins = [], []
        for island in islands:
            border = border_verts(island)
            if not border:              # a closed part without a seam: nothing to pin
                self.closed += 1
                continue
            self.islands.append([f.index for f in island])
            self.pins.append({v.index for v in border})

    def bm(self):
        bm = bmesh.from_edit_mesh(self.obj.data)
        for seq in (bm.verts, bm.edges, bm.faces):
            seq.ensure_lookup_table()
            seq.index_update()
        return bm

    def view_points(self, rotation):
        """Every visible vertex as seen along the view: {index: (x, y)}."""
        mat = rotation.to_matrix().to_4x4() @ self.obj.matrix_world
        return {v.index: (mat @ v.co).xy for v in self.bm().verts if not v.hide}

    def update(self):
        bmesh.update_edit_mesh(self.obj.data, loop_triangles=False, destructive=False)

    def restore_selection(self):
        bm = self.bm()
        for seq, flags in zip((bm.verts, bm.edges, bm.faces), self.sel):
            for x, on in zip(seq, flags):
                x.select = on
        self.update()


def _offset(number, columns):
    return (number % columns) * _STEP, (number // columns) * _STEP


def run(context, rotation, iterations):
    """Returns (islands, faces still folded over, closed parts skipped, islands left as
    projected)."""
    meshes = [_Mesh(o) for o in context.objects_in_mode_unique_data if o.type == 'MESH']
    total = sum(len(m.islands) for m in meshes)
    closed = sum(m.closed for m in meshes)
    if not total:
        return 0, 0, closed, 0

    # the view, scaled evenly so that everything visible fits 0-1: islands projected one
    # after the other from the same view stay in place next to each other
    points = [m.view_points(rotation) for m in meshes]
    xs = [p[0] for pts in points for p in pts.values()]
    ys = [p[1] for pts in points for p in pts.values()]
    x0, y0 = min(xs), min(ys)
    scale = 0.99 / max(max(xs) - x0, max(ys) - y0, 1e-9)
    projected = [{i: ((p[0] - x0) * scale + 0.005, (p[1] - y0) * scale + 0.005)
                  for i, p in pts.items()} for pts in points]

    columns = math.ceil(math.sqrt(total))
    number = 0
    for m, proj in zip(meshes, projected):
        bm = m.bm()
        uv = bm.loops.layers.uv.active
        for x in (*bm.faces, *bm.edges, *bm.verts):
            x.select = False
        for island, pins in zip(m.islands, m.pins):
            dx, dy = _offset(number, columns)
            number += 1
            for i in island:
                f = bm.faces[i]
                f.select_set(True)
                for lp in f.loops:
                    x, y = proj[lp.vert.index]
                    lp[uv].uv = (x + dx, y + dy)
                    lp[uv].pin_uv = lp.vert.index in pins
        if hasattr(bm, "uv_select_sync_valid"):
            bm.uv_select_sync_valid = False     # the UV operators read the mesh selection
        m.update()

    ts = context.tool_settings
    sync, ts.use_uv_select_sync = ts.use_uv_select_sync, True
    try:
        bpy.ops.uv.unwrap(method='ANGLE_BASED', fill_holes=False, correct_aspect=False,
                          margin=0.0)
        if iterations:
            bpy.ops.uv.minimize_stretch(fill_holes=False, blend=0.0, iterations=iterations)
    finally:
        ts.use_uv_select_sync = sync

    number = folded = failed = 0
    for m, proj in zip(meshes, projected):
        bm = m.bm()
        uv = bm.loops.layers.uv.active
        for island, pins in zip(m.islands, m.pins):
            dx, dy = _offset(number, columns)
            number += 1
            faces = [bm.faces[i] for i in island]
            loops = [lp for f in faces for lp in f.loops]
            bad = any(not (math.isfinite(c) and abs(c) < 1e4)
                      for lp in loops for c in lp[uv].uv)
            free = {tuple(lp[uv].uv) for lp in loops if lp.vert.index not in pins}
            bad = bad or len(free) == 1 and len({lp.vert.index for lp in loops} - pins) > 1
            failed += bad
            for lp in loops:
                if bad or lp.vert.index in pins:        # the border, exactly as projected
                    lp[uv].uv = proj[lp.vert.index]
                else:
                    x, y = lp[uv].uv
                    lp[uv].uv = (x - dx, y - dy)
            areas = [_area([tuple(lp[uv].uv) for lp in f.loops]) for f in faces]
            side = 1.0 if sum(areas) >= 0.0 else -1.0   # an island seen from behind: mirrored
            folded += sum(a * side < 0.0 for a in areas)
        m.restore_selection()
    return total, folded, closed, failed


class MULTICAMPROJECT_OT_ProjectPinBorder(bpy.types.Operator):
    """Project the seam islands of the selected faces from the view (nothing selected: all of
    them), pin their borders, and unwrap the inside between the pins with as little overlap
    and stretch as it can"""
    bl_idname = "multicamproject.project_pin_border"
    bl_label = "Project Pin Border"
    bl_options = {'REGISTER', 'UNDO'}

    iterations: IntProperty(
        name="Relax", default=50, min=0, soft_max=300, max=2000,
        description="Minimize Stretch steps after the unwrap: more of them unfold more of "
                    "the overlaps inside the islands")
    rotation: FloatVectorProperty(size=4, subtype='QUATERNION', default=(1.0, 0.0, 0.0, 0.0),
                                  options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        if context.mode != 'EDIT_MESH':
            cls.poll_message_set("Edit Mode")
            return False
        return True

    def invoke(self, context, event):
        rv3d = context.region_data
        if rv3d is None:
            self.report({'ERROR'}, "Project Pin Border: run it from the 3D View")
            return {'CANCELLED'}
        self.rotation = rv3d.view_matrix.to_quaternion()
        return self.execute(context)

    def execute(self, context):
        for obj in context.objects_in_mode_unique_data:
            uvs = obj.data.uv_layers
            if uvs.active is None:
                self.report({'ERROR'}, f"{obj.name} has no UV map")
                return {'CANCELLED'}
            # the scan's own UV holds its textures: never project over it by accident
            if uvs.get(UV_NORMAL) and uvs.active.name not in _EDITABLE:
                self.report({'ERROR'}, f"{obj.name}: the active UV map is {uvs.active.name} "
                                       f"- pick {UV_NORMAL} first")
                return {'CANCELLED'}
        islands, folded, closed, failed = run(context, Quaternion(self.rotation),
                                              self.iterations)
        if closed:
            self.report({'WARNING'}, f"{closed} closed part(s) without a seam skipped")
        if not islands:
            return {'CANCELLED'}
        if failed:
            self.report({'WARNING'}, f"{failed} island(s) could not be unwrapped, left as "
                                     "projected")
        self.report({'INFO'}, f"Project Pin Border: {islands} island(s)"
                    + (f", {folded:,} faces still folded over" if folded else ""))
        return {'FINISHED'}


def _menu(self, context):
    # first in the menu: Blender hands out the shortcut letters from the top down, so this one
    # gets P and Cube Projection another letter
    col = self.layout.column()      # its own layout: the operator context stays out of the rest
    col.operator_context = 'INVOKE_REGION_WIN'     # invoked, never executed: it reads the view
    col.operator(MULTICAMPROJECT_OT_ProjectPinBorder.bl_idname, icon='PINNED')
    col.operator("multicamproject.heal_torn_uv", icon='AUTOMERGE_OFF')     # its clean-up
    self.layout.separator()


def register():
    bpy.utils.register_class(MULTICAMPROJECT_OT_ProjectPinBorder)
    bpy.types.VIEW3D_MT_uv_map.prepend(_menu)


def unregister():
    bpy.types.VIEW3D_MT_uv_map.remove(_menu)
    bpy.utils.unregister_class(MULTICAMPROJECT_OT_ProjectPinBorder)
