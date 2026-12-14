"""
inpaint.py — Inpaint: remove spots (the scan's markers) from a camera photo, a BAo_ or an ALB_,
like Photoshop's content-aware fill. Image Editor only, next to Liquify and Lasso. The sources
and their _inpaint files: sources.py.

One working copy: Start loads the shown image's file fresh into MCP_IP_<name> (a generated
image, never saved) and the editor shows it. Every edit goes into that copy only:
  B  Brush   paint the selection (Alt / Ctrl: erase it)
  L  Lasso   drag a free lasso, or click points (click point 1 / double-click / Enter
             closes); Alt / Ctrl subtracts
  P  Patch   like Photoshop's Patch: lasso the spot (Shift adds, Alt / Ctrl subtracts),
             then drag the selection onto a clean area - on release the spot takes that
             area's pixels, their colour matched to the spot's edge (inpaint_fill.patch).
             For a spot across a content edge, which a fill smears
  F  Radius  drag the brush size (click / Enter keeps it, Esc / right-click puts it back)
  Enter      fill the selection (done on release when "Fill on Release" is on)
Each fill is one step of the session's own undo (Ctrl+Z / Ctrl+Shift+Z, also in the panel):
pixel writes are outside Blender's undo. Fills are not written into the 8K copy (0.3 s each:
foreach_set + the GPU upload); each is drawn as a texture over the editor (the copy is a byte
sRGB image shown without view transform, so its pixels draw as they are). The copy gets the
pixels at Save, or when the undo limit drops a fill.

Shift+Enter / Save: the copy is written as the source's _inpaint file (the original stays as it was)
and everything that shows the source takes it - what was made from it is outdated (a BG or
BAo_: 05 Bake Albedo again, an ALB_: 07 Generate Normal again). Esc, another selection or
another image in the editor end the modal (Esc first drops a lasso being drawn) and ask: Save / Discard / Keep (the copy
waits; the panel resumes or ends it).

The fill itself is inpaint_fill.py (pure numpy). Each UV island of uv_normal (plus its bake
margin) is filled from itself only: a selection across a seam never pulls the other side's
colours in, and the black outside the islands never bleeds in.
"""
import math
import os
import time

import bpy
from bpy.app.handlers import persistent
from bpy.props import EnumProperty, StringProperty

try:
    import gpu
    from gpu_extras.batch import batch_for_shader
except Exception:
    gpu = None
    batch_for_shader = None

try:
    import blf
except Exception:
    blf = None

import numpy as np

from . import inpaint_fill as ipf
from . import lasso_raster, props, sources

PREFIX = "MCP_IP_"
KEY = "mcp_ip_alb"          # on the copy: the edited image's name (leftover clean-up)

UNDO_BYTES = 1024 * 1024 * 1024
PUSH_AFTER = 0.4            # s after the last fill / undo: the copy takes the pixels (push)
# the editor's own view keys (Numpad . View Selected, Home, numpad zoom) - the modal used
# to swallow every key over the image (2026-11-03)
VIEW_KEYS = {'NUMPAD_PERIOD', 'HOME', 'NUMPAD_PLUSMINUS', 'NUMPAD_PLUS', 'NUMPAD_MINUS',
             'NUMPAD_1', 'NUMPAD_2', 'NUMPAD_4', 'NUMPAD_8', 'NDOF_MOTION',
             'NDOF_BUTTON_FIT'}
CONTEXT_PX = 384            # most pixels of known context around a fill
CLOSE_PX = 12.0             # region pixels: a click this close to point 1 closes the lasso
DRAG_PX = 6.0               # region pixels a press has to move to be a free lasso
OVERLAY_MAX = 512           # long side of the selection overlay texture

_session = None
_final = ""                 # the object an Inpaint Final starts on (its lock does not stop it)
_direct = ""                # the object whose ALB_ an Inpaint from 07 edits in place (Save
                            # writes the file itself, a copy in _previous: baking.alb_history)
_direct_tile = -1           # with _direct: that Texture Tile's ALB_ (export/tiles.py)
_direct_kind = 'ALB'        # with _direct_tile: its ALB_ or its BAo_
_op = None                  # the running modal (one at a time)
_draw_handle = None
_panel_handles = []         # draw handlers measuring the overlapping sidebars (_measure_panels)
_panels_bottom = {}         # region pointer -> lowest pixel row its panels cover (region space)


def _baking():
    from ..baking import common, engine, handmade
    return common, engine, handmade


# ── Session ───────────────────────────────────────────────────────────────────

