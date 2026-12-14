"""UV repairs behind the UV Check (docs/PLAN_texture_tiles_v2.md 11.2, 13.4, 5.2):

Update Paint UV   uv_normal (the paint UV): only the faces UV Check flags get a new place -
                  their shape from uv_tiles (unwrapped again where that is broken too), at
                  the paint UV's own pixels per metre - packed into the free space with every
                  other face LOCKED, so the rest keeps its painting.
Fix All Tiny      uv_tiles: the tiny folded / collapsed groups and one ring around them
                  unwrapped again with the ring's outer border pinned.
Match Tiles       uv_tiles: every tile at the lowest tile's pixels per metre.
Auto Layout Sel.  uv_tiles: the selected islands, at their tile's pixels per metre, packed
                  into the free space of their tile; the rest locked.
"""
import bmesh
import bpy
import numpy as np
from bpy.props import BoolProperty, StringProperty

from . import tiles, uv_check

PAINT = uv_check.PAINT_UV


# ---------------------------------------------------------------- helpers

def _enter_edit(context, obj):
    vl = context.view_layer
    if vl.objects.active is not obj:
        vl.objects.active = obj
    obj.select_set(True)
    was = obj.mode
    if obj.mode != 'EDIT':
        bpy.ops.object.mode_set(mode='EDIT')
    return was


def _leave(was):
    if was != 'EDIT':
        bpy.ops.object.mode_set(mode='OBJECT')


class _EditState:
    """Saves / restores face selection, the select mode, the active UV map and one map's pins
    around an edit (bmesh, Edit Mode)."""

    def __init__(self, context, obj, uv_name):
        self.context, self.obj, self.uv_name = context, obj, uv_name
        me = obj.data
        self.bm = bm = bmesh.from_edit_mesh(me)
        bm.faces.ensure_lookup_table()
        self.sel = [f.select for f in bm.faces]
        self.mode = tuple(context.tool_settings.mesh_select_mode)
        self.active = me.uv_layers.active.name if me.uv_layers.active else ""
        lay = bm.loops.layers.uv[uv_name]
        self.lay = lay
        self.pins = [[lp[lay].pin_uv for lp in f.loops] for f in bm.faces]

    def restore(self):
        obj = self.obj
        if obj.mode != 'EDIT':
            return
        me = obj.data
        bm = bmesh.from_edit_mesh(me)
        bm.faces.ensure_lookup_table()
        lay = bm.loops.layers.uv[self.uv_name]
        for f, pins, s in zip(bm.faces, self.pins, self.sel):
            for lp, p in zip(f.loops, pins):
                lp[lay].pin_uv = p
            f.select = s
        bm.select_flush_mode()
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        self.context.tool_settings.mesh_select_mode = self.mode
        if me.uv_layers.get(self.active):
            me.uv_layers.active = me.uv_layers[self.active]


def _select_only(bm, mask):
    """Exactly the faces in mask selected (verts / edges too - unwrap reads those)."""
    for v in bm.verts:
        v.select = False
    for e in bm.edges:
        e.select = False
    for f in bm.faces:
        f.select = bool(mask[f.index])
    bm.select_flush_mode()


def _put_back(me, uv_name, uv, keep_face, ls):
    """Writes uv back onto every loop of the faces in keep_face (Edit Mode): Blender's unwrap
    also moves faces it was not given, pinned or not."""
    bm = bmesh.from_edit_mesh(me)
    lay = bm.loops.layers.uv[uv_name]
    for f in bm.faces:
        if keep_face[f.index]:
            l0 = int(ls[f.index])
            for j, lp in enumerate(f.loops):
                lp[lay].uv = uv[l0 + j]
    bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)


def _uv_select_all(context):
    """UVs of the selected faces selected. UV Sync on: the face selection already is that -
    Select All there would select the whole mesh."""
    if context.tool_settings.use_uv_select_sync:
        return
    try:
        bpy.ops.uv.select_all(action='SELECT')
    except RuntimeError:
        pass


def _density(m, uv, faces):
    """Pixels-per-UV-unit per metre of `faces` together: sqrt(UV area / 3D area)."""
    a = np.abs(m.face_area_uv(uv)[faces]).sum()
    b = m.area3[faces].sum()
    return float(np.sqrt(a / b)) if a > 0 and b > 0 else 0.0


