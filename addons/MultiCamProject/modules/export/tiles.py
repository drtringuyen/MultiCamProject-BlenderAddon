"""Texture Tiles: one mesh, several final textures (ALB_ / NOR_ per tile).

The Split Parts (SPLIT_<name> face attributes) say which faces go together; each part sits
on a tile, several parts may share one, faces in no part go to the first tile. A second UV
map, uv_tiles, holds every tile side by side like UDIM: tile k (0-based) fills
u in [k, k+1], v in [0, 1]. uv_normal is not touched - projection, BAo_ and the paint
masks keep working on it; only the final bakes go through uv_tiles (one 8K per tile).

uv_tiles is made once when the switch goes on: a copy of uv_normal, each tile's islands
kept in their uv_normal shape (moved, turned by 90 degrees, all scaled the same), packed to
fill 0-1 on the tile. After that it is yours: edit it by hand ("Work on" picks the active
UV map) or fit one tile / all tiles again with the buttons. Nothing redoes it by itself; a reorder only shifts
the tiles, and faces off their tile are reported. MCP_TILE (the face's tile) follows
the parts automatically."""
import hashlib
import os

import bmesh
import bpy
import numpy as np
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)

from . import split

UV_FINAL = "uv_tiles"           # the artists' layout; the FBX gets it as uv_normal
LEGACY_UV = "uv_final"          # its name before 2026-12-14 (adopt_legacy renames it)
UNWRAP_TMP = "MCP_TILE_UNWRAP"
TILE_ATTR = "MCP_TILE"          # INT face attribute: the face's tile (baking/tiles_view)
MAIN = "Main"
PALETTE = ((0.95, 0.55, 0.15), (0.20, 0.65, 0.95), (0.95, 0.80, 0.15), (0.45, 0.85, 0.35),
           (0.85, 0.35, 0.75), (0.30, 0.85, 0.80), (0.95, 0.35, 0.35), (0.65, 0.55, 0.95))


def tiles_of(obj):
    return getattr(obj, "multicamproject_tiles", None) if obj is not None else None


def is_on(obj):
    t = tiles_of(obj)
    return bool(obj is not None and obj.type == 'MESH' and t is not None and t.enabled)


def merged(obj):
    """05-06-07 Textures (one panel) in place of 05, 06 and 07: every tiled object - the
    whole-object textures are in its Advanced fold, the panel never changes."""
    return is_on(obj)


def bakes_whole(obj):
    """05 / 07 / Finalize make the object's own ALB_ / NOR_ on uv_normal too (Advanced)."""
    return is_on(obj) and tiles_of(obj).whole_object


# ---------------------------------------------------------------- properties

_enum_cache = {}        # keep the item strings alive (Blender reads them later)


def _tile_items(self, context):
    t = self.id_data.multicamproject_tiles if hasattr(self.id_data, "multicamproject_tiles") \
        else None
    items = [(str(x.uid), x.name, f"Tile {i + 1}: {x.name}", 'NONE', x.uid)
             for i, x in enumerate(t.tiles)] if t is not None else []
    if not items:
        items = [("0", "-", "", 'NONE', 0)]
    _enum_cache[self.id_data.name] = items
    return items


def _changed(self, context):
    obj = self.id_data
    if isinstance(obj, bpy.types.Object):
        schedule(obj)


def _toggled(self, context):
    obj = self.id_data
    if self.enabled:
        if not len(self.tiles):
            start_tiles(obj)
        schedule(obj)
    else:
        try:
            from ..baking import tiles_view
            tiles_view.remove(obj)          # Final shows the one MAT_ again
        except ImportError:
            pass
    _redraw()


def _overlay_changed(self, context):
    _drop_batches()
    _redraw()


_MODE_ITEMS = (('BAKE', "Bake", "05 / 07 bake this tile's texture into 01.Bake"),
               ('LOAD', "Load", "Use the finished file in 02.Overrides (<name>.png) as it is"))
_mode_busy = set()


def _pick_items_make():
    """[ALB_Bake, ALB_Load] (NOR_), fixed tuples (Blender keeps no copy of dynamic item
    strings): Load is greyed out as "(not found)" until 02.Overrides has the file(s)."""
    out = {}
    for kind, n, step in (('ALB', "ALB_", "05 bakes"), ('NOR', "NOR_", "07 generates")):
        bake = ('BAKE', f"{n}Bake", f"{step} {n} into 01.Bake", 'NONE', 0)
        out[(kind, True)] = (bake, ('LOAD', f"{n}Load", f"{n} is the finished file in "
                                    "02.Overrides - nothing is baked", 'NONE', 1))
        out[(kind, False)] = (bake, ('LOAD', f"{n}Load (not found)",
                                     f"Not every tile has its {n} in 02.Overrides - export "
                                     "them first (the button beside it: export, then Load). "
                                     "Picking it stays on Bake", 'ERROR', 1))
    return out


_PICK_ITEMS = _pick_items_make()


def loads_available(obj, kind, scene=None, k=None):
    """Every tile's (or tile k's) ALB_ / NOR_ file is in 02.Overrides."""
    from ..baking import tiles_bake
    scene = scene or bpy.context.scene
    t = tiles_of(obj)
    ks = range(len(t.tiles)) if k is None else (k,)
    return bool(len(t.tiles)) and all(tiles_bake.override_available(scene, obj, i, kind)
                                      for i in ks)


def _mode_attr(kind):
    return "alb_mode" if kind == 'ALB' else "nor_mode"


def set_all_modes(obj, kind, want):
    """Every tile's ALB_ / NOR_ to Bake or Load (Load only when every file is there). A
    loaded NOR_ takes its loaded ALB_ with it, as the one-texture switch does."""
    if obj.multicamproject_bake.locked:
        return False
    scene = bpy.context.scene
    if want == 'LOAD' and not loads_available(obj, kind, scene):
        want = 'BAKE'
    for x in tiles_of(obj).tiles:
        if getattr(x, _mode_attr(kind)) != want:
            setattr(x, _mode_attr(kind), want)
    if kind == 'NOR' and want == 'LOAD' and loads_available(obj, 'ALB', scene):
        set_all_modes(obj, 'ALB', 'LOAD')
    from ..baking import gn_final
    if gn_final.get_modifier(obj) is not None and not gn_final.is_final(obj):
        gn_final.set_final(obj, scene, True)        # see what was picked: Baked Tiles
    return want == 'LOAD'


def _all_pick_items(t, _c, kind):
    return _PICK_ITEMS[(kind, loads_available(t.id_data, kind))]


def _all_pick_get(t, kind):
    return 1 if len(t.tiles) and all(getattr(x, _mode_attr(kind)) == 'LOAD'
                                     for x in t.tiles) else 0


def _all_pick_set(t, kind, value):
    set_all_modes(t.id_data, kind, 'LOAD' if value else 'BAKE')


def _tile_index(x):
    t = tiles_of(x.id_data)
    return next((i for i, y in enumerate(t.tiles) if y.uid == x.uid), None)


def _one_pick_items(x, _c, kind):
    k = _tile_index(x)
    return _PICK_ITEMS[(kind, k is not None and loads_available(x.id_data, kind, k=k))]


def _one_pick_set(x, kind, value):
    k = _tile_index(x)
    if k is None or x.id_data.multicamproject_bake.locked:
        return
    want = 'LOAD' if value == 1 and loads_available(x.id_data, kind, k=k) else 'BAKE'
    if getattr(x, _mode_attr(kind)) != want:
        setattr(x, _mode_attr(kind), want)


def _mode_changed(x, kind):
    """Bake | Load of one tile texture: Load points the image at 02.Overrides (back to Bake
    when the file is not there), Bake at its baked file in 01.Bake (none: Not baked)."""
    obj = x.id_data
    key = (obj.name, x.uid, kind)
    if key in _mode_busy:
        return
    t = tiles_of(obj)
    k = next((i for i, y in enumerate(t.tiles) if y.uid == x.uid), None)
    if k is None:
        return
    from ..baking import common, tiles_bake
    scene = bpy.context.scene
    ptr = "alb_image" if kind == 'ALB' else "nor_image"
    _mode_busy.add(key)
    try:
        if tiles_bake.is_load(x, kind):
            if not tiles_bake.override_available(scene, obj, k, kind):
                setattr(x, "alb_mode" if kind == 'ALB' else "nor_mode", 'BAKE')
                print(f"[MultiCamProject] {obj.name}: no "
                      f"{os.path.basename(tiles_bake.override_path(scene, obj, k, kind)) or 'Overrides folder'}"
                      " - stays on Bake")
            else:
                tiles_bake.point_at(scene, obj, k, kind,
                                    tiles_bake.override_path(scene, obj, k, kind))
        else:
            name = tiles_bake.names(obj, k)[1 if kind == 'ALB' else 2]
            path = common.texture_path(scene, name)
            if os.path.isfile(path):
                tiles_bake.point_at(scene, obj, k, kind, path)
                if kind == 'ALB':
                    x.alb_stamp = ""        # baked before the Load: bake it again
                else:
                    x.nor_stamp = ""
            else:
                setattr(x, ptr, None)
        from ..baking import tiles_view
        tiles_view.refresh(obj, scene)
    finally:
        _mode_busy.discard(key)
    _bake_cache.pop(obj.name, None)
    _redraw()


class MULTICAMPROJECT_PG_Tile(bpy.types.PropertyGroup):
    name: StringProperty(name="Name", description="The tile's name: its ALB_ / NOR_ / MAT_ "
                         "end in _<name> (the first tile keeps the object's own names)",
                         update=lambda s, c: _redraw())
    uid: IntProperty()
    color: FloatVectorProperty(name="Color", subtype='COLOR_GAMMA', size=3, min=0, max=1,
                               default=(0.95, 0.55, 0.15), update=_overlay_changed)
    # the tile's bakes (baking/tiles_bake.py); the first tile's ALB_ / NOR_ are also the
    # object's own alb_image / nor_image
    material: PointerProperty(type=bpy.types.Material)     # MAT_<obj>_<tile> (tiles_view)
    ba_image: PointerProperty(type=bpy.types.Image)
    alb_image: PointerProperty(type=bpy.types.Image)
    nor_image: PointerProperty(type=bpy.types.Image)
    ba_stamp: StringProperty()
    alb_stamp: StringProperty()
    nor_stamp: StringProperty()
    alb_mode: EnumProperty(name="ALB_", items=_MODE_ITEMS, default='BAKE',
                           update=lambda s, c: _mode_changed(s, 'ALB'))
    nor_mode: EnumProperty(name="NOR_", items=_MODE_ITEMS, default='BAKE',
                           update=lambda s, c: _mode_changed(s, 'NOR'))
    # the dropdowns of alb_mode / nor_mode: Bake | Load, Load only with the file
    alb_pick: EnumProperty(name="ALB_", items=lambda s, c: _one_pick_items(s, c, 'ALB'),
                           get=lambda s: 1 if s.alb_mode == 'LOAD' else 0,
                           set=lambda s, v: _one_pick_set(s, 'ALB', v), options={'SKIP_SAVE'},
                           description="This tile's ALB_: Bake (05, 01.Bake) or Load "
                                       "(02.Overrides)")
    nor_pick: EnumProperty(name="NOR_", items=lambda s, c: _one_pick_items(s, c, 'NOR'),
                           get=lambda s: 1 if s.nor_mode == 'LOAD' else 0,
                           set=lambda s, v: _one_pick_set(s, 'NOR', v), options={'SKIP_SAVE'},
                           description="This tile's NOR_: Bake (07, 01.Bake) or Load "
                                       "(02.Overrides)")