class Session:
    """The working copy of one image (a source's original or its _inpaint): pixels,
    selection, undo. Names only - undo reloads IDs."""

    def __init__(self, img, src, temp, buf, tris, margin):
        tris, islands = tris if tris is not None else (None, None)
        self.alb_name = img.name                # the edited image (any source)
        self.kind = src.kind
        self.tile = getattr(src, "tile", -1)    # a Texture Tile's ALB_ (edited in place)
        self.obj_name = src.owner.name          # the object, or the camera of a BG
        self.temp_name = temp.name
        self.path = _baking()[0].image_file(img)
        self.buf = buf                          # (h, w, 4) float32, the copy's pixels
        self.h, self.w = buf.shape[:2]
        self.tris = tris                        # uv_normal triangles in pixels, or None
        self.islands = islands                  # UV island (1..K) per triangle
        self.margin = margin
        self.sel = np.zeros((self.h, self.w), dtype=bool)
        self.sel_rect = None                    # bounds of everything touched in sel
        self.undo = []                          # [(x0, y0, before, after)]
        self.redo = []
        self.baked = []                         # undo records the copy holds already (push)
        self.overlay = None                     # (texture, rect) of the selection
        self.overlay_dirty = False
        self.tex = {}                           # id(undo record) -> GPU texture of its after
        self.pins = {}                          # editor area pointer -> its pin at Start
        self.uv = {}                            # editor area pointer -> (show_uv, opacity) at Start
        self.back_3d = None                     # area pointer: a 3D View turned UV Editor for
                                                # this Inpaint - a 3D View again at the end
        act = bpy.context.view_layer.objects.active
        self.active_name = act.name if act is not None else ""     # the selection at Start
        # Inpaint Final (05 row): the Finalized ALB_ of a locked object - Save makes NOR_
        # from it again and locks it again (baking.operators.FinalInpaintDone)
        self.final = src.kind == 'ALB' and _final == src.owner.name
        # Inpaint from 07's ALB_ row: Save writes over the edited file itself (Undo there)
        # (a tile's ALB_ / BAo_ always: they have no _inpaint copy)
        self.direct = self.tile >= 0 or (src.kind == 'ALB' and _direct == src.owner.name)

    @property
    def temp(self):
        return bpy.data.images.get(self.temp_name)

    @property
    def alb(self):
        return bpy.data.images.get(self.alb_name)

    @property
    def obj(self):
        return bpy.data.objects.get(self.obj_name)

    @property
    def src(self):
        owner = self.obj
        return sources.Source(self.kind, owner, self.tile) if owner is not None else None

    # selection
    def touch(self, rect):
        if rect is None:
            return
        if self.sel_rect is None:
            self.sel_rect = rect
        else:
            a = self.sel_rect
            self.sel_rect = (min(a[0], rect[0]), min(a[1], rect[1]),
                             max(a[2], rect[2]), max(a[3], rect[3]))
        self.overlay_dirty = True

    def has_selection(self):
        if self.sel_rect is None:
            return False
        x0, y0, x1, y1 = self.sel_rect
        return bool(self.sel[y0:y1, x0:x1].any())

    def clear_selection(self):
        if self.sel_rect is not None:
            x0, y0, x1, y1 = self.sel_rect
            self.sel[y0:y1, x0:x1] = False
        self.sel_rect = None
        self.overlay = None
        self.overlay_dirty = False

    # pixels
    def push(self):
        img = self.temp
        if img is not None:
            lasso_raster.write_pixels(img, self.buf)
        self.baked = list(self.undo)            # in the copy now: no longer drawn over it
        redraw()

    def is_baked(self, rec):
        return any(r is rec for r in self.baked)

    def _record(self, x0, y0, before, after):
        for rec in self.redo:
            self.tex.pop(id(rec), None)
        self.undo.append((x0, y0, before, after))
        self.redo.clear()
        _schedule_push()
        total = sum(r[2].nbytes * 2 for r in self.undo)
        dropped = False
        while len(self.undo) > 1 and total > UNDO_BYTES:
            rec = self.undo.pop(0)
            self.tex.pop(id(rec), None)
            total -= rec[2].nbytes * 2
            dropped = True
        if dropped:
            self.push()         # a dropped fill is no longer drawn: the copy needs its pixels

    def patch_texture(self, rec):
        """GPU texture of a fill's pixels (built once, drawn over the editor)."""
        tex = self.tex.get(id(rec))
        if tex is None and gpu is not None:
            temp = self.temp
            px = lasso_raster.to_display(rec[3], temp is not None and temp.is_float)
            px[..., 3] = 1.0
            try:
                tex = self.tex[id(rec)] = lasso_raster.make_texture(px)
            except Exception as e:
                print(f"[MultiCamProject] Inpaint patch texture: {e}")
        return tex

    def step(self, back):
        src, dst = (self.undo, self.redo) if back else (self.redo, self.undo)
        if not src:
            return False
        rec = src.pop()
        x0, y0, before, after = rec
        h, w = before.shape[:2]
        self.buf[y0:y0 + h, x0:x0 + w] = before if back else after
        dst.append(rec)
        if self.is_baked(rec):  # the copy holds it: write it again (0.3 s at 8K)
            self.push()
        else:
            _schedule_push()
        redraw()                # the overlay follows the undo list; the copy is not written
        return True

    def fill(self, st):
        """Fill the selection: one undo step. Returns the filled pixel count."""
        if self.sel_rect is None:
            return 0
        x0, y0, x1, y1 = self.sel_rect
        box = ipf.bbox(self.sel[y0:y1, x0:x1])
        if box is None:
            self.clear_selection()
            return 0
        rect = (x0 + box[0], y0 + box[1], x0 + box[2], y0 + box[3])
        size = max(rect[2] - rect[0], rect[3] - rect[1])
        # context around the hole: as big as the hole, but no more than CONTEXT_PX - the
        # fill learns from the pixels near its edge; a 1200 px hole made a 3600 px crop
        cx0, cy0, cx1, cy1 = ipf.crop_rect(rect, self.w, self.h,
                                           min(max(32, size), CONTEXT_PX) + st.grow
                                           + self.margin)
        crop = self.buf[cy0:cy1, cx0:cx1]
        hole = self.sel[cy0:cy1, cx0:cx1]
        labels = None
        if self.tris is not None:       # island per pixel; the bake margin joins its island
            labels = ipf.rasterize_triangles(self.tris, cx0, cy0, cx1 - cx0, cy1 - cy0,
                                             labels=self.islands)
            labels = ipf.dilate_labels(labels, self.margin) if labels.any() else None
        out, used = ipf.fill(crop, hole, grow=st.grow, grain=st.grain, labels=labels)
        self.clear_selection()
        ub = ipf.bbox(used)
        if ub is None:
            return 0
        ux0, uy0, ux1, uy1 = ub
        before = crop[uy0:uy1, ux0:ux1].copy()
        after = out[uy0:uy1, ux0:ux1].copy()
        crop[uy0:uy1, ux0:ux1] = after
        self._record(cx0 + ux0, cy0 + uy0, before, after)
        redraw()
        return int(used.sum())

    def patch_rect(self, st):
        """Bounds the Patch writes (the selection plus its feather and a 1 px ring), or None."""
        if self.sel_rect is None:
            return None
        x0, y0, x1, y1 = self.sel_rect
        box = ipf.bbox(self.sel[y0:y1, x0:x1])
        if box is None:
            return None
        return ipf.crop_rect((x0 + box[0], y0 + box[1], x0 + box[2], y0 + box[3]),
                             self.w, self.h, st.patch_feather + 2)

    def clamp_offset(self, rect, dx, dy):
        """(dx, dy) keeping the patch's source - rect moved by it - inside the image."""
        x0, y0, x1, y1 = rect
        return (int(min(max(round(dx), -x0), self.w - x1)),
                int(min(max(round(dy), -y0), self.h - y1)))

    def patch(self, st, dx, dy):
        """Patch: the selection takes the pixels at (dx, dy) from it, matched to its edge (or
        copied as they are). One undo step. Returns the patched pixel count."""
        rect = self.patch_rect(st)
        if rect is None:
            self.clear_selection()
            return 0
        dx, dy = self.clamp_offset(rect, dx, dy)
        if dx == 0 and dy == 0:
            return 0
        x0, y0, x1, y1 = rect
        dst = self.buf[y0:y1, x0:x1]
        src = self.buf[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
        labels = None
        if self.tris is not None:       # written on the islands only, matched per island
            labels = ipf.rasterize_triangles(self.tris, x0, y0, x1 - x0, y1 - y0,
                                             labels=self.islands)
            labels = ipf.dilate_labels(labels, self.margin) if labels.any() else None
        out, used = ipf.patch(dst, src, self.sel[y0:y1, x0:x1], match=st.patch_match,
                              feather=st.patch_feather, labels=labels)
        self.clear_selection()
        ub = ipf.bbox(used)
        if ub is None:
            return 0
        ux0, uy0, ux1, uy1 = ub
        before = dst[uy0:uy1, ux0:ux1].copy()
        after = out[uy0:uy1, ux0:ux1].copy()
        dst[uy0:uy1, ux0:ux1] = after
        self._record(x0 + ux0, y0 + uy0, before, after)
        redraw()
        return int(used.sum())


def active():
    """The open session, or None (also drops one whose copy disappeared)."""
    global _session
    if _session is not None and _session.temp is None:
        _session = None
    return _session


def running():
    return _op is not None


def owns(img):
    """img is the open session's working copy (Lasso and Liquify edit it through it)."""
    s = active()
    return s is not None and img is not None and img.name == s.temp_name


def dormant():
    """Lasso or Liquify works on the copy now: the Inpaint modal lets every event through."""
    from . import lasso_draw, session
    if lasso_draw.get_active_op() is not None:
        return True
    lq = session.active()
    return lq is not None and _session is not None and lq.photo_name == _session.temp_name


_push_at = [0.0]


def _schedule_push():
    """The copy takes the buffer PUSH_AFTER s after the last change (one 0.3 s write at 8K
    for a run of fills). Until then a fill is an overlay - drawn outside Blender's colour
    management, its whole box showed lighter than the image (2026-11-03)."""
    _push_at[0] = time.time() + PUSH_AFTER
    if not bpy.app.timers.is_registered(_auto_push):
        bpy.app.timers.register(_auto_push, first_interval=PUSH_AFTER)


def _auto_push():
    wait = _push_at[0] - time.time()
    if wait > 0.01:
        return wait
    s = active()
    if s is None:
        return None
    if dormant() or (_op is not None and getattr(_op, "_dragging", False)):
        return 0.3              # Lasso / Liquify on the copy, or a stroke going on: later
    if any(not s.is_baked(r) for r in s.undo):
        s.push()
    return None


def record_edit(x0, y0, before):
    """Lasso / Liquify changed the session's pixels (s.buf) in the block at (x0, y0) that
    held `before`: one undo step, drawn like a fill and written by Save. Returns it."""
    s = active()
    if s is None:
        return None
    h, w = before.shape[:2]
    s._record(x0, y0, before, s.buf[y0:y0 + h, x0:x0 + w].copy())
    redraw()
    return s.undo[-1] if s.undo else None


def revert_edit(rec):
    """Take a record_edit back (the Lasso's Esc / Ctrl+Z): its pixels and its step go,
    nothing to redo. False when the session no longer has it."""
    s = active()
    i = next((i for i, r in enumerate(s.undo) if r is rec), None) if s is not None else None
    if i is None:
        return False
    x0, y0, before, _after = rec
    h, w = before.shape[:2]
    s.buf[y0:y0 + h, x0:x0 + w] = before
    s.undo.pop(i)
    s.tex.pop(id(rec), None)
    if s.is_baked(rec):
        s.push()
    redraw()
    return True


def is_temp(img):
    return img is not None and KEY in img


def redraw():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in {'VIEW_3D', 'IMAGE_EDITOR'}:
                area.tag_redraw()


# ── Target ────────────────────────────────────────────────────────────────────

def target(context):
    """(image, Source): the source image this editor shows, else the active object's
    preferred one (sources.preferred)."""
    sp = context.space_data
    img = sp.image if sp is not None and sp.type == 'IMAGE_EDITOR' else None
    src = sources.classify(img)
    if src is not None:
        return img, src
    img = sources.preferred(context.active_object)
    src = sources.classify(img)
    return (img, src) if src is not None else (None, None)


def locked(src):
    """Why the source can't be inpainted now: its object is Locked Finish ('' = it can) -
    except the ALB_ an Inpaint Final opens (the final texture, before its NOR_)."""
    if src is None or src.kind == 'BG':
        return ""
    if sources.tiled(src.owner) and getattr(src, "tile", -1) < 0:
        return "Texture Tiles: bake, then inpaint the tiles' ALB_ (06)"
    if src.kind == 'ALB' and _final and _final == src.owner.name:
        return ""
    d = getattr(src.owner, "multicamproject_bake", None)
    return "Locked Finish: unlock it in 08 first" if d is not None and d.locked else ""


def start_reason(context):
    """None when Inpaint can start (or resume) here, else why not."""
    if running():
        return "Inpaint is running"
    if active() is not None:
        return None                     # resume
    from . import lasso_draw, session
    if lasso_draw.get_active_op() is not None:
        return "The lasso is running"
    if session.active() is not None:
        return "A Liquify session is running - Bake or Cancel it first"
    img, src = target(context)
    if img is None:
        return "Show an ALB_, BAo_ or camera photo here, or select a baked object"
    why = locked(src)
    if why:
        return why
    path = _baking()[0].image_file(img)
    if not path or not os.path.isfile(path):
        return f"{img.name} has no file - bake it again"
    return None


def _uv_triangles(obj, w, h, tile=-1):
    """(uv_normal triangles of obj in image pixels (n, 3, 2), UV island per triangle), or
    None. `tile` >= 0: that Texture Tile's faces on uv_tiles, moved into 0-1."""
    me = obj.data if obj.type == 'MESH' else None
    if me is not None and obj.mode == 'EDIT':
        obj.update_from_editmode()      # in Edit Mode the mesh's UV data reads empty
    if tile >= 0 and me is not None:
        return _tile_triangles(obj, w, h, tile)
    uv = me.uv_layers.get("uv_normal") if me is not None else None
    if uv is None:
        return None
    me.calc_loop_triangles()
    n = len(me.loop_triangles)
    if not n:
        return None
    loops = np.empty(n * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("loops", loops)
    uvs = np.empty(len(me.loops) * 2, dtype=np.float32)
    if obj.mode == 'EDIT':      # the layer's data reads empty there: the edit mesh has them,
        import bmesh            # its loops in the mesh's order (faces, then their loops)
        bm = bmesh.from_edit_mesh(me)
        lay = bm.loops.layers.uv.get("uv_normal")
        if lay is None:
            return None
        flat = [c for f in bm.faces for lp in f.loops for c in lp[lay].uv]
        if len(flat) != len(uvs):
            return None
        uvs[:] = flat
    else:
        uv.data.foreach_get("uv", uvs)
    tris = uvs.reshape(-1, 2)[loops].reshape(n, 3, 2)
    vidx = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", vidx)
    islands = ipf.triangle_islands(vidx[loops].reshape(n, 3), tris)
    return tris * np.array((w, h), dtype=np.float32), islands


def _tile_triangles(obj, w, h, k):
    """_uv_triangles of Texture Tile k: its faces' uv_tiles - (k, 0), Object Mode data."""
    from ..export import tiles
    me = obj.data
    uv = me.uv_layers.get(tiles.UV_FINAL)
    if uv is None:
        return None
    me.calc_loop_triangles()
    n = len(me.loop_triangles)
    if not n:
        return None
    loops = np.empty(n * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("loops", loops)
    tp = np.empty(n, dtype=np.int32)
    me.loop_triangles.foreach_get("polygon_index", tp)
    ft, _over = tiles.face_tiles(obj)
    keep = ft[tp] == k
    if not keep.any():
        return None
    loops = loops.reshape(n, 3)[keep].ravel()
    n = int(keep.sum())
    uvs = np.empty(len(me.loops) * 2, dtype=np.float32)
    uv.data.foreach_get("uv", uvs)
    uvs = uvs.reshape(-1, 2)
    uvs[:, 0] -= k - tiles.current_shift(obj)     # a tile shown in Edit Mode moved them
    tris = uvs[loops].reshape(n, 3, 2)
    vidx = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", vidx)
    islands = ipf.triangle_islands(vidx[loops].reshape(n, 3), tris)
    return tris * np.array((w, h), dtype=np.float32), islands


def start(context):
    """A working copy of the target ALB_, shown in this editor. Returns the session."""
    global _session
    reason = start_reason(context)
    if reason:
        raise ValueError(reason)
    if active() is not None:
        return _session
    common, _engine, _hm = _baking()
    alb, src = target(context)
    owner = bpy.data.objects.get(_direct) if _direct else None
    if owner is not None and _direct_tile >= 0:     # a Texture Tile's ALB_ / BAo_ row
        src = sources.Source(_direct_kind, owner, _direct_tile)
        alb = sources.original(src)
    elif owner is not None:     # 07's brush: the ALB_ the model uses, whatever the editor shows
        alb = common.alb_source(owner)    # (in Edit Mode it had switched to BAo_, 2026-11-03)
        src = sources.Source('ALB', owner)
    path = common.image_file(alb)
    file = bpy.data.images.load(path, check_existing=False)    # the file, not the float
    try:                                                       # buffer GN-Final may hold
        w, h = file.size
        if w < 2 or h < 2:
            raise ValueError(f"Cannot read {os.path.basename(path)}")
        buf = lasso_raster.read_pixels(file)
        is_float = file.is_float
    finally:
        bpy.data.images.remove(file)
    temp = bpy.data.images.new((PREFIX + alb.name)[:63], w, h, alpha=False,
                               float_buffer=is_float)
    temp.colorspace_settings.name = 'sRGB'
    temp[KEY] = alb.name
    margin = common.margin_px(common.settings(context.scene), w)
    # a baked texture fills per UV island of uv_normal; a photo is one piece
    tris = (_uv_triangles(src.owner, w, h, getattr(src, "tile", -1)) if src.kind != 'BG'
            else None)
    _session = Session(alb, src, temp, buf, tris, margin if src.kind != 'BG' else 0)
    _session.push()
    _ensure_handler()
    return _session


def _image_editors():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                yield area


def apply_uv(s=None):
    """Editors on the copy show the UV overlay as the Inpaint panel says (off by default:
    the wireframe hides the spots); each editor's own setting is kept for _restore_uv."""
    s = s or active()
    if s is None:
        return
    st = props.inpaint_settings()
    for area in _image_editors():
        sp = area.spaces.active
        if sp.image is None or sp.image.name != s.temp_name:
            continue
        uv = sp.uv_editor
        s.uv.setdefault(area.as_pointer(), (uv.show_uv, uv.uv_opacity))
        uv.show_uv = st.show_uv
        uv.uv_opacity = st.uv_opacity
        area.tag_redraw()


def _restore_uv(s):
    for area in _image_editors():
        saved = s.uv.get(area.as_pointer())
        if saved is not None:
            uv = area.spaces.active.uv_editor
            uv.show_uv, uv.uv_opacity = saved
            area.tag_redraw()
    s.uv.clear()


def _show(img_from, img_to, pins=None):
    """Editors on img_from show img_to. Setting the image from Python pins the editor: with
    `pins` ({area pointer: pin at Start}) the pin goes back to what it was, and an unpinned
    editor shows what Blender would show now - the active object's active Image Texture
    (it missed the selection change while it was pinned)."""
    for area in _image_editors():
        sp = area.spaces.active
        if sp.image != img_from:
            continue
        sp.image = img_to
        if pins is None:
            continue
        pin = pins.get(area.as_pointer(), False)
        if not pin and img_to is None:      # else it stays on what was inpainted
            follow = _auto_image(bpy.context.view_layer.objects.active)
            if follow is not None and follow != sp.image:
                sp.image = follow
        sp.use_image_pin = pin


def _auto_image(obj):
    """The image an unpinned editor follows for `obj`: the add-on's preferred source image
    (sources.preferred), else Blender's - the active material's active Image Texture node."""
    img = sources.preferred(obj)
    if img is not None:
        return img
    mat = obj.active_material if obj is not None else None
    nt = mat.node_tree if mat is not None else None
    node = nt.nodes.active if nt is not None else None
    if node is not None and node.type == 'TEX_IMAGE':
        from ... import quality
        return quality.full(node.image)
    return None


def save():
    """The copy written as the source's _inpaint file (the original is never written); the
    source's users take it. Ends the session. Returns the _inpaint image."""
    s = active()
    if s is None:
        raise ValueError("No Inpaint open")
    src, temp = s.src, s.temp
    if src is None or s.alb is None:
        raise ValueError(f"{s.alb_name} is gone - Discard")
    if s.direct or getattr(src, "tile", -1) >= 0:   # 07 / a tile / Save into ALB_: the
        # ALB_ file itself, Undo in 07 (a tile's ALB_ has no _inpaint copy)
        img = _save_into_alb(s, src)
        _end(img)
        return img
    # the copy's pixels with every fill (they were only drawn so far), straight to the PNG
    img = sources.save_pixels(src, bpy.context.scene, s.buf, skip=temp)
    _end(img)
    if s.final:             # the final ALB_ changed: NOR_ from it again, locked again
        try:
            bpy.ops.multicamproject.final_inpaint_done(object_name=s.obj_name)
        except Exception as e:
            print(f"[MultiCamProject] Inpaint Final: {e} - 07 + Lock by hand")
    return img


def _save_into_alb(s, src):
    """The copy written over the ALB_ file the model uses (a copy in _previous first, Undo
    in 07); an _inpaint is then switched off, so that file is the one ALB_. Returns ALB_."""
    from ..baking import alb_history
    common = _baking()[0]
    obj = src.owner
    d = obj.multicamproject_bake
    target = sources.original(src)      # the object's ALB_, or the tile's
    path = common.image_file(target)
    if not path or not os.path.isfile(path):
        raise ValueError(f"{target.name if target else 'ALB_'} has no file")
    from ..camera_project import imgsize
    size = imgsize.size(target)
    if size and tuple(size) != (s.w, s.h):
        raise ValueError(f"ALB_ is {size[0]}px, this copy {s.w}px - not written")
    alb_history.write_rgb(obj, path, bpy.context.scene, s.buf)
    k = getattr(src, "tile", -1)
    if k >= 0 and src.kind == 'BAO':
        _tile_bao_saved(obj, k, target)
    if k >= 0:
        return target
    if d.alb_inpaint is not None and d.alb_use_inpaint:
        d.alb_use_inpaint = False
        sources.relink(src, bpy.context.scene)
    return d.alb_image


def _tile_bao_saved(obj, k, img):
    """A tile's BAo_ was inpainted in place: its ALB_ is outdated (the next 05 makes it from
    this BAo_), and the object's BAo_ (uv_normal, the Processing view) takes it on the
    tile's faces - as the export button's Overwrite BAo_ does."""
    from ..baking import cache
    from ..export import tiles
    tiles.tiles_of(obj).tiles[k].alb_stamp = ""
    try:
        tiles.patch_bao(bpy.context, obj, k, img)
    except Exception as e:      # the tile's BAo_ is saved: only the Processing view lags
        print(f"[MultiCamProject] {img.name} saved, the object's BAo_ not patched: {e}")
    cache.clear()


def discard():
    s = active()
    if s is not None:
        _end(s.alb)


def _end(show):
    """Editors on the copy go back to `show`; the copy is removed."""
    global _session, _final, _direct, _direct_tile, _direct_kind
    s, _session = _session, None
    _final = ""
    _direct = ""
    _direct_tile = -1
    _direct_kind = 'ALB'
    if s is None:
        return
    s.tex.clear()
    _remove_handler()
    temp = s.temp
    _restore_uv(s)
    if temp is not None:
        _show(temp, show, s.pins)
        bpy.data.images.remove(temp)
    if s.back_3d is not None:
        _back_to_3d(s.back_3d)
    act = bpy.context.view_layer.objects.active
    if (act.name if act is not None else "") != s.active_name:
        _on_active_changed()    # another object meanwhile: the editors follow it now
    redraw()


def _area_by_pointer(ptr):
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.as_pointer() == ptr:
                return area
    return None


def _back_to_3d(ptr):
    """The area Inpaint was started from a 3D View in: the 3D View again - Blender keeps the
    area's 3D View space, so the view is as it was."""
    area = _area_by_pointer(ptr)
    if area is not None and area.type == 'IMAGE_EDITOR':
        area.ui_type = 'VIEW_3D'


# ── Region mapping / drawing ──────────────────────────────────────────────────

def _window_region(area):
    return next((r for r in area.regions if r.type == 'WINDOW'), None)


def _to_region(region, s):
    v2d = region.view2d
    x0, y0 = v2d.view_to_region(0.0, 0.0, clip=False)
    x1, y1 = v2d.view_to_region(1.0, 1.0, clip=False)
    return lambda px, py: (x0 + px / s.w * (x1 - x0), y0 + py / s.h * (y1 - y0))


def _overlay(s):
    """(texture, rect) of the selection in red, rebuilt when it changed."""
    if not s.overlay_dirty:
        return s.overlay
    s.overlay_dirty = False
    s.overlay = None
    if s.sel_rect is None or gpu is None:
        return None
    x0, y0, x1, y1 = s.sel_rect
    step = max(1, math.ceil(max(x1 - x0, y1 - y0) / OVERLAY_MAX))
    m = s.sel[y0:y1:step, x0:x1:step]
    if not m.any():
        return None
    rgba = np.zeros(m.shape + (4,), dtype=np.float32)
    rgba[..., 0] = 1.0
    rgba[..., 1] = 0.15
    rgba[..., 2] = 0.15
    rgba[..., 3] = m * 0.5
    try:
        tex = lasso_raster.make_texture(rgba)
    except Exception:
        return None
    s.overlay = (tex, (x0, y0, x0 + m.shape[1] * step, y0 + m.shape[0] * step))
    return s.overlay


def _line(region, pts, color, width=1.5, closed=False):
    if len(pts) < 2:
        return
    if closed:
        pts = list(pts) + [pts[0]]
    sh = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    batch = batch_for_shader(sh, 'LINE_STRIP', {"pos": pts})
    sh.bind()
    sh.uniform_float("viewportSize", (region.width, region.height))
    sh.uniform_float("lineWidth", width)
    sh.uniform_float("color", color)
    batch.draw(sh)


def _draw_patches(s, to_region):
    """The fills over the copy, oldest first (the copy itself has none of them)."""
    from . import lasso_draw
    shader, kind = lasso_draw._get_image_shader()
    if shader is None:
        return
    for rec in s.undo:
        if s.is_baked(rec):
            continue
        tex = s.patch_texture(rec)
        if tex is None:
            continue
        x0, y0, before = rec[0], rec[1], rec[2]
        x1, y1 = x0 + before.shape[1], y0 + before.shape[0]
        verts = [to_region(x0, y0), to_region(x1, y0), to_region(x1, y1), to_region(x0, y1)]
        lasso_draw._draw_tex_quad(shader, kind, tex, verts, (1.0, 1.0, 1.0, 1.0))


def _draw():
    s = active()
    if s is None or gpu is None:
        return
    ctx = bpy.context
    region, sp = ctx.region, ctx.space_data
    if region is None or sp is None or sp.image is None or sp.image.name != s.temp_name:
        return
    try:
        to_region = _to_region(region, s)
        gpu.state.blend_set('ALPHA')
        _draw_patches(s, to_region)
        op = _op
        if op is None or region.as_pointer() != op._region_ptr or dormant():
            gpu.state.blend_set('NONE')
            return
        ov = _overlay(s)
        if ov is not None:
            tex, (x0, y0, x1, y1) = ov
            from . import lasso_draw
            shader, kind = lasso_draw._get_image_shader()
            if shader is not None:
                verts = [to_region(x0, y0), to_region(x1, y0), to_region(x1, y1),
                         to_region(x0, y1)]
                lasso_draw._draw_tex_quad(shader, kind, tex, verts, (1.0, 1.0, 1.0, 1.0))
        if op._patch is not None:
            _draw_patch_preview(op, s, to_region, region)
        if op._points:
            pts = [to_region(*p) for p in op._points]
            if op._hover_px is not None and not op._dragging:
                pts.append(to_region(*op._hover_px))
            color = (1.0, 0.4, 0.3, 1.0) if op._subtract else (1.0, 1.0, 1.0, 0.95)
            _line(region, pts, (0.0, 0.0, 0.0, 0.6), 3.0, closed=True)
            _line(region, pts, color, 1.2, closed=True)
        st = props.inpaint_settings()
        if st.mode == 'BRUSH' and op._hover_region is not None:
            from . import tool
            scale = abs(to_region(1.0, 0.0)[0] - to_region(0.0, 0.0)[0])
            tool.draw_circle(op._hover_region, st.size * 0.5 * scale)
        gpu.state.blend_set('NONE')
        _draw_status(op, s, region)
    except Exception as e:
        print(f"[MultiCamProject] Inpaint draw: {e}")
        gpu.state.blend_set('NONE')


def _patch_preview(op, s):
    """(texture, rect) of the source pixels under the selection at the drag's offset (the
    plain copy, no colour match - that is done on release), rebuilt when the offset moved."""
    dx, dy = op._patch[1]
    pv = op._preview
    if pv is not None and pv[0] == (dx, dy):
        return pv[1], pv[2]
    op._preview = None
    st = props.inpaint_settings()
    rect = s.patch_rect(st)
    if rect is None or gpu is None:
        return None
    x0, y0, x1, y1 = rect
    step = max(1, math.ceil(max(x1 - x0, y1 - y0) / OVERLAY_MAX))
    m = ipf.feather_alpha(s.sel[y0:y1, x0:x1], st.patch_feather)[::step, ::step]
    src = s.buf[y0 + dy:y1 + dy:step, x0 + dx:x1 + dx:step]
    temp = s.temp
    px = lasso_raster.to_display(src.copy(), temp is not None and temp.is_float)
    px[..., 3] = m
    try:
        tex = lasso_raster.make_texture(np.ascontiguousarray(px, dtype=np.float32))
    except Exception:
        return None
    r = (x0, y0, x0 + m.shape[1] * step, y0 + m.shape[0] * step)
    op._preview = ((dx, dy), tex, r)
    return tex, r


def _draw_patch_preview(op, s, to_region, region):
    """Patch drag: the selection shows the source's pixels; a frame marks the source."""
    pv = _patch_preview(op, s)
    if pv is None:
        return
    tex, (x0, y0, x1, y1) = pv
    from . import lasso_draw
    shader, kind = lasso_draw._get_image_shader()
    if shader is not None:
        verts = [to_region(x0, y0), to_region(x1, y0), to_region(x1, y1), to_region(x0, y1)]
        lasso_draw._draw_tex_quad(shader, kind, tex, verts, (1.0, 1.0, 1.0, 1.0))
    dx, dy = op._patch[1]
    frame = [to_region(x0 + dx, y0 + dy), to_region(x1 + dx, y0 + dy),
             to_region(x1 + dx, y1 + dy), to_region(x0 + dx, y1 + dy)]
    _line(region, frame, (0.0, 0.0, 0.0, 0.6), 3.0, closed=True)
    _line(region, frame, (0.3, 0.8, 1.0, 1.0), 1.2, closed=True)


def _draw_status(op, s, region):
    if blf is None:
        return
    st = props.inpaint_settings()
    tool_txt = {'BRUSH': "Brush: paint · Alt/Ctrl erase · F / [ ] size",
                'LASSO': "Lasso: drag, or click points · Alt/Ctrl subtract",
                'PATCH': "Patch: lasso the spot, drag it onto a clean area · Shift add · "
                         "Alt/Ctrl subtract · Esc/right-click drops a drag"}[st.mode]
    text = (f"Inpaint {s.alb_name} — {tool_txt} · B/L/P tool · Enter fill · Alt+A deselect · "
            f"Ctrl+Z / Ctrl+Shift+Z · Shift+Enter save · Esc cancel   ({len(s.undo)} fill(s))")
    y = region.height - 24
    sh = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(sh, 'TRI_FAN', {"pos": [(0, y), (region.width, y),
                                                   (region.width, region.height),
                                                   (0, region.height)]})
    gpu.state.blend_set('ALPHA')
    sh.bind()
    sh.uniform_float("color", (0.08, 0.08, 0.08, 0.8))
    batch.draw(sh)
    gpu.state.blend_set('NONE')
    blf.position(0, 10, y + 7, 0)
    blf.size(0, 13)
    blf.color(0, 1.0, 1.0, 1.0, 1.0)
    blf.draw(0, text)


# ── The modal ─────────────────────────────────────────────────────────────────

def _selection_key(context):
    vl = context.view_layer
    act = vl.objects.active
    return (act.name if act is not None else "",
            frozenset(o.name for o in vl.objects if o.select_get(view_layer=vl)))


class MULTICAMPROJECT_OT_inpaint(bpy.types.Operator):
    """Remove spots (markers) from the shown ALB_, BAo_ or camera photo on a copy: Brush or
    Lasso a selection, Enter fills it from the pixels around it. Shift+Enter saves the copy
    as the _inpaint file (the original stays), Esc cancels (asks when there are fills). Another selection or another image in this
    editor asks too"""
    bl_idname = "multicamproject.inpaint"
    bl_label = "Inpaint"
    bl_options = {'REGISTER'}       # pixel writes are outside Blender's undo

    @classmethod
    def poll(cls, context):
        if context.area is None or context.area.type != 'IMAGE_EDITOR':
            return False
        reason = start_reason(context)
        if reason:
            cls.poll_message_set(reason)
        return reason is None

    def invoke(self, context, event):
        global _op
        try:
            s = start(context)
        except (ValueError, RuntimeError) as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        if _window_region(context.area) is None:
            return {'CANCELLED'}
        sp = context.space_data
        s.pins.setdefault(context.area.as_pointer(), sp.use_image_pin)
        sp.image = s.temp                   # pins the editor: _end puts the pin back
        apply_uv(s)                         # UV overlay off (panel toggle); _end restores it
        self._s = s
        self._bind(context.area)
        self._sel_key = _selection_key(context)
        self._points = []           # lasso, image pixels
        self._dragging = False      # LMB is down
        self._stroke = None         # 'PAINT' / 'ERASE' / 'LASSO'
        self._subtract = False
        self._free = False          # the lasso press may still become a drag
        self._press_region = None
        self._last_px = None
        self._hover_px = None
        self._hover_region = None
        self._last_click = (0.0, None)
        self._resize = None         # F: (centre region xy, size before, region px per image px)
        self._add = False           # Patch: Shift adds the lasso to the selection
        self._patch = None          # Patch drag: [press px, (dx, dy) to the source]
        self._preview = None        # Patch drag: (offset, texture, rect) of the source pixels
        _op = self
        context.window_manager.modal_handler_add(self)
        redraw()
        return {'RUNNING_MODAL'}

    # helpers
    def _region_xy(self, event):
        return event.mouse_x - self._region.x, event.mouse_y - self._region.y

    def _px(self, event):
        rx, ry = self._region_xy(event)
        u, v = self._region.view2d.region_to_view(rx, ry)
        return u * self._s.w, v * self._s.h

    def _in_region(self, event):
        mx, my = event.mouse_x, event.mouse_y
        r = self._region
        if not (r.x <= mx < r.x + r.width and r.y <= my < r.y + r.height):
            return False
        for o in self._area.regions:
            if (o.type != 'WINDOW' and o.width > 1 and o.height > 1
                    and o.x <= mx < o.x + o.width and o.y <= my < o.y + o.height):
                # an overlapping sidebar / toolbar is see-through below its last panel
                bottom = _panels_bottom.get(o.as_pointer())
                if bottom is not None and my - o.y < bottom:
                    continue
                return False
        return True

    def _in_area(self, event):
        a = self._area
        return a.x <= event.mouse_x < a.x + a.width and a.y <= event.mouse_y < a.y + a.height

    def _bind(self, area):
        region = _window_region(area)
        if region is None:
            return False
        self._area, self._region = area, region
        self._region_ptr = region.as_pointer()
        return True

    def _follow(self, context):
        """The editor moved - Ctrl+Space (full window) and back swap the area: take the
        Image Editor of this window that shows the working copy. False: there is none."""
        screen = context.window.screen if context.window else None
        old = self._area.as_pointer()
        for area in (screen.areas if screen else ()):
            if area.type == 'IMAGE_EDITOR' and area.spaces.active.image == self._s.temp:
                if self._s.back_3d == old:
                    self._s.back_3d = area.as_pointer()
                return self._bind(area)
        return False

    def _area_ok(self):
        try:
            return self._area.type == 'IMAGE_EDITOR' and self._region.type == 'WINDOW'
        except Exception:
            return False

    def _lost(self, context):
        """Why the modal has to stop (asks Save / Discard), or None."""
        screen = context.window.screen if context.window else None
        if not self._area_ok() or (screen is not None and self._area not in screen.areas[:]):
            if not self._follow(context):
                return "the editor closed"
        try:
            img = self._area.spaces.active.image
        except Exception:
            return "the editor closed"
        if img is None or img.name != self._s.temp_name:
            return "another image in the editor"
        if _selection_key(context) != self._sel_key:
            return "another selection"
        return None

    def _stop(self, context):
        global _op
        _op = None
        try:
            context.window.cursor_modal_restore()
        except Exception:
            pass
        redraw()

    def _ask(self, context, why):
        """End the modal; with fills, ask Save / Discard / Keep."""
        self._stop(context)
        if not self._s.undo:
            discard()
            self.report({'INFO'}, "Inpaint closed" + (f": {why}" if why else ""))
            return {'CANCELLED'}
        self._s.clear_selection()
        try:
            bpy.ops.multicamproject.inpaint_exit('INVOKE_DEFAULT', reason=why or "")
        except Exception as e:
            print(f"[MultiCamProject] Inpaint: no dialog ({e}) - the panel saves or discards")
        return {'CANCELLED'}

    # modal
    def modal(self, context, event):
        s = active()
        if s is not self._s:                    # saved / discarded from the panel
            self._stop(context)
            return {'FINISHED'}
        if dormant():                           # Lasso / Liquify on the copy: theirs
            return {'PASS_THROUGH'}
        if event.ctrl and event.alt and event.type in {'K', 'L'}:
            return {'PASS_THROUGH'}             # Lasso Cut / Liquify start on the copy
        why = self._lost(context)
        if why:
            return self._ask(context, why)
        self._area.tag_redraw()

        et, ev = event.type, event.value
        if et in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM',
                  'MIDDLEMOUSE'} or et in VIEW_KEYS:
            return {'PASS_THROUGH'}
        st = props.inpaint_settings(context)

        if self._resize is not None:            # F: the brush size follows the mouse
            return self._resizing(event, st)
        if self._patch is not None and ev == 'PRESS' and et in {'ESC', 'RIGHTMOUSE'}:
            self._end_patch(context)            # the drag is dropped, the selection stays
            return {'RUNNING_MODAL'}

        if et in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            inside = self._in_region(event)
            self._hover_region = self._region_xy(event) if inside else None
            self._hover_px = self._px(event)
            if self._dragging:
                self._drag_to(st, self._hover_px)
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'} if inside else {'PASS_THROUGH'}

        if et == 'LEFTMOUSE':
            if ev == 'PRESS':
                if not self._in_region(event):
                    return {'PASS_THROUGH'}
                return self._press(context, event, st)
            if ev == 'RELEASE' and self._dragging:
                return self._release(context, event, st)
            return {'RUNNING_MODAL'} if self._in_region(event) else {'PASS_THROUGH'}

        if ev != 'PRESS' or not self._in_area(event):
            return {'PASS_THROUGH'}
        if et == 'SPACE' and event.ctrl:        # full window and back: _lost follows the area
            return {'PASS_THROUGH'}

        if et == 'ESC':
            if self._points:
                self._points = []
                return {'RUNNING_MODAL'}
            return self._ask(context, None)
        if et in {'RET', 'NUMPAD_ENTER'}:
            if event.shift:
                return self._save(context)
            if len(self._points) >= 3:          # Patch: only closes (the drag patches)
                self._close_lasso(st, fill=st.mode != 'PATCH')
            else:
                self._fill(st)
            redraw()
            return {'RUNNING_MODAL'}
        if et == 'Z' and event.ctrl:
            if self._points and not event.shift:
                self._points.pop()
            elif not s.step(back=not event.shift):
                self.report({'INFO'}, "Inpaint: nothing to " + ("redo" if event.shift else "undo"))
            return {'RUNNING_MODAL'}
        if et == 'B':
            st.mode = 'BRUSH'
            self._points = []
        elif et == 'L':
            st.mode = 'LASSO'
        elif et == 'P':
            st.mode = 'PATCH'
        elif et == 'F' and self._in_region(event):
            self._start_resize(event, st)
        elif et == 'A' and event.alt:
            self._points = []
            s.clear_selection()
        elif et == 'LEFT_BRACKET':
            st.size = max(2, round(st.size / 1.15))
        elif et == 'RIGHT_BRACKET':
            st.size = min(2048, round(st.size * 1.15) + 1)
        elif not self._in_region(event):
            return {'PASS_THROUGH'}
        redraw()
        return {'RUNNING_MODAL'}

    def _press(self, context, event, st):
        px = self._px(event)
        self._subtract = event.alt or event.ctrl
        self._dragging = True
        self._press_region = self._region_xy(event)
        if st.mode == 'BRUSH':
            self._stroke = 'ERASE' if self._subtract else 'PAINT'
            self._last_px = px
            self._s.touch(ipf.stamp_disc(self._s.sel, px[0], px[1], st.size * 0.5,
                                         value=self._stroke == 'PAINT'))
            return {'RUNNING_MODAL'}
        s = self._s
        if (st.mode == 'PATCH' and not self._points and not self._subtract and not event.shift
                and s.sel_rect is not None):
            ix, iy = int(math.floor(px[0])), int(math.floor(px[1]))
            if 0 <= ix < s.w and 0 <= iy < s.h and s.sel[iy, ix]:
                self._stroke = 'PATCH'          # inside the selection: drag it to a source
                self._patch = [px, (0, 0)]
                context.window.cursor_modal_set('SCROLL_XY')
                return {'RUNNING_MODAL'}
        self._stroke = 'LASSO'
        if not self._points:
            self._add = event.shift
        if self._points:                        # click mode: next point, or close
            rx, ry = self._press_region
            now = time.monotonic()
            t0, p0 = self._last_click
            self._last_click = (now, (rx, ry))
            fx, fy = _to_region(self._region, self._s)(*self._points[0])
            double = p0 is not None and now - t0 < 0.35 and math.hypot(rx - p0[0],
                                                                          ry - p0[1]) < 6
            if len(self._points) >= 3 and (double or math.hypot(rx - fx, ry - fy) <= CLOSE_PX):
                self._dragging = False
                self._close_lasso(st)
                return {'RUNNING_MODAL'}
        self._points.append(px)
        self._free = not self._points[:-1]      # a press that starts a lasso may drag
        return {'RUNNING_MODAL'}

    def _drag_to(self, st, px):
        s = self._s
        if self._stroke in {'PAINT', 'ERASE'}:
            x0, y0 = self._last_px
            r = st.size * 0.5
            d = math.hypot(px[0] - x0, px[1] - y0)
            n = max(1, int(d / max(1.0, r * 0.3)))
            for i in range(1, n + 1):
                t = i / n
                s.touch(ipf.stamp_disc(s.sel, x0 + (px[0] - x0) * t, y0 + (px[1] - y0) * t,
                                       r, value=self._stroke == 'PAINT'))
            self._last_px = px
        elif self._stroke == 'PATCH' and self._patch is not None:
            (px0, py0), _old = self._patch
            rect = s.patch_rect(st)
            if rect is not None:
                self._patch[1] = s.clamp_offset(rect, px[0] - px0, px[1] - py0)
        elif self._stroke == 'LASSO' and self._free:
            lx, ly = self._points[-1]
            if math.hypot(px[0] - lx, px[1] - ly) * self._px_scale() >= 3.0:
                self._points.append(px)

    def _px_scale(self):
        """Region pixels per image pixel."""
        tr = _to_region(self._region, self._s)
        return abs(tr(1.0, 0.0)[0] - tr(0.0, 0.0)[0]) or 1.0

    def _release(self, context, event, st):
        self._dragging = False
        stroke, self._stroke = self._stroke, None
        if stroke in {'PAINT', 'ERASE'}:
            if stroke == 'PAINT' and st.auto_fill:
                self._fill(st)
            return {'RUNNING_MODAL'}
        if stroke == 'PATCH':
            dx, dy = self._patch[1] if self._patch is not None else (0, 0)
            self._end_patch(context)
            if dx or dy:
                self._apply_patch(st, dx, dy)
            return {'RUNNING_MODAL'}
        if stroke == 'LASSO' and self._free:
            rx, ry = self._region_xy(event)
            px, py = self._press_region
            if math.hypot(rx - px, ry - py) >= DRAG_PX and len(self._points) >= 3:
                self._close_lasso(st)           # a free lasso closes on release
            else:
                self._points = self._points[:1]     # a click: point 1 of a click lasso
            self._free = False
        return {'RUNNING_MODAL'}

    def _start_resize(self, event, st):
        """F, like Blender's brush radius: the circle stays put, the cursor on its rim."""
        st.mode = 'BRUSH'
        self._points = []
        scale = self._px_scale()
        rx, ry = self._region_xy(event)
        self._resize = ((rx - st.size * 0.5 * scale, ry), st.size, scale)
        self._hover_region = self._resize[0]
        redraw()

    def _resizing(self, event, st):
        (cx, cy), before, scale = self._resize
        et, ev = event.type, event.value
        if et in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            rx, ry = self._region_xy(event)
            st.size = max(2, min(2048, round(2.0 * math.hypot(rx - cx, ry - cy) / scale)))
        elif ev == 'PRESS' and et in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER', 'SPACE', 'F'}:
            self._resize = None
        elif ev == 'PRESS' and et in {'ESC', 'RIGHTMOUSE'}:
            st.size = before
            self._resize = None
        else:
            return {'RUNNING_MODAL'}
        self._hover_region = self._resize[0] if self._resize else self._region_xy(event)
        redraw()
        return {'RUNNING_MODAL'}

    def _close_lasso(self, st, fill=False):
        s, pts = self._s, self._points
        self._points = []
        if len(pts) < 3:
            return
        a = np.asarray(pts, dtype=np.float32)
        x0 = max(0, int(math.floor(float(a[:, 0].min()))))
        y0 = max(0, int(math.floor(float(a[:, 1].min()))))
        x1 = min(s.w, int(math.ceil(float(a[:, 0].max()))) + 1)
        y1 = min(s.h, int(math.ceil(float(a[:, 1].max()))) + 1)
        if x1 <= x0 or y1 <= y0:
            return
        m = lasso_raster.rasterize_polygon(pts, x0, y0, x1 - x0, y1 - y0)
        patch = st.mode == 'PATCH'
        if self._subtract:
            s.sel[y0:y1, x0:x1] &= ~m
        else:
            if patch and not self._add:         # Patch: a new lasso is a new selection
                s.clear_selection()
            s.sel[y0:y1, x0:x1] |= m
        s.touch((x0, y0, x1, y1))
        if ((st.auto_fill and not patch) or fill) and not self._subtract:
            self._fill(st)
        redraw()

    def _end_patch(self, context):
        self._patch = None
        self._preview = None
        self._stroke = None
        self._dragging = False
        try:
            context.window.cursor_modal_restore()
        except Exception:
            pass
        redraw()

    def _apply_patch(self, st, dx, dy):
        bpy.context.window.cursor_set('WAIT')
        try:
            n = self._s.patch(st, dx, dy)
        finally:
            bpy.context.window.cursor_set('DEFAULT')
        if not n:
            self.report({'INFO'}, "Patch: nothing patched (no selection on an island)")

    def _fill(self, st):
        bpy.context.window.cursor_set('WAIT')
        try:
            n = self._s.fill(st)
        finally:
            bpy.context.window.cursor_set('DEFAULT')
        if not n:
            self.report({'INFO'}, "Inpaint: nothing selected to fill")

    def _save(self, context):
        self._stop(context)
        if not self._s.undo:
            discard()
            self.report({'INFO'}, "Inpaint: no fills - nothing saved")
            return {'CANCELLED'}
        return _report_save(self)

    def cancel(self, context):
        """Blender ends the modal (file load, window closed): the copy waits in the panel."""
        self._stop(context)


def _report_save(op):
    try:
        img = save()
    except Exception as e:
        op.report({'ERROR'}, f"Inpaint save failed: {e}")
        return {'CANCELLED'}
    op.report({'INFO'}, f"Inpaint saved as {img.name} (the original stays as it was)")
    return {'FINISHED'}


def _measure_panels():
    """Draw handler of the Image Editor's sidebar / toolbar: with Region Overlap they are
    drawn see-through, opaque only where a panel is. One pixel column read back says where
    the lowest panel ends - below it the strokes reach the image (Blender's API has no panel
    bounds)."""
    region = bpy.context.region
    if region is None or region.height < 2 or region.width < 2:
        return
    try:
        fb = gpu.state.active_framebuffer_get()
        x = min(region.width - 1, max(0, region.width // 2))
        col = fb.read_color(x, 0, 1, region.height, 4, 0, 'FLOAT')
        col.dimensions = region.height * 4
        a = np.asarray(col, dtype=np.float32)[3::4]
    except Exception:
        _panels_bottom.pop(region.as_pointer(), None)
        return
    drawn = np.nonzero(a > 0.5)[0]
    _panels_bottom[region.as_pointer()] = int(drawn[0]) if len(drawn) else region.height


def _ensure_handler():
    global _draw_handle
    if not _panel_handles and gpu is not None and bpy.context.preferences.system.use_region_overlap:
        for kind in ('UI', 'TOOLS'):
            try:
                _panel_handles.append((bpy.types.SpaceImageEditor.draw_handler_add(
                    _measure_panels, (), kind, 'POST_PIXEL'), kind))
            except Exception:
                pass
        for area in _image_editors():
            for r in area.regions:
                if r.type in {'UI', 'TOOLS'}:
                    r.tag_redraw()
    if _draw_handle is None and gpu is not None:
        _draw_handle = bpy.types.SpaceImageEditor.draw_handler_add(_draw, (), 'WINDOW',
                                                                   'POST_PIXEL')


def _remove_handler():
    global _draw_handle
    if _draw_handle is not None:
        bpy.types.SpaceImageEditor.draw_handler_remove(_draw_handle, 'WINDOW')
        _draw_handle = None
    for h, kind in _panel_handles:
        try:
            bpy.types.SpaceImageEditor.draw_handler_remove(h, kind)
        except Exception:
            pass
    _panel_handles.clear()
    _panels_bottom.clear()


# ── Panel operators ───────────────────────────────────────────────────────────

class MULTICAMPROJECT_OT_inpaint_exit(bpy.types.Operator):
    """Save the Inpaint copy as the _inpaint file, discard it, or keep it for later"""
    bl_idname = "multicamproject.inpaint_exit"
    bl_label = "Inpaint"
    bl_options = {'REGISTER', 'INTERNAL'}

    reason: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    action: EnumProperty(
        name="Action", default='SAVE',
        items=[('SAVE', "Save", "Write the copy as the _inpaint file (the original stays)"),
               ('DISCARD', "Discard", "Throw the fills away"),
               ('KEEP', "Keep", "Keep the copy - Resume, Save or Discard it in the panel")])

    @classmethod
    def poll(cls, context):
        return active() is not None and not running()

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(
            self, width=360, title="Inpaint - save the fills?", confirm_text="OK")

    def draw(self, context):
        s = active()
        col = self.layout.column()
        if self.reason:
            col.label(text=f"Stopped: {self.reason}", icon='INFO')
        if s is not None:
            col.label(text=f"{len(s.undo)} fill(s) on {s.alb_name}")
        col.row().prop(self, "action", expand=True)

    def execute(self, context):
        if self.action == 'SAVE':
            return _report_save(self)
        if self.action == 'DISCARD':
            discard()
            self.report({'INFO'}, "Inpaint discarded")
        return {'FINISHED'}


class MULTICAMPROJECT_OT_inpaint_save(bpy.types.Operator):
    """Write the Inpaint copy as the _inpaint file (the original stays as it was) and end the
    Inpaint (Enter). What was made from the source goes back a step"""
    bl_idname = "multicamproject.inpaint_save"
    bl_label = "Save _inpaint"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        s = active()
        if dormant():
            cls.poll_message_set("Finish the Lasso / Liquify on the copy first")
            return False
        return s is not None and bool(s.undo)

    def execute(self, context):
        return _report_save(self)


class MULTICAMPROJECT_OT_inpaint_save_alb(bpy.types.Operator):
    """Write the Inpaint copy over the ALB_ file itself - the one the model, 07 and Export
    use (on Load the 02.Overrides file). The old ALB_ goes to _previous (Undo on 07's ALB_
    row); an ALB_ _inpaint is switched off, so the file is the one ALB_"""
    bl_idname = "multicamproject.inpaint_save_alb"
    bl_label = "Save into ALB_"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        s = active()
        if dormant():
            cls.poll_message_set("Finish the Lasso / Liquify on the copy first")
            return False
        if s is not None and s.kind != 'ALB':
            cls.poll_message_set("This is BAo_ / a photo, not ALB_ - open ALB_ (07's brush) "
                                 "to write into ALB_")
            return False
        return s is not None and bool(s.undo)

    def execute(self, context):
        s = active()
        s.direct = True
        try:
            img = save()
        except Exception as e:
            s.direct = False
            self.report({'ERROR'}, f"Not written: {e}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Written into {img.name} - old one in _previous, Undo on 07's "
                              "ALB_ row")
        return {'FINISHED'}


class MULTICAMPROJECT_OT_inpaint_discard(bpy.types.Operator):
    """Throw the Inpaint copy away: the image stays as it was"""
    bl_idname = "multicamproject.inpaint_discard"
    bl_label = "Discard"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return active() is not None and not dormant()

    def execute(self, context):
        discard()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_inpaint_step(bpy.types.Operator):
    """Undo / redo one fill of the Inpaint (Ctrl+Z / Ctrl+Shift+Z while it runs)"""
    bl_idname = "multicamproject.inpaint_step"
    bl_label = "Inpaint Undo"
    bl_options = {'REGISTER', 'INTERNAL'}

    redo: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return "Redo the next fill" if properties.redo else "Undo the last fill"

    @classmethod
    def poll(cls, context):
        return active() is not None

    def execute(self, context):
        if not active().step(back=not self.redo):
            return {'CANCELLED'}
        return {'FINISHED'}


class MULTICAMPROJECT_OT_inpaint_fill(bpy.types.Operator):
    """Fill the selection from the pixels around it (F)"""
    bl_idname = "multicamproject.inpaint_fill"
    bl_label = "Fill Selection"
    bl_options = {'REGISTER', 'INTERNAL'}

    @classmethod
    def poll(cls, context):
        s = active()
        return s is not None and s.sel_rect is not None

    def execute(self, context):
        active().fill(props.inpaint_settings(context))
        return {'FINISHED'}


def _source_from(kind, owner_name):
    owner = bpy.data.objects.get(owner_name)
    return sources.Source(kind, owner) if owner is not None and kind in sources.KINDS else None


def _editor_area(context):
    """An Image Editor to show a source in: this one, else the first of this window, else of
    any window. (window, area) or (None, None)."""
    if context.area is not None and context.area.type == 'IMAGE_EDITOR':
        return context.window, context.area
    wins = [context.window] + [w for w in context.window_manager.windows if w != context.window]
    for win in wins:
        for area in (win.screen.areas if win is not None else ()):
            if area.type == 'IMAGE_EDITOR':
                return win, area
    return None, None


_SRC_PROPS = dict(
    kind=EnumProperty(items=[('ALB', "ALB_", ""), ('BAO', "BAo_", ""), ('BG', "Camera BG", ""),
                             ('SHOWN', "Shown", "The image the editor shows")],
                      default='SHOWN', options={'HIDDEN', 'SKIP_SAVE'}),
    owner=StringProperty(options={'HIDDEN', 'SKIP_SAVE'}))


def _op_source(op, context):
    if op.kind == 'SHOWN':
        return target(context)[1]
    return _source_from(op.kind, op.owner)


class MULTICAMPROJECT_OT_inpaint_load(bpy.types.Operator):
    """Show this image in the Image Editor and start Inpaint on it - its _inpaint copy when
    there is one. Nothing is written until you Save (then <name>_inpaint is made)"""
    bl_idname = "multicamproject.inpaint_load"
    bl_label = "Inpaint"
    bl_options = {'REGISTER'}

    __annotations__ = dict(
        _SRC_PROPS,
        final=bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'},
                                     description="Inpaint Final: the Finalized ALB_ of a "
                                                 "locked object"),
        direct=bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'},
                                      description="07: Save writes the ALB_ file itself"),
        tile=bpy.props.IntProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'},
                                   description="A Texture Tile's ALB_ (in place)"))

    @classmethod
    def description(cls, context, props):
        if props.direct:
            return ("Inpaint ALB_ in place: edit it in the Image Editor, Save writes straight "
                    "into its own file (02.Overrides on Load) - the old one goes to _previous, "
                    "Undo next to this button puts it back. Discard: nothing written")
        if props.final:
            return ("Inpaint Final: inpaint the final ALB_ (after Finalize). Save makes NOR_ "
                    "from it again and locks the object again (a work window: sends it back)")
        return cls.__doc__

    def execute(self, context):
        global _final, _direct, _direct_tile, _direct_kind
        src = _op_source(self, context)
        if src is not None and self.tile >= 0:
            kind = src.kind if src.kind in {'ALB', 'BAO'} else 'ALB'
            src = sources.Source(kind, src.owner, self.tile)
            if sources.original(src) is None:
                self.report({'ERROR'}, f"This tile has no {sources.KINDS[kind]} yet - bake "
                                       f"it first")
                return {'CANCELLED'}
        if src is None:
            self.report({'ERROR'}, "Nothing to inpaint")
            return {'CANCELLED'}
        if running() or active() is not None:
            self.report({'WARNING'}, "An Inpaint is open - Save or Discard it first")
            return {'CANCELLED'}
        if self.final:
            if src.kind != 'ALB' or not src.owner.multicamproject_bake.locked:
                self.report({'WARNING'}, "Inpaint Final: Finalize the object first")
                return {'CANCELLED'}
            _final = src.owner.name     # its lock does not stop this Inpaint
        else:
            _final = ""
        _direct = src.owner.name if self.direct and (src.kind == 'ALB' or self.tile >= 0) \
            else ""
        _direct_tile = self.tile if _direct and self.tile >= 0 else -1
        _direct_kind = src.kind if _direct_tile >= 0 else 'ALB'
        why = locked(src)
        if why:
            self.report({'WARNING'}, why)
            return {'CANCELLED'}
        if src.kind == 'BG' and context.active_object is not None:
            # a camera photo: painted through the projection - Processing, Preview
            from ..camera_project.operators import processing_preview
            processing_preview(context, context.active_object)
        img = sources.current(src)
        if self.direct and src.kind == 'ALB' and self.tile < 0:  # what the model uses
            img = _baking()[0].alb_source(src.owner) or img          # (Load: the loaded file)
        if context.area is not None and context.area.type == 'VIEW_3D':
            return self._from_3d(context, img)
        win, area = _editor_area(context)
        if area is None:
            self.report({'WARNING'}, "Open an Image Editor (e.g. the UV Editing workspace), "
                                     "then press this again")
            return {'CANCELLED'}
        sp = area.spaces.active
        pin = sp.use_image_pin
        sp.image = img
        sp.use_image_pin = pin
        region = _window_region(area)
        with context.temp_override(window=win, area=area, region=region,
                                   space_data=sp, screen=win.screen):
            if bpy.ops.multicamproject.inpaint.poll():
                bpy.ops.multicamproject.inpaint('INVOKE_DEFAULT')
            else:
                self.report({'INFO'}, f"{img.name} shown - Inpaint: {start_reason(context)}")
        return {'FINISHED'}

    def _from_3d(self, context, img):
        """This 3D View becomes a UV Editor showing `img`, Inpaint starts there once the
        editor is laid out; Save / Discard turn it back into the 3D View."""
        win, area = context.window, context.area
        ptr = area.as_pointer()
        area.ui_type = 'UV'
        sp = area.spaces.active
        sp.image = img
        # pinned: unpinned, Edit Mode swaps it for the material's paint slot (BAo_ _inpaint)
        # before Inpaint reads it; the area turns back into the 3D View at the end anyway
        sp.use_image_pin = True
        sp.show_region_ui = True            # the Inpaint panel
        bpy.app.timers.register(lambda: _start_in(win, ptr), first_interval=0.05)
        return {'FINISHED'}


def _start_in(win, ptr):
    """Timer: Inpaint in the area a 3D View just turned into; back to 3D when it can't."""
    area = _area_by_pointer(ptr)
    if area is None or area.type != 'IMAGE_EDITOR':
        return None
    region = _window_region(area)
    sp = area.spaces.active
    try:
        ui = next((r for r in area.regions if r.type == 'UI'), None)
        if ui is not None:
            ui.active_panel_category = "MultiCamProject"
        with bpy.context.temp_override(window=win, area=area, region=region,
                                       space_data=sp, screen=win.screen):
            if bpy.ops.multicamproject.inpaint.poll():
                bpy.ops.multicamproject.inpaint('INVOKE_DEFAULT')
            else:
                print(f"[MultiCamProject] Inpaint: {start_reason(bpy.context)}")
    except Exception as e:
        print(f"[MultiCamProject] Inpaint did not start: {e}")
    s = active()
    if s is not None and running():
        s.back_3d = area.as_pointer()
        bpy.app.timers.register(lambda: _fit_in(win, ptr), first_interval=0.15)
    else:
        area.ui_type = 'VIEW_3D'
    return None


def _fit_in(win, ptr):
    """Timer: once the new editor has its size, the faces selected in Edit Mode in view
    (View Selected), else the whole image."""
    area = _area_by_pointer(ptr)
    if area is not None and area.type == 'IMAGE_EDITOR':
        try:
            with bpy.context.temp_override(window=win, area=area,
                                           region=_window_region(area),
                                           space_data=area.spaces.active):
                bpy.ops.image.view_all(fit_view=True)
                if _has_selected_faces(bpy.context.view_layer.objects.active):
                    bpy.ops.image.view_selected()
        except Exception as e:
            print(f"[MultiCamProject] Inpaint: no framing ({e})")
    return None


def _has_selected_faces(obj):
    if obj is None or obj.type != 'MESH' or obj.mode != 'EDIT':
        return False
    import bmesh
    return any(f.select for f in bmesh.from_edit_mesh(obj.data).faces)


class MULTICAMPROJECT_OT_inpaint_reload(bpy.types.Operator):
    """Start the _inpaint over: the original's pixels are copied into it (the materials keep
    showing the _inpaint). What was made from it goes back a step"""
    bl_idname = "multicamproject.inpaint_reload"
    bl_label = "Reload from Original"
    bl_options = {'REGISTER'}

    __annotations__ = dict(_SRC_PROPS)

    @classmethod
    def poll(cls, context):
        return active() is None

    def execute(self, context):
        src = _op_source(self, context)
        if src is None or locked(src):
            self.report({'WARNING'}, locked(src) or "Nothing to reload")
            return {'CANCELLED'}
        try:
            img = sources.reload(src, context.scene)
        except (RuntimeError, OSError) as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        self.report({'INFO'}, f"{img.name}: the original again")
        redraw()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_reveal_file(bpy.types.Operator):
    """Show this texture's file in its folder (Explorer, the file selected)"""
    bl_idname = "multicamproject.reveal_file"
    bl_label = "Show in Folder"
    bl_options = {'INTERNAL'}

    filepath: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, props):
        return f"{props.filepath}\nShow it in its folder" if props.filepath else cls.__doc__

    def execute(self, context):
        import subprocess
        path = os.path.normpath(self.filepath)
        if os.path.isfile(path) and os.name == 'nt':
            subprocess.Popen(["explorer", "/select,", path])
        elif os.path.isdir(os.path.dirname(path)):
            bpy.ops.wm.path_open(filepath=os.path.dirname(path))
        else:
            self.report({'WARNING'}, f"Not on disk: {path}")
            return {'CANCELLED'}
        return {'FINISHED'}


