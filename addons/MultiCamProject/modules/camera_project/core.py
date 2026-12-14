"""Camera projection logic: material, modifier wiring, camera scoring (Resort / Measure
Coverage only), images, slots."""
import os
import random
from contextlib import contextmanager

import bpy
import numpy as np

from ... import quality
from . import gn_builder, imgsize, wrapper
from .gn_builder import B

MOD_NAME = "GN-CameraProject"
MODES = ("Sharp", "Smooth", "Combined")
# coverage filter of the camera list and the auto pick: (key, label, minimum coverage)
COVERAGE_FILTERS = (('100', "100%", 0.999), ('80', ">80%", 0.8), ('50', ">50%", 0.5),
                    ('30', ">30%", 0.3), ('ALL', "All", 0.0))
AXES = ((0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0))    # Camera 1 ~ +-Y, 2 ~ +-X, 3 ~ +-Z
MAX_SAMPLES = 4000      # vertices sampled for scoring


def data(obj):
    return obj.multicamproject_cam


def slot_count(d):
    return int(d.slot_count)


def get_slots(d):
    """The active slots (Camera 1..slot_count). Slots above the count keep their camera
    but are not projected."""
    return [getattr(d, f"slot_{i}") for i in range(1, slot_count(d) + 1)]


def set_slots(d, cams):
    for i, cam in enumerate(cams, 1):
        setattr(d, f"slot_{i}", cam)


# ---------------------------------------------------------------- images

def bg_entry(cam, create=False):
    if cam is None or cam.type != 'CAMERA':     # the UI's enums also ask for meshes
        return None
    bgs = cam.data.background_images
    if len(bgs):
        return bgs[0]
    return bgs.new() if create else None


def cam_image(cam):
    bg = bg_entry(cam)
    return bg.image if bg else None


def image_ok(img):
    """True when the image file exists (or is packed/generated).
    Deliberately does not touch img.size: that decodes the photo, far too slow
    for hundreds of cameras. An image already in memory must have pixels."""
    if img is None:
        return False
    if img.source == 'FILE' and not img.packed_file:
        if not img.filepath or imgsize.entry(
                bpy.path.abspath(img.filepath, library=img.library)) is None:
            return False
    if img.has_data:
        return img.size[0] > 0 and img.size[1] > 0
    return True


def _render_aspect(scene):
    r = scene.render
    return (r.resolution_x * r.pixel_aspect_x) / max(1e-6, r.resolution_y * r.pixel_aspect_y)


def image_aspect(img, scene, load=True):
    """Width/height of the photo, read from the file header (imgsize) - never decoded
    for a PNG or JPEG. With load=False, other formats fall back to the render aspect
    instead of being decoded."""
    if image_ok(img):
        dims = imgsize.size(img, load=load)
        if dims:
            return dims[0] / dims[1]
    return _render_aspect(scene)


def _folder_listing(folder):
    folder = bpy.path.abspath(folder) if folder else ""
    if not folder or not os.path.isdir(folder):
        return folder, {}
    return folder, {f.lower(): f for f in os.listdir(folder)}


def _find_in_folder(folder, listing, cam):
    """Look for the camera's photo: first the current image's filename,
    then the camera's name (00032.jpg) or <camera name>.<ext>."""
    from ...folders import photo_names
    names = []
    img = cam_image(cam)
    if img and img.filepath:
        names.append(os.path.basename(bpy.path.abspath(img.filepath)))
    names += photo_names(cam.name)
    for n in names:
        real = listing.get(n.lower())
        if real:
            return os.path.join(folder, real)
    return None


def _reload(img):
    # only images already in memory need a reload; others load fresh when used
    if img and img.source == 'FILE' and img.has_data:
        img.reload()


def set_cam_image_path(cam, path):
    """Use `path` as the camera's background image (reuses an already loaded one)."""
    img = bpy.data.images.load(path, check_existing=True)
    _reload(img)
    bg = bg_entry(cam, create=True)
    bg.image = img
    cam.data.show_background_images = True
    return img


def relink_missing(obj, scene):
    """Every (non-global) scene camera whose photo file is missing gets it from obj's
    Folder (by file name, then camera name); MCP_'s Cam textures follow. Photos that load
    fine are left alone. Returns how many were relinked."""
    d = data(obj)
    folder, listing = _folder_listing(d.image_folder)
    if not listing:
        return 0
    n = 0
    for cam in scene_cameras(scene):
        if is_global(cam) or image_ok(cam_image(cam)):
            continue
        img = resolve_cam_image(cam, folder, listing)
        n += bool(img is not None and image_ok(img))
    if n:
        fill_cam_images(obj)
    return n


def resolve_cam_image(cam, folder, listing):
    """Fetch/reload the camera's photo. Returns the image (may be None)."""
    img = cam_image(cam)
    cd = getattr(cam, "multicamproject_camera", None)
    if cd is not None and cd.bg_original is not None:
        _reload(img)                # an inpainted photo (06) stays its _inpaint copy
        return img
    path = _find_in_folder(folder, listing, cam) if listing else None
    if path:
        same = img and os.path.normcase(bpy.path.abspath(img.filepath)) == os.path.normcase(path)
        if not same:
            return set_cam_image_path(cam, path)
    _reload(img)
    return img


# ---------------------------------------------------------------- scoring

def world_matrix(obj):
    """obj's world matrix, also when Blender has not evaluated it: objects in an excluded
    collection (the CAMERAS collection is often excluded) or hidden keep a stale
    matrix_world - zeros after a file load - and every such camera would see nothing. Then it
    comes from the parent chain (location / rotation / scale; the add-on's cameras have no
    constraints)."""
    vl = bpy.context.view_layer
    if vl is not None and vl.objects.get(obj.name) == obj and obj.visible_get(view_layer=vl):
        return obj.matrix_world.copy()
    m = obj.matrix_basis.copy()
    if obj.parent is not None and obj.parent_type == 'OBJECT':
        m = world_matrix(obj.parent) @ obj.matrix_parent_inverse @ m
    elif obj.parent is not None:        # bone / vertex parents need the evaluated matrix
        return obj.matrix_world.copy()
    return m