def _target_density(m, uv, mask):
    """The median pixels per metre (area weighted) of the faces in mask."""
    area_uv = np.abs(m.face_area_uv(uv))
    good = mask & (m.area3 > 1e-12) & (area_uv > 1e-14)
    if not good.any():
        return 0.0
    d = np.sqrt(area_uv[good] / m.area3[good])
    return uv_check._weighted_median(d, m.area3[good])


# ---------------------------------------------------------------- Update Paint UV

def update_paint_uv(context, obj, rep, margin_px=8, size=1024, passes=3):
    """Update Paint UV, again on what is still broken (unwrapped, other method) while that
    gets fewer. Returns a message."""
    msgs = []
    before = rep.fix_count(PAINT)
    method = None
    allowed = None              # later passes: only faces the first pass was given
    for i in range(passes):
        msg, bad = _update_paint_uv(context, obj, rep, margin_px, size, method, allowed)
        msgs.append(msg)
        if bad is None:
            break
        allowed = bad if allowed is None else allowed
        rep = uv_check.run(obj, context.scene)
        now = rep.fix_count(PAINT)
        if now == 0 or now >= before:
            break
        before, method = now, ('ANGLE_BASED' if i == 0 else 'CONFORMAL')
    left = rep.fix_count(PAINT)
    return msgs[0] + (f" - {left} still to fix (pass {len(msgs)})" if left else
                      f" - paint UV clean ({len(msgs)} pass{'es' if len(msgs) > 1 else ''})")


def _update_paint_uv(context, obj, rep, margin_px, size, force=None, allowed=None):
    """Returns a message. The flagged faces of uv_normal get a new place; nothing else moves."""
    cats = [c for c in rep.maps.get(PAINT, ()) if c.kind == uv_check.FIX]
    if not cats:
        return "Paint UV: nothing to repair", None
    if obj.mode == 'EDIT':
        obj.update_from_editmode()
    me = obj.data
    m = uv_check._Mesh(me)
    bad = np.zeros(m.nf, bool)
    for c in cats:
        bad[c.faces()] = True
    if allowed is not None:
        bad &= allowed
        if not bad.any():
            return "Paint UV: nothing more to repair", None
    paint = m.uv(PAINT)
    layout = m.uv(tiles.UV_FINAL)
    if paint is None:
        return "No uv_normal", None
    target = _target_density(m, paint, ~bad)
    att = me.attributes.get(tiles.TILE_ATTR)
    ft = np.zeros(m.nf, np.int64)
    if att is not None and len(att.data) == m.nf:
        a = np.empty(m.nf, np.int32)
        att.data.foreach_get("value", a)
        ft = a.astype(np.int64)
    # broken in the layout too: those groups are unwrapped instead of copied
    lay_bad = np.zeros(m.nf, bool)
    for c in rep.maps.get(tiles.UV_FINAL, ()):
        if c.kind == uv_check.FIX:
            lay_bad[c.faces()] = True
    groups = uv_check._groups(m, bad)
    new = paint.copy()
    unwrap = np.zeros(m.nf, bool)
    for g in groups:
        loops = np.nonzero(np.isin(m.lf, g))[0]
        if force or layout is None or lay_bad[g].any():
            unwrap[g] = True
            src = paint[loops]
        else:
            src = layout[loops].copy()
            src[:, 0] -= ft[m.lf[loops]]
        # density of this group in its source shape
        tmp = paint.copy()
        tmp[loops] = src
        d = _density(m, tmp, g)
        s = (target / d) if (d > 0 and target > 0) else 1.0
        c0 = src.mean(0)
        new[loops] = (src - c0) * s + 0.5      # piled in the middle: the pack separates them
    layer = me.uv_layers[PAINT]
    was = _enter_edit(context, obj)
    st = _EditState(context, obj, PAINT)
    try:
        bm = st.bm
        lay = st.lay
        badset = set(np.nonzero(bad)[0].tolist())
        for f in bm.faces:
            mine = f.index in badset
            l0 = int(m.ls[f.index])
            for j, lp in enumerate(f.loops):
                lp[lay].pin_uv = not mine
                if mine:
                    lp[lay].uv = new[l0 + j]
            f.select = True
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        me.uv_layers.active = me.uv_layers[PAINT]
        context.tool_settings.mesh_select_mode = (False, False, True)
        if unwrap.any():
            _select_only(bm, unwrap)
            bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
            _uv_select_all(context)
            bpy.ops.uv.unwrap(method=force or 'ANGLE_BASED', margin=0.0)
            _put_back(me, PAINT, new, ~unwrap, m.ls)
            # unwrap fills 0-1: each unwrapped group back to the paint UV's density
            bm = bmesh.from_edit_mesh(me)
            bm.faces.ensure_lookup_table()
            lay = bm.loops.layers.uv[PAINT]
            got = paint.copy()
            for f in bm.faces:
                if unwrap[f.index]:
                    l0 = int(m.ls[f.index])
                    for j, lp in enumerate(f.loops):
                        got[l0 + j] = lp[lay].uv
            for g in groups:
                if not unwrap[g[0]]:
                    continue
                loops = np.nonzero(np.isin(m.lf, g))[0]
                d = _density(m, got, g)
                sc = (target / d) if (d > 0 and target > 0) else 1.0
                c0 = got[loops].mean(0)
                new[loops] = (got[loops] - c0) * sc + 0.5
            _put_back(me, PAINT, new, unwrap, m.ls)
            bm = bmesh.from_edit_mesh(me)
            _select_only(bm, np.ones(m.nf, bool))
            bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        margin = margin_px / size
        placed = False
        for attempt in range(4):
            _uv_select_all(context)
            bpy.ops.uv.pack_islands(udim_source='CLOSEST_UDIM', rotate=True,
                                    rotate_method='CARDINAL', scale=False, pin=True,
                                    pin_method='LOCKED', margin_method='ADD', margin=margin,
                                    shape_method='CONCAVE')
            bm = bmesh.from_edit_mesh(me)
            lay = bm.loops.layers.uv[PAINT]
            out = False
            for f in bm.faces:
                if f.index in badset:
                    for lp in f.loops:
                        u, v = lp[lay].uv
                        if u < -1e-5 or u > 1 + 1e-5 or v < -1e-5 or v > 1 + 1e-5:
                            out = True
                            break
                if out:
                    break
            if not out:
                placed = True
                break
            # no room: the new islands a little smaller, then again
            pts =[lp[lay].uv.copy() for f in bm.faces if f.index in badset for lp in f.loops]
            cx = sum(p.x for p in pts) / len(pts)
            cy = sum(p.y for p in pts) / len(pts)
            for f in bm.faces:
                if f.index in badset:
                    for lp in f.loops:
                        p = lp[lay].uv
                        lp[lay].uv = ((p.x - cx) * 0.75 + 0.5, (p.y - cy) * 0.75 + 0.5)
            bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        _put_back(me, PAINT, paint, ~bad, m.ls)       # the promise: nothing else moved
    finally:
        st.restore()
        _leave(was)
    n = int(bad.sum())
    msg = f"Paint UV: {len(groups)} groups ({n} faces) placed again, the rest kept its place"
    if not placed:
        msg += " - not all fit in 0-1"
    return msg, bad


