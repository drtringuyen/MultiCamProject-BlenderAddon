"""Texture Tiles: what was inpainted on uv_normal (06: BAo_<obj>_inpaint, ALB_<obj>_inpaint)
carried onto the tiles' own bakes through uv_final.

Only the inpainted pixels are carried - the rest of a tile keeps its own full-detail bake.
Which ones: the mask 06 writes at Save (<bake folder>/_inpaint/<name>_inpaint_mask.png), else
(an inpaint of before the mask, or received without it) where the _inpaint differs from its
original. The mask still holds when the original is baked again later.

A face has both UVs, so each of its triangles is an affine map from tile pixels to uv_normal
pixels. The tile's BAo_ file itself stays clean: bakes get an inpainted copy."""
import os

import bpy
import numpy as np

from . import common, fingerprint

THRESHOLD = 1           # of 255: more than this is an inpainted pixel


# ---------------------------------------------------------------- what is carried

def images(obj):
    """{'BAO': image, 'ALB': image}: the _inpaint images the object's tiles take."""
    from . import route
    d = common.data(obj)
    out = {}
    if d.ba_inpaint is not None and route.get(obj) != route.PROJECTION \
            and common.bao_source(obj) == d.ba_inpaint:
        out['BAO'] = d.ba_inpaint
    if d.alb_inpaint is not None and common.alb_source(obj) == d.alb_inpaint:
        out['ALB'] = d.alb_inpaint
    return out


def stamp(obj):
    """For the tiles' ALB_ stamp: the saved inpaints ([] = none, the stamp as ever)."""
    return [(kind, fingerprint.inpaint_sig(img)) for kind, img in sorted(images(obj).items())]


# ---------------------------------------------------------------- files

def _read(path):
    """An 8-bit file's pixels (h, w, 3) uint8, rows bottom-up, as stored; None if unreadable."""
    if not path or not os.path.isfile(path):
        return None
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        if not w or not h or img.is_float:
            return None
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        return to_bytes(px.reshape(h, w, 4))
    finally:
        bpy.data.images.remove(img)


def to_bytes(px):
    out = np.empty(px.shape[:2] + (3,), np.uint8)
    for y in range(0, px.shape[0], 1024):
        out[y:y + 1024] = np.clip(np.rint(px[y:y + 1024, :, :3] * 255.0), 0, 255)
    return out


def _differ(a, b):
    if a is None or b is None or a.shape != b.shape:
        return None
    out = np.empty(a.shape[:2], bool)
    for y in range(0, a.shape[0], 1024):
        out[y:y + 1024] = (np.abs(a[y:y + 1024].astype(np.int16) - b[y:y + 1024])
                           > THRESHOLD).any(axis=2)
    return out


def mask_path(inpaint_path):
    stem = os.path.splitext(os.path.basename(inpaint_path))[0]
    folder = os.path.dirname(inpaint_path)
    if os.path.basename(folder) != "_inpaint":
        folder = os.path.join(folder, "_inpaint")       # Clean never looks there
    return os.path.join(folder, stem + "_mask.png")


def _mask(inpaint_path, inpaint, original_path):
    """The inpainted pixels (h, w) bool, or None when they cannot be known."""
    path = mask_path(inpaint_path)
    if os.path.isfile(path) and \
            os.path.getmtime(path) > os.path.getmtime(inpaint_path) - 60.0:
        m = _read(path)
        if m is not None and m.shape == inpaint.shape:
            return m[..., 0] > 127
    return _differ(inpaint, _read(original_path))