def _object_samples(obj):
    me = obj.data
    n = len(me.vertices)
    if n == 0:
        return None, None
    co = np.empty(n * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    nr = np.empty(n * 3, dtype=np.float32)
    me.vertex_normals.foreach_get("vector", nr)
    co, nr = co.reshape(n, 3), nr.reshape(n, 3)
    step = max(1, n // MAX_SAMPLES)
    co, nr = co[::step], nr[::step]
    m = world_matrix(obj)
    mw = np.array(m, dtype=np.float32)
    co_w = co @ mw[:3, :3].T + mw[:3, 3]
    nmat = np.array(m.to_3x3().inverted_safe().transposed(), dtype=np.float32)
    nr_w = nr @ nmat.T
    nr_w /= np.maximum(np.linalg.norm(nr_w, axis=1, keepdims=True), 1e-9)
    return co_w, nr_w


def score_camera(cam, co_w, nr_w, scene):
    """Same projection as the GN group. Returns (score, coverage): coverage = share of the
    object's (sampled) vertices in the frame, score = coverage x mean facing of those."""
    cd = cam.data
    if cd.type not in {'PERSP', 'ORTHO'}:
        return 0.0, 0.0
    ortho = cd.type == 'ORTHO'
    cm = world_matrix(cam)
    cmi = np.array(cm.inverted_safe(), dtype=np.float32)
    p = co_w @ cmi[:3, :3].T + cmi[:3, 3]
    depth = -p[:, 2]
    front = depth > 1e-6
    if not front.any():
        return 0.0, 0.0
    # frame width at each point (sensor fit horizontal)
    width = cd.ortho_scale if ortho else np.where(front, depth, 1.0) * cd.sensor_width / cd.lens
    u = p[:, 0] / width + 0.5 - cd.shift_x
    across = front & (u > 0) & (u < 1)
    if not across.any():        # nothing in the frame's width: no photo header read
        return 0.0, 0.0
    aspect = image_aspect(cam_image(cam), scene, load=False)
    v = (p[:, 1] / width - cd.shift_y) * aspect + 0.5
    inside = across & (v > 0) & (v < 1)
    if not inside.any():
        return 0.0, 0.0
    if ortho:       # every point looks along the camera's back axis
        back = np.array(cm.to_3x3().col[2], dtype=np.float32)
        to_cam = np.broadcast_to(back / max(np.linalg.norm(back), 1e-9), (int(inside.sum()), 3))
    else:
        to_cam = np.array(cm.translation, dtype=np.float32) - co_w[inside]
        to_cam /= np.maximum(np.linalg.norm(to_cam, axis=1, keepdims=True), 1e-9)
    facing = np.clip((nr_w[inside] * to_cam).sum(axis=1), 0.0, None).mean()
    coverage = float(inside.mean())
    return coverage * float(facing), coverage


def scene_cameras(scene):
    return [o for o in scene.objects if o.type == 'CAMERA']


# ---------------------------------------------------------------- material
# One Processing material per object, MCP_<name>, in material slot 1 (MAT_<name>, the
# Final material, is the baking module's). Three frames:
#   BAKED       BA_ (albedo baked from the Bake Source) on uv_normal, grey before a bake
#   PROJECTION  Cam 1..N on UV_cam1..N, weighted by VCMix (1-3) and VCMix2 (4-6)
#   BLEND       mask = VCMix alpha x VCMix2 alpha x camera cover (0 = baked, 1 = projected)
# The mode follows from the data: no BA_ = projection only (grey where erased), and an
# object without cameras has no MCP_ at all (Final shows its bake).

MAT_TAG = "multicamproject_material"
MAT_VERSION_KEY = "multicamproject_mat_version"
MAT_VERSION = 12        # bump when the material's node setup changes
LAYOUT_VERSION = 6      # from here on nodes have stable names: a rebuild keeps their spots
PREFIX = "MCP_"
OLD_PREFIX = "MAT_"                 # projection material before the 2026-09-25 rename
BAKED_TAG = "multicamproject_baked"     # MAT_<name> built by the baking module
LEGACY_PREFIX = "MATMCP_"           # material of the removed Convert Material button
BAKED_ALBEDO = "Baked Albedo"       # the BAo_ Image Texture node (from the Original)
BAKED_NORMAL = "Baked Normal"       # the BNo_ Image Texture node
GENERATED_NORMAL = "Generated Normal"   # the BNp_ Image Texture node (from the Projection)
NO_BAKE = "No Bake"                 # the grey RGB node while there is no BAo_
USE_ORIGINAL = "Use Original"       # ROUTE: the Value nodes the object's Bake Route sets
USE_PROJECTION = "Use Projection"
ROUTE_VALUES = {'ORIGINAL': (1.0, 0.0), 'PROJECTION': (0.0, 1.0), 'MIXED': (1.0, 1.0)}
UV_INDEX = "uv_index"               # face attribute: the face's material slot
UV_NORMAL = "uv_normal"             # the user's non-overlapping bake UV (never touched here)


def material_name(obj):
    return f"{PREFIX}{obj.name}"


ROUGHNESS = 1.0         # every Principled BSDF the add-on touches (scans are fully rough)


def set_roughness(mat, value=ROUGHNESS):
    """Roughness = value on every Principled BSDF of `mat` (a Roughness link is removed).
    Returns True when something changed."""
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return False
    changed = False
    nt = mat.node_tree
    for n in nt.nodes:
        if n.type != 'BSDF_PRINCIPLED':
            continue
        sock = n.inputs["Roughness"]
        for link in list(sock.links):
            nt.links.remove(link)
            changed = True
        if abs(sock.default_value - value) > 1e-6:
            sock.default_value = value
            changed = True
    return changed


def roughness_ok(mat, value=ROUGHNESS):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return True
    return all(not n.inputs["Roughness"].links and abs(n.inputs["Roughness"].default_value - value) <= 1e-6
               for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')


def _is_ours(mat):
    return bool(mat.get(MAT_TAG) or mat.get(BAKED_TAG)) or mat.name.startswith(LEGACY_PREFIX)


# Texture Tiles' layout and the temporary maps of its unwrap / bake (export/tiles.py,
# baking/tiles_bake.py): the add-on's own, never a scan UV
TILE_UVS = ("uv_tiles", "uv_final", "MCP_TILE_UV", "MCP_TILE_UNWRAP")    # uv_final: before 2026-12-14


def ours_uv(name):
    """A UV map the add-on makes (UV_camN, uv_normal, the tiles' maps)."""
    return name.startswith("UV_cam") or name == UV_NORMAL or name in TILE_UVS


def _scan_uv(obj, warnings):
    """The scan's UV map - the mesh's only one besides the addon's UV_camN, the bake
    target uv_normal and Texture Tiles' uv_tiles."""
    uvs = [u for u in obj.data.uv_layers if not ours_uv(u.name)]
    if not uvs:
        warnings.append("Mesh has no UV map - original scan textures skipped")
        return None
    if len(uvs) > 1:
        uv = next((u for u in uvs if u.active_render), uvs[0])
        warnings.append(f"Mesh has {len(uvs)} UV maps - the original scan uses '{uv.name}'")
        return uv.name
    return uvs[0].name


def _named(node, name):
    """Give a builder node its stable name - the key of material_layout.LAYOUT."""
    node.name = name
    return node


def baked_images(obj):
    """(BAo_, the original's normal) of the object - baked from its Bake Source (the baking
    module's data). The normal is BNo_ (its surface), or BNoG_ (generated from BAo_) when
    the object's Original Normal says so and BNoG_ exists."""
    d = getattr(obj, "multicamproject_bake", None)
    if d is None:
        return None, None
    bn = getattr(d, "bn_image", None)
    if getattr(d, "original_normal", 'BAKED') == 'GENERATED' and getattr(d, "bng_image", None):
        bn = d.bng_image
    try:                                # BAo_ as inpainted (06), when it was
        from ..baking import common
        ba = common.bao_source(obj)
    except ImportError:
        ba = getattr(d, "ba_image", None)
    return ba, bn


def generated_normal(obj):
    """BNp_ of the object (the normal generated from the projection's BAp_)."""
    d = getattr(obj, "multicamproject_bake", None)
    return getattr(d, "bnp_image", None)


def _route_of(obj):
    d = getattr(obj, "multicamproject_bake", None)
    return getattr(d, "route", 'MIXED')


def _build_normal_mix(b, baked_normal, bnp, mask):
    """BNo_ where the mask is 0, BNp_ where it is 1 (a plain mix, as Bake Final makes NOR_),
    so painting VCMix alpha shows the normals too. A missing one is the surface's own."""
    f = b.t.nodes["BAKED"]
    geo = None
    if baked_normal is None or bnp is None:
        geo = _named(b.n("ShaderNodeNewGeometry", (700, -936), f),
                     "Surface Normal").outputs["Normal"]
    gen = geo
    if bnp is not None:
        uv = b.t.nodes.get("Baked UV") or _named(
            b.n("ShaderNodeUVMap", (29, -300), f, uv_map=UV_NORMAL), "Baked UV")
        tex = _named(b.n("ShaderNodeTexImage", (400, -636), f, image=bnp), GENERATED_NORMAL)
        tex.label = "BNp (Projection Normal)"
        b.link(uv.outputs["UV"], tex.inputs["Vector"])
        nm = _named(b.n("ShaderNodeNormalMap", (700, -636), f, space='TANGENT', uv_map=UV_NORMAL),
                    "Generated Normal Map")
        b.link(tex.outputs["Color"], nm.inputs["Color"])
        gen = nm.outputs["Normal"]
    f = b.t.nodes["BLEND"]
    mix = _named(b.n("ShaderNodeMix", (620, -300), f, data_type="VECTOR"), "Normal Mix")
    b.link(mask, mix.inputs[0])
    b.link(baked_normal if baked_normal is not None else geo, gn_builder._sock(mix.inputs, "A"))
    b.link(gen, gn_builder._sock(mix.inputs, "B"))
    norm = _named(b.vmath("NORMALIZE", gn_builder._sock(mix.outputs, "Result"), None,
                          (800, -300), f), "Normal Mix Normalize")
    return norm.outputs["Vector"]


def _build_route(b, obj, baked, cover, vcmask):
    """ROUTE frame: the object's Bake Route as two Values (set_route), o = Use Original,
    p = Use Projection. Returns (BAKED color, color mask, normal mask):
        color mask  = p x (o ? VCMix mask : camera cover)
                      Original 0 / Projection: where a camera sees it / Mixed: VCMix alpha
        BAKED color = o ? BAo_ : grey (From Projection ignores the original)
        normal mask = o ? color mask : 1 (BNo_ -> BNp_; From Projection: BNp_ alone)"""
    f = _named(b.frame("ROUTE", (-150, 900)), "ROUTE")
    o_val, p_val = ROUTE_VALUES.get(_route_of(obj), (1.0, 1.0))
    o = _named(b.n("ShaderNodeValue", (0, 0), f), USE_ORIGINAL)
    o.label = "Use Original (Bake Route)"
    o.outputs[0].default_value = o_val
    p = _named(b.n("ShaderNodeValue", (0, -120), f), USE_PROJECTION)
    p.label = "Use Projection (Bake Route)"
    p.outputs[0].default_value = p_val
    sel = _named(b.n("ShaderNodeMix", (200, 0), f, data_type="FLOAT"), "Route Mask Select")
    sel.label = "cover / VCMix mask"
    b.link(o.outputs[0], sel.inputs[0])
    b.link(cover, gn_builder._sock(sel.inputs, "A"))
    b.link(vcmask, gn_builder._sock(sel.inputs, "B"))
    mask = _named_math(b, "Route Mask", "MULTIPLY", gn_builder._sock(sel.outputs, "Result"),
                       p.outputs[0], (400, 0), "Route Mask", f)
    grey = _named(b.n("ShaderNodeRGB", (200, -250), f), "Original Off")
    grey.label = "Original off (grey)"
    grey.outputs[0].default_value = (0.5, 0.5, 0.5, 1.0)
    col = _named(b.n("ShaderNodeMix", (400, -250), f, data_type="RGBA"), "Route Original")
    b.link(o.outputs[0], col.inputs[0])
    b.link(grey.outputs[0], gn_builder._sock(col.inputs, "A"))
    b.link(baked, gn_builder._sock(col.inputs, "B"))
    nmask = _named(b.n("ShaderNodeMix", (600, 0), f, data_type="FLOAT"), "Route Normal Mask")
    b.link(o.outputs[0], nmask.inputs[0])
    gn_builder._sock(nmask.inputs, "A").default_value = 1.0
    b.link(mask, gn_builder._sock(nmask.inputs, "B"))
    return (gn_builder._sock(col.outputs, "Result"), mask,
            gn_builder._sock(nmask.outputs, "Result"))


def set_route(obj):
    """MCP_ follows the object's Bake Route (its two ROUTE Values) - no rebuild."""
    mat = data(obj).material if hasattr(obj, "multicamproject_cam") else None
    if mat is None or mat.node_tree is None:
        return
    for name, v in zip((USE_ORIGINAL, USE_PROJECTION),
                       ROUTE_VALUES.get(_route_of(obj), (1.0, 1.0))):
        n = mat.node_tree.nodes.get(name)
        if n is not None and abs(n.outputs[0].default_value - v) > 1e-6:
            n.outputs[0].default_value = v


@contextmanager
def route_override(obj, route):
    """MCP_ shows `route` for a moment (BAp_ is rendered as From Projection)."""
    mat = data(obj).material if hasattr(obj, "multicamproject_cam") else None
    nodes = mat.node_tree.nodes if mat is not None and mat.node_tree else None
    saved = []
    try:
        if nodes is not None:
            for name, v in zip((USE_ORIGINAL, USE_PROJECTION), ROUTE_VALUES[route]):
                n = nodes.get(name)
                if n is not None:
                    saved.append((n, n.outputs[0].default_value))
                    n.outputs[0].default_value = v
        yield
    finally:
        for n, v in saved:
            n.outputs[0].default_value = v


def _build_baked(b, ba, bn):
    """BAKED frame: BAo_ (the albedo baked from the Original) on uv_normal, flat grey
    before a bake. Returns (color, normal or None) - BNo_ through a tangent Normal Map."""
    f = _named(b.frame("BAKED", (-1730, 411)), "BAKED")
    uv = None
    if ba is not None or bn is not None:
        uv = _named(b.n("ShaderNodeUVMap", (29, -300), f, uv_map=UV_NORMAL), "Baked UV")
    if ba is None:
        rgb = _named(b.n("ShaderNodeRGB", (851, -36), f, label="Not baked from a source"), NO_BAKE)
        rgb.outputs[0].default_value = (0.5, 0.5, 0.5, 1.0)
        col = rgb.outputs[0]
    else:
        tex = _named(b.n("ShaderNodeTexImage", (400, -36), f, image=ba), BAKED_ALBEDO)
        tex.label = "BAo (Original Albedo)"
        b.link(uv.outputs["UV"], tex.inputs["Vector"])
        col = tex.outputs["Color"]
    if bn is None:
        return col, None
    tex = _named(b.n("ShaderNodeTexImage", (400, -336), f, image=bn), BAKED_NORMAL)
    tex.label = "BNo (Original Normal)"
    b.link(uv.outputs["UV"], tex.inputs["Vector"])
    nm = _named(b.n("ShaderNodeNormalMap", (700, -336), f, space='TANGENT', uv_map=UV_NORMAL),
                "Baked Normal Map")
    b.link(tex.outputs["Color"], nm.inputs["Color"])
    return col, nm.outputs["Normal"]


def _weighted(b, f, ws, cams, x, name):
    """sum(w_i * photo_i) / sum(w_i) over one layer's cameras; returns (color, sum)."""
    acc, tot = None, None
    for w, (i, tex) in zip(ws, cams):
        y = -50 - (i - 1) * 300
        sc = _named(b.vmath("SCALE", tex.outputs["Color"], None, (x, y), f), f"Cam{i} Scale")
        b.link(w, sc.inputs["Scale"])
        if acc is None:
            acc = sc.outputs[0]
        else:
            acc = _named(b.vmath("ADD", acc, sc.outputs[0], (x + 250, y), f), f"Cam{i} Add").outputs[0]
        if tot is None:
            tot = w
        else:
            tot = b.math("ADD", tot, w, (x + 250, y - 150), parent=f)
            _named(tot.node, f"Cam{i} Weight Sum")
    mx =b.math("MAXIMUM", tot, 1e-6, (x + 450, -950), parent=f)
    _named(mx.node, f"{name} Max")
    inv = b.math("DIVIDE", 1.0, mx, (x + 600, -950), parent=f)
    _named(inv.node, f"{name} Inverse")
    norm = _named(b.vmath("SCALE", acc, None, (x + 750, -450), f), f"{name} cameras")
    norm.label = f"{name} cameras"
    b.link(inv, norm.inputs["Scale"])
    return norm.outputs[0], tot


def _named_math(b, name, *args, **kw):
    out = b.math(*args, **kw)
    _named(out.node, name)
    return out


def _paint_tex_node(b, f, obj, kind, loc):
    """The object's CMX1_ / CMX2_ / MSK_ on uv_normal: (color, alpha), None without that
    image."""
    from . import paint_tex
    img = paint_tex.get(obj, kind) if obj is not None else None
    if img is None:
        return None
    paint_tex.setup_image(img)
    uv = b.t.nodes.get("Paint UV") or _named(
        b.n("ShaderNodeUVMap", (loc[0] - 250, loc[1]), f, uv_map=UV_NORMAL), "Paint UV")
    tex = _named(b.n("ShaderNodeTexImage", loc, f, image=img), paint_tex.node_name(kind))
    tex.label = f"{kind} (painted)"
    b.link(uv.outputs["UV"], tex.inputs["Vector"])
    return tex.outputs["Color"], tex.outputs["Alpha"]


def _toggled(b, f, toggle, vertex, painted, data_type, name, loc):
    """The vertex layer (toggle 0) or the paint texture (toggle 1)."""
    mx = _named(b.n("ShaderNodeMix", loc, f, data_type=data_type), name)
    b.link(toggle, mx.inputs[0])
    b.link(vertex, gn_builder._sock(mx.inputs, "A"))
    b.link(painted, gn_builder._sock(mx.inputs, "B"))
    return gn_builder._sock(mx.outputs, "Result")


def _build_projection(b, n, obj=None):
    """PROJECTION frame: cameras 1-3 weighted by VCMix, 4-6 by VCMix2 (each normalised).
    Cameras 1-3 win (VCMix on top): s1 = sum(VCMix), w2 = sum(VCMix2) x (1 - s1), color =
    (s1 x cams 1-3 + w2 x cams 4-6) / (s1 + w2) - no dark seams at soft edges. Blend
    mask = VCMix alpha x VCMix2 alpha x (s1 + w2): erasing either alpha, or no camera
    covering the face, shows the scan.
    Paint Textures (paint_tex, version 5), the Paint Textures Value at 1: CMX1_ / CMX2_
    replace VCMix / VCMix2 R, G, B (their sums count / paint_tex.HEAD), MSK_ G picks between
    the groups instead of "1-3 on top" (w1 = (1 - G) x s1, w2 = G x s2, the cover is
    max(s1, s2): a stroke into a group that never covered there must not dip it) and
    1 - MSK_ R is the blend mask instead of the alphas. No alpha is read.
    Returns (color, blend mask, camera cover)."""
    from . import paint_tex
    f = _named(b.frame("PROJECTION", (-1730, 1500)), "PROJECTION")
    tog = _named(b.n("ShaderNodeValue", (-300, -1700), f), paint_tex.TOGGLE)
    tog.label = "Paint Textures"
    tog.outputs[0].default_value = 1.0 if obj is None or paint_tex.mode(obj) == 'TEXTURE' else 0.0
    toggle = tog.outputs[0]
    texs = []
    for i in range(1, n + 1):
        y = -50 - (i - 1) * 300
        uvn = _named(b.n("ShaderNodeUVMap", (50, y), f, uv_map=f"UV_cam{i}"), f"CamUV_{i}")
        tex = _named(b.n("ShaderNodeTexImage", (300, y), f, extension="CLIP"), f"CamTex_{i}")
        tex.label = f"Cam {i}"
        b.link(uvn.outputs["UV"], tex.inputs["Vector"])
        texs.append((i, tex))
    layers = []
    for layer, name in enumerate(gn_builder.LAYERS):
        cams = texs[layer * 3:layer * 3 + 3]
        if not cams:
            break
        vc = _named(b.n("ShaderNodeVertexColor", (350, -950 - layer * 250), f, layer_name=name),
                    f"{name} Attribute")
        sepc = _named(b.n("ShaderNodeSeparateColor", (550, -950 - layer * 250), f), f"{name} Separate")
        weights = vc.outputs["Color"]
        painted = _paint_tex_node(b, f, obj, f"CMX{layer + 1}", (0, -1900 - layer * 350))
        if painted is not None:     # CMXk_ instead of the vertex layer
            weights = _toggled(b, f, toggle, weights, painted[0], "RGBA", f"CMX{layer + 1} or {name}",
                               (400, -1900 - layer * 350))
        b.link(weights, sepc.inputs[0])
        ws = [sepc.outputs[k] for k in ("Red", "Green", "Blue")]
        if layer == 0:      # R, G, B fan out to many nodes: one reroute each keeps it readable
            routed = []
            for k, w in enumerate(ws):
                r = _named(b.n("NodeReroute", (700, -950 - k * 25), f), f"{name} {'RGB'[k]}")
                b.link(w, r.inputs[0])
                routed.append(r.outputs[0])
            ws = routed
        col, _tot = _weighted(b, f, ws, cams, 700 + layer * 1000, name)
        layers.append((col, vc, ws, painted))
    color, vc1, ws1, _cmx1 = layers[0]
    mask = vc1.outputs["Alpha"]
    textured = any(lay[3] is not None for lay in layers)
    msk = _paint_tex_node(b, f, obj, "MSK", (0, -2600)) if textured else None
    msk_r = msk_g = None
    if msk is not None:
        sep = _named(b.n("ShaderNodeSeparateColor", (250, -2600), f), "MSK Separate")
        b.link(msk[0], sep.inputs[0])
        msk_r, msk_g = sep.outputs["Red"], sep.outputs["Green"]
    # the textures' weights sum to HEAD where a camera fully shows: count them / HEAD
    scale = None
    if textured:
        scale = _named_math(b, "Paint Weight Scale", "MULTIPLY_ADD", toggle,
                            1.0 / paint_tex.HEAD - 1.0, (2550, -1700), "Paint Weight Scale", f)
        scale.node.inputs[2].default_value = 1.0

    def layer_sum(ws, y, label):
        a = _named_math(b, f"{label} A", "ADD", ws[0], ws[1], (2700, y), parent=f)
        if scale is None:
            t = _named_math(b, label, "ADD", a, ws[2], (2850, y), label, f)
        else:
            t = _named_math(b, f"{label} Sum", "ADD", a, ws[2], (2850, y), parent=f)
            t = _named_math(b, label, "MULTIPLY", t, scale, (2950, y), label, f)
        t.node.use_clamp = True
        return t

    s1 = layer_sum(ws1, -1200, "1-3 Cover")
    cover = s1                  # where the cameras see the face (From Projection's mask)

    def painted_mask(alpha, loc):
        """1 - MSK_ R instead of the vertex alphas."""
        if msk_r is None:
            return alpha
        inv = _named_math(b, "MSK Projected", "SUBTRACT", 1.0, msk_r, (loc[0] - 150, loc[1]),
                          "1 - MSK R", f)
        return _toggled(b, f, toggle, alpha, inv, "FLOAT", "MSK or Vertex", loc)

    if len(layers) > 1:
        col2, vc2, ws2, _cmx2 = layers[1]
        s2 = layer_sum(ws2, -1400, "4-6 Weight")
        free = _named_math(b, "1-3 Uncovered", "SUBTRACT", 1.0, s1, (3050, -1300), parent=f)
        w2 = _named_math(b, "4-6 Share", "MULTIPLY", s2, free, (3200, -1400),
                         "4-6 Share (1-3 on top)", f)
        w1 = s1
        if msk_g is not None:   # the paint textures: MSK_ G picks the group
            g_inv = _named_math(b, "MSK 1-3", "SUBTRACT", 1.0, msk_g, (3050, -1600), "1 - MSK G", f)
            w1t = _named_math(b, "1-3 by MSK", "MULTIPLY", s1, g_inv, (3200, -1600), "1-3 by MSK G", f)
            w2t = _named_math(b, "4-6 by MSK", "MULTIPLY", s2, msk_g, (3200, -1800), "4-6 by MSK G", f)
            w1 = _toggled(b, f, toggle, s1, w1t, "FLOAT", "1-3 Weight", (3350, -1600))
            w2 = _toggled(b, f, toggle, w2, w2t, "FLOAT", "4-6 Weight by Group", (3350, -1800))
        both = _named_math(b, "Cameras Cover", "ADD", w1, w2, (3350, -1300), "Cameras Cover", f)
        both.node.use_clamp = True
        cover = both
        if msk_g is not None:
            top = _named_math(b, "Groups Cover", "MAXIMUM", s1, s2, (3350, -2000), "max(s1, s2)", f)
            cover = _toggled(b, f, toggle, both, top, "FLOAT", "Cover by Group", (3500, -2000))
        safe = _named_math(b, "Cameras Cover Max", "MAXIMUM", both, 1e-6, (3500, -1300), parent=f)
        share = _named_math(b, "4-6 Fraction", "DIVIDE", w2, safe, (3650, -1300), "4-6 Fraction", f)
        mx = _named(b.n("ShaderNodeMix", (3800, -450), f, data_type="RGBA"), "VCMix on top")
        mx.label = "VCMix on top"
        b.link(share, mx.inputs[0])
        b.link(color, gn_builder._sock(mx.inputs, "A"))
        b.link(col2, gn_builder._sock(mx.inputs, "B"))
        color = gn_builder._sock(mx.outputs, "Result")
        # nothing covers the face (1-3 cleared, 4-6 do not see it): the scan shows
        alphas = _named_math(b, "Both Alphas", "MULTIPLY", mask, vc2.outputs["Alpha"],
                             (3650, -1100), "VCMix a x VCMix2 a", f)
        alphas = painted_mask(alphas, (3650, -1600))
        mask = _named_math(b, "Blend Mask", "MULTIPLY", alphas, cover, (3800, -1200), "Blend Mask", f)
    else:
        mask = painted_mask(mask, (3650, -1600))
    return color, mask, cover


def _place(nt, kept):
    """Node positions: where the node stood before this rebuild (the user's arrangement),
    else material_layout.LAYOUT, else the builder's own spot."""
    from .material_layout import LAYOUT
    for node in nt.nodes:
        loc = kept.get(node.name) or LAYOUT.get(node.name)
        if loc is not None:
            node.location = loc


def build_material(obj, warnings=None):
    """(Re)build MCP_<name> in place. Keeps where the nodes stand (by name - a node the
    rebuild adds takes its place from material_layout)."""
    warnings = [] if warnings is None else warnings
    mat = ensure_own_material(obj)
    kept = {}
    if mat.use_nodes and mat.get(MAT_VERSION_KEY, 0) >= LAYOUT_VERSION:
        # older builds named their nodes Math.012 etc.: those names mean nothing now
        kept = {n.name: tuple(n.location) for n in mat.node_tree.nodes}
    mat[MAT_TAG] = True
    mat[MAT_VERSION_KEY] = MAT_VERSION
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    b = B(nt)
    out = _named(b.n("ShaderNodeOutputMaterial", (1200, 0)), "Material Output")
    bsdf = _named(b.n("ShaderNodeBsdfPrincipled", (900, 0)), "Principled BSDF")
    bsdf.inputs["Roughness"].default_value = ROUGHNESS
    b.link(bsdf.outputs[0], out.inputs["Surface"])

    baked, normal = _build_baked(b, *baked_images(obj))
    projected, vcmask, cover = _build_projection(b, slot_count(data(obj)), obj)
    baked, mask, nmask = _build_route(b, obj, baked, cover, vcmask)

    # 0 = baked, 1 = projected
    f = _named(b.frame("BLEND", (-150, 250)), "BLEND")
    mix = _named(b.n("ShaderNodeMix", (620, -40), f, data_type="RGBA"), "Blend Mix")
    b.link(mask, mix.inputs[0])
    b.link(baked, gn_builder._sock(mix.inputs, "A"))
    b.link(projected, gn_builder._sock(mix.inputs, "B"))
    b.link(gn_builder._sock(mix.outputs, "Result"), bsdf.inputs["Base Color"])
    bnp = generated_normal(obj)
    if normal is not None or bnp is not None:
        b.link(_build_normal_mix(b, normal, bnp, nmask), bsdf.inputs["Normal"])
    # the slot cameras' photos right away: a rebuild (e.g. after Bake from Source) must
    # not wait for apply_slots
    fill_cam_images(obj, mat)
    if not getattr(getattr(obj, "multicamproject_bake", None), "show_normal", True):
        for n in nt.nodes:          # its EXPORT row's normal toggle is off: flat
            if n.type == 'NORMAL_MAP':
                n.inputs["Strength"].default_value = 0.0
    _place(nt, kept)
    from ... import quality
    quality.sync_material(mat)      # Preview: its Emission output active
    return mat


def fill_cam_images(obj, mat=None):
    """CamTex_1..n of MCP_ show the slot cameras' photos (an Image Texture without an image
    renders pink in Cycles). Returns the slots whose camera has no usable image."""
    mat = mat or data(obj).material
    if mat is None or mat.node_tree is None:
        return []
    missing = []
    for i, cam in enumerate(get_slots(data(obj)), 1):
        tex = mat.node_tree.nodes.get(f"CamTex_{i}")
        if tex is None or cam is None:
            continue
        img = cam_image(cam)
        if quality.full(tex.image) != img:
            tex.image = img
        tex.label = f"Cam {i}: {cam.name}"
        if img is None or not image_ok(img):
            missing.append(i)
    return missing


def _baked_ok(nodes, obj):
    """The BAKED frame shows the object's current BA_ / BN_ (or grey without BA_), and
    PROJECTION its paint textures."""
    from . import paint_tex
    for kind in paint_tex.KINDS:        # a paint texture node exactly for each paint texture
        pn = nodes.get(paint_tex.node_name(kind))
        if (quality.full(pn.image) if pn is not None else None) != paint_tex.get(obj, kind):
            return False
    ba, bn = baked_images(obj)
    if ba is None:
        return nodes.get(NO_BAKE) is not None
    tex, ntex = nodes.get(BAKED_ALBEDO), nodes.get(BAKED_NORMAL)
    gtex = nodes.get(GENERATED_NORMAL)
    full = quality.full                 # a Light Preview copy counts as its image
    return (tex is not None and full(tex.image) == ba
            and (full(ntex.image) if ntex is not None else None) == bn
            and (full(gtex.image) if gtex is not None else None) == generated_normal(obj))


def _material_ok(mat, n, obj=None):
    """Built for exactly `n` cameras (CamTex_1..n, no CamTex_n+1) and, with `obj`, for its
    BA_ / BN_."""
    if mat is None or not mat.node_tree or mat.get(MAT_VERSION_KEY) != MAT_VERSION:
        return False
    nodes = mat.node_tree.nodes
    return (all(nodes.get(f"CamTex_{i}") for i in range(1, n + 1)) and not nodes.get(f"CamTex_{n + 1}")
            and (obj is None or _baked_ok(nodes, obj)))


def ensure_material(obj):
    """Each object owns its MCP_<name> (see ownership below), built for its camera count."""
    mat = ensure_own_material(obj)
    if not _material_ok(mat, slot_count(data(obj)), obj):
        mat = build_material(obj)
    data(obj).material = mat
    return mat


# ---------------------------------------------------------------- ownership
# An object owns the MCP_ its multicamproject_cam.material points to (and the MAT_ its
# multicamproject_bake.material points to). A duplicate (Shift+D) points to the same one:
# the object named after it wins, else the first by name. Remesh originals and objects in
# no collection (deleted, not purged yet) never own one. Nothing is stored on the material
# itself: an ID property there would keep a deleted object alive.

def _originals():
    """Remesh originals and picked high polys (every Bake Source): they own no MCP_/MAT_."""
    out = set()
    for o in bpy.data.objects:
        if o.type == 'MESH' and hasattr(o, "multicamproject_bake"):
            d = o.multicamproject_bake
            out.update((d.source, getattr(d, "bake_source", None)))
    return out - {None}


def owners(ptr, name_fn):
    """{material: owner object} of every material an object points to through `ptr(obj)`.
    `name_fn(obj)`: the name that material should have."""
    skip = _originals()
    users = {}
    for o in bpy.data.objects:
        if o.type != 'MESH' or o.library or o in skip or not o.users_collection:
            continue
        m = ptr(o)
        if m is not None:
            users.setdefault(m, []).append(o)
    return {m: next((o for o in objs if name_fn(o) == m.name), None) or min(objs, key=lambda o: o.name)
            for m, objs in users.items()}


def mcp_pointer(obj):
    d = getattr(obj, "multicamproject_cam", None)
    m = d.material if d is not None else None
    return m if m is not None and m.get(MAT_TAG) else None


def mat_pointer(obj):
    d = getattr(obj, "multicamproject_bake", None)
    m = d.material if d is not None else None
    return m if m is not None and m.get(BAKED_TAG) else None


def baked_name(obj):
    """MAT_<name> (the baking module's naming scheme when it is there)."""
    try:
        from ..baking.common import mat_name
    except ImportError:
        return f"{OLD_PREFIX}{obj.name}"
    return mat_name(obj)


def claim_name(idb, want, coll):
    """Give `idb` the name `want`; an ID already holding it steps aside (<want>_stale)."""
    if idb.name == want:
        return
    other = coll.get(want)
    if other is not None and other is not idb:
        other.name = want + "_stale"
    idb.name = want


def own_material(obj):
    """obj's MCP_: the one it points to when it owns it, else the one named after it that
    no other object owns. None when it has none (new, or a duplicate's)."""
    own = owners(mcp_pointer, material_name)
    m = mcp_pointer(obj)
    if m is not None and own.get(m) is obj:
        return m
    m = bpy.data.materials.get(material_name(obj))
    if m is not None and m.get(MAT_TAG) and own.get(m) in (None, obj):
        return m
    return None


def ensure_own_material(obj):
    """obj's own MCP_, named after it: its own (renamed after the object), a copy of the
    original's on a duplicate (node layout kept), or a new one."""
    mat = own_material(obj)
    if mat is None:
        src = mcp_pointer(obj)
        mat = src.copy() if src is not None else bpy.data.materials.new(material_name(obj))
    mat[MAT_TAG] = True
    claim_name(mat, material_name(obj), bpy.data.materials)
    data(obj).material = mat
    return mat


def own_baked(obj):
    """obj's MAT_ when it owns the one it points to, else None."""
    m = mat_pointer(obj)
    return m if m is not None and owners(mat_pointer, baked_name).get(m) is obj else None


def shared_mesh(obj):
    return obj.data.users > 1 and sum(o.data == obj.data for o in bpy.data.objects) > 1


def keeps_scan(obj):
    """Only an object without a Bake Source keeps its scan materials (after MCP_ / MAT_):
    it may still become one (0C Remesh makes it the original). A Remesh copy or a picked
    low poly bakes BA_ from its source - the scan's materials and UVs mean nothing there."""
    d = getattr(obj, "multicamproject_bake", None)
    return d is None or getattr(d, "bake_source", None) is None


def arrange_slots(obj, head):
    """Material slots = `head` (MCP_, MAT_), then the scan materials in their order (only
    while keeps_scan). Other add-on materials (a duplicate's, MATMCP_) and empty slots go.
    The faces' material index and uv_index follow their material. Returns True when the
    slots changed. A mesh shared by several objects is left alone (its slots are every
    user's)."""
    me = obj.data
    slots = obj.material_slots
    cur = [s.material for s in slots]
    scan = []
    for m in cur if keeps_scan(obj) else ():
        if m is not None and m not in head and not _is_ours(m) and m not in scan:
            scan.append(m)
    new = list(head) + scan
    if cur == new and all(s.link == 'DATA' for s in slots):
        return False
    if shared_mesh(obj):
        return False
    remap = np.array([new.index(m) if m in new else 0 for m in cur] or [0], dtype=np.int32)
    n = len(me.polygons)
    mi = np.empty(n, dtype=np.int32)
    me.polygons.foreach_get("material_index", mi)
    mi = remap[np.clip(mi, 0, len(remap) - 1)]
    attr = me.attributes.get(UV_INDEX)
    ui = None
    if attr is not None and attr.domain == 'FACE' and attr.data_type == 'INT':
        ui = np.empty(n, dtype=np.int32)
        attr.data.foreach_get("value", ui)
        inside = (ui >= 0) & (ui < len(cur))
        ui[inside] = remap[ui[inside]]
    for s in slots:
        if s.link == 'OBJECT':
            s.material = None
            s.link = 'DATA'
    me.materials.clear()
    for m in new:
        me.materials.append(m)
    me.polygons.foreach_set("material_index", mi)
    if ui is not None:
        me.attributes[UV_INDEX].data.foreach_set("value", ui)
    me.update()
    obj.active_material_index = 0
    return True


def _remove_legacy(obj):
    """Drop the Convert Material button's modifier (and its group once unused)."""
    for m in [m for m in obj.modifiers if m.type == 'NODES' and m.node_group
              and m.node_group.name == gn_builder.MATINDEX]:
        obj.modifiers.remove(m)
    ng = bpy.data.node_groups.get(gn_builder.MATINDEX)
    if ng and ng.users == 0:
        bpy.data.node_groups.remove(ng)


# set by the baking module: obj -> its own MAT_ (made when missing, a duplicate's released)
BAKED_HOOK = None


def head_materials(obj):
    """The slots every projection object starts with: MCP_, then MAT_ (always, with the
    baking module; else once it has one)."""
    baked = BAKED_HOOK(obj) if BAKED_HOOK is not None else own_baked(obj)
    return [ensure_own_material(obj)] + ([baked] if baked is not None else [])


def place_material(obj):
    """MCP_<name> in slot 1, MAT_<name> in slot 2, the scan materials after them (see
    keeps_scan). A MATMCP_ or another object's MCP_/MAT_ leaves the slots (MATMCP_ is
    deleted)."""
    legacy = bpy.data.materials.get(LEGACY_PREFIX + obj.name)
    head = head_materials(obj)
    mat = head[0]
    arrange_slots(obj, head)
    if legacy and legacy.users == 0:
        bpy.data.materials.remove(legacy)
    obj.active_material_index = 0
    return mat


def write_uv_index(obj):
    """uv_index (face, int) = the face's scan material slot: Remesh gives the original its
    scan materials back with it (remesh.workflow.repair_original). Faces on slot 1 - after
    Bake Camera Mixture - keep their value."""
    me = obj.data
    n = len(me.polygons)
    mi = np.empty(n, dtype=np.int32)
    me.polygons.foreach_get("material_index", mi)
    old = np.zeros(n, dtype=np.int32)
    attr = me.attributes.get(UV_INDEX)
    if attr is not None and attr.domain == 'FACE' and attr.data_type == 'INT':
        attr.data.foreach_get("value", old)
    elif attr is not None:          # e.g. the 2D corner version baked from the old modifier
        if attr.domain == 'CORNER' and attr.data_type == 'FLOAT2':
            buf = np.empty(len(me.loops) * 2, dtype=np.float32)
            attr.data.foreach_get("vector", buf)
            starts = np.empty(n, dtype=np.int32)
            me.polygons.foreach_get("loop_start", starts)
            old = buf[starts * 2].round().astype(np.int32)
        me.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = me.attributes.new(UV_INDEX, 'INT', 'FACE')
    attr.data.foreach_set("value", np.where(mi == 0, old, mi))


def combine_materials(obj):
    """Setup/Reload All step: MCP_ + MAT_ in the slots, MCP_ rebuilt.
    Returns a list of warning strings."""
    warnings = []
    _remove_legacy(obj)
    place_material(obj)
    if keeps_scan(obj):
        write_uv_index(obj)
    data(obj).material = build_material(obj, warnings)
    return warnings


# ---------------------------------------------------------------- modifier

def get_modifier(obj):
    mod = obj.modifiers.get(MOD_NAME)
    if mod and mod.type == 'NODES':
        return mod
    for m in obj.modifiers:
        if m.type == 'NODES' and gn_builder.is_main(m.node_group):
            return m
    return None


# the add-on's own modifiers that belong above the projection (remesh.workflow DECIMATE /
# SNAP, remesh.core _TEMP_MOD, baking.engine SUBDIV - named here, the modules are optional)
OWN_ABOVE = {"Decimate", "Snap to Source", "_MCP_PolyCut", "MCP_BAKE_SUBDIV"}


def foreign_above(obj):
    """Other add-ons' / hand-made modifiers shown above the projection, e.g. MeshBuildTimelapse's
    playback: what they make (a build stage at this frame) is what gets projected, painted
    and read back - not the mesh, so reads stop matching it and paint moves with the frame."""
    mod = get_modifier(obj)
    if mod is None:
        return []
    mods = list(obj.modifiers)
    return [m for m in mods[:mods.index(mod)] if m.show_viewport and m.name not in OWN_ABOVE]


def move_below(obj, mods):
    """`mods` to the end of the stack, after the projection (GN-Final, which keeps itself
    last, stays after them). Through the data API, in their order."""
    for m in mods:
        obj.modifiers.move(list(obj.modifiers).index(m), len(obj.modifiers) - 1)
    try:
        from ..baking import gn_final
        fin = gn_final.get_modifier(obj)
    except ImportError:
        fin = None
    if fin is not None:
        obj.modifiers.move(list(obj.modifiers).index(fin), len(obj.modifiers) - 1)
    obj.update_tag()


LENS_SHIFT_BIG = 0.5    # a lens shift past half the photo: worth a look at the calibration


def lens_shift(cam):
    """The camera's lens shift (x, y) in photo widths - from the photogrammetry calibration
    (principal point off the photo center); the projection uses it as Blender's view does."""
    cd = cam.data if cam is not None else None
    return (cd.shift_x, cd.shift_y) if cd is not None and cam.type == 'CAMERA' else (0.0, 0.0)


KEEP_INPUTS = ("Mode", "Previous Bake", "Occlusion")
_OLD_NAMES = {"Previous Bake": "Original Blend"}    # before the 2026-09-24 rename


def _read_keep(mod):
    keep = {}
    if mod and mod.node_group:
        for k in KEEP_INPUTS:
            for name in (k, _OLD_NAMES.get(k)):
                try:
                    keep[k] = get_input(mod, name)
                    break
                except (KeyError, AttributeError, TypeError):
                    pass
    return keep


def keep_mode(obj, remember=True):
    """The projection Mode is a menu: its stored value can end up matching no item (blank)
    - GN-CameraProject then outputs no geometry and a bake finds "no UV map". A valid Mode
    is remembered on the object (`remember`), a blank one gets the remembered Mode back.
    Returns the Mode now ('' = still blank)."""
    mod = get_modifier(obj)
    if mod is None or mod.node_group is None:
        return ""
    try:
        cur = get_input(mod, "Mode")
    except (KeyError, AttributeError, TypeError):
        return ""
    d = data(obj)
    if cur in MODES:
        if remember and d.mode_name != cur:
            d.mode_name = cur
        return cur
    if d.mode_name in MODES:
        try:
            set_input(mod, "Mode", d.mode_name)
            cur = get_input(mod, "Mode")
        except (KeyError, AttributeError, TypeError):
            pass
        if cur in MODES:
            print(f"[MultiCamProject] '{obj.name}': projection Mode was blank - {cur} put back")
    return cur if cur in MODES else ""


def _write_keep(mod, keep):
    for k, v in keep.items():
        if k == "Mode" and v not in MODES:
            continue            # never write a blank Mode back over a good one
        try:
            if get_input(mod, k) != v:
                set_input(mod, k, v)
        except (KeyError, AttributeError, TypeError):
            pass


def _setup_objects(exclude=None):
    return [o for o in bpy.data.objects
            if o is not exclude and o.type == 'MESH' and data(o).is_setup and get_modifier(o)]


def ensure_modifier(obj):
    """The object's modifier on the group for its slot count, with the groups up to date.
    The groups are shared (and all use the single-camera group): a rebuild resets every
    object's inputs and breaks its lens drivers, so every group in use is rebuilt and all
    other set-up objects get their settings back and are rewired too."""
    mod = get_modifier(obj)
    n = slot_count(data(obj))
    others = _setup_objects(exclude=obj)
    counts = {n} | {slot_count(data(o)) for o in others}
    rebuilt = not all(gn_builder.up_to_date(k) for k in counts)
    others = [(o, _read_keep(get_modifier(o))) for o in others] if rebuilt else []
    keep = _read_keep(mod)
    for k in counts - {n}:
        gn_builder.ensure_node_groups(k)
    main = gn_builder.ensure_node_groups(n)
    if mod is None:
        mod = obj.modifiers.new(MOD_NAME, 'NODES')
        rebuilt = True      # a fresh modifier's Mode menu needs the update below too
    if wrapper.ensure(obj, mod, main):
        rebuilt = True      # other group: its Mode menu needs the update below too
    if rebuilt:
        # a rebuilt group's Mode menu has no items until the next update - restoring
        # "Sharp" before that fails silently
        bpy.context.view_layer.update()
    _write_keep(mod, keep)
    if others:
        # the others' wrappers still mirror the old groups: their Mode menu has no items,
        # so writing "Sharp" / "Smooth" there fails silently and apply_slots would then
        # read the blank value back. Rebuild their wrappers, update once, then restore.
        for o, _k in others:
            wrapper.ensure(o, get_modifier(o), gn_builder.ensure_node_groups(slot_count(data(o))))
        bpy.context.view_layer.update()
    for o, k in others:     # groups are up to date now, so this does not recurse
        _write_keep(get_modifier(o), k)
        apply_slots(o, bpy.context.scene)
        keep_mode(o)
    keep_mode(obj)
    return mod


def ident(ng, name):
    for it in ng.interface.items_tree:
        if getattr(it, "in_out", None) == "INPUT" and it.name == name:
            return it.identifier
    raise KeyError(name)


def required_inputs(n):
    return ("Material", "Mode", "Previous Bake", "Occlusion") + tuple(
        f"{k} {i}" for i in range(1, n + 1)
        for k in ("Camera", "Focal", "Sensor", "Aspect", "Ortho", "Ortho Scale",
                  "Lens Shift X", "Lens Shift Y")) + tuple(
        f"UV Shift Cam{i}" for i in range(1, n + 1))


def missing_inputs(ng, n):
    """Inputs apply_slots needs (for `n` slots) but a hand-edited group no longer has."""
    names = {it.name for it in ng.interface.items_tree
             if getattr(it, "in_out", None) == "INPUT"}
    return [k for k in required_inputs(n) if k not in names]


def input_socket(mod, name):
    """Blender 5.2: modifier inputs live on mod.properties.inputs.<Socket_N>.
    Returns the RNA holder with `.value` (plain inputs only - see get_input)."""
    return getattr(mod.properties.inputs, ident(mod.node_group, name))


def get_input(mod, name):
    """Plain inputs from the modifier, ID inputs (Material, Camera N) from its wrapper."""
    s = wrapper.id_socket(mod, name)
    return input_socket(mod, name).value if s is None else s.default_value


def set_input(mod, name, value):
    s = wrapper.id_socket(mod, name)
    if s is None:
        input_socket(mod, name).value = value
    elif s.default_value != value:      # a node tree edit: re-evaluates every user
        s.default_value = value


def input_path(mod, name):
    return f'modifiers["{mod.name}"].properties.inputs.{ident(mod.node_group, name)}.value'


def _set_driver(obj, path, cam, prop):
    if cam is None:
        return
    d = obj.driver_add(path).driver
    d.type = "AVERAGE"
    var = d.variables.new()
    var.name = "v"
    var.targets[0].id_type = "CAMERA"
    var.targets[0].id = cam.data
    var.targets[0].data_path = prop


def remove_drivers(obj, mod):
    """Remove every driver on this modifier, including stale ones whose socket
    identifier no longer exists after a node-group rebuild."""
    ad = obj.animation_data
    if not ad:
        return
    prefix = f'modifiers["{mod.name}"]'
    for fc in [fc for fc in ad.drivers if fc.data_path.startswith(prefix)]:
        ad.drivers.remove(fc)


# ---------------------------------------------------------------- pixel shift

def cam_data(cam):
    return cam.multicamproject_camera


def is_global(cam):
    return cam is not None and cam_data(cam).is_global


def shift_holder(obj, cam, create=False):
    """What holds the shift of `cam` for `obj` (has `.shift`): the camera itself when it is
    global (one shift for every object), else the object's shift item."""
    if is_global(cam):
        return cam_data(cam)
    return shift_item(obj, cam, create)


def users(cam):
    """Set-up objects that have `cam` in one of their slots."""
    return [o for o in bpy.data.objects
            if o.type == 'MESH' and data(o).is_setup and cam in get_slots(data(o))]


def push_global_shift(cam):
    """A global camera's shift into every object that slots it, and its background offset."""
    shift = tuple(cam_data(cam).shift)
    for o in users(cam):
        mod = get_modifier(o)
        if mod and mod.node_group:
            set_input(mod, f"UV Shift Cam{slot_of(o, cam)}", shift)
    set_camera_offset(cam, shift)


def set_global(cam, value, obj, scene):
    """Mark `cam` global / object-attached. The shift carries over from / to `obj`'s own
    shift, so the photo does not jump; every object using the camera is rewired."""
    if is_global(cam) == value:
        return
    cd = cam_data(cam)
    if value:
        it = shift_item(obj, cam) if obj else None
        cd.is_global = True
        if it:
            cd["shift"] = tuple(it.shift)     # raw write: rewire below pushes it
    else:
        cd.is_global = False
        if obj:
            shift_item(obj, cam, create=True)["shift"] = tuple(cd.shift)
    for o in users(cam):
        apply_slots(o, scene)
    holder = shift_holder(obj, cam) if obj else cd
    set_camera_offset(cam, holder.shift)


def shift_item(obj, cam, create=False):
    """The object's remembered pixel shift for `cam` (initialised to 0,0)."""
    d = data(obj)
    for it in d.shifts:
        if it.camera == cam:
            return it
    if not create or cam is None:
        return None
    it = d.shifts.add()
    it.camera = cam
    return it


def migrate_shifts(obj, scene):
    """One-time: shifts used to be stored in pixels, now in UV range (-1..1).
    Writes the raw ID property so no update callback touches the cameras."""
    d = data(obj)
    if d.shift_version >= 1:
        return
    for it in d.shifts:
        if it.camera is None:
            continue
        img = cam_image(it.camera)
        dims = imgsize.size(img, load=True) if image_ok(img) else None
        if dims:
            w, h = dims
        else:
            w, h = scene.render.resolution_x, scene.render.resolution_y
        px = it.shift
        it["shift"] = (max(-1.0, min(1.0, px[0] / w)), max(-1.0, min(1.0, px[1] / h)))
    d.shift_version = 1


def migrate_material_names():
    """One-time (2026-09-25): the projection material MAT_<obj> is now MCP_<obj>, MAT_ is
    the baked export material. An untagged MCP_ already holding the name steps aside -
    the tagged (addon-built) one wins."""
    for mat in [m for m in bpy.data.materials
                if m.get(MAT_TAG) and m.name.startswith(OLD_PREFIX) and not m.library]:
        new = PREFIX + mat.name[len(OLD_PREFIX):]
        other = bpy.data.materials.get(new)
        if other is not None:
            if other.get(MAT_TAG):
                continue        # already migrated - the MAT_ one is a stale copy
            other.name = new + ".old"
        mat.name = new
    ng = bpy.data.node_groups.get(gn_builder.MATINDEX)
    if ng and ng.users == 0:
        bpy.data.node_groups.remove(ng)


def sync_occlusion(obj):
    """The modifier's Occlusion = not Project through (the camera weights the GN computes
    skip faces the object's own mesh hides from a camera, like Paint and Fill)."""
    mod = get_modifier(obj)
    if mod is None or mod.node_group is None:
        return
    want = not data(obj).project_through
    try:
        if bool(get_input(mod, "Occlusion")) != want:
            set_input(mod, "Occlusion", want)
    except (KeyError, AttributeError):
        pass


def cam_uvd(cam, scene, co):
    """Per world point: (u, v) in `cam`'s photo (0-1 inside the frame) and its depth in
    front of the camera (<= 0: behind it). The projection's own mapping."""
    cd = cam.data
    cmi = np.array(world_matrix(cam).inverted_safe(), dtype=np.float32)
    p = co @ cmi[:3, :3].T + cmi[:3, 3]
    depth = -p[:, 2]
    front = depth > 1e-6
    width = (cd.ortho_scale if cd.type == 'ORTHO'
             else np.where(front, depth, 1.0) * cd.sensor_width / cd.lens)
    aspect = image_aspect(cam_image(cam), scene, load=False)
    return (p[:, 0] / width + 0.5 - cd.shift_x,
            (p[:, 1] / width - cd.shift_y) * aspect + 0.5, depth)


def _cam_sees(obj, cam, scene, co, nr, bvh=None):
    """Per point (world co, unit normal nr): in `cam`'s frame, facing it and not hidden by
    the object's own mesh (a ray to the camera)."""
    from mathutils.bvhtree import BVHTree
    from mathutils import Vector
    n = len(co)
    cm = world_matrix(cam)
    ortho = cam.data.type == 'ORTHO'
    u, v, depth = cam_uvd(cam, scene, co)
    front = depth > 1e-6
    eye = np.array(cm.translation, dtype=np.float32)
    if ortho:
        back = np.array(cm.to_3x3().col[2], dtype=np.float32)
        to_cam = np.broadcast_to(back / max(np.linalg.norm(back), 1e-9), (n, 3))
        dist = np.full(n, 1e6, dtype=np.float32)
    else:
        to_cam = eye - co
        dist = np.linalg.norm(to_cam, axis=1)
        to_cam = to_cam / np.maximum(dist[:, None], 1e-9)
    sees = front & (u > 0) & (u < 1) & (v > 0) & (v < 1) & ((nr * to_cam).sum(axis=1) > 0)
    me, mw = obj.data, obj.matrix_world
    if bvh is None:
        verts = [mw @ vt.co for vt in me.vertices]
        bvh = BVHTree.FromPolygons(verts, [tuple(f.vertices) for f in me.polygons])
    eps = 1e-3 * max(obj.dimensions) if max(obj.dimensions) else 1e-4
    for i in np.flatnonzero(sees):
        start = Vector((co[i] + nr[i] * eps).tolist())
        hit = bvh.ray_cast(start, Vector(to_cam[i].tolist()), float(dist[i]))
        if hit[0] is not None:
            sees[i] = False
    return sees


def _world_normals(obj, nr):
    n3 = np.array(obj.matrix_world.inverted_safe().transposed().to_3x3(), dtype=np.float32)
    nr = nr @ n3.T
    return nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-9)


def visible_faces(obj, cam, scene):
    """Per face: True when `cam` really sees it - in its frame, facing it, and not hidden
    by the object's own mesh (a ray from the face centre to the camera). The same test as
    the projection's Occlusion. Object Mode mesh data, world space."""
    me = obj.data
    n = len(me.polygons)
    if n == 0 or cam is None:
        return np.zeros(n, dtype=bool)
    co = np.empty(n * 3, dtype=np.float32)
    me.polygons.foreach_get("center", co)
    nr = np.empty(n * 3, dtype=np.float32)
    me.polygons.foreach_get("normal", nr)
    m4 = np.array(obj.matrix_world, dtype=np.float32)
    co = co.reshape(n, 3) @ m4[:3, :3].T + m4[:3, 3]
    return _cam_sees(obj, cam, scene, co, _world_normals(obj, nr.reshape(n, 3)))


SEEN_SAMPLES = 20000    # points spread over the faces for visible_parts


def visible_parts(obj, cam, scene, budget=SEEN_SAMPLES):
    """Per face: True when `cam` sees ANY part of it - points spread over each face (a
    large face of a retopo is half hidden more often than not). For Paint Textures: the
    texture takes the paint per pixel, so a face only has to be partly in view."""
    me = obj.data
    n = len(me.polygons)
    if n == 0 or cam is None:
        return np.zeros(n, dtype=bool)
    me.calc_loop_triangles()
    t = len(me.loop_triangles)
    if t >= budget:                     # dense: the centres are fine enough
        return visible_faces(obj, cam, scene)
    k = max(1, int(np.sqrt(2.0 * budget / t)) - 1)      # (k+1)(k+2)/2 points per triangle
    bary = np.array([((i + 1 / 3) / (k + 1), (j + 1 / 3) / (k + 1)) for i in range(k + 1)
                     for j in range(k + 1 - i)], dtype=np.float32)
    bary = np.c_[bary, 1.0 - bary.sum(axis=1)]
    tv = np.empty(t * 3, np.int32)
    me.loop_triangles.foreach_get("vertices", tv)
    poly = np.empty(t, np.int32)
    me.loop_triangles.foreach_get("polygon_index", poly)
    vco = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", vco)
    tri = vco.reshape(-1, 3)[tv].reshape(t, 3, 3)
    pts = np.einsum("pk,tkc->tpc", bary, tri).reshape(-1, 3)
    m4 = np.array(obj.matrix_world, dtype=np.float32)
    pts = pts @ m4[:3, :3].T + m4[:3, 3]
    fn = np.empty(n * 3, np.float32)
    me.polygons.foreach_get("normal", fn)
    nr = _world_normals(obj, fn.reshape(n, 3)[poly])
    nr = np.repeat(nr, len(bary), axis=0)
    seen = _cam_sees(obj, cam, scene, pts, nr)
    out = np.zeros(n, dtype=bool)
    np.logical_or.at(out, np.repeat(poly, len(bary)), seen)
    return out


def migrate_all():
    scene = bpy.context.scene
    migrate_material_names()
    for obj in _setup_objects():
        if not obj.library:
            sync_occlusion(obj)     # Project through (off by default) drives Occlusion
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and data(obj).is_setup and data(obj).shift_version < 1:
            migrate_shifts(obj, scene)
            if get_modifier(obj):
                apply_slots(obj, scene)
        if obj.type == 'MESH' and not obj.library:
            migrate_mask2(obj)
    migrate_wrappers(scene)
    for obj in _setup_objects():
        if not obj.library:
            keep_mode(obj, remember=False)      # loading must not mark the file changed


MASK2_LEFTOVER = 0.02   # share of VCMix2 corners an old marker may have left non-zero


def migrate_mask2(obj):
    """Before the blend mask was VCMix alpha x VCMix2 alpha, VCMix2 alpha was paint_sync's
    marker, kept at 0: a VCMix2 with (almost) no alpha takes VCMix's alpha. Almost: the last
    camera 4-6 stroke of the old design could leave a few marker corners non-zero, and an
    exact-zero test skipped such meshes, leaving them grey (No Bake) everywhere."""
    ca = obj.data.color_attributes
    l1, l2 = (ca.get(n) for n in gn_builder.LAYERS)
    if (l1 is None or l2 is None or l1.domain != l2.domain
            or obj.data.attributes.get(gn_builder.MASK2_STASH) is not None):
        return False
    a1 = np.empty(len(l1.data) * 4, dtype=np.float32)
    l1.data.foreach_get("color", a1)
    a2 = np.empty(len(l2.data) * 4, dtype=np.float32)
    l2.data.foreach_get("color", a2)
    if a1[3::4].max(initial=0.0) <= 1e-4:
        return False
    if np.count_nonzero(a2[3::4] > 1e-4) > MASK2_LEFTOVER * len(l2.data):
        return False
    a2[3::4] = a1[3::4]
    l2.data.foreach_set("color", a2)
    print(f"[MultiCamProject] '{obj.name}': VCMix2 alpha taken from VCMix (blend mask)")
    return True


def migrate_wrappers(scene):
    """(2026-09-26) Setups from before wrapper.py keep their IDs on the modifier (leaking a
    user on every save), and a duplicated object shares its original's wrapper: both get
    their own wrapper. Runs on every load - a no-op once done."""
    for obj in bpy.data.objects:
        if obj.type != 'MESH' or obj.library or not data(obj).is_setup:
            continue
        mod = get_modifier(obj)
        if mod is None or mod.node_group is None:
            continue
        ng = mod.node_group
        if not wrapper.is_wrapper(ng) or ng.users > 1 or wrapper.outdated(ng):
            apply_slots(obj, scene)     # wraps, and re-adds the lens drivers


def set_camera_offset(cam, shift):
    """The shift is in UV units (-1..1 = one full photo width/height). Blender
    measures the background offset in frame width (X) / frame height (Y) -
    measured live in 5.2 - and the photo fills the frame, so it is used as-is."""
    bg = bg_entry(cam)
    if bg:
        bg.offset = tuple(shift)


def push_shift(obj, item, scene, to_camera):
    """Write one shift item into the modifier input of its slot and, optionally,
    into the camera's background offset."""
    cam = item.camera
    if cam is None:
        return
    slot = slot_of(obj, cam)
    mod = get_modifier(obj)
    if slot and mod and mod.node_group:
        set_input(mod, f"UV Shift Cam{slot}", tuple(item.shift))
    if to_camera:
        set_camera_offset(cam, item.shift)


def min_coverage(d):
    return {k: v for k, _l, v in COVERAGE_FILTERS}[d.coverage_filter]


def passes(d, item):
    """Before the list is scored every camera passes (the filter needs the coverage). For a
    whole list use coverage_test: measured() looks at every camera."""
    return coverage_test(d)(item)


def coverage_test(d):
    """passes() for many items: the list is checked once, not once per camera (with ~600
    cameras that was 360,000 checks per redraw)."""
    if not measured(d):
        return lambda item: True
    low = min_coverage(d)
    return lambda item: item.coverage >= low


def searched(d, item):
    """The camera list's search: its name contains the typed text (any case)."""
    return d.cam_search.lower() in item.camera.name.lower()


def display_order(obj):
    """Camera list items for the UI: the slots first, then the cameras that pass the
    coverage filter and the search, most coverage first (by name before a measure)."""
    d = data(obj)
    slots = get_slots(d)
    ok = coverage_test(d)
    search = d.cam_search.lower()
    items = [it for it in d.cameras if it.camera]
    top = sorted((it for it in items if it.camera in slots), key=lambda it: slots.index(it.camera))
    rest = sorted((it for it in items if it.camera not in slots and ok(it)
                   and search in it.camera.name.lower()), key=sort_key)
    return top, rest


def sort_key(item):
    """The camera list's order: most coverage first, then by name (all 0 before a measure)."""
    return -item.coverage, item.camera.name.lower() if item.camera else ""


def view_axis(cam):
    """Unit direction the camera looks along (world)."""
    v = -world_matrix(cam).to_3x3().col[2]
    return v.normalized() if v.length else v


def axis_pick(d, n):
    """Cameras for slots 1..n: Camera 1 looks most along +-Y, 2 along +-X, 3 along +-Z (a tie
    goes to more coverage), 4..n the most coverage left. Only cameras that see the object
    (the list is scored), have an image and pass the coverage filter; when too few pass,
    the next best by coverage fill up. Returns (cameras, warning or '')."""
    items = [it for it in d.cameras if it.camera and it.coverage > 0
             and image_ok(cam_image(it.camera))]
    test = coverage_test(d)
    ok = [it for it in items if test(it)]
    picked, below = [], 0

    def best_along(pool, axis):
        free = [it for it in pool if it.camera not in picked]
        if not free:
            return None
        return max(free, key=lambda it: (round(abs(view_axis(it.camera).dot(axis)), 3), it.coverage))

    for axis in AXES[:n]:
        it = best_along(ok, axis)
        if it is None:          # none left that passes: the axis rule still holds below it
            it = best_along(items, axis)
            below += it is not None
        if it is not None:
            picked.append(it.camera)
    for pool in (ok, items):    # slots 4-6: the most coverage left
        for it in sorted(pool, key=lambda it: -it.coverage):
            if len(picked) >= n:
                break
            if it.camera not in picked:
                picked.append(it.camera)
                below += pool is items
    warning = (f"Only {len(ok)} camera(s) pass the coverage filter - {below} picked below it"
               if below else "")
    if not items:
        warning = "No camera with a photo sees the object"
    return (picked + [None] * n)[:n], warning


def measured(d):
    """True once the list was scored (some camera has a coverage)."""
    return any(it.coverage > 0 for it in d.cameras)


def rescore(obj, scene):
    """Rebuild the camera list: every scene camera not removed by hand. Nothing is measured
    and no slot changes - a camera keeps the coverage it was measured with, a new one starts
    at 0 (Resort / Measure Coverage score them). Returns the set listed."""
    d = data(obj)
    removed = {r.camera for r in d.removed if r.camera}
    old = {it.camera: (it.score, it.coverage) for it in d.cameras if it.camera}
    cams = [c for c in scene_cameras(scene) if c not in removed]
    d.cameras.clear()
    for c in cams:
        it = d.cameras.add()
        it.camera = c
        it.score, it.coverage = old.get(c, (0.0, 0.0))
    return set(cams)


def measure_coverage(obj, scene):
    """Project up to MAX_SAMPLES of the object's vertices into every scene camera, then
    rebuild the camera list - the cameras that see nothing of it leave the list. Photos
    are not loaded. Returns the set of cameras that see it."""
    d = data(obj)
    if obj.mode == 'EDIT':
        obj.update_from_editmode()      # score the mesh as edited, not as last left
    # matrix_world is runtime data: right after a file load (load_post, the startup timer)
    # it reads all zeros until the depsgraph runs, and every camera then sees nothing
    vl = bpy.context.view_layer
    if vl is not None and vl in scene.view_layers.values():
        vl.update()
    elif len(scene.view_layers):
        scene.view_layers[0].update()
    co_w, nr_w = _object_samples(obj)
    removed = {r.camera for r in d.removed if r.camera}
    scored = []
    if co_w is not None:
        scored = [(*score_camera(c, co_w, nr_w, scene), c) for c in scene_cameras(scene)
                  if c not in removed]
    # every camera with the object in frame is kept - also one that sees only back faces
    # (score 0, e.g. the back camera of a relief); the coverage filter only hides / skips
    # a slot camera stays listed too (slots are never repicked here: Resort does that)
    slots = set(get_slots(d))
    scored = sorted([sc for sc in scored if sc[1] > 0 or sc[2] in slots], key=lambda sc: -sc[1])
    d.cameras.clear()
    for sc, cov, c in scored:
        it = d.cameras.add()
        it.camera = c
        it.score = sc
        it.coverage = cov
    return {c for _s, _cov, c in scored}


def remove_camera(obj, cam):
    """Take `cam` out of the object's list for good (until restored): Reload All and the
    coverage refresh skip it. A slot holding it keeps it."""
    d = data(obj)
    if not any(r.camera == cam for r in d.removed):
        d.removed.add().camera = cam
    for i, it in enumerate(d.cameras):
        if it.camera == cam and cam not in get_slots(d):
            d.cameras.remove(i)
            break


def restore_cameras(obj, scene):
    """Bring every removed camera back into the list (not measured)."""
    data(obj).removed.clear()
    rescore(obj, scene)


def auto_pick(obj, scene):
    """Resort - the only automatic pick: measure every camera, then slots by axis_pick;
    afterwards the slots count as not picked by hand."""
    d = data(obj)
    measure_coverage(obj, scene)
    cams, warning = axis_pick(d, slot_count(d))
    set_slots(d, cams)
    d.user_picked = False
    apply_slots(obj, scene)
    return warning


def apply_slots(obj, scene):
    """Push slots 1/2/3 into the modifier (camera, lens drivers, aspect) and material."""
    d = data(obj)
    migrate_shifts(obj, scene)
    mod = ensure_modifier(obj)
    mat = ensure_material(obj)
    set_input(mod, "Material", mat)
    remove_drivers(obj, mod)
    for i, cam in enumerate(get_slots(d), 1):
        set_input(mod, f"Camera {i}", cam)
        _set_driver(obj, input_path(mod, f"Focal {i}"), cam, "lens")
        _set_driver(obj, input_path(mod, f"Sensor {i}"), cam, "sensor_width")
        _set_driver(obj, input_path(mod, f"Ortho {i}"), cam, "type")    # enum -> 0 persp, 1 ortho
        _set_driver(obj, input_path(mod, f"Ortho Scale {i}"), cam, "ortho_scale")
        _set_driver(obj, input_path(mod, f"Lens Shift X {i}"), cam, "shift_x")
        _set_driver(obj, input_path(mod, f"Lens Shift Y {i}"), cam, "shift_y")
        img = cam_image(cam) if cam else None
        set_input(mod, f"Aspect {i}", image_aspect(img, scene))
        it = shift_holder(obj, cam, create=True) if cam else None
        set_input(mod, f"UV Shift Cam{i}", tuple(it.shift) if it else (0.0, 0.0))
        tex = mat.node_tree.nodes[f"CamTex_{i}"]
        if quality.full(tex.image) != img:
            tex.image = img
        tex.label = f"Cam {i}: {cam.name}" if cam else f"Cam {i}"
    obj.update_tag()


def assign_slot(obj, cam, slot, scene):
    """Put `cam` in slot 1..slot_count. A camera lives in one slot only - if it already sat in
    another slot, the two slots swap."""
    d = data(obj)
    slots = get_slots(d)
    idx = slot - 1
    if cam in slots:
        k = slots.index(cam)
        if k != idx:
            slots[k] = slots[idx]
    slots[idx] = cam
    set_slots(d, slots)
    d.user_picked = True
    apply_slots(obj, scene)


def free_cameras(d, slots):
    """Cameras with a photo for an empty slot: by coverage once measured (Resort / Measure
    Coverage), else in random order."""
    ok = coverage_test(d)
    free = [it.camera for it in d.cameras if it.camera and it.camera not in slots
            and ok(it) and image_ok(cam_image(it.camera))]
    if not measured(d):
        random.shuffle(free)
    return free


def refill_slots(d, slots, sees, warnings):
    """Never repicks: every slot camera stays (Resort picks again). Only an empty slot, or
    one whose camera is gone from the scene, gets a free camera (free_cameras)."""
    free = free_cameras(d, slots)
    for i, cam in enumerate(slots):
        if cam is not None and cam in sees:
            if not image_ok(cam_image(cam)):
                warnings.append(f"Camera {i + 1}: '{cam.name}' has no loaded image")
            continue
        new = free.pop(0) if free else None
        if cam is not None:
            warnings.append(f"Camera {i + 1}: '{cam.name}' is gone -> "
                            f"{new.name if new else 'left empty'}")
        slots[i] = new
    return slots


def check_slots(obj, scene):
    """Refresh: the camera list (Selected + Other Cameras) is made again (not measured), the
    Camera 1-n picks stay (Resort picks again), empty slots are
    filled from the list. The object's own MCP_ goes back into its material slot (a
    duplicate keeps the original's), slot photos are fetched from the folder when missing,
    then CamTex_1..n and the GN modifier are rewired to the slots.
    Returns (fixes, warnings) as strings."""
    d = data(obj)
    fixes, warnings = [], []
    folder, listing = _folder_listing(d.image_folder)
    before = get_slots(d)
    for cam in before:
        if cam is not None and not image_ok(cam_image(cam)) and not is_global(cam):
            resolve_cam_image(cam, folder, listing)
    old_count = len(d.cameras)
    sees = rescore(obj, scene)
    if len(d.cameras) != old_count:
        fixes.append(f"Camera list: {old_count} -> {len(d.cameras)}")
    slots = refill_slots(d, list(before), sees, warnings)
    for i, (a, b) in enumerate(zip(before, slots), 1):
        if a is None and b is not None:
            fixes.append(f"Camera {i}: empty -> {b.name}")
    set_slots(d, slots)

    before = [s.material.name if s.material else "" for s in obj.material_slots]
    mat = place_material(obj)
    own = mat.name
    after = [s.material.name if s.material else "" for s in obj.material_slots]
    if after != before:
        fixes.append(f"Material slots: {', '.join(before[:3]) or 'none'} -> {', '.join(after[:3])}")
    mod = get_modifier(obj)
    mod_mat = get_input(mod, "Material") if mod else None
    if mod_mat is not None and mod_mat != mat:
        fixes.append(f"Modifier material: {mod_mat.name} -> {own}")

    nodes = mat.node_tree.nodes if mat and mat.node_tree else {}
    for i, cam in enumerate(slots, 1):
        img = cam_image(cam) if cam is not None else None
        if cam is not None and not image_ok(img):
            warnings.append(f"Camera {i}: '{cam.name}' has no loaded image")
        try:
            gn_cam = get_input(mod, f"Camera {i}") if mod else None
        except (KeyError, AttributeError, TypeError):    # group not built for this count yet
            gn_cam = None
        if gn_cam != cam:
            fixes.append(f"GN Camera {i}: {gn_cam.name if gn_cam else 'empty'} -> "
                         f"{cam.name if cam else 'empty'}")
        tex = nodes.get(f"CamTex_{i}")
        if tex is not None and quality.full(tex.image) != img:
            fixes.append(f"Cam {i}: {tex.image.name if tex.image else 'empty'} -> "
                         f"{img.name if img else 'empty'}")
    apply_slots(obj, scene)
    return fixes, warnings


def slot_of(obj, cam):
    slots = get_slots(data(obj))
    return slots.index(cam) + 1 if cam in slots else 0


def change_slot_count(obj, scene):
    """After the Cameras dropdown: empty new slots get free cameras (free_cameras), then
    the modifier moves to the group for the new count and the
    material is rebuilt for it. Slots above the count keep their camera."""
    d = data(obj)
    if not d.is_setup:
        return
    slots = get_slots(d)
    free = free_cameras(d, slots)
    for i, cam in enumerate(slots):
        if cam is None and free:
            slots[i] = free.pop(0)
    set_slots(d, slots)
    apply_slots(obj, scene)


# ---------------------------------------------------------------- vertex paint

_RGB = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
SLOT_COLORS = {i: _RGB[(i - 1) % 3] for i in range(1, 7)}  # R/G/B of VCMix (1-3), VCMix2 (4-6)


def slot_layer(slot):
    """Color layer a slot paints into."""
    return gn_builder.LAYERS[(slot - 1) // 3]
PAINT_BRUSH = "brushes/essentials_brushes-mesh_vertex.blend/Brush/Paint Hard"


def projection_layers(obj, names, previous=0.0):
    """{name: (domain, RGBA buffer)} of what GN-CameraProject computes from the cameras
    alone (Previous Bake 0; `previous` None: as set, i.e. what MCP_ shows), read with the
    projection on and every modifier after it off -
    Final hides the projection and GN-Final drops the layers, so reading the evaluated mesh
    as it is could give nothing (and a blank layer mixes all cameras equally)."""
    mod = get_modifier(obj)
    if mod is None or not names:
        return {}
    mods = list(obj.modifiers)
    idx = mods.index(mod)
    saved = [(m, m.show_viewport) for m in mods]
    prev = get_input(mod, "Previous Bake")
    vl = bpy.context.view_layer
    out = {}
    try:
        mod.show_viewport = True
        for m in mods[idx + 1:]:
            m.show_viewport = False
        if previous is not None:
            set_input(mod, "Previous Bake", previous)
        obj.update_tag()
        vl.update()
        ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        for name in names:
            src = ev.color_attributes.get(name)
            if src is not None:
                buf = np.empty(len(src.data) * 4, dtype=np.float32)
                src.data.foreach_get("color", buf)
                out[name] = (src.domain, buf)
    finally:
        for m, v in saved:
            m.show_viewport = v
        set_input(mod, "Previous Bake", prev)
        obj.update_tag()
        vl.update()
    return out


def reset_camera_mix(obj):
    """VCMix / VCMix2 R, G, B (which camera shows where) from the cameras again; the alphas
    (the blend mask: projected or baked) stay. Object Mode. Returns the layers reset."""
    me = obj.data
    names = [n for n in gn_builder.LAYERS if me.color_attributes.get(n) is not None]
    fresh = projection_layers(obj, names)
    done = []
    for name in names:
        a = me.color_attributes[name]
        got = fresh.get(name)
        if got is None or got[0] != a.domain or len(got[1]) != len(a.data) * 4:
            continue
        cur = np.empty(len(a.data) * 4, dtype=np.float32)
        a.data.foreach_get("color", cur)
        new = got[1].copy()
        new[3::4] = cur[3::4]
        a.data.foreach_set("color", new)
        done.append(name)
    obj.update_tag()
    return done


def ensure_paint_layer(obj, layer="VCMix"):
    """Painting edits the mesh's own VCMix / VCMix2 - the layers Previous Bake blends in,
    since the modifier recomputes them. Without one (never baked), each starts as a copy
    of what the modifier shows now. Previous Bake goes to 1 so strokes show 1:1.
    Object mode only. Returns a list of info strings."""
    info = []
    me = obj.data
    # both layers at once (Previous Bake blends every layer the mesh has); read what the
    # modifier shows before adding anything to the mesh
    missing = [n for n in gn_builder.LAYERS[:1 + (slot_count(data(obj)) > 3)]
               if me.color_attributes.get(n) is None]
    copies = projection_layers(obj, missing) if missing else {}
    for name in missing:
        domain, buf = copies.get(name, ('CORNER', None))
        new = me.color_attributes.new(name, 'FLOAT_COLOR', domain)
        if buf is not None and len(buf) == len(new.data) * 4:
            new.data.foreach_set("color", buf)
            info.append(f"{name} copied into the mesh to paint on")
        else:
            info.append(f"{name}: the projection could not be read (a live Decimate?) - "
                        "Reset Camera Mix after applying it")
    base = me.color_attributes.get(layer)
    me.color_attributes.active_color = base
    mod = get_modifier(obj)
    if mod and get_input(mod, "Previous Bake") < 1.0:
        set_input(mod, "Previous Bake", 1.0)
        info.append("Previous Bake set to 1 so the paint shows")
    return info


def set_paint_brush(context, color=None, blend='MIX', force=False):
    """Vertex Paint brush for VCMix: a Draw brush (Shift+drag smooths, Blender's own
    keymap; Airbrush when the panel says so) with the camera's color and the given blend."""
    from . import paint_tex
    vp = context.tool_settings.vertex_paint
    br = vp.brush
    paint_tex.brush_asset(PAINT_BRUSH, br, paint_tex.airbrush_on(context.scene),
                          br is not None and br.vertex_brush_type == 'DRAW', force)
    br = vp.brush
    br.blend = blend
    if color is not None:
        br.color = color
        vp.unified_paint_settings.color = color     # used when the color is unified


# ---------------------------------------------------------------- reload all

def refresh(obj, scene):
    """Reload All: images -> clipping -> camera list -> empty slots -> material -> rewire.
    No camera is measured and no slot repicked (Resort does that).
    Returns a list of warning strings."""
    d = data(obj)
    warnings = []
    imgsize.forget()        # photos copied in since the last look count

    cams = scene_cameras(scene)
    folder, listing = _folder_listing(d.image_folder)
    if d.image_folder and not listing:
        warnings.append(f"Image folder not found or empty: {d.image_folder}")
    for cam in cams:
        if is_global(cam):      # image and clipping belong to the global setup
            continue
        resolve_cam_image(cam, folder, listing)
        cam.data.clip_start = d.clip_start
        cam.data.clip_end = d.clip_end

    sees = rescore(obj, scene)
    set_slots(d, refill_slots(d, get_slots(d), sees, warnings))

    ok = coverage_test(d)
    missing = [it.camera.name for it in d.cameras
               if ok(it) and not image_ok(cam_image(it.camera))]
    if missing:
        warnings.append(f"{len(missing)} camera(s) without image: {', '.join(missing[:5])}"
                        + ("..." if len(missing) > 5 else ""))
    warnings += combine_materials(obj)
    apply_slots(obj, scene)
    return warnings


def setup(obj, scene):
    d = data(obj)
    mod = ensure_modifier(obj)
    if not d.image_folder:      # the scene's Camera Photos (Linking panel)
        props = getattr(scene, "multicamproject_props", None)
        if props is not None and props.photos_folder:
            d.image_folder = props.photos_folder
    if not d.is_setup:
        set_input(mod, "Mode", "Sharp")
        d.user_picked = False
        if not len(d.shifts):
            d.shift_version = 1
    d.is_setup = True
    sync_occlusion(obj)
    return refresh(obj, scene)
