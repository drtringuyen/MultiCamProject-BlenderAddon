"""Export checks. Each returns a list of Issue; the panel shows them in the summary box
and inline in the status rows - never as popups. Nothing here loads image pixels or
reads the size of an unloaded image: sizes come from the bake or from PNG headers."""
import os
import struct
from collections import namedtuple

import bpy
import numpy as np

from ..baking import cache, common, fingerprint

Issue = namedtuple("Issue", "obj code text severity")

ERROR, WARNING, INFO = 'ERROR', 'WARNING', 'INFO'
# warnings that do not stop an object from being ready: orange, never red
SOFT = {'UV_BAD',       # uv_normal overlapping / outside 0-1: often fine, the user decides
        'OVERRIDE',     # a loaded file's size / bit depth (02.Overrides): the user's call
        'SPLIT'}        # split parts overlapping / a name twice: the FBX is still written


def blocking(issue):
    return issue.severity != INFO and issue.code not in SOFT


def soft(issue):
    return issue.severity != INFO and issue.code in SOFT

# code -> (summary text with {n}, fix operator or None, fix label)
SUMMARY = {
    'NAME': ("{n} name(s) need renaming", "multicamproject.export_rename", "Rename objects"),
    'MATERIAL': ("{n} with material problems", "multicamproject.material_refresh",
                 "Refresh materials"),
    'TRANSFORM': ("{n} transform(s) not applied", "multicamproject.export_fix_transforms",
                  "Fix transforms"),
    'OUTDATED': ("{n} outdated bake(s)", "multicamproject.export_update_outdated",
                 "Update outdated"),
    'UV_MISSING': ("{n} missing uv_normal", "multicamproject.export_make_uv", "Make uv_normal"),
    'UV_BAD': ("{n} uv_normal outside 0-1 / overlapping", None, "fix it by hand"),
    'UV_EXTRA': ("{n} with extra UV maps (dropped in the FBX)", None, ""),
    'NOT_BAKED': ("{n} not baked", "multicamproject.export_bake_missing", "Bake missing"),
    'FILE': ("{n} texture file(s) missing", "multicamproject.export_bake_missing", "Bake missing"),
    'TEXTURE': ("{n} texture size / format problem(s)", "multicamproject.export_bake_missing",
                "Bake again"),
    'SHARED_MESH': ("{n} mesh(es) shared by several objects", None, "make single user"),
    'MESH': ("{n} mesh warning(s)", None, ""),
    'COLOR': ("{n} without scan color (Color from ALB)", None, ""),
    'DECIMATE': ("{n} with the Decimate not applied (03)", "multicamproject.export_apply_decimate",
                 "Apply + unwrap"),
    'HANDMADE': ("{n} handmade with problems", None, "see the object's notes"),
    'OVERRIDE': ("{n} loaded texture(s) of another size / format", None,
                 "fix the file in 02.Overrides"),
    'SPLIT': ("{n} with split part problems", None,
              "Object Data > Split Parts > Select Overlaps / rename"),
    'OVERRIDE_FILE': ("{n} loaded texture(s) missing in 02.Overrides", None,
                      "put the file back, or switch it to Bake (07)"),
    'TILES': ("{n} with Texture Tiles problems", None,
              "Object Data > Split Parts > Texture Tiles"),
}

DECIMATE = "Decimate"       # remesh.workflow.DECIMATE (export works without the module)


def live_decimate(obj):
    """The low poly's Decimate is still a modifier: uv_normal would be made on the dense
    mesh and collapsed at export - it is left out of the FBX until 03 applies it."""
    mod = obj.modifiers.get(DECIMATE)
    return mod is not None and mod.type == 'DECIMATE' and mod.show_render

# ---------------------------------------------------------------- names

def check_names(obj, plan):
    """`plan`: fixes.planned_names of all EXPORT objects ({object: the name it should have})."""
    out = []
    if obj in plan:
        out.append(Issue(obj.name, 'NAME', f"should be '{plan[obj]}'", WARNING))
    d = common.data(obj)
    for item, want in ((d.material, common.mat_name(obj)), (d.alb_image, common.alb_name(obj)),
                       (d.nor_image, common.nor_name(obj))):
        if item is not None and item.name != want:
            out.append(Issue(obj.name, 'NAME', f"'{item.name}' should be '{want}'", WARNING))
    for img in (d.alb_image, d.nor_image):
        path = common.image_file(img)
        if path and os.path.splitext(os.path.basename(path))[0] != img.name:
            out.append(Issue(obj.name, 'NAME', f"file '{os.path.basename(path)}' should be "
                             f"'{img.name}.png'", WARNING))
    return out


