"""Bakes: BAo_ / BNo_ from the Bake Source (04, Cycles), BAp_, ALB_ and the blend mask from
the object's own Processing material (06, EEVEE). Work textures are PNG files in the bake
folder (store_work), never packed.

Only Bake from Source needs Cycles: it casts rays from the low poly onto the high poly. What
the object shows on its own uv_normal needs no rays - EEVEE renders a copy of the evaluated
object laid out in UV space (uv_render), much faster than a Cycles bake.

The render/bake settings save + restore and the image preparation follow BakeLab 2
(GPL-3, Shahzod Boyxonov) - only this small subset is ported.

Every object is baked in its own bpy.ops.object.bake call: a shared material can only
point its active image node at one object's image at a time.
"""
import os
import tempfile
import time
from contextlib import contextmanager

import bpy
import numpy as np

from ..camera_project import core as cp
from ..camera_project import paint_soften
from . import common, fingerprint, gn_final, jobs, material

TMP_NODE = "MCP_BAKE_TMP"
TMP_IMAGE = "MCP_ALB_BAKE_TMP"

_RENDER_ATTRS = ("engine",)
_CYCLES_ATTRS = ("device", "samples", "bake_type", "use_denoising", "use_adaptive_sampling")
_BAKE_ATTRS = ("margin", "margin_type", "target", "use_clear", "use_selected_to_active",
               "use_cage", "cage_extrusion", "max_ray_distance", "normal_space", "normal_r",
               "normal_g", "normal_b", "use_pass_direct", "use_pass_indirect", "use_pass_color",
               "use_pass_emit", "use_pass_diffuse", "use_pass_glossy", "use_pass_transmission")


def _save(holder, attrs):
    return {a: getattr(holder, a) for a in attrs if hasattr(holder, a)}


def _restore(holder, saved):
    for a, v in saved.items():
        try:
            setattr(holder, a, v)
        except (AttributeError, TypeError, ValueError):
            pass


@contextmanager
def render_state(scene):
    """save_defaults / restore_defaults: everything the bake changes comes back."""
    saved = (_save(scene.render, _RENDER_ATTRS), _save(scene.cycles, _CYCLES_ATTRS),
             _save(scene.render.bake, _BAKE_ATTRS))
    try:
        yield
    finally:
        _restore(scene.render, saved[0])
        _restore(scene.cycles, saved[1])
        _restore(scene.render.bake, saved[2])


@contextmanager
def selection(context, active, selected):
    """Exactly `selected` selected and `active` active; the user's selection comes back."""
    vl = context.view_layer
    old_sel = [o for o in context.selected_objects]
    old_active = vl.objects.active
    try:
        for o in old_sel:
            o.select_set(False)
        for o in selected:
            o.select_set(True)
        vl.objects.active = active
        yield
    finally:
        for o in context.selected_objects:
            o.select_set(False)
        for o in old_sel:
            if o.name in vl.objects:
                o.select_set(True)
        vl.objects.active = old_active


def prepare_image(current, name, size, is_float, colorspace):
    """Reuse the image by pointer (then by name) - never a .001. Resized when needed."""
    img = current or bpy.data.images.get(name)
    if img is not None and img.is_float != is_float:
        # e.g. GN-Final sampled ALB (GN adds a float buffer): drop the buffers, the
        # image reloads from its file as it was saved
        img.buffers_free()
    if img is None:
        img = bpy.data.images.new(name, size, size, alpha=False, float_buffer=is_float)
    elif img.name != name and not bpy.data.images.get(name):
        img.name = name
    if tuple(img.size) != (size, size):
        img.scale(size, size)
    img.colorspace_settings.name = colorspace
    return img


def _eval_materials(obj):
    """The materials Cycles sees on the object: its slots plus the projection's GN material."""
    mats = [s.material for s in obj.material_slots if s.material]
    mod = common.cp_modifier(obj)
    if mod is not None and mod.show_render and mod.node_group:
        try:
            m = cp.get_input(mod, "Material")
        except (KeyError, AttributeError):
            m = None
        if m is not None:
            mats.append(m)
    return list(dict.fromkeys(mats))


@contextmanager
def target_nodes(obj, image):
    """A temporary active Image Texture node on `image` in every material the bake sees."""
    added = []
    try:
        for mat in _eval_materials(obj):
            mat.use_nodes = True
            nt = mat.node_tree
            n = nt.nodes.new("ShaderNodeTexImage")
            n.name = TMP_NODE
            n.image = image
            n.location = (-1200, 1200)
            nt.nodes.active = n
            added.append((nt, n))
        yield
    finally:
        for nt, n in added:
            try:
                nt.nodes.remove(n)
            except (ReferenceError, RuntimeError):
                pass


def configure(scene, bake_type):
    s = common.settings(scene)
    scene.render.engine = 'CYCLES'
    scene.cycles.device = s.device
    scene.cycles.samples = s.anti_alias
    scene.cycles.bake_type = bake_type
    b = scene.render.bake
    b.target = 'IMAGE_TEXTURES'
    b.use_clear = True
    b.margin = common.margin_px(s)
    b.margin_type = 'EXTEND'
    b.use_selected_to_active = False