class MULTICAMPROJECT_PG_TilePart(bpy.types.PropertyGroup):
    name: StringProperty()          # the SPLIT_ attribute
    tile: EnumProperty(name="Tile", description="The texture this split part is baked into",
                       items=_tile_items, update=_changed)


_WORK_UVS = (UV_FINAL, "uv_normal")


def _work_uv_get(self):
    me = self.id_data.data if isinstance(self.id_data, bpy.types.Object) else None
    uvs = getattr(me, "uv_layers", None)
    act = uvs.active.name if uvs is not None and uvs.active else ""
    return 0 if act == UV_FINAL else 1


def _work_uv_set(self, value):
    me = self.id_data.data if isinstance(self.id_data, bpy.types.Object) else None
    uvs = getattr(me, "uv_layers", None)
    if uvs is None:
        return
    layer = uvs.get(_WORK_UVS[value])
    if layer is not None:
        uvs.active = layer          # the UV Editor shows and edits the active map
    _drop_batches()
    _redraw()


def _set_overlay(self, value):
    self.show_3d = self.show_uv = value


class MULTICAMPROJECT_PG_Tiles(bpy.types.PropertyGroup):
    work_uv: EnumProperty(
        name="Work on", description="The UV map you see and edit in the UV Editor (the "
        "active UV map). Bakes always use the right one",
        items=((UV_FINAL, "uv_tiles", "The final layout: one 0-1 square per tile, side by "
                "side. Edit it like any UV map; the Arrange UV buttons redo a tile", 'UV', 0),
               ("uv_normal", "uv_normal", "The processing UV: projection, BAo_ and the paint "
                "masks", 'UV_DATA', 1)),
        get=_work_uv_get, set=_work_uv_set)
    enabled: BoolProperty(
        name="Texture Tiles",
        description="Bake this object into one texture per tile (one 8K each) instead of one "
                    "texture. Parts pick their tile; uv_tiles is made and kept up to date",
        update=_toggled)
    tiles: CollectionProperty(type=MULTICAMPROJECT_PG_Tile)
    active: IntProperty()
    parts: CollectionProperty(type=MULTICAMPROJECT_PG_TilePart)
    next_uid: IntProperty(default=1)
    built: StringProperty()         # unused (old automatic builds); kept in the manifest
    final_tiles: BoolProperty(default=True)     # unused since 2026-12-14: a tiled object's
                                                # Baked view is always Baked Tiles
    # the 04 / 05 bar: every tile at once - Load only when every tile has its file
    alb_pick: EnumProperty(name="ALB_", items=lambda s, c: _all_pick_items(s, c, 'ALB'),
                           get=lambda s: _all_pick_get(s, 'ALB'),
                           set=lambda s, v: _all_pick_set(s, 'ALB', v),
                           options={'SKIP_SAVE'},
                           description="Every tile's ALB_: Bake (05, 01.Bake) or Load "
                                       "(02.Overrides; each tile can differ below)")
    nor_pick: EnumProperty(name="NOR_", items=lambda s, c: _all_pick_items(s, c, 'NOR'),
                           get=lambda s: _all_pick_get(s, 'NOR'),
                           set=lambda s, v: _all_pick_set(s, 'NOR', v),
                           options={'SKIP_SAVE'},
                           description="Every tile's NOR_: Bake (07, 01.Bake) or Load "
                                       "(02.Overrides; each tile can differ below)")
    show_textures: BoolProperty(name="Tile Textures", default=True,
                                description="Each tile's ALB_ / NOR_: Bake | Load, show, "
                                            "inpaint, export")
    note: StringProperty()          # the last build's message ('' = fine)
    whole_object: BoolProperty(
        name="Bake one texture for the whole object too", default=False,
        description="05 / 07 / Finalize also make the object's own ALB_ / NOR_ on uv_normal "
                    "(for checking or exporting by hand). The tiles are what Export uses")
    show_3d: BoolProperty(name="Tiles in 3D View", default=True,
                          description="Tint the faces by their tile's color (Object Mode)",
                          update=_overlay_changed)
    show_uv: BoolProperty(name="Tiles in UV Editor", default=True,
                          description="Draw the tiles and their uv_tiles in the UV / Image "
                                      "Editor", update=_overlay_changed)
    show_overlay: BoolProperty(
        name="Texture Tile", description="Show the tiles: their colors on the faces in the 3D "
        "View, their squares and uv_tiles in the UV Editor",
        get=lambda s: s.show_3d or s.show_uv, set=_set_overlay)


# ---------------------------------------------------------------- tiles + parts

def _new_tile(t, name):
    x = t.tiles.add()
    x.uid = t.next_uid
    t.next_uid += 1
    x.color = PALETTE[(x.uid - 1) % len(PALETTE)]
    names = {y.name for y in t.tiles if y != x}
    base, n = name or "Tile", 1
    x.name = base
    while x.name in names:
        n += 1
        x.name = f"{base}{n}"
    return x


def sync_parts(obj):
    """The part -> tile map follows the mesh's SPLIT_ attributes: new parts go on the tile
    named like them (else the first), gone parts are dropped."""
    t = tiles_of(obj)
    names = split.live_names(obj)
    for i in reversed(range(len(t.parts))):
        if t.parts[i].name not in names:
            t.parts.remove(i)
    have = {p.name for p in t.parts}
    for n in names:
        if n not in have and len(t.tiles):
            p = t.parts.add()
            p.name = n
            same = next((x for x in t.tiles if x.name == split.label(n)), t.tiles[0])
            p.tile = str(same.uid)


def start_tiles(obj):
    """Switch on: a "Main" tile when faces are in no part, then one tile per part."""
    t = tiles_of(obj)
    counts, _over, none = split.stats(obj.data)
    if none or not counts:
        _new_tile(t, MAIN)
    for n in sorted(counts):
        _new_tile(t, split.label(n))
    sync_parts(obj)


def face_tiles(obj, me=None):
    """(tile index per face, faces in two parts). Parts with no tile and faces in no part
    go to tile 0. Object Mode (the mesh data). `me`: another mesh carrying obj's SPLIT_
    attributes (an evaluated copy for a bake)."""
    me = me or obj.data
    t = tiles_of(obj)
    n = len(me.polygons)
    names = split.part_names(me)
    m = split.masks(me)
    own = split.owners(names, m, n)
    over = int((np.sum([v.astype(np.int32) for v in m.values()], axis=0) > 1).sum()) \
        if m else 0
    index = {x.uid: i for i, x in enumerate(t.tiles)}
    part_tile = np.zeros(len(names) + 1, dtype=np.int32)       # [-1] = no part
    by_name = {p.name: p for p in t.parts}
    for i, name in enumerate(names):
        p = by_name.get(name)
        try:
            part_tile[i] = index.get(int(p.tile), 0) if p is not None else 0
        except (TypeError, ValueError):
            part_tile[i] = 0
    return part_tile[own], over


# ---------------------------------------------------------------- uv_tiles

def _loop_faces(me):
    lt = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_total", lt)
    return np.repeat(np.arange(len(me.polygons), dtype=np.int32), lt)


def _final_uv(me):
    return _layer_uv(me, UV_FINAL)


def _layer_uv(me, name):
    layer = me.uv_layers.get(name)
    if layer is None:
        return None
    uv = np.empty(len(me.loops) * 2, dtype=np.float32)
    layer.uv.foreach_get("vector", uv)
    return uv.reshape(-1, 2)


def tile_hash(obj, k):
    """Tile k's faces and their uv_tiles: a bake stamp changes when either does (a part
    moved, the tile unwrapped again or edited by hand). Object Mode."""
    me = obj.data
    ft, _over = face_tiles(obj)
    faces = np.nonzero(ft == k)[0]
    h = hashlib.md5(np.int64(len(me.polygons)).tobytes())
    h.update(np.ascontiguousarray(faces, dtype=np.int32).tobytes())
    uv = _final_uv(me)
    if uv is not None:
        h.update(np.ascontiguousarray(uv[(ft == k)[_loop_faces(me)]]).tobytes())
    return h.hexdigest()[:16]


_place_cache = {}


def misplaced(obj):
    """{tile index: faces whose uv_tiles is not on their tile} (u in [k, k+1], v in 0-1,
    judged by the face's UV centre). Object Mode, cached 2 s for the panel."""
    import time
    me = obj.data
    if obj.mode != 'OBJECT' or me.uv_layers.get(UV_FINAL) is None:
        return {}
    now = time.monotonic()
    key = (len(me.polygons), tuple(p.tile for p in tiles_of(obj).parts),
           tuple(x.uid for x in tiles_of(obj).tiles))
    hit = _place_cache.get(obj.name)
    if hit and hit[1] == key and now - hit[0] < 2.0:
        return hit[2]
    uv = _final_uv(me)
    lf = _loop_faces(me)
    n = len(me.polygons)
    cnt = np.maximum(np.bincount(lf, minlength=n), 1)
    cu = np.bincount(lf, weights=uv[:, 0], minlength=n) / cnt
    cv = np.bincount(lf, weights=uv[:, 1], minlength=n) / cnt
    ft, _over = face_tiles(obj)
    bad = (np.floor(cu) != ft) | (cv < 0.0) | (cv > 1.0)
    out = {int(k): int(v) for k, v in zip(*np.unique(ft[bad], return_counts=True))}
    _place_cache[obj.name] = (now, key, out)
    return out


def adopt_legacy(obj):
    """The layout map was called uv_final before 2026-12-14: renamed to uv_tiles (data, the
    stamps and every edit stay). Also for a mesh received from an older work file, which
    loads no file - else a missing uv_tiles would be laid out again over the artist's
    work. True when it renamed."""
    me = obj.data if obj is not None and obj.type == 'MESH' else None
    if me is None or obj.library or me.library or obj.mode == 'EDIT':
        return False                # Edit Mode writes its own names back on leaving
    old = me.uv_layers.get(LEGACY_UV)
    if old is None or me.uv_layers.get(UV_FINAL) is not None:
        return False
    old.name = UV_FINAL
    print(f"[MultiCamProject] {obj.name}: {LEGACY_UV} renamed to {UV_FINAL}")
    return True