# ---------------------------------------------------------------- Fix All Tiny (uv_tiles)

def fix_tiny(context, obj, faces):
    """Unwrap the faces + one ring around them on uv_tiles, the ring's outer border pinned."""
    if not len(faces):
        return "Nothing tiny"
    if obj.mode == 'EDIT':
        obj.update_from_editmode()
    m = uv_check._Mesh(obj.data)
    before = m.uv(tiles.UV_FINAL)
    was = _enter_edit(context, obj)
    me = obj.data
    st = _EditState(context, obj, tiles.UV_FINAL)
    try:
        bm = st.bm
        lay = st.lay
        core = set(int(i) for i in faces)
        region = set(core)
        for i in core:                               # one ring of neighbours
            for v in bm.faces[i].verts:
                for f in v.link_faces:
                    region.add(f.index)
        border = set()
        for i in region:
            for v in bm.faces[i].verts:
                if any(f.index not in region for f in v.link_faces):
                    border.add(v.index)
        inside = np.zeros(m.nf, bool)
        inside[list(region)] = True
        for f in bm.faces:
            for lp in f.loops:
                lp[lay].pin_uv = (not inside[f.index]) or (lp.vert.index in border)
        _select_only(bm, inside)
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        me.uv_layers.active = me.uv_layers[tiles.UV_FINAL]
        context.tool_settings.mesh_select_mode = (False, False, True)
        _uv_select_all(context)
        bpy.ops.uv.unwrap(method='ANGLE_BASED', margin=0.0)
        _put_back(me, tiles.UV_FINAL, before, ~inside, m.ls)
    finally:
        st.restore()
        _leave(was)
    return f"{len(core)} faces unwrapped again (border pinned)"