def note_save(inpaint_path, px, original_path, fresh=False):
    """06 is about to write `px` as the _inpaint file: its mask = the pixels inpainted before
    plus the ones that change now. `fresh`: the original copied in again, nothing inpainted."""
    from .normal import pngio
    new = to_bytes(px)
    mask = np.zeros(new.shape[:2], bool)
    if not fresh:
        old = _read(inpaint_path)
        if old is not None and old.shape == new.shape:
            was = _mask(inpaint_path, old, original_path)
            if was is not None:
                mask |= was
            mask |= _differ(new, old)
        else:
            diff = _differ(new, _read(original_path))
            if diff is None:
                return
            mask = diff
    path = mask_path(inpaint_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pngio.write_rgb8(path, np.repeat((mask * np.uint8(255))[..., None], 3, axis=2))


# ---------------------------------------------------------------- uv_normal -> a tile

def _triangles(obj, k, size, w, h):
    """Tile k's triangles: (on the tile, on uv_normal), pixels, (n, 3, 2) each."""
    from ..export import tiles as tt
    me = obj.data
    fin, nor = me.uv_layers.get(tt.UV_FINAL), me.uv_layers.get(common.UV_NORMAL)
    if fin is None or nor is None:
        return None
    ft, _over = tt.face_tiles(obj)
    me.calc_loop_triangles()
    n = len(me.loop_triangles)
    loops, poly = np.empty(n * 3, np.int32), np.empty(n, np.int32)
    me.loop_triangles.foreach_get("loops", loops)
    me.loop_triangles.foreach_get("polygon_index", poly)
    loops = loops.reshape(-1, 3)[ft[poly] == k]
    a, b = (np.empty(len(me.loops) * 2, np.float32) for _ in range(2))
    fin.uv.foreach_get("vector", a)
    nor.uv.foreach_get("vector", b)
    a = a.reshape(-1, 2).astype(np.float64)
    a[:, 0] -= k
    return a[loops] * size, b.reshape(-1, 2).astype(np.float64)[loops] * (w, h)


def _inside(t, size):
    """(y0, y1, x0, x1, bary 1, bary 2, inside) of triangle `t`'s pixel centres, or None."""
    x0, y0 = np.maximum(np.floor(t.min(0) - 0.5).astype(int), 0)
    x1, y1 = np.minimum(np.ceil(t.max(0) + 0.5).astype(int), size)
    e1, e2 = t[1] - t[0], t[2] - t[0]
    det = e1[0] * e2[1] - e1[1] * e2[0]
    if x1 <= x0 or y1 <= y0 or abs(det) < 1e-9:
        return None
    px = np.arange(x0, x1) + 0.5 - t[0, 0]
    py = (np.arange(y0, y1) + 0.5 - t[0, 1])[:, None]
    u = (px * e2[1] - py * e2[0]) / det
    v = (py * e1[0] - px * e1[1]) / det
    return y0, y1, x0, x1, u, v, (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1.0 + 1e-6)


def _bilinear(img, x, y):
    """img (h, w, c) uint8 at pixel positions (centres at .5) -> floats 0-255."""
    h, w = img.shape[:2]
    x, y = np.clip(x - 0.5, 0, w - 1), np.clip(y - 0.5, 0, h - 1)
    xi, yi = np.minimum(x.astype(int), w - 2), np.minimum(y.astype(int), h - 2)
    fx, fy = (x - xi)[:, None], (y - yi)[:, None]
    top = img[yi, xi] * (1 - fx) + img[yi, xi + 1] * fx
    return top * (1 - fy) + (img[yi + 1, xi] * (1 - fx) + img[yi + 1, xi + 1] * fx) * fy


def _grown(mask):
    """One pixel wider, so the edge blends outside the inpainted pixels."""
    m = mask.copy()
    m[1:] |= mask[:-1]
    m[:-1] |= mask[1:]
    side = m.copy()
    m[:, 1:] |= side[:, :-1]
    m[:, :-1] |= side[:, 1:]
    return m


class Carry:
    """The inpaints of one object during one bake (each file read once)."""

    def __init__(self, obj, scene):
        self.obj, self.scene, self._got, self.notes = obj, scene, {}, []
        self.kinds = images(obj)

    def _load(self, kind):
        if kind not in self._got:
            got = None
            img = self.kinds[kind]
            d = common.data(self.obj)
            path = common.image_file(img)
            orig = common.image_file(d.alb_image if kind == 'ALB' else d.ba_image)
            px = _read(path)
            mask = _mask(path, px, orig) if px is not None else None
            if mask is None:
                self.notes.append(f"{img.name} not carried to the tiles: its file or its "
                                  "original's cannot be compared")
                print(f"[MultiCamProject] {self.obj.name}: {self.notes[-1]}")
            elif mask.any():
                got = (px, (_grown(mask) * np.uint8(255))[..., None])
            self._got[kind] = got
        return self._got[kind]

    def apply(self, kind, k, px):
        """The inpainted pixels of `kind` into tile k's `px` ((size, size, >=3) sRGB floats,
        rows bottom-up), in place, margin too. Returns the pixels changed."""
        got = self._load(kind) if kind in self.kinds else None
        if got is None:
            return 0
        src, mask = got
        h, w = src.shape[:2]
        size = px.shape[0]
        tris = _triangles(self.obj, k, size, w, h)
        if tris is None:
            return 0
        done = 0
        for t, s in zip(*tris):
            x0, y0 = np.maximum(np.floor(s.min(0)).astype(int) - 1, 0)
            x1, y1 = np.ceil(s.max(0)).astype(int) + 1
            if not mask[y0:max(y1, 0), x0:max(x1, 0)].any():
                continue
            r = _inside(t, size)
            if r is None:
                continue
            ty0, ty1, tx0, tx1, u, v, ins = r
            uu, vv = u[ins][:, None], v[ins][:, None]
            at = s[0] + uu * (s[1] - s[0]) + vv * (s[2] - s[0])
            a = _bilinear(mask, at[:, 0], at[:, 1]) / 255.0
            hit = a[:, 0] > 0.0
            if not hit.any():
                continue
            new = _bilinear(src, at[hit, 0], at[hit, 1]) / 255.0
            yy, xx = np.nonzero(ins)
            yy, xx = yy[hit] + ty0, xx[hit] + tx0
            px[yy, xx, :3] = px[yy, xx, :3] * (1 - a[hit]) + new * a[hit]
            done += len(yy)
        if done:
            from . import engine
            covered = np.zeros((size, size), bool)
            for t in tris[0]:
                r = _inside(t, size)
                if r is not None:
                    covered[r[0]:r[1], r[2]:r[3]] |= r[6]
            engine.extend_margin(px, covered,
                                 common.margin_px(common.settings(self.scene), size))
        print(f"[MultiCamProject] {self.obj.name}: {done} inpainted pixels of "
              f"{self.kinds[kind].name} onto tile {k}")
        return done

    def inpainted_copy(self, kind, k, img):
        """A temporary image: `img` (a tile's file) with the inpaint - None when nothing of
        it is on this tile. The caller removes it."""
        if kind not in self.kinds or self._load(kind) is None:
            return None
        base = _read(common.image_file(img))
        if base is None or base.shape[0] != base.shape[1]:
            return None
        size = base.shape[0]
        px = np.ones((size, size, 4), np.float32)
        px[..., :3] = base
        px[..., :3] /= 255.0
        del base
        if not self.apply(kind, k, px):
            return None
        tmp = bpy.data.images.new(img.name + "_MCP_INPAINT_TMP", size, size, alpha=False,
                                  float_buffer=False)
        tmp.colorspace_settings.name = 'sRGB'
        tmp.pixels.foreach_set(px.ravel())
        tmp.update()
        return tmp