class MULTICAMPROJECT_OT_inpaint_remove(bpy.types.Operator):
    """Remove the _inpaint: its file goes to the Recycle Bin and the materials show the
    original again. What was made from it goes back a step"""
    bl_idname = "multicamproject.inpaint_remove"
    bl_label = "Remove Inpaint"
    bl_options = {'REGISTER'}

    __annotations__ = dict(_SRC_PROPS)

    @classmethod
    def poll(cls, context):
        return active() is None

    def execute(self, context):
        src = _op_source(self, context)
        if src is None or locked(src):
            self.report({'WARNING'}, locked(src) or "Nothing to remove")
            return {'CANCELLED'}
        if sources.inpaint_image(src) is None:
            self.report({'INFO'}, "No _inpaint to remove")
            return {'CANCELLED'}
        ip = sources.inpaint_image(src)
        orig = sources.original(src)
        for area in _image_editors():           # editors on the copy show the original
            if area.spaces.active.image == ip:
                area.spaces.active.image = orig
                area.spaces.active.use_image_pin = False
        sources.remove(src, context.scene)
        self.report({'INFO'}, f"{sources.label(src)}: back to the original")
        redraw()
        return {'FINISHED'}


# ── Handlers ──────────────────────────────────────────────────────────────────

def recover():
    """Remove leftover copies (a file saved during an Inpaint, an undo past Start)."""
    s = active()
    live = s.temp_name if s else None
    for img in [i for i in bpy.data.images if KEY in i and i.name != live]:
        alb = bpy.data.images.get(img.get(KEY, ""))
        _show(img, alb)
        bpy.data.images.remove(img)