def check_materials(obj):
    """Own MCP_ + MAT_, named after the object, in slots 1-2, wired into the GN modifiers."""
    from ..baking import matsync
    return [Issue(obj.name, 'MATERIAL', text, WARNING) for _k, text in matsync.problems(obj)]


# ---------------------------------------------------------------- textures folders

def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def used_files():
    """Every file an image of this .blend points at."""
    return {_norm(bpy.path.abspath(i.filepath, library=i.library))
            for i in bpy.data.images if i.source in {'FILE', 'SEQUENCE', 'TILED'} and i.filepath}


OWN = common.OWN_PREFIXES     # the add-on's own textures - the only files a clean-up touches


def pngs(folder, fresh=True):
    """ALB_*.png / NOR_*.png in `folder`. Other files are never listed: the folder may be
    shared with other assets (e.g. a team's textures folder). `fresh=False` (panel
    redraws): the folder as read up to cache.FILE_TTL seconds ago."""
    if not fresh:
        return [os.path.join(folder, f) for f in cache.listdir(folder)
                if f.lower().endswith(".png") and f.startswith(OWN)
                and cache.isfile(os.path.join(folder, f))]
    try:
        return [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                if f.lower().endswith(".png") and f.startswith(OWN)
                and os.path.isfile(os.path.join(folder, f))]
    except OSError:
        return []


def unused_textures(scene, fresh=True):
    """This .blend's old ALB_/NOR_ PNGs in the bake folder: recorded as its own
    (baking.owned) and no longer used by any of its images. Another file's bakes in a
    shared folder are never listed. Anything that removes files keeps `fresh`; the
    panel passes False."""
    from ..baking import owned
    used = used_files()
    own = owned.names(scene)
    found = [p for p in pngs(common.output_dir(scene), fresh)
             if owned.is_own(scene, p, own) and _norm(p) not in used]
    if not found:
        return []
    from ... import steps
    keep = steps.kept_test(scene)       # a linked work file's, an exported texture's bake
    return [p for p in found if not keep(p)]


def export_textures_dir(scene):
    return os.path.normpath(os.path.join(bpy.path.abspath(scene.multicamproject_export.folder),
                                         "Textures"))


def stale_export_textures(scene, keep_names):
    """ALB_/NOR_ PNGs in <export>/Textures/ that an earlier export of this .blend wrote
    (baking.owned), that are not `keep_names` (texture names) and that no image of this
    .blend uses."""
    from ..baking import owned
    used = used_files()
    own = owned.names(scene)
    keep = {n.lower() + ".png" for n in keep_names}
    return [p for p in pngs(export_textures_dir(scene))
            if os.path.basename(p).lower() not in keep and _norm(p) not in used
            and owned.is_own(scene, p, own)]


def export_texture_names(scene):
    """The ALB_/NOR_ names an export of EXPORT writes into <export>/Textures/."""
    from ..baking import tiles_view
    names = []
    for o in common.export_objects(scene):
        d = common.data(o)
        names += [img.name for img in (d.alb_image, d.nor_image) if img is not None]
        names += [img.name for pair in tiles_view.tile_images(o) for img in pair
                  if img is not None]
    return names


def unused_export_textures(scene):
    """[(path, this file's own)] - ALB_/NOR_ PNGs in <export>/Textures/ that the export of
    EXPORT does not write and no image of this .blend uses, whoever wrote them (the Export
    button's clean-up asks first; an export itself only removes this file's own)."""
    from ..baking import owned
    used = used_files()
    own = owned.names(scene)
    keep = {n.lower() + ".png" for n in export_texture_names(scene)}
    return [(p, owned.is_own(scene, p, own)) for p in pngs(export_textures_dir(scene))
            if os.path.basename(p).lower() not in keep and _norm(p) not in used]


# ---------------------------------------------------------------- UV