def make_uv_tiles(obj):
    """uv_tiles as a copy of uv_normal (else of the active UV map); the active map stays.
    Returns the layer."""
    from ..camera_project import core as cp
    me = obj.data
    uvs = me.uv_layers
    adopt_legacy(obj)
    layer = uvs.get(UV_FINAL)
    if layer is not None:
        return layer
    src = uvs.get(cp.UV_NORMAL) or uvs.active
    prev = uvs.active.name if uvs.active else ""
    if src is not None:
        uvs.active = src
    layer = uvs.new(name=UV_FINAL, do_init=src is not None)     # copies the active map
    if layer is None:
        raise RuntimeError("No room for uv_tiles (8 UV maps at most)")
    if uvs.get(prev):
        uvs.active = uvs[prev]
    return layer


def write_tile_attr(obj):
    """MCP_TILE (the face's tile, read by GN-Tiles) from the parts. Object Mode."""
    me = obj.data
    ft, over = face_tiles(obj)
    att = me.attributes.get(TILE_ATTR)
    if att is not None and (att.domain != 'FACE' or att.data_type != 'INT'):
        me.attributes.remove(att)
        att = None
    if att is None:
        att = me.attributes.new(TILE_ATTR, 'INT', 'FACE')
    else:
        old = np.empty(len(me.polygons), dtype=np.int32)
        att.data.foreach_get("value", old)
        if np.array_equal(old, ft):
            return ft, over
    att.data.foreach_set("value", ft.astype(np.int32))
    me.update()
    return ft, over


def _islands(me, uv, faces):
    """The island of every face in `faces` (-1: not in it), and how many: connected through
    edges that are no seam and that `uv` (per loop) does not cut. By the seams too, since
    islands laid side by side (Project Pin Border) share their border UVs."""
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    ls = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_start", ls)
    ls = ls.tolist()

    def corners(f, e):
        """{vertex: its UV} of face `f` at edge `e`."""
        out = {}
        for i, lp in enumerate(f.loops):
            if lp.vert in e.verts:
                out[lp.vert.index] = uv[ls[f.index] + i]
        return out

    def joined(f, g, e):
        a, b = corners(f, e), corners(g, e)
        return all(abs(a[v][0] - b[v][0]) < 1e-6 and abs(a[v][1] - b[v][1]) < 1e-6 for v in a)

    own = np.full(len(me.polygons), -1, dtype=np.int32)
    n = 0
    for start in np.nonzero(faces)[0].tolist():
        if own[start] != -1:
            continue
        own[start] = n
        stack = [bm.faces[start]]
        while stack:
            f = stack.pop()
            for e in f.edges:
                if e.seam or len(e.link_faces) != 2:
                    continue
                for g in e.link_faces:
                    if faces[g.index] and own[g.index] == -1 and joined(f, g, e):
                        own[g.index] = n
                        stack.append(g)
        n += 1
    bm.free()
    return own, n


def _pack(context, obj, faces, spread, rotate):
    """Blender's Pack Islands on a UV map of its own holding `spread`: the packed UVs."""
    from ..baking import common
    s = common.settings(context.scene)
    res = common.resolution(obj, context.scene)
    margin = 2.0 * common.margin_px(s, res) / res
    me = obj.data
    uvs = me.uv_layers
    tmp = uvs.new(name=UNWRAP_TMP, do_init=False)
    if tmp is None:
        raise RuntimeError("No room for a temporary UV map (8 at most)")
    try:
        tmp.uv.foreach_set("vector", spread.astype(np.float32).ravel())
        uvs.active = tmp
        me.vertices.foreach_set("select", np.zeros(len(me.vertices), dtype=bool))
        me.edges.foreach_set("select", np.zeros(len(me.edges), dtype=bool))
        me.polygons.foreach_set("select", faces)
        me.update()
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            bpy.ops.mesh.select_mode(type='FACE', use_extend=False, use_expand=False)
            bpy.ops.uv.select_all(action='SELECT')
            bpy.ops.uv.pack_islands(shape_method='CONCAVE', margin_method='FRACTION',
                                    margin=margin, rotate=rotate, rotate_method='CARDINAL')
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')
        out = np.empty(len(me.loops) * 2, dtype=np.float32)
        uvs[UNWRAP_TMP].uv.foreach_get("vector", out)
        return out.reshape(-1, 2).astype(np.float64)
    finally:
        if uvs.get(UNWRAP_TMP):
            uvs.remove(uvs[UNWRAP_TMP])