def save_png8(img, path):
    """8-bit PNG at `path`, always the same file; the image then points at it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.filepath_raw = path
    img.file_format = 'PNG'
    img.save(filepath=path)
    link_file(img, path)


def link_file(img, path):
    """Point the image at its file (relative when the .blend is saved) and reload."""
    try:
        rel = bpy.path.relpath(path) if bpy.data.filepath else path
    except ValueError:          # another drive than the .blend: no relative path
        rel = path
    img.source = 'FILE'
    img.filepath = rel
    if img.packed_file is not None:     # a packed BA_/BN_ of before 2026-10-05: the file wins
        img.unpack(method='REMOVE')
        img.filepath = rel
    img.reload()


SUBDIV = "MCP_BAKE_SUBDIV"
SUBDIV_BUDGET = 2_000_000       # faces the temporary subdivision may make


def subdiv_levels(obj):
    """Simple subdivision levels for the bake: 2 on a low poly, fewer on a dense mesh."""
    n = max(len(obj.data.polygons), 1)
    levels = 0
    while levels < 2 and n * 4 ** (levels + 1) <= SUBDIV_BUDGET:
        levels += 1
    return levels


@contextmanager
def subdivided(context, obj):
    """A temporary Simple Subdivision right before GN-CameraProject. The photos are placed
    per vertex, and a perspective camera's UV is not linear across a big triangle: on a
    low poly the photo would slide. More vertices keep it in place (uv_normal and the
    VCMix layers only get linear in-between values)."""
    cpm = common.cp_modifier(obj)
    levels = subdiv_levels(obj)
    if cpm is None or levels == 0:
        yield
        return
    m = obj.modifiers.new(SUBDIV, 'SUBSURF')
    m.subdivision_type = 'SIMPLE'
    m.levels = m.render_levels = levels
    if hasattr(m, "uv_smooth"):
        m.uv_smooth = 'NONE'
    name = m.name
    with context.temp_override(object=obj, active_object=obj):
        bpy.ops.object.modifier_move_to_index(modifier=name, index=list(obj.modifiers).index(cpm))
    context.view_layer.update()
    try:
        yield
    finally:
        m = obj.modifiers.get(name)
        if m is not None:
            obj.modifiers.remove(m)
        context.view_layer.update()


def _bake(context, obj, selected, bake_type, size, image, **kw):
    """One bpy.ops.object.bake into `image` (the one of target_nodes), on uv_normal - a
    generator: yields the jobs.BakeJob (`yield from` it)."""
    s = common.settings(context.scene)
    params = dict(type=bake_type, margin=common.margin_px(s, size), use_clear=True,
                  target='IMAGE_TEXTURES', uv_layer=common.UV_NORMAL)
    params.update(kw)               # uv_layer: a Texture Tile bakes into its own UV
    yield jobs.BakeJob(context, obj, selected, image, params)


def _uv_normal_active(obj):
    """uv_normal active while baking (the previous active UV comes back)."""
    uvs = obj.data.uv_layers
    prev = uvs.active.name if uvs.active else ""
    uvs.active = uvs[common.UV_NORMAL]
    return prev


def _uv_restore(obj, prev):
    uvs = obj.data.uv_layers
    if uvs.get(prev):
        uvs.active = uvs[prev]


BLACK_TEXT = "{} came out completely black - the file on disk was not touched."


def _image_black(img):
    """A baked image holds nothing but black (Cycles reports no error for that)."""
    px = np.empty(len(img.pixels), dtype=np.float32)
    img.pixels.foreach_get(px)
    return not px.reshape(-1, img.channels)[:, :3].any()


def _work_image(name, size, colorspace, is_float=False):
    """A fresh generated image to bake a work texture into (the work texture itself keeps
    showing its file until the new one is written)."""
    img = bpy.data.images.new(name + "_MCP_TMP", size, size, alpha=False, float_buffer=is_float)
    img.colorspace_settings.name = colorspace
    return img


MAX_PATH = 259      # Windows: Blender (and its Python) cannot write or read a longer path


def _check_length(path):
    if os.name == 'nt' and len(os.path.normpath(path)) > MAX_PATH:
        raise RuntimeError(f"Path too long for Windows ({len(os.path.normpath(path))} of "
                           f"{MAX_PATH} characters) - use a shorter bake folder or object "
                           f"name: {os.path.normpath(path)}")


def store_work(scene, tmp, old, name, normal=False):
    """A work texture (BAo_/BNo_/BAp_/BNp_) into <bake folder>/<name>.png - never packed:
    an albedo as an 8-bit sRGB PNG, a normal (`normal`, `tmp` a float image or an RGB array
    (h, w, 3) rows bottom-up) as a 16-bit PNG of raw values. The same image every time
    (`old`, else by name), pointed at the file. `tmp` (an image) is removed. Returns it."""
    from .normal import highpass, pngio
    path = common.texture_path(scene, name)
    _check_length(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if normal:
        rgb = tmp if isinstance(tmp, np.ndarray) else highpass.read_pixels(tmp)
        pngio.write_rgb16(path, np.ascontiguousarray(rgb, dtype=np.float32),
                          common.settings(scene).png_compression)
        del rgb
    else:
        tmp.filepath_raw = path
        tmp.file_format = 'PNG'
        tmp.save(filepath=path)
    if isinstance(tmp, bpy.types.Image):
        bpy.data.images.remove(tmp)
    img = old or bpy.data.images.get(name)
    if img is None:
        img = bpy.data.images.load(path, check_existing=False)
    if img.name != name:
        other = bpy.data.images.get(name)
        if other is not None and other != img:
            other.name = name + "_stale"
        img.name = name
    img.colorspace_settings.name = 'Non-Color' if normal else 'sRGB'
    link_file(img, path)
    try:
        from . import owned
        owned.add(scene, [path])
    except ImportError:
        pass
    return img


def copy_file(scene, src_img, dst_name, current, normal=False):
    """A final texture (ALB_ / NOR_) as a copy of a work texture's file (From Original /
    From Projection: no second bake). Returns the image, pointed at the copy."""
    src = common.image_file(src_img)
    if not src or not os.path.isfile(src):
        raise RuntimeError(f"'{src_img.name}' has no file - bake it again")
    return copy_path(scene, src, dst_name, current, normal)


def copy_path(scene, src, dst_name, current, normal=False):
    """copy_file from a file path."""
    import shutil
    path = common.texture_path(scene, dst_name)
    _check_length(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.normcase(os.path.abspath(src)) != os.path.normcase(os.path.abspath(path)):
        shutil.copyfile(src, path)
    img = current or bpy.data.images.get(dst_name)
    if img is None:
        img = bpy.data.images.load(path, check_existing=False)
    if img.is_float and not normal:
        img.buffers_free()
    if img.name != dst_name and not bpy.data.images.get(dst_name):
        img.name = dst_name
    img.colorspace_settings.name = 'Non-Color' if normal else 'sRGB'
    link_file(img, path)
    return img


# ---------------------------------------------------------------- EEVEE: the object on its uv_normal

UV_TMP = "MCP_UV_RENDER_TMP"
_OFFS = ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1))


def _flat_group(flat_uv=common.UV_NORMAL):
    """GN: every face on its own, each corner at its uv_normal (u, v, 0) - the mesh laid out
    in UV space, every attribute kept. `flat_uv`: another UV map to lay it out by (a
    Texture Tile's shifted uv_tiles)."""
    ng = bpy.data.node_groups.new(UV_TMP, 'GeometryNodeTree')
    ng.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    nodes, links = ng.nodes, ng.links
    gi = nodes.new("NodeGroupInput")
    go = nodes.new("NodeGroupOutput")
    split = nodes.new("GeometryNodeSplitEdges")         # one corner per vertex
    uv = nodes.new("GeometryNodeInputNamedAttribute")
    uv.data_type = 'FLOAT_VECTOR'
    uv.inputs["Name"].default_value = flat_uv
    pos = nodes.new("GeometryNodeSetPosition")
    links.new(gi.outputs[0], split.inputs["Mesh"])
    links.new(split.outputs[0], pos.inputs["Geometry"])
    links.new(uv.outputs["Attribute"], pos.inputs["Position"])
    links.new(pos.outputs[0], go.inputs[0])
    return ng


def uv_render(context, obj, size, emit=True, prepare=None, flat_uv=common.UV_NORMAL):
    """_uv_render with obj's MCP_ / MAT_ on their BSDF output and no texture cap (Preview
    must not reach a bake)."""
    from ... import quality
    with quality.final(quality.object_materials(obj)):
        return _uv_render(context, obj, size, emit, prepare, flat_uv)


def _uv_render(context, obj, size, emit=True, prepare=None, flat_uv=common.UV_NORMAL):
    """obj as its materials show it, rendered by EEVEE on uv_normal: (size, size, 4) linear
    floats, rows bottom-up, alpha > 0 where a face covers the pixel. `emit`: every material
    shows its color as Emission (the Diffuse Color a Cycles bake would read); else the
    materials must already show what to read (the blend mask).
    A copy of the evaluated object (projection, temporary subdivision) renders in a scene of
    its own: nothing of the user's scene renders along, obj is not touched.
    `prepare(me)`: changes the copy first, `prepare(None)` gives the mesh to copy instead of
    the evaluated object (e.g. the plain mesh, before its modifiers)."""
    s = common.settings(context.scene)
    dg = context.evaluated_depsgraph_get()
    raw = prepare(None) if prepare is not None else None
    if raw is not None:
        me = raw.copy()
    else:
        me = bpy.data.meshes.new_from_object(obj.evaluated_get(dg),
                                             preserve_all_data_layers=True, depsgraph=dg)
    if prepare is not None:
        prepare(me)
    sc = bpy.data.scenes.new(UV_TMP)
    flat = bpy.data.objects.new(UV_TMP, me)
    cam_data = bpy.data.cameras.new(UV_TMP)
    cam = bpy.data.objects.new(UV_TMP + "_cam", cam_data)
    ng = _flat_group(flat_uv)
    fd, path = tempfile.mkstemp(".exr", "mcp_uv_")
    os.close(fd)
    mats = list(dict.fromkeys(m for m in me.materials if m is not None))
    culled = [m for m in mats if m.use_backface_culling]      # mirrored islands face away
    img = None
    try:
        if me.attributes.get(flat_uv) is None:
            raise RuntimeError(f"No '{flat_uv}' after the modifiers")
        for m in culled:
            m.use_backface_culling = False
        sc.collection.objects.link(flat)
        sc.collection.objects.link(cam)
        flat.modifiers.new("UV", 'NODES').node_group = ng
        cam_data.type = 'ORTHO'
        cam_data.ortho_scale = 1.0
        cam_data.clip_start, cam_data.clip_end = 0.1, 10.0
        cam.location = (0.5, 0.5, 1.0)          # looks down on UV 0-1
        sc.camera = cam
        r = sc.render
        r.engine = 'BLENDER_EEVEE'
        r.resolution_x = r.resolution_y = size
        r.resolution_percentage = 100
        r.film_transparent = True
        r.filter_size = 0.0                     # one texel = its own color, like a bake
        r.use_motion_blur = False
        r.use_compositing = r.use_sequencer = False
        r.image_settings.file_format = 'OPEN_EXR'
        r.image_settings.color_depth = '32'
        r.filepath = path
        sc.eevee.taa_render_samples = s.anti_alias
        v = sc.view_settings
        v.view_transform, v.look, v.exposure, v.gamma = 'Standard', 'None', 0.0, 1.0
        if emit:
            with emission_colors(mats, 'EEVEE'):
                bpy.ops.render.render(write_still=True, scene=sc.name)
        else:
            bpy.ops.render.render(write_still=True, scene=sc.name)
        img = bpy.data.images.load(path, check_existing=False)
        px = np.empty(size * size * 4, np.float32)
        img.pixels.foreach_get(px)
    finally:
        for m in culled:
            m.use_backface_culling = True
        if img is not None:
            bpy.data.images.remove(img)
        bpy.data.objects.remove(flat)
        bpy.data.objects.remove(cam)
        bpy.data.meshes.remove(me)
        bpy.data.cameras.remove(cam_data)
        bpy.data.node_groups.remove(ng)
        bpy.data.scenes.remove(sc)
        try:
            os.remove(path)
        except OSError:
            pass
    px = px.reshape(size, size, 4)
    a = px[..., 3]
    part = (a > 0.0) & (a < 1.0)            # an island's edge: premultiplied -> its own color
    px[part, :3] /= a[part, None]
    return px


def extend_margin(px, covered, margin):
    """Cycles' EXTEND margin: `margin` rings of uncovered pixels around the islands take a
    covered neighbour's value. px (h, w, c) and covered (h, w) change in place. Only the
    islands' borders are touched: about 1 s at 8K."""
    h, w = covered.shape
    flat = px.reshape(h * w, -1)
    cov = covered.reshape(-1)
    edge = np.zeros_like(covered)           # covered pixels next to an uncovered one
    edge[:, :-1] |= ~covered[:, 1:]
    edge[:, 1:] |= ~covered[:, :-1]
    edge[:-1] |= ~covered[1:]
    edge[1:] |= ~covered[:-1]
    front = np.flatnonzero(edge & covered)
    del edge
    for _ in range(margin):
        if not len(front):
            break
        y, x = np.divmod(front, w)
        dst, src = [], []
        for dy, dx in _OFFS:
            yy, xx = y + dy, x + dx
            ok = (yy >= 0) & (yy < h) & (xx >= 0) & (xx < w)
            n = yy[ok] * w + xx[ok]
            free = ~cov[n]
            dst.append(n[free])
            src.append(front[ok][free])
        dst = np.concatenate(dst)
        src = np.concatenate(src)
        dst, first = np.unique(dst, return_index=True)
        flat[dst] = flat[src[first]]
        cov[dst] = True
        front = dst


def to_srgb(px, rows=1024):
    """Linear -> sRGB-encoded (0-1, what an 8-bit sRGB image stores) in place, a block of
    rows at a time (no 8K-sized temporaries)."""
    for y in range(0, px.shape[0], rows):
        blk = px[y:y + rows]
        np.clip(blk, 0.0, 1.0, out=blk)
        blk[:] = np.where(blk <= 0.0031308, blk * 12.92,
                          1.055 * np.power(blk, 1.0 / 2.4) - 0.055)


# ---------------------------------------------------------------- 04 Bake from Source

SOURCE_EMIT = "MCP_SOURCE_EMIT_TMP"


def _color_socket(nt):
    """The color a scan material shows: a Principled BSDF's linked Base Color, else a
    linked Emission Color, else (None, a Base Color / Emission default value)."""
    nodes = list(nt.nodes)
    for kind, sock in (('BSDF_PRINCIPLED', "Base Color"), ('EMISSION', "Color")):
        for n in nodes:
            if n.type == kind and n.inputs[sock].links:
                return n.inputs[sock].links[0].from_socket, None
    for kind, sock in (('BSDF_PRINCIPLED', "Base Color"), ('EMISSION', "Color")):
        n = next((n for n in nodes if n.type == kind), None)
        if n is not None:
            return None, tuple(n.inputs[sock].default_value)
    return None, (0.8, 0.8, 0.8, 1.0)


def _used_materials(obj):
    """The materials obj's faces use (by material index)."""
    me = obj.data
    mi = np.empty(len(me.polygons), np.int32)
    me.polygons.foreach_get("material_index", mi)
    slots = obj.material_slots
    return list(dict.fromkeys(slots[i].material for i in np.unique(mi).tolist()
                              if i < len(slots) and slots[i].material is not None))


def _output(nt, target):
    """The Material Output `target` ('CYCLES' / 'EEVEE') renders with: the active one among
    those for All / target, else the first of those, else any."""
    outs = [n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL']
    mine = [n for n in outs if n.target in {'ALL', target}]
    return (next((n for n in mine if n.is_active_output), None) or (mine[0] if mine else None)
            or (outs[0] if outs else None))


def source_colors(src):
    """Every material the source's faces use shows its color as an Emission for one EMIT
    bake: scans are often unlit (image -> Emission, BSDF unconnected), which a Diffuse
    Color bake reads as black."""
    return emission_colors(_used_materials(src), 'CYCLES')


@contextmanager
def emission_colors(mats, target):
    """Every material of `mats` shows its color (_color_socket) as an Emission to `target`'s
    output - read unlit by an EMIT bake or an EEVEE render. The materials are put back after."""
    changed = []
    try:
        for mat in mats:
            if mat is None or not mat.use_nodes or mat.node_tree is None:
                continue
            nt = mat.node_tree
            out = _output(nt, target)
            if out is None:
                continue
            surface = out.inputs["Surface"]
            old = surface.links[0].from_socket if surface.links else None
            sock, value = _color_socket(nt)
            emit = nt.nodes.new("ShaderNodeEmission")
            emit.name = SOURCE_EMIT
            emit.inputs["Strength"].default_value = 1.0
            if sock is not None:
                nt.links.new(sock, emit.inputs["Color"])
            else:
                emit.inputs["Color"].default_value = value
            nt.links.new(emit.outputs[0], surface)
            changed.append((nt, emit, surface, old))
        yield
    finally:
        for nt, emit, surface, old in changed:
            try:
                nt.nodes.remove(emit)
                if old is not None:
                    nt.links.new(old, surface)
            except (ReferenceError, RuntimeError):
                pass

def source_problem(obj, context=None):
    """Why Bake from Source cannot run for `obj` ('' = it can)."""
    context = context or bpy.context
    src = common.data(obj).bake_source
    if src is None and common.self_bake(obj):
        return self_problem(obj)
    if src is None:
        return "No Bake Source (2B Remesh / 2C Retopo, or pick the high poly)"
    if src == obj or src.type != 'MESH':
        return "The Bake Source must be another mesh"
    if context.scene.objects.get(src.name) != src:     # excluded is fine: shown for the bake
        return f"'{src.name}' is not in this scene"
    if not common.has_uv_normal(obj):
        return f"No '{common.UV_NORMAL}' UV map - unwrap the low poly first"
    if src.data is None or not len(src.data.vertices):
        return (f"'{src.name}' has no mesh - if it is offloaded, its scan file was not found: "
                "wait for Google Drive to sync, then open the .blend again")
    return ""


def bake_from_source(context, obj):
    """bake_from_source_steps, blocking."""
    return jobs.run_sync(bake_from_source_steps(context, obj))


def self_problem(obj):
    """Why the 2D self-bake cannot run ('' = it can)."""
    if not common.has_uv_normal(obj):
        return f"No '{common.UV_NORMAL}' UV map - make it in 02 first"
    if obj.data.attributes.get(cp.UV_INDEX) is None:
        return "No uv_index: run 2D Only Project again (Reload All)"
    if not cp._scan_uv(obj, []):
        return "No scan UV map left to read the scan textures with"
    if not any(s.material is not None and not cp._is_ours(s.material)
               for s in obj.material_slots):
        return "No scan material left to bake from"
    return ""


def _scan_mesh(obj):
    """prepare() for the self-bake: the plain mesh, its faces back on their scan material
    (uv_index), the scan UV rendering - its textures have no UV Map node."""
    scan_uv = cp._scan_uv(obj, [])

    def prepare(me):
        if me is None:
            return obj.data
        n = len(me.polygons)
        idx = np.zeros(n, np.int32)
        me.attributes[cp.UV_INDEX].data.foreach_get("value", idx)
        mi = np.empty(n, np.int32)
        me.polygons.foreach_get("material_index", mi)
        me.polygons.foreach_set("material_index", np.where(idx > 0, idx, mi))
        uv = me.uv_layers.get(scan_uv)
        if uv is not None:
            uv.active_render = True
    return prepare


def _bake_self(context, obj):
    """2D Only Project: BAo_ = the scan's own textures rendered by EEVEE onto uv_normal
    (no Bake Source, no rays). A generator (jobs); returns the seconds."""
    scene = context.scene
    s = common.settings(scene)
    d = common.data(obj)
    why = self_problem(obj)
    if why:
        raise RuntimeError(why)
    t0 = time.perf_counter()
    size = common.resolution(obj, scene)
    ba = _work_image(common.ba_name(obj), size, 'sRGB')
    try:
        yield jobs.Step("BAo_: the scan's own textures (EEVEE)")
        px = uv_render(context, obj, size, prepare=_scan_mesh(obj))
        yield jobs.Step("BAo_: margin")
        covered = px[..., 3] > 0.0
        px[..., 3] = 1.0
        to_srgb(px[..., :3])
        extend_margin(px, covered, common.margin_px(s, size))
        ba.pixels.foreach_set(px.ravel())
        del px
    except Exception:
        bpy.data.images.remove(ba)      # the old BAo_ stays as it was
        raise
    yield jobs.Step("BAo_: writing")
    d.ba_image = store_work(scene, ba, d.ba_image, common.ba_name(obj))
    d.bn_stale = d.bn_image is not None
    d.ba_size = size
    d.ba_far_share = d.ba_far_max = d.ba_fit_cage = 0.0
    d.ba_fingerprint = fingerprint.stamp_source(obj)
    d.last_ba_seconds = time.perf_counter() - t0
    if hasattr(obj, "multicamproject_cam") and obj.multicamproject_cam.is_setup:
        cp.ensure_material(obj)         # the BAKED frame shows the new BAo_
    return d.last_ba_seconds


def bake_from_source_steps(context, obj, normal=None):
    """BAo_ (the source's colors) and BNo_ (its surface, tangent normals - only when the
    object's Original Normal is From Original's Surface) onto obj's uv_normal - Selected to Active from the Bake Source, at the object's resolution. Both are
    files in the bake folder, overwritten on the next bake; MCP_ shows them under the
    projection. The low poly and its source are shown for the whole time (a Remesh original
    usually sits in an excluded collection). 2D Only Project: the self-bake instead.
    `normal`: bake BNo_ too (None = when Original Normal is From Original's Surface; 03's
    button bakes BAo_ only). A generator (jobs); returns the seconds."""
    why = source_problem(obj, context) or common.uv_collapsed_text(obj)
    if why:
        raise RuntimeError(why)
    if common.data(obj).bake_source is None and common.self_bake(obj):
        return (yield from _bake_self(context, obj))
    with common.shown(context, [obj, common.data(obj).bake_source]):
        return (yield from _bake_from_source(context, obj, normal))


def _bake_from_source(context, obj, normal=None):
    from .normal import mesh_bake
    scene = context.scene
    s = common.settings(scene)
    d = common.data(obj)
    why = source_problem(obj, context)
    if why:
        raise RuntimeError(why)
    t0 = time.perf_counter()
    src = d.bake_source
    size = common.resolution(obj, scene)    # one resolution: BA_ / BN_ match ALB_ / NOR_
    try:
        from ..remesh import workflow
        workflow.clear_custom_normals(obj)      # they would aim the rays anywhere
    except ImportError:
        pass
    d.ba_far_share, d.ba_far_max, d.ba_fit_cage = source_distance(obj, src)
    was_final = gn_final.is_final(obj)
    ba = _work_image(common.ba_name(obj), size, 'sRGB')
    # BNo_ (Cycles) only when asked for: 07's Bake from Scan bakes it (bake_scan_normal_steps)
    normal = bool(normal)
    bn = (_work_image(common.bn_name(obj), size, 'Non-Color', is_float=True)    # 16-bit PNG
          if normal else None)
    prev = _uv_normal_active(obj)
    try:
        with render_state(scene), \
                selection(context, obj, [obj, src]):
            # the source's colors as Emission (lit or unlit scan alike), baked as EMIT
            with source_colors(src), target_nodes(obj, ba):
                configure(scene, 'EMIT')
                yield jobs.Step("Bake from Source: colors (BAo_)")
                yield from _bake(context, obj, [obj, src], 'EMIT', size, ba,
                                 use_selected_to_active=True, cage_extrusion=common.cage(obj))
            if bn is not None:
                with mesh_bake.smoothed_source(context, src, s) as hp, target_nodes(obj, bn):
                    configure(scene, 'NORMAL')
                    b = scene.render.bake
                    b.normal_space = 'TANGENT'
                    b.normal_r, b.normal_g, b.normal_b = 'POS_X', 'POS_Y', 'POS_Z'     # OpenGL, Y+
                    sel = [obj, hp]
                    hp.select_set(True)
                    yield jobs.Step("Bake from Source: surface (BNo_)")
                    yield from _bake(context, obj, sel, 'NORMAL', size, bn,
                                     use_selected_to_active=True, cage_extrusion=common.cage(obj),
                                     normal_space='TANGENT')
        if _image_black(ba):
            raise RuntimeError(BLACK_TEXT.format("BAo_") + " Check the Bake Source and the Cage, "
                               "or restart Blender if a smaller size works.")
    except Exception:
        bpy.data.images.remove(ba)      # the old BAo_ / BNo_ stay as they were
        if bn is not None:
            bpy.data.images.remove(bn)
        raise
    finally:
        _uv_restore(obj, prev)
        if gn_final.is_final(obj) != was_final:
            gn_final.set_final(obj, scene, was_final)
    yield jobs.Step("Bake from Source: writing BAo_" + (" / BNo_" if bn is not None else ""))
    d.ba_image = store_work(scene, ba, d.ba_image, common.ba_name(obj))
    if bn is not None:
        d.bn_image = store_work(scene, bn, d.bn_image, common.bn_name(obj), normal=True)
    d.bn_stale = bn is None and d.bn_image is not None     # an older BNo_ left as it was
    d.ba_size = size
    d.ba_fingerprint = fingerprint.stamp_source(obj)
    d.last_ba_seconds = time.perf_counter() - t0
    if hasattr(obj, "multicamproject_cam") and obj.multicamproject_cam.is_setup:
        cp.ensure_material(obj)         # the BAKED frame shows the new BAo_ / BNo_
    return d.last_ba_seconds


def bake_scan_normal_steps(context, obj):
    """07 Bake from Scan: BNo_ alone - the Bake Source's surface baked onto obj's uv_normal
    (tangent, OpenGL Y+), BAo_ untouched. A generator (jobs)."""
    from .normal import mesh_bake
    scene = context.scene
    s = common.settings(scene)
    d = common.data(obj)
    src = d.bake_source
    if src is None:
        raise RuntimeError("Bake from Scan needs a Bake Source (2B / 2C)")
    size = common.resolution(obj, scene)
    bn = _work_image(common.bn_name(obj), size, 'Non-Color', is_float=True)    # 16-bit PNG
    prev = _uv_normal_active(obj)
    was_final = gn_final.is_final(obj)
    try:
        with common.shown(context, [obj, src]), render_state(scene), \
                selection(context, obj, [obj, src]), \
                mesh_bake.smoothed_source(context, src, s) as hp, target_nodes(obj, bn):
            configure(scene, 'NORMAL')
            b = scene.render.bake
            b.normal_space = 'TANGENT'
            b.normal_r, b.normal_g, b.normal_b = 'POS_X', 'POS_Y', 'POS_Z'     # OpenGL, Y+
            hp.select_set(True)
            yield jobs.Step("Normal: the scan's surface (BNo_)")
            yield from _bake(context, obj, [obj, hp], 'NORMAL', size, bn,
                             use_selected_to_active=True, cage_extrusion=common.cage(obj),
                             normal_space='TANGENT')
    except Exception:
        bpy.data.images.remove(bn)
        raise
    finally:
        _uv_restore(obj, prev)
        if gn_final.is_final(obj) != was_final:
            gn_final.set_final(obj, scene, was_final)
    yield jobs.Step("Normal: writing BNo_")
    d.bn_image = store_work(scene, bn, d.bn_image, common.bn_name(obj), normal=True)
    d.bn_stale = False


def source_distance(obj, src, samples=4000):
    """(share farther than the Cage, largest distance, the Cage that reaches 99%) from the
    low poly's vertices to the source's surface. Rays start Cage outside the low poly: a
    part farther away than that misses the source (black in BA_) or hits the wrong side."""
    from mathutils.bvhtree import BVHTree
    cage = common.cage(obj)
    dg = bpy.context.evaluated_depsgraph_get()
    tree = BVHTree.FromObject(src.evaluated_get(dg), dg)
    me = obj.data
    n = len(me.vertices)
    if not n:
        return 0.0, 0.0, cage
    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)[np.linspace(0, n - 1, min(samples, n)).astype(int)]
    m = np.array(src.matrix_world.inverted() @ obj.matrix_world, np.float32)
    co = co @ m[:3, :3].T + m[:3, 3]
    dist = np.array([(h[3] if (h := tree.find_nearest(p))[0] is not None else 1e9)
                     for p in co.tolist()], np.float32)
    scale = max(src.matrix_world.to_scale())        # the source's local units -> world
    dist *= scale
    return (float((dist > cage).mean()), float(dist.max()),
            float(np.percentile(dist, 99)) * 1.1)


def needs_source_bake(obj, normal=False):
    """A route that uses the Original and no current BAo_ (or, `normal` - 07 with From
    Original's Surface picked - no current BNo_): 05 / 07 bake from the source first."""
    from . import route
    d = common.data(obj)
    return (route.uses_original(obj) and route.has_original(obj)
            and (d.ba_image is None or not common.file_ok(d.ba_image)
                 or fingerprint.ba_outdated(obj)
                 or (normal and d.bake_source is not None
                     and (d.bn_stale or d.bn_image is None or not common.file_ok(d.bn_image)))))


def needs_projection_bake(obj):
    """A route that uses the Projection and no current BAp_: Bake Final renders it first."""
    from . import route
    d = common.data(obj)
    return (route.uses_projection(obj) and route.has_projection(obj)
            and (d.bap_image is None or not common.file_ok(d.bap_image)
                 or fingerprint.bp_outdated(obj)))


# ---------------------------------------------------------------- 06: BAp_ from the Projection

def _render_albedo(context, obj, size, route_view=None, prepare=None,
                   flat_uv=common.UV_NORMAL, ensure=True):
    """MCP_ rendered by EEVEE on uv_normal (as `route_view` shows it, else as the object's
    route does) with a temporary subdivision against sliding photos, margin filled:
    (size, size, 4) sRGB-encoded floats. A generator (jobs)."""
    s = common.settings(context.scene)
    missing = cp.fill_cam_images(obj)       # never bake an empty (pink) Cam texture
    if missing:
        raise RuntimeError(f"Camera slot(s) {', '.join(map(str, missing))} have no "
                           "image - it would bake pink (Reload All / pick the photo)")
    if ensure:          # False: the caller swapped an image in MCP_ (a Texture Tile's BAo_)
        cp.ensure_material(obj)
    gn_final.set_final(obj, context.scene, False)
    context.view_layer.update()
    with subdivided(context, obj), paint_soften.softened(obj), (
            cp.route_override(obj, route_view) if route_view else _nothing()):
        px = uv_render(context, obj, size, prepare=prepare, flat_uv=flat_uv)
    if not px[..., :3].any():
        raise RuntimeError(BLACK_TEXT.format("The render"))
    yield jobs.Step("Albedo: margin")
    covered = px[..., 3] > 0.0
    px[..., 3] = 1.0
    to_srgb(px[..., :3])
    extend_margin(px, covered, common.margin_px(s, size))
    return px


@contextmanager
def _nothing():
    yield


def bake_projection_steps(context, obj):
    """BAp_<name>: MCP_ as From Projection shows it (the cameras where they see the face,
    grey elsewhere) - a file in the bake folder. A generator (jobs); returns the seconds."""
    from . import route
    scene = context.scene
    d = common.data(obj)
    if not route.has_projection(obj):
        raise RuntimeError("No camera projection (02)")
    size = common.resolution(obj, scene)
    t0 = time.perf_counter()
    was_final = gn_final.is_final(obj)
    tmp = _work_image(common.bap_name(obj), size, 'sRGB')
    try:
        yield jobs.Step("Projection: EEVEE render (BAp_)")
        px = yield from _render_albedo(context, obj, size, route_view=route.PROJECTION)
        tmp.pixels.foreach_set(px.ravel())
        del px
    except Exception:
        bpy.data.images.remove(tmp)
        raise
    finally:
        if gn_final.is_final(obj) != was_final:
            gn_final.set_final(obj, scene, was_final)
    yield jobs.Step("Projection: writing BAp_")
    d.bap_image = store_work(scene, tmp, d.bap_image, common.bap_name(obj))
    d.bp_size = size
    d.bp_fingerprint = fingerprint.stamp_projection(obj)
    d.last_bp_seconds = time.perf_counter() - t0
    return d.last_bp_seconds


# ---------------------------------------------------------------- 06 Bake Final

def _save_albedo(obj, scene, tmp, path):
    """tmp (8-bit) into ALB_<name>.png; ALB_ is the same image every time, on that file."""
    d = common.data(obj)
    name = common.alb_name(obj)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp.filepath_raw = path
    tmp.file_format = 'PNG'
    tmp.save(filepath=path)
    img = d.alb_image or bpy.data.images.get(name)
    if img is None:
        img = bpy.data.images.load(path, check_existing=False)
        img.name = name
    elif img.name != name and not bpy.data.images.get(name):
        img.name = name
    img.colorspace_settings.name = 'sRGB'
    link_file(img, path)
    d.alb_image = img


def _save_paint(obj):
    """The object's dirty paint textures into their files (a step for the status bar)."""
    from ... import module_manager
    if not module_manager.is_loaded("camera_project"):
        return
    from ..camera_project import paint_tex
    if any(img.is_dirty for img in paint_tex.images(obj).values()):
        yield jobs.Step("Saving the paint textures (CMX1_ / CMX2_ / MSK_)")
        paint_tex.save_dirty([obj])


def bake_albedo(context, obj):
    """bake_albedo_steps, blocking."""
    return jobs.run_sync(bake_albedo_steps(context, obj))


def bake_albedo_steps(context, obj, _whole=False):
    """ALB_<name> by the object's Bake Route:
        From Original    a copy of BAo_ (baked from the source first when needed)
        From Projection  a copy of BAp_ (rendered first when needed)
        Mixed            MCP_ (BAo_ and the projection by the VCMix mask) rendered by EEVEE
                         on uv_normal; BAp_ is rendered too (BNp_ is made from it)
    The object's paint textures (CMX1_ / CMX2_ / MSK_) are written to their files too, so
    the files hold the painting this ALB_ was baked from (else only a .blend save writes
    them). Builds MAT_, stores the fingerprint; the object ends up in Final. A generator
    (jobs); returns the seconds."""
    from . import route
    from . import tiles_bake
    if tiles_bake.is_on(obj) and not _whole:
        # Texture Tiles: one ALB_ per tile through uv_tiles (only the ones not current); the
        # object's own ALB_ on uv_normal only with Advanced > One texture (debug) - the tile
        # bake makes BAo_ / the projection / the paint files it needs itself
        from ... import steps
        t0 = time.perf_counter()
        steps.forget()
        if not steps._merged(obj) and not steps.whole_alb_fresh(obj):
            yield jobs.Step("ALB_ of the whole object (uv_normal)", 0.0)
            yield from bake_albedo_steps(context, obj, _whole=True)
        yield jobs.Step("ALB_ of each tile (uv_tiles)", 0.0)
        yield from tiles_bake.bake_steps(context, obj, albedo=True, normal=False)
        material.build(obj, context.scene)
        from . import tiles_view
        tiles_view.build_materials(obj)
        gn_final.set_final(obj, context.scene, True)        # GN-Tiles follows
        secs = time.perf_counter() - t0
        common.data(obj).last_bake_seconds = secs
        return secs
    scene = context.scene
    d = common.data(obj)
    size = common.resolution(obj, scene)
    t0 = time.perf_counter()
    name = common.alb_name(obj)
    path = common.texture_path(scene, name)
    from ..tex_override import core as tex
    if tex.loads(scene, obj, 'ALB'):    # TexOverride Load: the file in 02.Overrides, as it is
        yield jobs.Step(f"Albedo: Load {os.path.basename(tex.override_path(scene, obj, 'ALB'))}")
        tex.link(scene, obj, 'ALB')
        d.last_bake_seconds = time.perf_counter() - t0
        return d.last_bake_seconds
    why = route.problem(obj)
    if why:
        raise RuntimeError(why)
    r = route.get(obj)
    if needs_source_bake(obj):
        yield jobs.Step("Bake BAo_", 0.0)
        yield from bake_from_source_steps(context, obj, normal=False)
    if needs_projection_bake(obj):
        yield from bake_projection_steps(context, obj)
    if r == route.ORIGINAL:
        yield jobs.Step(f"Albedo: copying BAo_ to {os.path.basename(path)}")
        d.alb_image = copy_file(scene, common.bao_source(obj), name, d.alb_image)
    elif r == route.PROJECTION:
        yield jobs.Step(f"Albedo: copying BAp_ to {os.path.basename(path)}")
        d.alb_image = copy_file(scene, d.bap_image, name, d.alb_image)
    else:
        # a fresh 8-bit image nothing else uses: the ALB image itself may hold a float
        # buffer (GN-Final samples it for "Sampled from ALB"), and a float buffer saves 16-bit
        tmp = bpy.data.images.new(TMP_IMAGE, size, size, alpha=False, float_buffer=False)
        tmp.colorspace_settings.name = 'sRGB'
        try:
            yield jobs.Step("Albedo: EEVEE render (Mixed)")
            px = yield from _render_albedo(context, obj, size)
            tmp.pixels.foreach_set(px.ravel())
            del px
            yield jobs.Step(f"Albedo: writing {os.path.basename(path)}")
            _save_albedo(obj, scene, tmp, path)
        finally:
            bpy.data.images.remove(tmp)
    d.alb_size = size
    yield from _save_paint(obj)
    material.build(obj, scene)
    d.fingerprint = fingerprint.compute(obj)
    d.last_bake_seconds = time.perf_counter() - t0
    gn_final.set_final(obj, scene, True)
    return d.last_bake_seconds


MASK_EMIT = "MCP_MASK_EMIT_TMP"


def bake_mask(context, obj, size):
    """bake_mask_steps, blocking."""
    return jobs.run_sync(bake_mask_steps(context, obj, size))


def bake_mask_steps(context, obj, size):
    """The blend mask (0 = baked, 1 = projected) on uv_normal as (size, size) floats, rows
    bottom-up - MCP_'s mask sent to an Emission, rendered by EEVEE on uv_normal (uv_render).
    None without a projection. A generator (jobs)."""
    scene = context.scene
    s = common.settings(scene)
    mat = cp.data(obj).material if hasattr(obj, "multicamproject_cam") else None
    nt = mat.node_tree if mat is not None else None
    mix = nt.nodes.get("Blend Mix") if nt is not None else None
    out = nt.nodes.get("Material Output") if nt is not None else None
    if common.cp_modifier(obj) is None or mix is None or out is None or not mix.inputs[0].links:
        return None
    mask_out = mix.inputs[0].links[0].from_socket
    surface = out.inputs["Surface"]
    old = surface.links[0].from_socket if surface.links else None
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.name = MASK_EMIT
    was_final = gn_final.is_final(obj)
    try:
        nt.links.new(mask_out, emit.inputs["Color"])
        nt.links.new(emit.outputs[0], surface)
        gn_final.set_final(obj, scene, False)
        context.view_layer.update()
        yield jobs.Step("Normal: blend mask (EEVEE)")
        with subdivided(context, obj), paint_soften.softened(obj):    # the same mask as ALB_
            px = uv_render(context, obj, size, emit=False)
        mask = np.ascontiguousarray(px[..., :1])
        covered = px[..., 3] > 0.0
        del px
        extend_margin(mask, covered, common.margin_px(s, size))
        return np.clip(mask[..., 0], 0.0, 1.0)
    finally:
        nt.nodes.remove(emit)
        if old is not None:
            nt.links.new(old, surface)
        if gn_final.is_final(obj) != was_final:
            gn_final.set_final(obj, scene, was_final)