# ---------------------------------------------------------------- Fix Overlap (rebuild)

def _uv_from_border(f, layers):
    """Every loop of the new face f takes its vertex's UV from an old face around it - the
    one across the loop's own edge (or the previous edge) first, so a seam keeps its side."""
    for lp in f.loops:
        src = None
        for e in (lp.edge, lp.link_loop_prev.edge):
            for other in e.link_loops:
                if other.face is not f and other.face.tag:
                    src = other if other.vert is lp.vert else other.link_loop_next
                    break
            if src is not None:
                break
        if src is None:
            src = next((o for o in lp.vert.link_loops if o.face.tag), None)
        if src is None:
            continue
        for lay in layers:
            lp[lay].uv = src[lay].uv
            lp[lay].pin_uv = False


def fix_overlap(context, obj, faces):
    """The faces deleted, the holes they leave filled from their border and triangulated.
    The fill adds no vertex, so every new corner takes the UV its neighbours already have."""
    if not len(faces):
        return "Nothing overlaps", 0
    was = _enter_edit(context, obj)
    me = obj.data
    try:
        bm = bmesh.from_edit_mesh(me)
        bm.faces.ensure_lookup_table()
        n = len(bm.faces)
        gone = [bm.faces[int(i)] for i in set(int(i) for i in faces) if int(i) < n]
        gset = set(gone)
        # the hole's border: edges of the deleted faces that keep a face outside them
        border = {e for f in gone for e in f.edges
                  if any(lf not in gset for lf in e.link_faces)}
        own_e = {e for f in gone for e in f.edges}
        own_v = {v for f in gone for v in f.verts}
        for f in bm.faces:
            f.tag = f not in gset           # tag = an old face that stays (UV source)
        bmesh.ops.delete(bm, geom=gone, context='FACES_ONLY')
        # FACES_ONLY keeps every edge / vertex: drop the deleted faces' ones no face uses
        # any more (wire edges the mesh had before stay)
        loose_e = [e for e in own_e if e.is_valid and not e.link_faces]
        bmesh.ops.delete(bm, geom=loose_e, context='EDGES')
        loose_v = [v for v in own_v if v.is_valid and not v.link_edges]
        bmesh.ops.delete(bm, geom=loose_v, context='VERTS')
        border = [e for e in border if e.is_valid]
        res = bmesh.ops.holes_fill(bm, edges=border, sides=0)
        new = list(res["faces"])
        if new:
            tri = bmesh.ops.triangulate(bm, faces=new, quad_method='BEAUTY',
                                        ngon_method='BEAUTY')
            new = list(tri["faces"])
        layers = list(bm.loops.layers.uv.values())
        for f in new:
            # face data (tile, material, parts) from a neighbour across the border
            nb = next((o for e in f.edges for o in e.link_faces if o.tag), None)
            if nb is not None:
                f.copy_from(nb)
            _uv_from_border(f, layers)
        for f in bm.faces:
            f.tag = False
        # leave the new faces selected to look at
        for v in bm.verts:
            v.select = False
        for e in bm.edges:
            e.select = False
        for f in bm.faces:
            f.select = False
        for f in new:
            f.select = True
        bm.select_flush_mode()
        open_border = sum(1 for e in border if e.is_valid and e.is_boundary)
        bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
    finally:
        _leave(was)
    msg = f"{len(gone)} faces deleted, hole filled with {len(new)} triangles"
    if open_border:
        msg += f" - {open_border} border edges left open (hole on the mesh's edge)"
    return msg, len(new)


# ---------------------------------------------------------------- Match Tiles