def _fit(context, obj, faces, uv_normal, lf, even=True):
    """The islands of `faces` exactly as uv_normal has them, packed to fill 0-1: each is only
    moved and turned by 90 degrees. even: each island first scaled to the same pixels per
    metre (its own uniform scale, the shape stays exact); else all by the same amount."""
    own, n = _islands(obj.data, uv_normal, faces)
    loops = np.nonzero(faces[lf])[0]
    isl = own[lf[loops]]
    src = uv_normal[loops].astype(np.float64)
    count = np.bincount(isl, minlength=n)

    def centre(p):
        return np.stack([np.bincount(isl, p[:, i], n) / count for i in (0, 1)], 1)

    c0 = centre(src)
    rel = src - c0[isl]
    if even and n > 1:
        from . import uv_check
        m = uv_check._Mesh(obj.data)
        full = uv_normal.astype(np.float64)
        auv = np.abs(m.face_area_uv(full))
        fsel = np.nonzero(faces)[0]
        f_isl = own[fsel]
        a3 = np.bincount(f_isl, m.area3[fsel], n)
        au = np.bincount(f_isl, auv[fsel], n)
        with np.errstate(divide="ignore", invalid="ignore"):
            dens = np.sqrt(au / a3)
        ok = np.isfinite(dens) & (dens > 0)
        if ok.any():
            o = np.argsort(dens[ok])
            cw = np.cumsum(a3[ok][o])
            target = dens[ok][o][min(np.searchsorted(cw, cw[-1] * 0.5), len(o) - 1)]
            s = np.where(ok, target / np.where(ok, dens, 1.0), 1.0)
            rel = rel * s[isl][:, None]
    # apart from each other, or Pack Islands would move neighbours as one
    cols = int(np.ceil(np.sqrt(n)))
    step = 2.2 * max(float(np.abs(rel).max()), 1e-6)
    cell = np.stack([np.arange(n) % cols, np.arange(n) // cols], 1) * step
    spread = np.zeros((len(obj.data.loops), 2))
    spread[loops] = rel + cell[isl]
    z = rel[:, 0] + 1j * rel[:, 1]
    power = np.bincount(isl, np.abs(z) ** 2, n)
    good = power > 1e-14
    best = None
    for rotate in (False, True):
        got = _pack(context, obj, faces, spread, rotate)[loops]
        if not np.isfinite(got).all():
            continue
        c1 = centre(got)
        w = got - c1[isl]
        # read back only each island's place, quarter turn and the one scale, and apply
        # them to uv_normal: the shape stays exact
        wz = (w[:, 0] + 1j * w[:, 1]) * np.conj(z)
        a = (np.bincount(isl, wz.real, n) + 1j * np.bincount(isl, wz.imag, n)) \
            / np.maximum(power, 1e-30)
        scale = float(np.median(np.abs(a[good]))) if good.any() else 1.0
        turn = 1j ** np.round(np.angle(a) / (np.pi / 2))
        turn[~good] = 1.0
        if best is None or scale > best[0] * 1.02:      # turned only where it gains
            p = z * turn[isl] * scale
            best = (scale, np.stack([p.real, p.imag], 1) + c1[isl])
    if best is None:
        raise RuntimeError("Pack Islands failed")
    out = np.zeros((len(obj.data.loops), 2))
    out[loops] = best[1]
    return out


def unwrap_tiles(context, obj, only=None, even=True):
    """Each tile's islands, in exactly their shape, packed to fill 0-1 on their tile in
    uv_tiles: the first time from uv_normal, after that from uv_tiles itself (the artists'
    shapes stay, only places change). even: every island at the tile's pixels per metre.
    `only`: one tile index. Object Mode. Returns a message."""
    if obj.mode != 'OBJECT':
        raise RuntimeError("Object Mode needed")
    t = tiles_of(obj)
    if not len(t.tiles):
        raise RuntimeError("No tiles")
    sync_parts(obj)
    me = obj.data
    if me.uv_layers.get("uv_normal") is None:
        raise RuntimeError("No uv_normal to take the islands from")
    adopt_legacy(obj)
    existed = me.uv_layers.get(UV_FINAL) is not None
    make_uv_tiles(obj)
    ft, over = write_tile_attr(obj)
    uvs = me.uv_layers
    prev_active = uvs.active.name if uvs.active else ""
    prev_render = next((u.name for u in uvs if u.active_render), "")
    lf = _loop_faces(me)
    saved = {}
    for coll in ("vertices", "edges", "polygons"):
        for flag in ("hide", "select"):     # hidden faces are packed too
            a = np.empty(len(getattr(me, coll)), dtype=bool)
            getattr(me, coll).foreach_get(flag, a)
            saved[coll, flag] = a
    ts = context.scene.tool_settings
    select_mode = tuple(ts.mesh_select_mode)
    done = []
    try:
        uv = _final_uv(me)
        source = uv.copy() if existed else _layer_uv(me, "uv_normal")
        for coll in ("vertices", "edges", "polygons"):
            getattr(me, coll).foreach_set("hide", np.zeros(len(getattr(me, coll)), dtype=bool))
        from ..baking.engine import selection
        with selection(context, obj, [obj]):
            with context.temp_override(active_object=obj, object=obj, selected_objects=[obj],
                                       selected_editable_objects=[obj]):
                for k in range(len(t.tiles)):
                    if only is not None and k != only:
                        continue
                    faces = ft == k
                    if not faces.any():
                        continue
                    loops = faces[lf]
                    uv[loops] = _fit(context, obj, faces, source, lf, even)[loops]
                    uv[loops, 0] += k
                    done.append(t.tiles[k].name)
        uvs[UV_FINAL].uv.foreach_set("vector", uv.ravel())
    finally:
        for (coll, flag), a in saved.items():
            if len(getattr(me, coll)) == len(a):
                getattr(me, coll).foreach_set(flag, a)
        ts.mesh_select_mode = select_mode
        me.update()
        if uvs.get(prev_active):
            uvs.active = uvs[prev_active]
        if uvs.get(prev_render):
            uvs[prev_render].active_render = True
    _drop_batches()
    _place_cache.pop(obj.name, None)
    t.note = f"{over} faces in two parts - Select Overlaps, fix before baking" if over else ""
    msg = "uv_tiles: uv_normal fitted on " + (", ".join(done) if done else "nothing")
    if over:
        msg += f"; {over} faces in two parts (first part wins)"
    return msg


def shift_tiles(obj, old_index):
    """Tiles reordered: move each tile's uv_tiles by its index change (the layout stays).
    `old_index`: {uid: index before}."""
    me = obj.data
    uv = _final_uv(me)
    if uv is None or obj.mode != 'OBJECT':
        return
    ft, _over = face_tiles(obj)
    lt = ft[_loop_faces(me)]
    for k, x in enumerate(tiles_of(obj).tiles):
        d = k - old_index.get(x.uid, k)
        if d:
            uv[lt == k, 0] += d
    me.uv_layers[UV_FINAL].uv.foreach_set("vector", uv.ravel())
    me.update()


# ---------------------------------------------------------------- one tile under its image

# The Image Editor draws an image on 0-1 only. Showing tile k's ALB_ / NOR_ in Edit Mode moves
# ALL of uv_tiles by -k so that tile sits on its image; leaving Edit Mode moves it back.
# Bakes, stamps and checks only ever see the normal layout. How far it is moved is read
# from the data (MCP_TILE against the face's u), never trusted from memory, so an undo in
# Edit Mode cannot make it move twice.
_view = {}          # obj name -> (tile shown on 0-1, mode it was shown in): the overlay


def _shift_from(ft, cu):
    """How many tiles uv_tiles is moved left: the median of (tile - floor(u)) over faces."""
    if len(ft) == 0:
        return 0
    return int(np.round(np.median(ft - np.floor(cu))))


def view_tile(obj, k):
    """Edit Mode: move all of uv_tiles so tile k sits on 0-1. Returns the move (tiles) or
    None when uv_tiles / MCP_TILE is missing."""
    me = obj.data
    bm = bmesh.from_edit_mesh(me)
    uvl = bm.loops.layers.uv.get(UV_FINAL)
    tl = bm.faces.layers.int.get(TILE_ATTR)
    if uvl is None or tl is None:
        return None
    bm.faces.ensure_lookup_table()
    n = len(bm.faces)
    step = max(1, n // 4000)            # a sample tells the current move
    ft, cu = [], []
    for i in range(0, n, step):
        f = bm.faces[i]
        ls = f.loops
        ft.append(f[tl])
        cu.append(sum(l[uvl].uv.x for l in ls) / max(len(ls), 1))
    s0 = _shift_from(np.array(ft, np.float64), np.array(cu, np.float64))
    d = k - s0
    if d:
        keep = s0 == 0 and obj.name not in _exact
        exact = []
        for f in bm.faces:
            for l in f.loops:
                if keep:            # the layout as it is, before any move: settle puts it
                    exact.append(tuple(l[uvl].uv))      # back exactly (no float noise)
                l[uvl].uv.x -= d
        if keep:
            _exact[obj.name] = np.array(exact, np.float32)
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
    return d


def _current(me):
    """(move in tiles, uv_tiles as (n, 2)) from the mesh data; move 0 unless nearly every
    face is off by the same whole tile (faces moved by hand onto another square stay put)."""
    att = me.attributes.get(TILE_ATTR)
    if att is None or me.uv_layers.get(UV_FINAL) is None \
            or len(att.data) != len(me.polygons) or not len(me.polygons):
        return 0, None
    uv = _final_uv(me)
    lf = _loop_faces(me)
    n = len(me.polygons)
    cnt = np.maximum(np.bincount(lf, minlength=n), 1)
    cu = np.bincount(lf, weights=uv[:, 0], minlength=n) / cnt
    ft = np.empty(n, dtype=np.int32)
    att.data.foreach_get("value", ft)
    s = _shift_from(ft, cu)
    if s and np.mean((ft - np.floor(cu)) == s) >= 0.9:
        return s, uv
    return 0, uv


def current_shift(obj):
    """How many tiles uv_tiles is moved left by a shown tile (mesh data: in Edit Mode call
    obj.update_from_editmode() first). 0 = the normal layout."""
    return _current(obj.data)[0]


_exact = {}         # obj name -> uv_tiles before a tile was shown (Edit Mode loop order)


def settle(obj):
    """Object Mode: uv_tiles back to its normal layout if a shown tile left it moved.
    Every loop not edited meanwhile gets its exact old value: -1 then +1 in float32 is not
    always the same number, and the tile's bake stamp hashes the bytes (viewing a tile made
    its ALB_ / NOR_ outdated). Returns the move undone (0 = nothing to do)."""
    me = obj.data
    s, uv = _current(me)
    before = _exact.pop(obj.name, None)
    fixed = False
    if uv is not None and before is not None and len(before) == len(uv):
        back = uv.copy()
        back[:, 0] += s
        close = np.abs(back - before).max(axis=1) < 1e-4
        back[close] = before[close]
        fixed = not np.array_equal(back, uv)
        uv = back
    elif s:
        uv[:, 0] += s
        fixed = True
    if fixed:
        layer = me.uv_layers[UV_FINAL]
        layer.uv.foreach_set("vector", uv.ravel())
        me.update()
        _place_cache.pop(obj.name, None)
        _drop_batches(obj.name)
        print(f"[MultiCamProject] {obj.name}: uv_tiles moved back {s} tile(s)")
    return s


def _view_shift(obj):
    """The tile the overlay puts on 0-1 (0 = the normal layout)."""
    hit = _view.get(obj.name)
    return hit[0] if hit and hit[1] == obj.mode else 0


class MULTICAMPROJECT_OT_TileTexShow(bpy.types.Operator):
    """Show this tile's texture in the Image / UV Editor and move all of uv_tiles so this
    tile sits on the image (0-1), in Edit Mode to change it by hand. Leaving Edit Mode
    puts the tiles back in place"""
    bl_idname = "multicamproject.tile_tex_show"
    bl_label = "Show Tile Texture"
    bl_options = {'INTERNAL'}

    object_name: StringProperty()
    tile: IntProperty()
    image_name: StringProperty()

    def execute(self, context):
        r = bpy.ops.multicamproject.show_image(image_name=self.image_name)
        if 'FINISHED' not in r:
            return {'CANCELLED'}
        obj = bpy.data.objects.get(self.object_name)
        if obj is None or not is_on(obj):
            return {'FINISHED'}
        if obj.mode not in {'OBJECT', 'EDIT'}:
            return {'FINISHED'}         # painting etc.: just the image
        if obj.data.uv_layers.get(UV_FINAL) is None:
            return {'FINISHED'}
        if obj.mode == 'OBJECT':
            # the UVs themselves move (to edit them by hand): that is Edit Mode, which
            # puts them back when you leave it
            if obj.multicamproject_bake.locked:
                return {'FINISHED'}
            vl = context.view_layer
            if vl.objects.get(obj.name) is None:
                return {'FINISHED'}
            vl.objects.active = obj
            obj.select_set(True)
            try:
                bpy.ops.object.mode_set(mode='EDIT')
            except RuntimeError as e:
                self.report({'WARNING'}, f"Edit Mode not possible: {e}")
                return {'FINISHED'}
        obj.data.uv_layers.active = obj.data.uv_layers[UV_FINAL]
        d = view_tile(obj, self.tile)
        if d is None:
            self.report({'WARNING'}, "uv_tiles or MCP_TILE missing - leave Edit Mode "
                                     "once, then click again")
            return {'FINISHED'}
        _view[obj.name] = (self.tile, 'EDIT')
        _drop_batches(obj.name)
        _redraw()
        return {'FINISHED'}


# ---------------------------------------------------------------- MCP_TILE follows the parts

_pending = set()
_timer = {"on": False}


def schedule(obj):
    _pending.add(obj.name)
    _drop_batches(obj.name)
    _place_cache.pop(obj.name, None)
    if not _timer["on"]:
        _timer["on"] = True
        bpy.app.timers.register(_run, first_interval=0.3)


def _window():
    wm = bpy.context.window_manager
    return wm.windows[0] if wm and wm.windows else None


def _run():
    """Switched on: uv_tiles made from uv_normal once, then the map you work on. Always:
    MCP_TILE written. uv_tiles is never redone by itself - that is the Arrange
    UV button, so your hand edits stay."""
    from ..baking import jobs
    if jobs.busy():
        return 2.0
    win = _window()
    left = set()
    for name in list(_pending):
        obj = bpy.data.objects.get(name)
        if obj is None or not is_on(obj):
            continue
        try:
            sync_parts(obj)             # in Edit Mode too: the Tile dropdowns
            if obj.mode != 'OBJECT':
                left.add(name)          # the rest when it leaves Edit Mode
                continue
            adopt_legacy(obj)
            if obj.data.uv_layers.get(UV_FINAL) is None:
                if obj.multicamproject_bake.locked:
                    tiles_of(obj).note = "Locked Finish - uv_tiles not made"
                    continue
                if win is not None:
                    with bpy.context.temp_override(window=win):
                        msg = unwrap_tiles(bpy.context, obj)
                else:
                    msg = unwrap_tiles(bpy.context, obj)
                obj.data.uv_layers.active = obj.data.uv_layers[UV_FINAL]
                print(f"[MultiCamProject] {obj.name}: {msg}")
            else:
                write_tile_attr(obj)
        except Exception as e:          # noqa: BLE001 - shown in the panel, never raised
            tiles_of(obj).note = f"uv_tiles not made: {e}"
            print(f"[MultiCamProject] {obj.name}: uv_tiles not made: {e}")
    _pending.clear()
    _pending.update(left)
    _redraw()
    if left:
        return 1.0
    _timer["on"] = False
    return None


@bpy.app.handlers.persistent
def _on_depsgraph(scene, depsgraph):
    """Leaving Edit Mode (parts re-assigned, uv_tiles edited): MCP_TILE again, overlays
    redrawn."""
    for u in depsgraph.updates:
        if not u.is_updated_geometry:
            continue
        obj = u.id.original if isinstance(u.id, bpy.types.Object) else None
        if obj is None or not is_on(obj) or obj.mode != 'OBJECT':
            continue
        if _view.get(obj.name, (0, ''))[1] == 'EDIT':
            _view.pop(obj.name, None)
        try:
            if adopt_legacy(obj):       # an older work file's mesh (Receive) / left Edit Mode
                settle(obj)
                schedule(obj)
                continue
            if settle(obj):             # a tile was shown in Edit Mode: normal layout back
                continue                # (its own update comes round again)
        except Exception:       # noqa: BLE001 - mesh mid-change
            pass
        if obj.name in _pending:
            continue
        _drop_batches(obj.name)
        _place_cache.pop(obj.name, None)
        try:
            att = obj.data.attributes.get(TILE_ATTR)
            if att is None or len(att.data) != len(obj.data.polygons):
                schedule(obj)
                continue
            ft, _o = face_tiles(obj)
            old = np.empty(len(ft), dtype=np.int32)
            att.data.foreach_get("value", old)
            if not np.array_equal(old, ft):
                schedule(obj)
        except Exception:       # noqa: BLE001 - mesh mid-change
            pass


# ---------------------------------------------------------------- operators

class MULTICAMPROJECT_OT_TileAdd(bpy.types.Operator):
    """Add a texture tile (one more ALB_ / NOR_ for this object)"""
    bl_idname = "multicamproject.tile_add"
    bl_label = "Add Tile"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = context.object
        t = tiles_of(obj)
        _new_tile(t, "Tile")
        t.active = len(t.tiles) - 1
        schedule(obj)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_TileRemove(bpy.types.Operator):
    """Remove this tile; its parts move to the first tile"""
    bl_idname = "multicamproject.tile_remove"
    bl_label = "Remove Tile"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty()

    def execute(self, context):
        obj = context.object
        t = tiles_of(obj)
        if len(t.tiles) < 2 or not 0 <= self.index < len(t.tiles):
            self.report({'WARNING'}, "An object keeps at least one tile")
            return {'CANCELLED'}
        gone = t.tiles[self.index].uid
        t.tiles.remove(self.index)
        first = str(t.tiles[0].uid)
        for prt in t.parts:
            try:
                if int(prt.tile) == gone:
                    prt.tile = first
            except (TypeError, ValueError):
                prt.tile = first
        t.active = min(t.active, len(t.tiles) - 1)
        schedule(obj)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_TileMove(bpy.types.Operator):
    """Move this tile left / right in uv_tiles (the first tile keeps the object's names)"""
    bl_idname = "multicamproject.tile_move"
    bl_label = "Move Tile"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty()
    step: IntProperty(default=-1)

    def execute(self, context):
        obj = context.object
        t = tiles_of(obj)
        new = self.index + self.step
        if not (0 <= self.index < len(t.tiles) and 0 <= new < len(t.tiles)):
            return {'CANCELLED'}
        old = {x.uid: i for i, x in enumerate(t.tiles)}
        t.tiles.move(self.index, new)
        shift_tiles(obj, old)           # each tile's islands go along, layout kept
        schedule(obj)
        return {'FINISHED'}

    @classmethod
    def poll(cls, context):
        return is_on(context.object) and context.mode == 'OBJECT'


class MULTICAMPROJECT_OT_TileRebuild(bpy.types.Operator):
    """Auto Layout: pack every island of uv_tiles again onto the tile its split part is on.
    The islands keep their shape exactly (your hand edits stay); their places change. Even
    Density first scales each island to the tile's pixels per metre"""
    bl_idname = "multicamproject.tile_rebuild"
    bl_label = "Auto Layout"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1, options={'SKIP_SAVE'})      # -1 = every tile
    even: BoolProperty(name="Even Density", default=True,
                       description="Scale each island to the tile's pixels per metre first")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(
            self, title="Auto Layout", confirm_text="Auto Layout", width=380)

    def draw(self, context):
        col = self.layout.column()
        col.label(text=("Every island of this tile" if self.index >= 0 else
                        "Every island of every tile") + " gets a new place.", icon='UV')
        col.label(text="Shapes stay exactly as they are; places change.")
        col.prop(self, "even")

    @classmethod
    def poll(cls, context):
        return is_on(context.object) and context.mode in {'OBJECT', 'EDIT_MESH'}

    @classmethod
    def description(cls, context, props):
        if props.index >= 0:
            return ("Auto Layout this tile: its islands packed again onto the tile, shapes "
                    "kept exactly, places changed")
        return cls.__doc__

    def execute(self, context):
        obj = context.object
        edit = obj.mode == 'EDIT'
        if edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        _view.pop(obj.name, None)
        settle(obj)                     # a shown tile: the normal layout first
        try:
            self.report({'INFO'}, unwrap_tiles(context, obj,
                                               None if self.index < 0 else self.index,
                                               self.even))
        except RuntimeError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        finally:
            if edit:
                bpy.ops.object.mode_set(mode='EDIT')
        _redraw()
        return {'FINISHED'}


_KIND_ITEMS = (('ALB', "ALB_", ""), ('NOR', "NOR_", ""))


def _tile_image(obj, k, kind):
    t = tiles_of(obj)
    if obj is None or t is None or not 0 <= k < len(t.tiles):
        return None
    x = t.tiles[k]
    return x.alb_image if kind == 'ALB' else x.nor_image


def draw_tile_switch(layout, obj, kind):
    """04 / 05 bar of a tiled object: [ALB_Bake v] for every tile, and while 02.Overrides
    lacks a tile's file (its textures made) [export] that writes them there and picks
    Load."""
    t = tiles_of(obj)
    row = layout.row(align=True)
    row.enabled = not obj.multicamproject_bake.locked
    row.prop(t, "alb_pick" if kind == 'ALB' else "nor_pick", text="")
    from ... import steps
    if not loads_available(obj, kind) and steps.tiles_made(obj, kind):
        op = row.operator("multicamproject.tile_tex_export_load", text="", icon='EXPORT')
        op.object_name, op.kind = obj.name, kind
    return row


class MULTICAMPROJECT_OT_TileTexExportLoad(bpy.types.Operator):
    """Write every tile's texture as you see it into 02.Overrides, then pick Load for them
    all - Load is only offered once every tile has its file there"""
    bl_idname = "multicamproject.tile_tex_export_load"
    bl_label = "Export Tiles to 02.Overrides + Load"
    bl_options = {'REGISTER'}

    object_name: StringProperty(options={'SKIP_SAVE'})
    kind: EnumProperty(items=_KIND_ITEMS, options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, props):
        n = "ALB_" if props.kind == 'ALB' else "NOR_"
        return (f"Load needs every tile's {n} in 02.Overrides: write them there as you see "
                f"them, then Load them all")

    def execute(self, context):
        obj = bpy.data.objects.get(self.object_name)
        if obj is None or not is_on(obj):
            return {'CANCELLED'}
        if obj.multicamproject_bake.locked:
            self.report({'WARNING'}, f"{obj.name} is Locked - Unlock first")
            return {'CANCELLED'}
        done, missing = [], []
        for k, x in enumerate(tiles_of(obj).tiles):
            if _tile_image(obj, k, self.kind) is None:
                missing.append(x.name)
                continue
            r = bpy.ops.multicamproject.tile_tex_export(object_name=obj.name, tile=k,
                                                        kind=self.kind)
            if 'FINISHED' not in r:
                self.report({'ERROR'}, f"Tile {x.name}: export failed - nothing loaded")
                return {'CANCELLED'}
            done.append(x.name)
        n = "ALB_" if self.kind == 'ALB' else "NOR_"
        if missing:
            self.report({'WARNING'}, f"{n} of {', '.join(missing)} not made yet (bake first) - "
                                     f"exported {', '.join(done) or 'none'}, still on Bake")
            return {'FINISHED'}
        set_all_modes(obj, self.kind, 'LOAD')
        self.report({'INFO'}, f"{n} of {', '.join(done)} in 02.Overrides, now Load")
        _redraw()
        return {'FINISHED'}


_TARGET_ITEMS = (('OVERRIDE', "Override", "Into 02.Overrides as the tile's override"),
                 ('ASK', "Ask", "ALB_: a menu with the choices"),
                 ('BAO', "Overwrite BAo_", "Over the tile's BAo_ (and its part of the BAo_)"),
                 ('CANCEL', "Cancel", "Nothing happens"))


def _tile_bao_path(scene, obj, k):
    """Tile k's BAo_ file - BAo_<obj>_<tile>.png in the bake folder when it has none yet."""
    from ..baking import common, tiles_bake
    x = tiles_of(obj).tiles[k]
    return (common.image_file(x.ba_image) if x.ba_image is not None else "") or \
        common.texture_path(scene, tiles_bake.names(obj, k)[0])


def _bao_patch_material(img):
    """A temporary material: `img` through the tile's TILE_UV, as Emission."""
    from ..baking import tiles_bake
    mat = bpy.data.materials.new("MCP_TILE_BAO_TMP")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    uv = nt.nodes.new("ShaderNodeUVMap")
    uv.uv_map = tiles_bake.TILE_UV
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.extension = 'EXTEND'
    em = nt.nodes.new("ShaderNodeEmission")
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(uv.outputs["UV"], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Color"], em.inputs["Color"])
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    return mat


def patch_bao(context, obj, k, tile_img):
    """Tile k's faces in the object's BAo_ (uv_normal, the one MCP_ shows - its inpainted
    copy when that is on) take `tile_img` (the tile's new BAo_): EEVEE renders the tile's
    faces flat on uv_normal reading tile_img through the tile's UV, pasted over the old
    pixels where they cover. Returns the file written, '' when the object has no BAo_."""
    import numpy as np
    from ..baking import common, engine, handmade, tiles_bake
    from ..baking.normal import pngio
    from ..tex_override.operators import MULTICAMPROJECT_OT_TexExportOverride as Exp
    bao = common.bao_source(obj)
    dst = common.image_file(bao) if bao is not None else ""
    if not dst or not os.path.isfile(dst):
        return ""
    w, h = bao.size
    if not w or w != h:
        raise RuntimeError(f"{bao.name} is not square ({w}x{h})")
    mat = _bao_patch_material(tile_img)
    inner = tiles_bake._tile_prepare(obj, k)

    def prepare(me):
        if me is None:
            return inner(None)
        inner(me)
        if len(me.materials):
            for i in range(len(me.materials)):
                me.materials[i] = mat
        else:
            me.materials.append(mat)
    try:
        px = engine.uv_render(context, obj, w, emit=False, prepare=prepare,
                              flat_uv=common.UV_NORMAL)
    finally:
        bpy.data.materials.remove(mat)
    a = px[..., 3:4].copy()
    new = np.ascontiguousarray(px[..., :3])
    del px
    engine.to_srgb(new)
    old = np.empty(w * h * bao.channels, np.float32)
    bao.pixels.foreach_get(old)
    old = old.reshape(h, w, bao.channels)[..., :3]
    if bao.is_float and bao.colorspace_settings.name == 'sRGB':
        old = np.ascontiguousarray(old)
        engine.to_srgb(old)
    rgb = np.ascontiguousarray(old * (1.0 - a) + new * a, dtype=np.float32)
    del old, new, a
    tmp = dst + ".tmp.png"
    when = os.path.getmtime(dst)
    try:
        pngio.write_rgb8(tmp, rgb)
        del rgb
        Exp._replace(tmp, dst)
        # an inpainted BAo_'s time is in every tile's ALB_ stamp: only tile k changed (its
        # ALB_ is outdated by its own stamp), the other tiles stay current
        os.utime(dst, (when, when))
    finally:
        if os.path.isfile(tmp):
            os.remove(tmp)
    handmade._reload_file(dst)
    return dst


class MULTICAMPROJECT_OT_TileTexExport(bpy.types.Operator):
    """Write this tile texture as you see it into 02.Overrides (<name>.png) - pick Load to
    use it from there. An older file there goes to the Recycle Bin. ALB_: a menu also
    offers to overwrite the tile's BAo_ with it"""
    bl_idname = "multicamproject.tile_tex_export"
    bl_label = "Tile Texture to 02.Overrides"
    bl_options = {'REGISTER'}

    object_name: StringProperty(options={'SKIP_SAVE'})
    tile: IntProperty(options={'SKIP_SAVE'})
    kind: EnumProperty(items=_KIND_ITEMS, options={'SKIP_SAVE'})
    target: EnumProperty(items=_TARGET_ITEMS, default='OVERRIDE', options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, props):
        if props.target == 'CANCEL':
            return "Nothing happens"
        if props.target == 'BAO':
            return ("Replace the tile's BAo_ with this ALB_ as you see it, and paste it into "
                    "the object's BAo_ (uv_normal) on the tile's faces - old files to the "
                    "Recycle Bin. The tile's ALB_ / NOR_ are outdated then")
        if props.target == 'ASK' and props.kind == 'ALB':
            return "Overwrite the tile's BAo_ with this ALB_, or write it into 02.Overrides (a menu asks)"
        return cls.__doc__

    def invoke(self, context, event):
        if self.target == 'CANCEL':
            return {'CANCELLED'}
        if self.target != 'ASK' or self.kind != 'ALB':
            if self.target == 'ASK':
                self.target = 'OVERRIDE'
            return self.execute(context)
        return self._ask(context)

    def _ask(self, context):
        """[Overwrite BAo_<obj>_<tile>.png] [Override / Export ALB_... (02.Overrides)] [Cancel]."""
        from ..baking import cache, tiles_bake
        obj = bpy.data.objects.get(self.object_name)
        if obj is None or _tile_image(obj, self.tile, 'ALB') is None:
            self.report({'WARNING'}, "This tile has no texture yet")
            return {'CANCELLED'}
        scene, name, k = context.scene, obj.name, self.tile
        bao = _tile_bao_path(scene, obj, k)
        ovr = tiles_bake.override_path(scene, obj, k, 'ALB')
        locked = "Locked - Unlock first" if obj.multicamproject_bake.locked else ""
        choices = [('BAO', f"{'Overwrite' if cache.isfile(bao) else 'Write'} "
                           f"{os.path.basename(bao)}", 'IMAGE_DATA', locked),
                   ('OVERRIDE', f"{'Override' if ovr and cache.isfile(ovr) else 'Export'} "
                                f"{os.path.basename(ovr) or 'ALB_'} (02.Overrides)", 'EXPORT',
                    "" if ovr else "No Overrides folder set (Project Setup)")]
        idname = self.bl_idname
        title = tiles_bake.names(obj, k)[1]

        def draw(menu, _context):
            col = menu.layout.column()
            for target, text, icon, why in choices:
                r = col.row()
                r.enabled = not why
                op = r.operator(idname, text=text + (f"  ({why})" if why else ""), icon=icon)
                op.object_name, op.tile, op.kind, op.target = name, k, 'ALB', target
            r = col.row()
            r.active = False
            r.label(text="Writes the texture as Blender shows it now", icon='INFO')
            col.separator()
            op = col.operator(idname, text="Cancel", icon='CANCEL')
            op.object_name, op.tile, op.kind, op.target = name, k, 'ALB', 'CANCEL'

        context.window_manager.popup_menu(draw, title=f"{title}: where to?", icon='QUESTION')
        return {'CANCELLED'}

    def _to_bao(self, context, obj, img):
        """The tile's ALB_ (as shown) over its BAo_k, stamped current (not baked again); the
        object's BAo_ patched on the tile's faces; the tile's ALB_ outdated."""
        from ..baking import cache, common, engine, handmade, tiles_bake
        from ..tex_override.operators import MULTICAMPROJECT_OT_TexExportOverride as Exp
        from ..tex_override.operators import write_shown
        scene, k = context.scene, self.tile
        if obj.multicamproject_bake.locked:
            self.report({'WARNING'}, f"{obj.name} is Locked - Unlock first")
            return {'CANCELLED'}
        x = tiles_of(obj).tiles[k]
        dst = os.path.normpath(_tile_bao_path(scene, obj, k))
        tmp = None
        try:
            engine._check_length(dst)
            tmp = write_shown(img, dst)
            Exp._replace(tmp, dst)
        except (OSError, RuntimeError) as e:
            self.report({'ERROR'}, f"{os.path.basename(dst)}: {e}")
            return {'CANCELLED'}
        finally:
            if tmp and os.path.isfile(tmp):
                os.remove(tmp)
        ba_name = tiles_bake.names(obj, k)[0]
        ba = x.ba_image or bpy.data.images.get(ba_name)
        if ba is None:
            ba = bpy.data.images.load(dst, check_existing=False)
            ba.name = ba_name
        ba.colorspace_settings.name = 'sRGB'
        engine.link_file(ba, dst)
        handmade._reload_file(dst)
        try:
            from ..baking import owned
            owned.add(scene, [dst])
        except ImportError:
            pass
        x.ba_image = ba
        x.ba_stamp = tiles_bake.ba_stamp(obj, k, scene)     # current: not baked over it
        x.alb_stamp = ""                                    # ALB_ (then NOR_) outdated
        patched = ""
        try:
            patched = patch_bao(context, obj, k, ba)
        except Exception as e:      # the tile's BAo_ is written already: say what is missing
            self.report({'WARNING'}, f"{os.path.basename(dst)} written, but the object's BAo_ "
                                     f"was not patched: {e}")
            cache.clear()
            _redraw()
            return {'FINISHED'}
        cache.clear()
        extra = f" + {os.path.basename(patched)} on its faces" if patched else ""
        self.report({'INFO'}, f"{os.path.basename(dst)}{extra} written - bake the tile again")
        _redraw()
        return {'FINISHED'}

    def execute(self, context):
        from ..baking import cache, common, handmade, tiles_bake
        from ..tex_override.operators import MULTICAMPROJECT_OT_TexExportOverride as Exp
        from ..tex_override.operators import write_shown
        if self.target == 'CANCEL':
            return {'CANCELLED'}
        obj = bpy.data.objects.get(self.object_name)
        img = _tile_image(obj, self.tile, self.kind)
        if img is None:
            self.report({'WARNING'}, "This tile has no texture yet")
            return {'CANCELLED'}
        if self.target == 'BAO':
            if self.kind != 'ALB':
                self.report({'WARNING'}, "Only ALB_ can overwrite BAo_")
                return {'CANCELLED'}
            return self._to_bao(context, obj, img)
        dst = tiles_bake.override_path(context.scene, obj, self.tile, self.kind)
        if not dst:
            self.report({'WARNING'}, "No Overrides folder set (Project Setup)")
            return {'CANCELLED'}
        dst = os.path.normpath(dst)
        tmp = None
        try:
            tmp = write_shown(img, dst)
            if os.path.isfile(dst) and \
                    os.path.normcase(common.image_file(img)) == os.path.normcase(dst):
                from ..baking import alb_history     # the file itself: Undo takes it back
                alb_history.push(obj, dst, context.scene)
            Exp._replace(tmp, dst)
        except (OSError, RuntimeError) as e:
            self.report({'ERROR'}, f"{os.path.basename(dst)}: {e}")
            return {'CANCELLED'}
        finally:
            if tmp and os.path.isfile(tmp):
                os.remove(tmp)
        handmade._reload_file(dst)
        cache.clear()
        self.report({'INFO'}, f"{os.path.basename(dst)} written to 02.Overrides")
        _redraw()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_TileTexRefresh(bpy.types.Operator):
    """Read this tile texture from its file again (edited outside Blender)"""
    bl_idname = "multicamproject.tile_tex_refresh"
    bl_label = "Reload Tile Texture"
    bl_options = {'REGISTER'}

    object_name: StringProperty(options={'SKIP_SAVE'})
    tile: IntProperty(options={'SKIP_SAVE'})
    kind: EnumProperty(items=_KIND_ITEMS, options={'SKIP_SAVE'})

    def execute(self, context):
        from ..baking import cache
        obj = bpy.data.objects.get(self.object_name)
        img = _tile_image(obj, self.tile, self.kind)
        if img is None:
            return {'CANCELLED'}
        img.reload()
        cache.clear()
        _bake_cache.pop(obj.name, None)
        _redraw()
        return {'FINISHED'}


# ---------------------------------------------------------------- panel

def _draw_tex_row(col, context, obj, k, x, kind):
    """The standard texture row (baking/texrow.py): [ALB_ Bed · state] [inpaint][undo]
    [Bake v] [file] [export] [folder] [refresh]. The name shows the image in the UV Editor
    with the tile's UVs on it."""
    from ... import module_manager
    from ..baking import alb_history, texrow, tiles_bake
    scene = context.scene
    img = x.alb_image if kind == 'ALB' else x.nor_image
    # memo: the bake stamp hashes the tile's faces + the projection inputs (~11 ms a tile)
    from ... import steps
    st = (steps.memo(("kind_state", obj.name, k, kind, scene.name),
                     lambda: tiles_bake.kind_state(obj, k, scene, kind))
          if obj.mode == 'OBJECT' else '')
    text = f"{'ALB_' if kind == 'ALB' else 'NOR_'} {x.name}"
    if st and st != 'ok':
        text += "  ·  " + {'outdated': "outdated", 'missing': "not baked"}[st]
    locked = obj.multicamproject_bake.locked

    def show(left, label, kw):
        op = left.operator("multicamproject.tile_tex_show", text=label, emboss=False, **kw)
        op.object_name, op.tile, op.image_name = obj.name, k, img.name

    def edit(sub):
        if kind != 'ALB' or img is None or not module_manager.is_loaded("image_editor"):
            return 0
        sub.enabled = not locked
        op = sub.operator("multicamproject.inpaint_load", text="", icon='ANCHOR_CENTER')
        op.kind, op.owner, op.direct, op.tile = 'ALB', obj.name, True, k
        u = sub.row(align=True)
        u.enabled = bool(alb_history.count(obj))
        u.operator("multicamproject.alb_undo", text="", icon='LOOP_BACK').object_name = obj.name
        return 2

    def switch(sw):
        sw.enabled = not locked
        sw.prop(x, "alb_pick" if kind == 'ALB' else "nor_pick", text="")

    def export(row):
        op = row.operator("multicamproject.tile_tex_export", text="", icon='EXPORT')
        op.object_name, op.tile, op.kind, op.target = obj.name, k, kind, 'ASK'

    def refresh(row):
        op = row.operator("multicamproject.tile_tex_refresh", text="", icon='FILE_REFRESH')
        op.object_name, op.tile, op.kind = obj.name, k, kind

    texrow.draw(col, text=text, img=img, icon='IMAGE_RGB' if kind == 'ALB' else 'NORMALS_FACE',
                show=show, edit=edit, switch=switch, export=export, refresh=refresh,
                alert=st == 'outdated')
    if tiles_bake.is_load(x, kind) and not tiles_bake.override_available(scene, obj, k, kind):
        r = col.row()
        r.alert = True
        r.label(text="Override not found - the next bake goes back to Bake", icon='ERROR')


def draw_tile_textures(layout, context, obj):
    """Every tile's ALB_ / NOR_ rows (like 07's), folded."""
    t = tiles_of(obj)
    header, body = layout.panel(f"multicamproject_tile_tex_{obj.name}", default_closed=False)
    header.label(text="Tile Textures (uv_tiles)", icon='TEXTURE')
    if body is None:
        return
    counts = _tile_counts(obj)
    col = body.column(align=True)
    for k, x in enumerate(t.tiles):
        if obj.mode == 'OBJECT' and counts and k not in counts:
            continue                    # an empty tile bakes nothing
        _draw_tex_row(col, context, obj, k, x, 'ALB')
        _draw_tex_row(col, context, obj, k, x, 'NOR')
        col.separator(factor=0.4)

def draw_part_tile(row, obj, name):
    """The Tile dropdown in a Split Parts row (Tiles mode)."""
    t = tiles_of(obj)
    p = next((x for x in t.parts if x.name == name), None)
    if p is not None:
        row.prop(p, "tile", text="")
    else:
        row.label(text="(new)")
        if obj.name not in _pending:
            schedule(obj)               # its dropdown, in a moment (a draw cannot write)


def draw_tiles(layout, context, obj):
    t = tiles_of(obj)
    if t is None:
        return
    box = layout.box()
    head = box.row(align=True)
    head.prop(t, "enabled", icon='UV')
    if not t.enabled:
        box.label(text="One texture for the whole object", icon='INFO')
        return
    head.prop(t, "show_overlay", text="", icon='OVERLAY')
    uvs = obj.data.uv_layers
    if uvs.get(UV_FINAL) is not None and uvs.active is not None \
            and uvs.active.name != UV_FINAL:
        # the guard: uv_normal is the paint UV - edits there move the painting
        warn = box.row(align=True)
        warn.label(text=f"{uvs.active.name} is active: that is the paint UV - your layout "
                        "is uv_tiles", icon='ERROR')
        warn.operator("multicamproject.uv_edit_tiles", text="Edit uv_tiles", icon='UV')
    from ..baking import common
    res = common.resolution(obj, context.scene)
    counts = _tile_counts(obj)
    baked = _bake_states(obj, context.scene)
    off = misplaced(obj)
    col = box.column(align=True)
    for i, x in enumerate(t.tiles):
        row = col.row(align=True)
        sw = row.row(align=True)
        sw.ui_units_x = 1.2
        sw.prop(x, "color", text="")
        row.prop(x, "name", text="")
        n = counts.get(i)
        info = row.row(align=True)
        info.ui_units_x = 6
        if obj.mode != 'OBJECT':
            text = ""
        elif n is None:
            text = "empty - no bake"
        else:
            text = f"{n} faces"
        info.label(text=text + (" · first" if i == 0 else ""),
                   icon='ERROR' if obj.mode == 'OBJECT' and n is None else 'NONE')
        st = baked.get(i)
        if st and st != 'empty':
            b = row.row(align=True)
            b.ui_units_x = 4
            b.label(text={'ok': "Baked", 'outdated': "Outdated", 'missing': "Not baked"}[st],
                    icon={'ok': 'CHECKMARK', 'outdated': 'TIME', 'missing': 'DOT'}[st])
        op = row.operator("multicamproject.tile_rebuild", text="", icon='UV',
                          depress=bool(off.get(i)))
        op.index = i
        op = row.operator("multicamproject.tile_move", text="", icon='TRIA_LEFT')
        op.index, op.step = i, -1
        op = row.operator("multicamproject.tile_move", text="", icon='TRIA_RIGHT')
        op.index, op.step = i, 1
        row.operator("multicamproject.tile_remove", text="", icon='X').index = i
    row = box.row(align=True)
    row.operator("multicamproject.tile_add", icon='ADD')
    row.operator("multicamproject.tile_rebuild", text="Auto Layout (all tiles)",
                 icon='UV').index = -1
    used = len(counts) if counts else len(t.tiles)
    box.label(text=f"{used} textures of {res // 1024}K - parts pick their tile above",
              icon='TEXTURE')
    if uvs.get(UV_FINAL) is not None:
        from . import uv_check_ui
        uv_check_ui.draw_button(box, context, obj)
    if obj.data.uv_layers.get(UV_FINAL) is None:
        box.label(text="uv_tiles not made yet", icon='ERROR')
    elif off:
        box.label(text="Not on their tile: " + ", ".join(
            f"{t.tiles[k].name} {n} faces" for k, n in sorted(off.items())
            if k < len(t.tiles)) + " - Arrange UV (or move them by hand)", icon='ERROR')
    if t.note:
        box.label(text=t.note, icon='ERROR')


def _tile_counts(obj):
    if obj.mode != 'OBJECT':
        return {}
    key = (obj.name, _parts_key(obj), len(obj.data.polygons))
    hit = _counts_cache.get(obj.name)
    if hit and hit[0] == key:
        return hit[1]
    ft, _over = face_tiles(obj)
    out = {int(k): int(v) for k, v in zip(*np.unique(ft, return_counts=True))}
    _counts_cache[obj.name] = (key, out)
    return out


_counts_cache = {}
_bake_cache = {}


def _bake_states(obj, scene):
    """{tile index: 'ok'|'outdated'|'missing'|'empty'}, at most every 2 s (the stamps hash
    the projection)."""
    import time
    if obj.mode != 'OBJECT':
        return {}
    hit = _bake_cache.get(obj.name)
    now = time.monotonic()
    if hit and now - hit[0] < 2.0:
        return hit[1]
    try:
        from ..baking import tiles_bake
        out = {i: st for i, (_n, _f, st) in enumerate(tiles_bake.state(obj, scene))}
    except Exception:       # noqa: BLE001 - the panel never breaks on a stamp
        out = {}
    _bake_cache[obj.name] = (now, out)
    return out


# ---------------------------------------------------------------- GPU overlays

_batches = {}       # (space, obj name) -> (key, data)
_handles = []


def _drop_batches(name=None):
    if name is None:
        _batches.clear()
        _counts_cache.clear()
    else:
        for k in [k for k in _batches if k[1] == name]:
            del _batches[k]
        _counts_cache.pop(name, None)


def _redraw():
    wm = bpy.context.window_manager
    for win in wm.windows if wm else ():
        for area in win.screen.areas:
            if area.type in {'VIEW_3D', 'IMAGE_EDITOR', 'PROPERTIES'}:
                area.tag_redraw()


def _colors(obj):
    t = tiles_of(obj)
    return np.array([tuple(x.color) for x in t.tiles] or [(1, 1, 1)], dtype=np.float32)


def _parts_key(obj):
    t = tiles_of(obj)
    return (tuple((p.name, p.tile) for p in t.parts), tuple(x.uid for x in t.tiles))


def _key(obj):
    t = tiles_of(obj)
    return (_parts_key(obj), len(obj.data.polygons), len(obj.data.vertices),
            tuple(tuple(round(c, 3) for c in x.color) for x in t.tiles))


def _active_tiled(context):
    obj = context.active_object
    return obj if is_on(obj) else None


def _draw_3d():
    import gpu
    from gpu_extras.batch import batch_for_shader
    context = bpy.context
    obj = _active_tiled(context)
    if obj is None or obj.mode != 'OBJECT' or not tiles_of(obj).show_3d:
        return
    if not obj.visible_get():
        return
    space = context.space_data
    if space is not None and not space.overlay.show_overlays:
        return                      # Viewport Overlays off: the tint with them
    k = ('3D', obj.name)
    key = _key(obj) + (tuple(round(v, 5) for row in obj.matrix_world for v in row),)
    hit = _batches.get(k)
    if hit is None or hit[0] != key:
        me = obj.data
        me.calc_loop_triangles()
        nt = len(me.loop_triangles)
        tv = np.empty(nt * 3, np.int32)
        tp = np.empty(nt, np.int32)
        me.loop_triangles.foreach_get("vertices", tv)
        me.loop_triangles.foreach_get("polygon_index", tp)
        co = np.empty(len(me.vertices) * 3, np.float32)
        me.vertices.foreach_get("co", co)
        nor = np.empty(len(me.vertices) * 3, np.float32)
        me.vertex_normals.foreach_get("vector", nor)
        co, nor = co.reshape(-1, 3), nor.reshape(-1, 3)
        size = float(np.linalg.norm(co.max(axis=0) - co.min(axis=0))) if len(co) else 1.0
        co = co + nor * (size * 0.0015)         # lifted off the surface: no z-fighting
        m = np.array(obj.matrix_world, np.float32)
        co = co @ m[:3, :3].T + m[:3, 3]
        ft, _over = face_tiles(obj)
        cols = _colors(obj)
        c = np.clip(ft[tp], 0, len(cols) - 1)
        rgba = np.concatenate([cols[c], np.full((nt, 1), 0.45, np.float32)], axis=1)
        sh = gpu.shader.from_builtin('SMOOTH_COLOR')
        batch = batch_for_shader(sh, 'TRIS', {"pos": co[tv],
                                              "color": np.repeat(rgba, 3, axis=0)})
        hit = (key, (sh, batch))
        _batches[k] = hit
    sh, batch = hit[1]
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.depth_mask_set(False)
    batch.draw(sh)
    gpu.state.depth_test_set('NONE')
    gpu.state.blend_set('NONE')


def _uv_data(obj):
    """(segments in UV space, colors per segment vertex, fill % per tile) of uv_tiles."""
    me = obj.data
    layer = me.uv_layers.get(UV_FINAL)
    if layer is None:
        return None
    nl = len(me.loops)
    uv = np.empty(nl * 2, np.float32)
    layer.uv.foreach_get("vector", uv)
    uv = uv.reshape(-1, 2)
    ls = np.empty(len(me.polygons), np.int32)
    lt = np.empty(len(me.polygons), np.int32)
    me.polygons.foreach_get("loop_start", ls)
    me.polygons.foreach_get("loop_total", lt)
    lf = np.repeat(np.arange(len(me.polygons), dtype=np.int32), lt)
    nxt = np.arange(nl, dtype=np.int64) + 1
    last = ls + lt - 1
    nxt[last] = ls
    seg = np.stack([uv, uv[nxt]], axis=1).reshape(-1, 2)
    ft, _over = face_tiles(obj)
    cols = _colors(obj)
    c = np.clip(ft[lf], 0, len(cols) - 1)
    rgba = np.concatenate([cols[c], np.full((nl, 1), 0.8, np.float32)], axis=1)
    me.calc_loop_triangles()
    nt = len(me.loop_triangles)
    tl = np.empty(nt * 3, np.int32)
    tp = np.empty(nt, np.int32)
    me.loop_triangles.foreach_get("loops", tl)
    me.loop_triangles.foreach_get("polygon_index", tp)
    a, b, cc = (uv[tl.reshape(-1, 3)[:, i]] for i in range(3))
    area = 0.5 * np.abs((b[:, 0] - a[:, 0]) * (cc[:, 1] - a[:, 1])
                        - (cc[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1]))
    fill = np.bincount(np.clip(ft[tp], 0, len(cols) - 1), weights=area, minlength=len(cols))
    return seg, np.repeat(rgba, 2, axis=0), fill


def _uv_warning_lines(obj):
    """What to tell the artist when a tiled object has no uv_tiles map."""
    from ..camera_project import core as cp
    uvs = obj.data.uv_layers
    lines = [f"{obj.name}: no {UV_FINAL} UV map - the tiles can't be shown"]
    if uvs.get(LEGACY_UV) is not None:
        lines.append(f"{LEGACY_UV} is its old name: leave Edit Mode and it is renamed to "
                     f"{UV_FINAL}")
        return lines
    other = [u.name for u in uvs if u.name != cp.UV_NORMAL and not u.name.startswith("MCP_")]
    if other:
        lines.append("Your own layout? Rename that UV map to " + UV_FINAL
                     + " (here: " + ", ".join(other) + ")")
    lines.append("Or Texture Tiles > Auto Layout (all tiles) arranges " + cp.UV_NORMAL
                 + " onto the tiles")
    return lines


def _draw_uv_warning(obj, region):
    import blf
    lines = _uv_warning_lines(obj)
    font = 0
    scale = bpy.context.preferences.system.ui_scale
    blf.size(font, 14 * scale)
    step = 20 * scale
    y = region.height - 70 * scale
    for i, text in enumerate(lines):
        if i == 0:
            blf.color(font, 1.0, 0.55, 0.15, 1.0)
        else:
            blf.color(font, 0.9, 0.9, 0.9, 1.0)
        blf.position(font, 20 * scale, y - i * step, 0)
        blf.draw(font, text)


def _draw_uv():
    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader
    context = bpy.context
    obj = _active_tiled(context)
    if obj is None or not tiles_of(obj).show_uv:
        return
    space = context.space_data
    if space is None or getattr(space, "mode", "") != 'UV':
        return              # the UV Editor only, not over an image being inpainted
    region = context.region
    v2d = region.view2d if region else None
    if v2d is None:
        return
    uvs = obj.data.uv_layers
    if uvs.get(UV_FINAL) is None:
        _draw_uv_warning(obj, region)
        return
    if uvs.active is None or uvs.active.name != UV_FINAL:
        return              # Work on uv_normal: the plain UV Editor, no tiles
    t = tiles_of(obj)
    vs = _view_shift(obj)       # a shown tile sits on 0-1: the squares move with it
    x0, y0 = v2d.view_to_region(0.0, 0.0, clip=False)
    x1, y1 = v2d.view_to_region(1.0, 1.0, clip=False)
    sx, sy = x1 - x0, y1 - y0
    x0 -= sx * vs
    off = np.array([x0, y0], np.float32)
    scl = np.array([sx, sy], np.float32)
    gpu.state.blend_set('ALPHA')
    line = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    line.uniform_float("viewportSize", (region.width, region.height))
    fill = None
    if obj.mode == 'OBJECT':
        k = ('UV', obj.name)
        key = _key(obj)
        hit = _batches.get(k)
        if hit is None or hit[0] != key:
            data = _uv_data(obj)
            hit = (key, data)
            _batches[k] = hit
        if hit[1] is not None:
            seg, cols, fill = hit[1]
            # the wireframe lives in UV units; the matrix maps it to the region each draw
            sh = gpu.shader.from_builtin('SMOOTH_COLOR')
            bk = ('UVB', obj.name)
            bhit = _batches.get(bk)
            if bhit is None or bhit[0] != key:
                bhit = (key, batch_for_shader(sh, 'LINES', {"pos": seg, "color": cols}))
                _batches[bk] = bhit
            with gpu.matrix.push_pop():
                gpu.matrix.load_identity()
                gpu.matrix.load_projection_matrix(_pixel_projection(region))
                gpu.matrix.translate((off[0], off[1], 0))
                gpu.matrix.scale((scl[0], scl[1], 1))
                bhit[1].draw(sh)
    font = 0
    blf.size(font, 13)
    for i, x in enumerate(t.tiles):
        r, g, b = x.color
        quad = [(off[0] + sx * i, off[1]), (off[0] + sx * (i + 1), off[1]),
                (off[0] + sx * (i + 1), off[1] + sy), (off[0] + sx * i, off[1] + sy)]
        line.uniform_float("lineWidth", 2.0)
        line.uniform_float("color", (r, g, b, 1.0))
        batch_for_shader(line, 'LINES', {"pos": [quad[0], quad[1], quad[1], quad[2],
                                                 quad[2], quad[3], quad[3], quad[0]]}).draw(line)
        blf.color(font, r, g, b, 1.0)
        name = f"{i + 1}  {x.name}"
        if blf.dimensions(font, name)[0] > sx - 6:
            name = str(i + 1)
        blf.position(font, quad[3][0] + 4, quad[3][1] + 6, 0)
        blf.draw(font, name)
        if fill is not None and i < len(fill):
            pct = f"{fill[i] * 100:.0f}% filled"
            if blf.dimensions(font, pct)[0] > sx - 6:
                pct = f"{fill[i] * 100:.0f}%"
            blf.position(font, quad[0][0] + 4, quad[0][1] - 18, 0)
            blf.draw(font, pct)
    gpu.state.blend_set('NONE')


class _Guides:
    """A layout of Viewport Overlays > Guides that adds Texture Tile right of Reference
    Spheres (a panel's append only reaches below all of it)."""

    def __init__(self, layout, tiles, state):
        for k, v in (("_l", layout), ("_t", tiles), ("_s", state)):
            object.__setattr__(self, k, v)

    def __getattr__(self, name):
        return getattr(self._l, name)

    def __setattr__(self, name, value):
        setattr(self._l, name, value)

    def row(self, **kw):
        return _Guides(self._l.row(**kw), self._t, self._s)

    def column(self, **kw):
        return _Guides(self._l.column(**kw), self._t, self._s)

    def split(self, **kw):
        return _Guides(self._l.split(**kw), self._t, self._s)

    def prop(self, data, name, *args, **kw):
        self._l.prop(data, name, *args, **kw)
        if name == "show_look_dev" and not self._s["drawn"]:
            self._l.prop(self._t, "show_overlay")
            self._s["drawn"] = True


class _Panel:
    def __init__(self, real, layout):
        self._r, self.layout = real, layout

    def __getattr__(self, name):
        return getattr(self._r, name)


_guides = {"orig": None}


def _draw_guides(self, context):
    """Blender's Guides, with the active object's tile switch."""
    obj = _active_tiled(context)
    if obj is None:
        return _guides["orig"](self, context)
    t, state = tiles_of(obj), {"drawn": False}
    _guides["orig"](_Panel(self, _Guides(self.layout, t, state)), context)
    if not state["drawn"]:      # no Reference Spheres (Solid view): a line of its own
        self.layout.active = context.space_data.overlay.show_overlays
        self.layout.prop(t, "show_overlay")


def _patch_guides(on):
    """Blender's own draw among the panel's draw functions, ours in its place."""
    funcs = bpy.types.VIEW3D_PT_overlay_guides._dyn_ui_initialize()
    if on and _draw_guides not in funcs:
        _guides["orig"] = funcs[0]
        funcs[0] = _draw_guides
    elif not on and _draw_guides in funcs:
        funcs[funcs.index(_draw_guides)] = _guides["orig"]


def _pixel_projection(region):
    from mathutils import Matrix
    w, h = max(region.width, 1), max(region.height, 1)
    return Matrix(((2 / w, 0, 0, -1), (0, 2 / h, 0, -1), (0, 0, 1, 0), (0, 0, 0, 1)))


# ---------------------------------------------------------------- register

_classes = (MULTICAMPROJECT_PG_Tile, MULTICAMPROJECT_PG_TilePart, MULTICAMPROJECT_PG_Tiles,
            MULTICAMPROJECT_OT_TileAdd, MULTICAMPROJECT_OT_TileRemove,
            MULTICAMPROJECT_OT_TileMove, MULTICAMPROJECT_OT_TileRebuild,
            MULTICAMPROJECT_OT_TileTexExport, MULTICAMPROJECT_OT_TileTexExportLoad,
            MULTICAMPROJECT_OT_TileTexRefresh,
            MULTICAMPROJECT_OT_TileTexShow)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Object.multicamproject_tiles = PointerProperty(type=MULTICAMPROJECT_PG_Tiles)
    if _on_depsgraph not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    _patch_guides(True)
    if not bpy.app.background:
        _handles.append((bpy.types.SpaceView3D, bpy.types.SpaceView3D.draw_handler_add(
            _draw_3d, (), 'WINDOW', 'POST_VIEW')))
        _handles.append((bpy.types.SpaceImageEditor,
                         bpy.types.SpaceImageEditor.draw_handler_add(
                             _draw_uv, (), 'WINDOW', 'POST_PIXEL')))


def unregister():
    _patch_guides(False)
    for space, h in _handles:
        space.draw_handler_remove(h, 'WINDOW')
    _handles.clear()
    if _on_depsgraph in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph)
    if bpy.app.timers.is_registered(_run):
        bpy.app.timers.unregister(_run)
    _timer["on"] = False
    _pending.clear()
    _view.clear()
    _exact.clear()
    _drop_batches()
    del bpy.types.Object.multicamproject_tiles
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