@persistent
def _on_load(_):
    global _session, _op
    _session, _op = None, None
    _remove_handler()
    recover()


@persistent
def _on_undo(_):
    """Blender's undo reloads IDs: put the copy's pixels back (or a new copy if it went)."""
    global _session
    s = _session
    if s is None:
        recover()
        return
    temp = s.temp
    if temp is None:
        temp = bpy.data.images.new(s.temp_name, s.w, s.h, alpha=False)
        temp.colorspace_settings.name = 'sRGB'
        temp[KEY] = s.alb_name
        s.temp_name = temp.name
    s.push()


# ── The editor follows the active object ──────────────────────────────────────
#
# Blender's UV editor follows the active material's active Image Texture node; MCP_ (slot 1)
# has none, so selecting a baked object left the editor empty. A new active object puts its
# preferred image (ALB_ inpainted > ALB_ > BAo_ inpainted > BAo_, sources.preferred) into
# every unpinned Image Editor that shows nothing or another source image; any other image
# stays. Not while an Inpaint is open: its copy stays. A msgbus on the active object - no
# timer runs while nothing changes.

_owner = object()


def follow_active():
    if active() is not None:
        return None
    obj = bpy.context.view_layer.objects.active
    img = sources.preferred(obj)
    if img is None:
        return None
    for area in _image_editors():
        sp = area.spaces.active
        if sp.use_image_pin or sp.image == img:
            continue
        if sp.image is not None and sources.classify(sp.image) is None:
            continue
        sp.image = img
        sp.use_image_pin = False        # setting it from Python pins it
    return None


