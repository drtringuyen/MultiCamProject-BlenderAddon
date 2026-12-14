"""Fix Seam / Seam-leveling / Bake / Apply on one tile of a Texture Tiles object.

The Seam Fix pipeline works on an object whose albedo is an image on uv_normal in its slot
materials. A tile's ALB_ is on uv_tiles (the tile's square) in a material Geometry Nodes
sets - so the pipeline runs, unchanged, on a helper object:

    SF_<object>_<tile>   only the tile's faces, uv_normal = its uv_tiles square on 0-1,
                         one material (the tile's ALB_ into Base Color), at the object's
                         place; not selectable - the real object stays active and shows as
                         wire meanwhile, the helper solid with the preview
    Apply                the bake over the tile's ALB_ file (Seam Fix's own Apply), then the
                         helper's new uv_normal back into the tile's faces of uv_tiles (+k),
                         and the tile's ALB_ stamp renewed (its new UVs are what it was
                         made for - a rebake would undo the fix)
    Reset                helper, its mesh and material gone, the object back as it was

SRC_FACE (a face attribute of the helper) holds each helper face's index on the object.
"""
import bmesh
import bpy
import numpy as np

from . import geometry as geo

SRC_FACE = "SF_src_face"
OWNER = "seamfix_tile_owner"        # helper object: the real object's name
TILE = "seamfix_tile"               # helper object: the tile index
HELPER = "seamfix_tile_helper"      # real object: its helper's name
DISPLAY = "seamfix_display"         # real object: its display type before


def _tiles():
    from ..export import tiles
    return tiles


def helper_of(obj):
    """The helper of a real object, or None."""
    if obj is None:
        return None
    h = bpy.data.objects.get(obj.get(HELPER, "")) if obj.get(HELPER) else None
    return h if h is not None and h.get(OWNER) == obj.name else None


def owner_of(helper):
    return bpy.data.objects.get(helper.get(OWNER, "")) if helper is not None else None


def is_helper(obj):
    return obj is not None and bool(obj.get(OWNER))


def tile_of(helper):
    return int(helper.get(TILE, 0))


def why_not(obj, k):
    """'' or why tile k of obj cannot get a helper."""
    tt = _tiles()
    if obj.mode != 'OBJECT':
        return "Leave Edit Mode (Tab) first"
    if obj.multicamproject_bake.locked:
        return "Locked Finish: unlock it in 08 first"
    x = tt.tiles_of(obj).tiles[k]
    img = x.alb_image
    if img is None:
        return f"Tile {x.name} has no ALB_ yet (05)"
    from ..baking import common
    if not common.file_ok(img):
        return f"{img.name} has no file on disk"
    ft, _o = tt.face_tiles(obj)
    if not (ft == k).any():
        return f"Tile {x.name} has no faces"
    return ""