def match_tiles(obj):
    """Each tile's islands scaled about the tile's centre to the lowest tile's px/m."""
    if obj.mode == 'EDIT':
        raise RuntimeError("Object Mode needed")
    me = obj.data
    m = uv_check._Mesh(me)
    uv = m.uv(tiles.UV_FINAL)
    att = me.attributes.get(tiles.TILE_ATTR)
    if uv is None or att is None:
        return "No uv_tiles"
    ft = np.empty(m.nf, np.int32)
    att.data.foreach_get("value", ft)
    meds = {}
    for k in np.unique(ft).tolist():
        d = _target_density(m, uv, ft == k)
        if d > 0:
            meds[k] = d
    if len(meds) < 2:
        return "One tile: nothing to match"
    low = min(meds.values())
    lt = ft[m.lf]
    for k, d in meds.items():
        f = low / d
        sel = lt == k
        if f < 0.999:
            uv[sel, 0] = (uv[sel, 0] - (k + 0.5)) * f + (k + 0.5)
            uv[sel, 1] = (uv[sel, 1] - 0.5) * f + 0.5
    me.uv_layers[tiles.UV_FINAL].uv.foreach_set("vector", uv.astype(np.float32).ravel())
    me.update()
    return f"Tiles matched at {low * 8192 / 1000:.1f}K px/m (8K) - some space is left free"


# ---------------------------------------------------------------- Auto Layout Selected

def auto_layout_selected(context, obj, even=True):
    """Edit Mode: the selected faces' islands repacked into the free space of their tile
    (closest tile), the rest locked. even: first scaled to their tile's px/m."""
    if obj.mode != 'EDIT':
        raise RuntimeError("Edit Mode: select the islands first")
    me = obj.data
    obj.update_from_editmode()
    m = uv_check._Mesh(me)
    uv = m.uv(tiles.UV_FINAL)
    sel = np.zeros(m.nf, bool)
    me.polygons.foreach_get("select", sel)
    if not sel.any():
        return "Select faces first"
    isl = uv_check.islands(m, uv)
    pick = np.isin(isl, np.unique(isl[sel]))         # whole islands
    att = me.attributes.get(tiles.TILE_ATTR)
    ft = np.zeros(m.nf, np.int64)
    if att is not None and len(att.data) == m.nf:
        a = np.empty(m.nf, np.int32)
        att.data.foreach_get("value", a)
        ft = a.astype(np.int64)
    new = uv.copy()
    if even:
        for i in np.unique(isl[pick]).tolist():
            g = np.nonzero(isl == i)[0]
            k = int(np.bincount(ft[g]).argmax())
            target = _target_density(m, uv, (ft == k) & ~pick)
            d = _density(m, uv, g)
            if d > 0 and target > 0:
                loops = np.nonzero(np.isin(m.lf, g))[0]
                c0 = uv[loops].mean(0)
                new[loops] = (uv[loops] - c0) * (target / d) + c0
    st = _EditState(context, obj, tiles.UV_FINAL)
    try:
        bm = st.bm
        lay = st.lay
        for f in bm.faces:
            mine = bool(pick[f.index])
            l0 = int(m.ls[f.index])
            for j, lp in enumerate(f.loops):
                lp[lay].pin_uv = not mine
                if mine:
                    lp[lay].uv = new[l0 + j]
            f.select = True
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        me.uv_layers.active = me.uv_layers[tiles.UV_FINAL]
        _uv_select_all(context)
        from ..baking import common
        res = common.resolution(obj, context.scene)
        margin = 2.0 * common.margin_px(common.settings(context.scene), res) / res
        bpy.ops.uv.pack_islands(udim_source='CLOSEST_UDIM', rotate=True,
                                rotate_method='CARDINAL', scale=False, pin=True,
                                pin_method='LOCKED', margin_method='ADD', margin=margin,
                                shape_method='CONCAVE')
    finally:
        st.restore()
    return f"{len(np.unique(isl[pick]))} islands placed again on their tile"


# ---------------------------------------------------------------- operators

def _report(context):
    obj = context.active_object
    rep = uv_check.cached(obj) if obj else None
    if rep is None and obj is not None:
        rep = uv_check.run(obj, context.scene)
    return obj, rep