def _uv_stats(obj):
    """(outside 0-1, overlap share) of uv_normal, from a coarse rasterization."""
    me = obj.data
    attr = me.attributes.get(common.UV_NORMAL)
    if attr is None:
        return 0.0, 0.0
    uv = np.empty(len(attr.data) * 2, dtype=np.float32)
    attr.data.foreach_get("vector", uv)
    uv = uv.reshape(-1, 2)
    outside = float(((uv < -1e-4) | (uv > 1 + 1e-4)).any(axis=1).mean()) if len(uv) else 0.0
    me.calc_loop_triangles()
    nt = len(me.loop_triangles)
    if nt == 0:
        return outside, 0.0
    loops = np.empty(nt * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("loops", loops)
    tri = uv[loops].reshape(nt, 3, 2).astype(np.float64)
    grid = 512
    lo = np.floor(tri.min(axis=1) * grid).astype(np.int64)
    hi = np.ceil(tri.max(axis=1) * grid).astype(np.int64)
    lo, hi = np.clip(lo, 0, grid), np.clip(hi, 0, grid)
    w, h = np.maximum(hi[:, 0] - lo[:, 0], 0), np.maximum(hi[:, 1] - lo[:, 1], 0)
    cnt = w * h
    total = int(cnt.sum())
    if total == 0 or total > 30_000_000:
        return outside, 0.0
    idx = np.repeat(np.arange(nt), cnt)
    k = np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    px = lo[idx, 0] + k % w[idx]
    py = lo[idx, 1] + k // w[idx]
    p = (np.stack([px, py], axis=1) + 0.5) / grid
    a, b, c = tri[idx, 0], tri[idx, 1], tri[idx, 2]

    def cross(o, u, v):
        return (u[:, 0] - o[:, 0]) * (v[:, 1] - o[:, 1]) - (u[:, 1] - o[:, 1]) * (v[:, 0] - o[:, 0])

    area = cross(a, b, c)
    s = np.sign(area)
    inside = ((cross(a, b, p) * s > 1e-12) & (cross(b, c, p) * s > 1e-12)
              & (cross(c, a, p) * s > 1e-12) & (np.abs(area) > 1e-14))
    hits = np.bincount(px[inside] * grid + py[inside], minlength=grid * grid)
    covered = int((hits > 0).sum())
    return outside, (float((hits > 1).sum()) / covered if covered else 0.0)


def uv_stats(obj):
    if obj.mode == 'EDIT':          # no UV data in the mesh until Edit Mode is left
        return 0.0, 0.0
    return cache.get(obj, "uv_stats", _uv_stats)


def check_uv(obj):
    me = obj.data
    if me.uv_layers.get(common.UV_NORMAL) is None:
        return [Issue(obj.name, 'UV_MISSING', "no uv_normal (Smart UV on export, or unwrap "
                      "it yourself)", ERROR)]
    why = common.uv_collapsed_text(obj)
    if why:
        return [Issue(obj.name, 'UV_BAD', why, ERROR)]
    out = []
    outside, overlap = uv_stats(obj)
    if outside > 0:
        out.append(Issue(obj.name, 'UV_BAD', f"uv_normal: {outside:.1%} of corners outside 0-1",
                         WARNING))
    if overlap > 0.005:
        out.append(Issue(obj.name, 'UV_BAD', f"uv_normal: {overlap:.1%} overlapping", WARNING))
    from ..camera_project import core as cp
    known = {common.UV_NORMAL}
    if cp.keeps_scan(obj):          # a low poly's scan UV means nothing (GN-Final drops it)
        known.add(cp._scan_uv(obj, []))
    extra = [u.name for u in me.uv_layers if u.name not in known and not cp.ours_uv(u.name)]
    if extra:
        out.append(Issue(obj.name, 'UV_EXTRA', f"extra UV maps {', '.join(extra)} "
                         "(only uv_normal goes into the FBX)", INFO))
    return out


def check_color(obj, scene):
    s = common.settings(scene)
    if common.data(obj).bake_source is not None:
        return []               # a low poly takes Color from ALB (see gn_final.color_source)
    if s.color_source == 'SCAN_ATTRIBUTE' and obj.data.color_attributes.get(s.scan_color_name) is None:
        return [Issue(obj.name, 'COLOR', f"no '{s.scan_color_name}' - Color comes from ALB", INFO)]
    return []


# ---------------------------------------------------------------- transform + mesh

def _bbox_pivot(obj):
    """Bottom center of the mesh in world orientation, relative to the origin."""
    me = obj.data
    n = len(me.vertices)
    if n == 0:
        return (0.0, 0.0, 0.0)
    co = np.empty(n * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    m = np.array(obj.matrix_world.to_3x3(), dtype=np.float32)
    co = co.reshape(n, 3) @ m.T
    lo, hi = co.min(axis=0), co.max(axis=0)
    return (float(lo[0] + hi[0]) / 2, float(lo[1] + hi[1]) / 2, float(lo[2]))


def users_of_mesh(me):
    return [o for o in bpy.data.objects if o.data == me]


def check_transform(obj):
    out = []
    if len(users_of_mesh(obj.data)) > 1:
        return [Issue(obj.name, 'SHARED_MESH', "mesh shared by several objects - transforms "
                      "cannot be applied", WARNING)]
    loc, rot, sca = obj.matrix_world.decompose()
    if obj.matrix_world.to_3x3().determinant() < 0:
        out.append(Issue(obj.name, 'TRANSFORM', "negative scale", WARNING))
    elif rot.angle > 1e-4 or any(abs(v - 1.0) > 1e-4 for v in sca):
        out.append(Issue(obj.name, 'TRANSFORM', "rotation/scale not applied", WARNING))
    else:       # clean in the world, but its own transform only cancels the parent's
        _l, prot, psca = obj.matrix_basis.decompose()
        if prot.angle > 1e-4 or any(abs(v - 1.0) > 1e-4 for v in psca):
            out.append(Issue(obj.name, 'TRANSFORM', "rotation/scale only cancel the parent's",
                             WARNING))
    pivot = cache.get(obj, "pivot", _bbox_pivot)
    if max(abs(v) for v in pivot) > 0.001:
        out.append(Issue(obj.name, 'TRANSFORM', "origin not at the bottom center", WARNING))
    return out


def _mesh_counts(obj):
    me = obj.data
    lt = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_total", lt)
    return int((lt - 2).sum()), int((lt > 4).sum())


def mesh_counts(obj):
    """(triangles, n-gons)."""
    return cache.get(obj, "mesh_counts", _mesh_counts)


def check_mesh(obj):
    _tris, ngons = mesh_counts(obj)
    if ngons:
        return [Issue(obj.name, 'MESH', f"{ngons} n-gons (tangents may differ in Unity)", INFO)]
    return []


# ---------------------------------------------------------------- textures + state

def png_header(path):
    """(width, height, bit depth, color type) of a PNG file, or None."""
    try:
        with open(path, "rb") as f:
            h = f.read(26)
        if h[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        w, hh, depth, ctype = struct.unpack(">IIBB", h[16:26])
        return w, hh, depth, ctype
    except OSError:
        return None


def check_textures(obj, scene):
    d = common.data(obj)
    s = common.settings(scene)
    out = []
    from ...panels import tiles_merged
    if tiles_merged(obj):               # Texture Tiles: each tile's ALB_ / NOR_ is exported
        from ..baking import tiles_view
        from . import tiles
        t = tiles.tiles_of(obj)
        ft, _o = tiles.face_tiles(obj)
        for k, (alb, nor) in enumerate(tiles_view.tile_images(obj)):
            if k >= len(t.tiles) or not (ft == k).any():
                continue
            for img, label in ((alb, "ALB_"), (nor, "NOR_")):
                if img is None or not common.file_ok(img):
                    out.append(Issue(obj.name, 'NOT_BAKED',
                                     f"tile {t.tiles[k].name}: no {label}", WARNING))
        return out
    if d.alb_image is None:
        return [Issue(obj.name, 'NOT_BAKED', "not baked", WARNING)] if common.has_uv_normal(obj) else []
    from ..tex_override import core as tex
    for img, label, depth in ((d.alb_image, "ALB", 8), (d.nor_image, "NOR", 16)):
        if img is None:
            if label == "NOR":
                out.append(Issue(obj.name, 'NOT_BAKED', "no normal map", WARNING))
            continue
        # a loaded file (02.Overrides) is the user's: told, never baked over by a fix
        loaded = tex.is_load(obj, label)
        bad = 'OVERRIDE' if loaded else 'TEXTURE'
        tag = f"{label} (02.Overrides)" if loaded else label
        path = common.image_file(img)
        exists, mtime = cache.file_state(path) if path else (False, 0.0)
        if not exists:
            out.append(Issue(obj.name, 'OVERRIDE_FILE' if loaded else 'FILE',
                             f"{tag} file missing: {path or img.name}", ERROR))
            continue
        hdr = cache.get(obj, f"png_{label}_{path}_{mtime}", lambda _o: png_header(path))
        if hdr is None:
            out.append(Issue(obj.name, bad, f"{tag} is not a PNG", WARNING))
            continue
        w, h, dep, _ct = hdr
        res = common.resolution(obj, scene)
        if (w, h) != (res, res):
            out.append(Issue(obj.name, bad, f"{tag} is {w}x{h}, not {res}", WARNING))
        if dep != depth:
            out.append(Issue(obj.name, bad, f"{tag} is {dep}-bit, not {depth}-bit", WARNING))
        if common.file_black(img):
            out.append(Issue(obj.name, bad, f"{tag} is completely black - bake it again", ERROR))
    if d.nor_image is not None and d.nor_image.colorspace_settings.name != 'Non-Color':
        out.append(Issue(obj.name, 'TEXTURE', "NOR is not Non-Color", WARNING))
    if d.material is None:
        out.append(Issue(obj.name, 'NOT_BAKED', "no MAT_ material", WARNING))
    return out


def check_state(obj):
    out = []
    if live_decimate(obj):
        out.append(Issue(obj.name, 'DECIMATE', "Decimate not applied (03) - left out of the FBX",
                         ERROR))
    if common.data(obj).locked:     # 08 Locked Finish: final as it is, never outdated
        return out
    from ..baking import route
    why = route.problem(obj) if not common.data(obj).handmade else ""
    if why:
        out.append(Issue(obj.name, 'ROUTE', f"{why} - change the Bake Route (06)", ERROR))
    elif fingerprint.original_outdated(obj) and common.data(obj).ba_image is not None:
        out.append(Issue(obj.name, 'OUTDATED', f"BAo_ outdated - {fingerprint.ba_why(obj)}",
                         WARNING))
    elif fingerprint.projection_outdated(obj):
        out.append(Issue(obj.name, 'OUTDATED', "BAp_ outdated - the projection changed since "
                         "the bake", WARNING))
    elif common.file_black(common.data(obj).alb_image):
        pass        # check_textures says so
    elif fingerprint.is_outdated(obj):
        what = {route.ORIGINAL: "BAo_ / the route", route.PROJECTION: "the projection / the route",
                route.MIXED: "the projection or BAo_"}[route.get(obj)]
        out.append(Issue(obj.name, 'OUTDATED', f"outdated - {what} changed since the bake",
                         WARNING))
    return out


def check_handmade(obj):
    """A handmade object: its MAT_ with ALB_ (and NOR_) as PNG files, and uv_normal.
    Sizes, bit depths, transforms and bakes are the maker's business."""
    d = common.data(obj)
    out = []
    if d.material is None:
        return [Issue(obj.name, 'HANDMADE', "no material with an albedo texture - pick one, "
                      "then tick Handmade again", ERROR)]
    slots = [s.material for s in obj.material_slots]
    if slots[:1] != [d.material]:
        out.append(Issue(obj.name, 'MATERIAL', f"slot 1 should be {d.material.name}", WARNING))
    for img, label in ((d.alb_image, "ALB"), (d.nor_image, "NOR")):
        if img is None:
            if label == "ALB":
                out.append(Issue(obj.name, 'HANDMADE', "no albedo texture", ERROR))
            else:
                out.append(Issue(obj.name, 'HANDMADE', "no normal texture", INFO))
            continue
        path = common.image_file(img)
        if not cache.isfile(path):
            out.append(Issue(obj.name, 'FILE', f"{label} file missing: {path or img.name}", ERROR))
        elif not path.lower().endswith(".png"):
            out.append(Issue(obj.name, 'HANDMADE', f"{label} is not a PNG file (tick Handmade "
                             "again to write one)", ERROR))
    if d.nor_image is not None and d.nor_image.colorspace_settings.name != 'Non-Color':
        out.append(Issue(obj.name, 'TEXTURE', "NOR is not Non-Color", WARNING))
    from ..baking import handmade
    if handmade.needs_rebake(obj):
        out.append(Issue(obj.name, 'HANDMADE', "uv_normal changed, the textures did not - "
                         "Rebake in 03 (or Cancel the UV edit)", WARNING))
    elif handmade.has_uv_old(obj):
        out.append(Issue(obj.name, 'HANDMADE', "UV edit still open - Finish in 03", INFO))
    if obj.data.uv_layers.get(common.UV_NORMAL) is None:
        out.append(Issue(obj.name, 'HANDMADE', "no uv_normal - rename the textures' UV map to "
                         "uv_normal", ERROR))
    else:
        outside, overlap = uv_stats(obj)
        if outside > 0:     # tiling / mirrored textures are allowed by hand: notes only
            out.append(Issue(obj.name, 'UV_BAD', f"uv_normal: {outside:.1%} of corners outside "
                             "0-1", INFO))
        if overlap > 0.005:
            out.append(Issue(obj.name, 'UV_BAD', f"uv_normal: {overlap:.1%} overlapping", INFO))
        extra = [u.name for u in obj.data.uv_layers if u.name != common.UV_NORMAL]
        if extra:
            out.append(Issue(obj.name, 'UV_EXTRA', f"extra UV maps {', '.join(extra)} "
                             "(only uv_normal goes into the FBX)", INFO))
    return out


def check_split(obj, scene):
    from . import split
    if not split.part_names(obj.data):
        return []
    st = split.shown_stats(obj)         # Edit Mode: the bmesh, the mesh is stale there
    if st is None:
        return []
    counts, over, none = st
    parts = [split.label(n) for n, c in counts.items() if c]
    out = [Issue(obj.name, 'SPLIT_INFO', f"split into {len(parts)}: {', '.join(parts)}"
                 + (f" + {none} faces on itself" if none else " (an empty)"), INFO)]
    if over:
        out.append(Issue(obj.name, 'SPLIT', f"{over} faces in two split parts "
                         "(go to the first by name)", WARNING))
    clash = split.clashes(scene, common.export_objects(scene)).get(obj.name)
    if clash:
        out.append(Issue(obj.name, 'SPLIT', f"split part name(s) {', '.join(clash)} used "
                         "elsewhere (comes out as .001)", WARNING))
    return out


def check_tiles(obj, scene):
    """Texture Tiles: uv_tiles current, one tile per face, every tile baked and current."""
    from . import tiles
    if not tiles.is_on(obj):
        return []
    from ..baking import tiles_bake
    if obj.mode != 'OBJECT':
        return []
    why = tiles_bake.problem(obj)
    if why:
        return [Issue(obj.name, 'TILES', why, ERROR)]
    out = []
    off = tiles.misplaced(obj)
    if off:
        out.append(Issue(obj.name, 'TILES', f"{sum(off.values())} faces of uv_tiles not on "
                         "their tile (Arrange UV on Tiles or move them)", ERROR))
    st = tiles_bake.state(obj, scene)
    used = [(n, f, x) for n, f, x in st if x != 'empty']
    out.append(Issue(obj.name, 'TILES_INFO', f"{len(used)} texture tiles: "
                     + ", ".join(n for n, _f, _x in used), INFO))
    missing = [n for n, _f, x in used if x == 'missing']
    old = [n for n, _f, x in used if x == 'outdated']
    if missing:
        out.append(Issue(obj.name, 'NOT_BAKED', f"tile(s) not baked: {', '.join(missing)}",
                         ERROR))
    if old:
        out.append(Issue(obj.name, 'OUTDATED', f"tile(s) outdated: {', '.join(old)}", WARNING))
    return out


def object_issues(obj, scene, plan):
    from ..baking import handmade
    names = check_names(obj, plan) if scene.multicamproject_export.auto_names else []
    if handmade.is_handmade(obj):
        return names + check_handmade(obj) + check_mesh(obj) + check_split(obj, scene)
    from . import tiles
    uv = check_uv(obj)
    if tiles.is_on(obj):            # the FBX gets uv_tiles's tiles, not uv_normal
        uv = [i for i in uv if i.code not in ('UV_BAD', 'UV_EXTRA')]
    return (names + check_materials(obj) + uv + check_color(obj, scene)
            + check_transform(obj) + check_mesh(obj) + check_textures(obj, scene)
            + check_state(obj) + check_split(obj, scene) + check_tiles(obj, scene))


# ---------------------------------------------------------------- scenes

SceneInfo = namedtuple("SceneInfo", "name cameras images shared")


def other_scenes(scene):
    """The file's other scenes: their cameras, the images those cameras show, and the
    objects they share with `scene`."""
    mine = set(scene.objects)
    out = []
    for sc in bpy.data.scenes:
        if sc == scene:
            continue
        cams = [o for o in sc.objects if o.type == 'CAMERA']
        imgs = {bg.image for c in cams for bg in c.data.background_images if bg.image}
        shared = sorted(o.name for o in sc.objects if o in mine and o.type == 'MESH')
        out.append(SceneInfo(sc.name, len(cams), len(imgs), shared))
    return out