def make(context, obj, k):
    """The helper of tile k (made again when it is there). Returns it."""
    tt = _tiles()
    old = helper_of(obj)
    if old is not None:
        if tile_of(old) == k:
            return old
        raise RuntimeError(f"Seam Fix runs on tile {tile_of(old) + 1} - Reset or Apply it "
                           "first")
    me = obj.data
    x = tt.tiles_of(obj).tiles[k]
    ft, _o = tt.face_tiles(obj)
    keep = np.nonzero(ft == k)[0]
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        src = bm.faces.layers.int.get(SRC_FACE) or bm.faces.layers.int.new(SRC_FACE)
        for f in bm.faces:
            f[src] = f.index
        drop = [f for f in bm.faces if ft[f.index] != k]
        if drop:
            bmesh.ops.delete(bm, geom=drop, context='FACES')
        lay_t = bm.loops.layers.uv[tt.UV_FINAL]
        lay_n = bm.loops.layers.uv.get(geo.UV_SRC) or bm.loops.layers.uv.new(geo.UV_SRC)
        for f in bm.faces:
            for lp in f.loops:
                u, v = lp[lay_t].uv
                lp[lay_n].uv = (u - k, v)
        name = f"SF_{obj.name}_{x.name}"
        hme = bpy.data.meshes.new(name)
        bm.to_mesh(hme)
    finally:
        bm.free()
    for layer in [l for l in hme.uv_layers if l.name != geo.UV_SRC]:
        hme.uv_layers.remove(layer)
    hme.uv_layers.active = hme.uv_layers[geo.UV_SRC]
    hme.uv_layers[geo.UV_SRC].active_render = True
    hme.materials.clear()
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
    uvn = nt.nodes.new("ShaderNodeUVMap")
    uvn.uv_map = geo.UV_SRC
    uvn.location = (-700, 200)
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = x.alb_image
    tex.location = (-400, 200)
    nt.links.new(uvn.outputs["UV"], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    hme.materials.append(mat)
    hme.polygons.foreach_set("material_index", np.zeros(len(hme.polygons), np.int32))
    h = bpy.data.objects.new(name, hme)
    context.scene.collection.objects.link(h)
    h.matrix_world = obj.matrix_world.copy()
    h.hide_select = True
    h[OWNER] = obj.name
    h[TILE] = k
    obj[HELPER] = h.name
    obj[DISPLAY] = obj.display_type
    obj.display_type = 'WIRE'
    print(f"[MultiCamProject] Seam Fix: helper {h.name} ({len(keep)} faces of tile {x.name})")
    return h


def remove(obj):
    """The helper, its mesh and material gone; the object shown as before."""
    h = helper_of(obj)
    if h is not None:
        me = h.data
        mats = [m for m in me.materials if m is not None]
        bpy.data.objects.remove(h)
        if me.users == 0:
            bpy.data.meshes.remove(me)
        for m in mats:
            if m.users == 0:
                bpy.data.materials.remove(m)
    if DISPLAY in obj:
        obj.display_type = obj[DISPLAY]
        del obj[DISPLAY]
    if HELPER in obj:
        del obj[HELPER]


def src_faces(h):
    att = h.data.attributes.get(SRC_FACE)
    a = np.empty(len(h.data.polygons), np.int32)
    att.data.foreach_get("value", a)
    return a


def write_back(obj, h):
    """The helper's uv_normal (Seam Fix's new layout) into obj's uv_tiles (+k), and the
    tile's ALB_ stamp renewed."""
    tt = _tiles()
    k = tile_of(h)
    me, hme = obj.data, h.data
    src = src_faces(h)
    if src.max(initial=-1) >= len(me.polygons):
        raise RuntimeError(f"{obj.name} changed since Fix Seam - Reset and run it again")
    ls = np.empty(len(me.polygons), np.int64)
    me.polygons.foreach_get("loop_start", ls)
    lt = np.empty(len(me.polygons), np.int64)
    me.polygons.foreach_get("loop_total", lt)
    hls = np.empty(len(hme.polygons), np.int64)
    hme.polygons.foreach_get("loop_start", hls)
    hlt = np.empty(len(hme.polygons), np.int64)
    hme.polygons.foreach_get("loop_total", hlt)
    if not np.array_equal(lt[src], hlt):
        raise RuntimeError(f"{obj.name} changed since Fix Seam - Reset and run it again")
    huv = np.empty(len(hme.loops) * 2, np.float32)
    hme.uv_layers[geo.UV_SRC].uv.foreach_get("vector", huv)
    huv = huv.reshape(-1, 2)
    uv = np.empty(len(me.loops) * 2, np.float32)
    layer = me.uv_layers[tt.UV_FINAL]
    layer.uv.foreach_get("vector", uv)
    uv = uv.reshape(-1, 2)
    to = np.concatenate([np.arange(a, a + n) for a, n in zip(ls[src], hlt)])
    frm = np.concatenate([np.arange(a, a + n) for a, n in zip(hls, hlt)])
    uv[to] = huv[frm]
    uv[to, 0] += k
    layer.uv.foreach_set("vector", uv.ravel())
    me.update()
    from ..baking import tiles_bake
    x = tt.tiles_of(obj).tiles[k]
    x.alb_stamp = tiles_bake.alb_stamp(obj, k, bpy.context.scene)
    tt._drop_batches(obj.name)
    try:
        from ..export import uv_check
        uv_check.forget(obj.name)
    except ImportError:
        pass
    return len(to)


def select_on_owner(context, h, faces):
    """Helper faces selected on the real object (Edit Mode there)."""
    obj = owner_of(h)
    if obj is None or not len(faces):
        return
    src = src_faces(h)
    from ..export import uv_check_ui
    uv_check_ui.select_faces(context, obj, src[np.asarray(list(faces), np.int64)])