class MULTICAMPROJECT_OT_UpdatePaintUV(bpy.types.Operator):
    """Repair the paint UV (uv_normal): only the faces UV Check flags get a new place, at the
    same pixels per metre as the rest; every other face stays where it is and keeps its
    painting. The repaired faces show projection until painted again. BAo_ bakes again"""
    bl_idname = "multicamproject.update_paint_uv"
    bl_label = "Update Paint UV"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return tiles.is_on(obj) and not obj.multicamproject_bake.locked

    def execute(self, context):
        obj, rep = _report(context)
        try:
            msg = update_paint_uv(context, obj, rep)
        except RuntimeError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        uv_check.run(obj, context.scene)
        tiles._redraw()
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVFixTiny(bpy.types.Operator):
    """Unwrap every tiny group of this kind again on uv_tiles, with one ring of neighbours
    and that ring's outer border pinned (they hold almost no pixels)"""
    bl_idname = "multicamproject.uv_fix_tiny"
    bl_label = "Fix All Tiny"
    bl_options = {'REGISTER', 'UNDO'}

    key: StringProperty(default="FOLDED")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return tiles.is_on(obj) and not obj.multicamproject_bake.locked

    def execute(self, context):
        obj, rep = _report(context)
        c = rep.get(tiles.UV_FINAL, self.key)
        faces = np.unique(np.concatenate(c.tiny)) if c is not None and c.tiny else []
        msg = fix_tiny(context, obj, faces)
        uv_check.run(obj, context.scene)
        tiles._redraw()
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVFixOverlap(bpy.types.Operator):
    """Delete the overlapping faces, fill the hole from its border and triangulate it.
    The new triangles take the UVs their border already has (no new vertex).
    While stepping: the group shown, else every group of the row"""
    bl_idname = "multicamproject.uv_fix_overlap"
    bl_label = "Fix Overlap"
    bl_options = {'REGISTER', 'UNDO'}

    uv: StringProperty(default=tiles.UV_FINAL)
    key: StringProperty(default="OVERLAP")
    index: bpy.props.IntProperty(default=-1)    # -1: every group, tiny included

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return tiles.is_on(obj) and not obj.multicamproject_bake.locked

    def execute(self, context):
        from . import uv_check_ui
        obj = context.active_object
        c = uv_check_ui._category(context, self.uv, self.key)
        if c is None:
            self.report({'WARNING'}, "Check again first")
            return {'CANCELLED'}
        if 0 <= self.index < len(c.groups):
            faces = c.groups[self.index]
        else:
            faces = c.faces()
        msg, _n = fix_overlap(context, obj, faces)
        uv_check.run(obj, context.scene)
        tiles._redraw()
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVMatchTiles(bpy.types.Operator):
    """Scale every tile's islands to the lowest tile's pixels per metre, so all tiles look
    equally sharp (some space stays free)"""
    bl_idname = "multicamproject.uv_match_tiles"
    bl_label = "Match Tiles"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return tiles.is_on(obj) and not obj.multicamproject_bake.locked

    def execute(self, context):
        obj = context.active_object
        edit = obj.mode == 'EDIT'
        if edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            msg = match_tiles(obj)
        finally:
            if edit:
                bpy.ops.object.mode_set(mode='EDIT')
        uv_check.forget(obj.name)
        tiles._drop_batches(obj.name)
        tiles._redraw()
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVAutoLayoutSelected(bpy.types.Operator):
    """Edit Mode: place the selected islands again in the free space of their tile, at the
    tile's pixels per metre; everything else stays where it is"""
    bl_idname = "multicamproject.uv_auto_layout_selected"
    bl_label = "Auto Layout Selected"
    bl_options = {'REGISTER', 'UNDO'}

    even: BoolProperty(name="Even Density", default=True,
                       description="Scale the islands to their tile's pixels per metre first")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return tiles.is_on(obj) and obj.mode == 'EDIT' \
            and not obj.multicamproject_bake.locked

    def execute(self, context):
        obj = context.active_object
        try:
            msg = auto_layout_selected(context, obj, self.even)
        except RuntimeError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        uv_check.forget(obj.name)
        tiles._redraw()
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_UVEditTiles(bpy.types.Operator):
    """Make uv_tiles the map you see and edit again (uv_normal is the paint UV: editing it
    by hand moves the painting)"""
    bl_idname = "multicamproject.uv_edit_tiles"
    bl_label = "Edit uv_tiles"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    def execute(self, context):
        obj = context.active_object
        uvs = obj.data.uv_layers
        if uvs.get(tiles.UV_FINAL):
            uvs.active = uvs[tiles.UV_FINAL]
        tiles._drop_batches()
        tiles._redraw()
        return {'FINISHED'}


_classes = (MULTICAMPROJECT_OT_UpdatePaintUV, MULTICAMPROJECT_OT_UVFixTiny,
            MULTICAMPROJECT_OT_UVFixOverlap,
            MULTICAMPROJECT_OT_UVMatchTiles, MULTICAMPROJECT_OT_UVAutoLayoutSelected,
            MULTICAMPROJECT_OT_UVEditTiles)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