def _on_active_changed():
    # after Blender's own update of the editors (and outside the msgbus callback)
    if not bpy.app.timers.is_registered(follow_active):
        bpy.app.timers.register(follow_active, first_interval=0.05)


def _subscribe():
    bpy.msgbus.clear_by_owner(_owner)
    bpy.msgbus.subscribe_rna(key=(bpy.types.LayerObjects, "active"), owner=_owner, args=(),
                             notify=_on_active_changed, options={'PERSISTENT'})


@persistent
def _on_load_follow(_):
    _subscribe()


_HANDLERS = ((bpy.app.handlers.load_post, _on_load),
             (bpy.app.handlers.load_post, _on_load_follow),
             (bpy.app.handlers.undo_post, _on_undo),
             (bpy.app.handlers.redo_post, _on_undo))

CLASSES = (MULTICAMPROJECT_OT_inpaint,
           MULTICAMPROJECT_OT_inpaint_load,
           MULTICAMPROJECT_OT_inpaint_reload,
           MULTICAMPROJECT_OT_inpaint_remove,
           MULTICAMPROJECT_OT_reveal_file,
           MULTICAMPROJECT_OT_inpaint_exit,
           MULTICAMPROJECT_OT_inpaint_save, MULTICAMPROJECT_OT_inpaint_save_alb,
           MULTICAMPROJECT_OT_inpaint_discard,
           MULTICAMPROJECT_OT_inpaint_step,
           MULTICAMPROJECT_OT_inpaint_fill)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    for lst, fn in _HANDLERS:
        if fn not in lst:
            lst.append(fn)
    _subscribe()


def unregister():
    global _op
    _op = None
    bpy.msgbus.clear_by_owner(_owner)
    if bpy.app.timers.is_registered(follow_active):
        bpy.app.timers.unregister(follow_active)
    _remove_handler()
    try:
        discard()
    except Exception as e:
        print(f"[MultiCamProject] Inpaint discard on unregister failed: {e}")
    for lst, fn in _HANDLERS:
        if fn in lst:
            lst.remove(fn)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
