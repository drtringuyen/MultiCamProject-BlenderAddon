"""UV Check (Texture Tiles v2, docs/PLAN_texture_tiles_v2.md sections 11-13).

Two maps are checked:
  uv_tiles   the artists' layout: what the final tile textures are baked through
  uv_normal  the paint UV: projection, BAo_, the 1K paint textures (never edited by hand;
             Update Paint UV repairs it)

Fix (counted on the button, in GROUPS of faces joined by edges, never in faces):
  FOLDED      a face mirrored against its own island (signed UV area of the other sign)
  COLLAPSED   (almost) no UV area while the face has a real 3D area
  OVERLAP     two faces that are not neighbours cover the same texels (a pixel grid at a
              check resolution, so touching edges never count)
  OFF_TILE    uv_tiles only: the face is not inside its tile's square
  OUTSIDE     uv_normal only: outside 0-1
Notes (shown, never counted):
  STRETCHED   an island with far fewer / more pixels per metre than its map's median
  UNEVEN      tiles whose pixels per metre differ by more than 25%

A group smaller than TINY_PX pixels at the map's texture size is "tiny": one line, one
Fix All Tiny button. Everything here reads the mesh data (Object Mode, or Edit Mode after
update_from_editmode) and never writes.
"""
import hashlib
import time

import bpy
import numpy as np

from . import tiles

PAINT_UV = "uv_normal"
FIX, NOTE = 'FIX', 'NOTE'
TINY_PX = 16.0                  # px^2: smaller groups go into the tiny bucket
LAYOUT_RES = 2048               # check grid per tile (uv_tiles)
PAINT_RES = 1024                # check grid of uv_normal (the paint textures are 1K)

CATEGORIES = {
    # key: (kind, label, why - the one line the popup shows)
    "FOLDED": (FIX, "Folded", "The texture is mirrored and smeared here"),
    "OVERLAP": (FIX, "Overlapping", "Two places share the same pixels - one of them gets "
                                    "the other's texture"),
    "COLLAPSED": (FIX, "Collapsed", "No pixels here - it shows a stretched line"),
    "OFF_TILE": (FIX, "Off its tile", "Baked into the wrong texture (outside its tile's "
                                      "square)"),
    "OUTSIDE": (FIX, "Outside 0-1", "Not on the paint texture at all"),
    "STRETCHED": (NOTE, "Stretched", "Fewer or more pixels here than elsewhere"),
    "UNEVEN": (NOTE, "Uneven tiles", "One tile is sharper than another"),
}
MAP_LABEL = {tiles.UV_FINAL: "Layout (uv_tiles)", PAINT_UV: "Paint UV (uv_normal)"}


class Category:
    __slots__ = ("key", "groups", "tiny", "area_pct", "text")

    def __init__(self, key):
        self.key = key
        self.groups = []        # [np.array of face indices], big ones (stepped through)
        self.tiny = []          # small ones (Fix All Tiny)
        self.area_pct = 0.0     # % of the 3D surface
        self.text = ""          # notes: the detail ("AB 6.1K px/m, CD 4.4K px/m")

    @property
    def kind(self):
        return CATEGORIES[self.key][0]

    @property
    def label(self):
        return CATEGORIES[self.key][1]

    @property
    def why(self):
        return CATEGORIES[self.key][2]

    def count(self):
        return len(self.groups) + len(self.tiny)

    def faces(self, tiny=True):
        parts = self.groups + (self.tiny if tiny else [])
        return np.unique(np.concatenate(parts)) if parts else np.zeros(0, np.int64)


class Report:
    def __init__(self):
        self.maps = {}          # uv name -> [Category] (only the ones with something)
        self.when = 0.0
        self.seconds = 0.0
        self.topo = None        # (verts, edges, faces) checked: face numbers are only valid for it

    def cats(self, uv=None, kind=None):
        for name, cs in self.maps.items():
            if uv is not None and name != uv:
                continue
            for c in cs:
                if kind is None or c.kind == kind:
                    yield name, c

    def fix_count(self, uv=None):
        return sum(c.count() for _n, c in self.cats(uv, FIX))

    def note_count(self, uv=None):
        return sum(c.count() or 1 for _n, c in self.cats(uv, NOTE))

    def get(self, uv, key):
        return next((c for c in self.maps.get(uv, ()) if c.key == key), None)


# ---------------------------------------------------------------- mesh arrays

class _Mesh:
    """The arrays every check shares, read once."""

    def __init__(self, me):
        self.me = me
        nf, nl = len(me.polygons), len(me.loops)
        self.nf, self.nl = nf, nl
        self.ls = np.empty(nf, np.int64)
        me.polygons.foreach_get("loop_start", self.ls)
        self.lt = np.empty(nf, np.int64)
        me.polygons.foreach_get("loop_total", self.lt)
        self.lf = np.repeat(np.arange(nf), self.lt)
        nxt = np.arange(nl) + 1
        nxt[self.ls + self.lt - 1] = self.ls
        self.nxt = nxt
        self.lv = np.empty(nl, np.int64)
        me.loops.foreach_get("vertex_index", self.lv)
        self.le = np.empty(nl, np.int64)
        me.loops.foreach_get("edge_index", self.le)
        self.area3 = np.empty(nf)
        me.polygons.foreach_get("area", self.area3)
        seam = np.zeros(len(me.edges), bool)
        if len(me.edges):
            me.edges.foreach_get("use_seam", seam)
        self.seam = seam
        me.calc_loop_triangles()
        nt = len(me.loop_triangles)
        tl = np.empty(nt * 3, np.int64)
        me.loop_triangles.foreach_get("loops", tl)
        self.tl = tl.reshape(-1, 3)
        self.tp = np.empty(nt, np.int64)
        me.loop_triangles.foreach_get("polygon_index", self.tp)
        # the two loops of every edge with exactly two faces (manifold edges)
        order = np.argsort(self.le, kind="stable")
        e_sorted = self.le[order]
        cnt = np.bincount(self.le, minlength=len(me.edges))
        two = cnt[e_sorted] == 2
        first = np.ones(len(order), bool)
        first[1:] = e_sorted[1:] != e_sorted[:-1]
        a = order[two & first]
        b = order[np.nonzero(two & first)[0] + 1]
        self.pair_a, self.pair_b = a, b             # loop pairs on the same edge
        self.pair_edge = self.le[a]
        self.tot3 = float(self.area3.sum()) or 1.0

    def uv(self, name):
        layer = self.me.uv_layers.get(name)
        if layer is None:
            return None
        if len(layer.uv) == self.nl:
            uv = np.empty(self.nl * 2, np.float64)
            layer.uv.foreach_get("vector", uv)
            return uv.reshape(-1, 2)
        # Edit Mode hides the mesh's UV data (length 0): read the edit mesh, faces in order,
        # each face's loops from its first loop - the same order as the mesh's loops
        import bmesh
        bm = bmesh.from_edit_mesh(self.me)
        lay = bm.loops.layers.uv.get(name)
        if lay is None:
            return None
        uv = np.array([lp[lay].uv[:] for f in bm.faces for lp in f.loops], np.float64)
        if len(uv) != self.nl:
            raise RuntimeError("Mesh changed in Edit Mode - press UV Check again")
        return uv.reshape(-1, 2)

    def face_area_uv(self, uv):
        """Signed UV area per face (shoelace over the face's loops)."""
        x, y = uv[:, 0], uv[:, 1]
        cross = x * y[self.nxt] - x[self.nxt] * y
        return 0.5 * np.bincount(self.lf, cross, self.nf)

    def face_adjacent(self):
        """(face a, face b) of every manifold edge."""
        return self.lf[self.pair_a], self.lf[self.pair_b]

    def uv_joined(self, uv, eps=1e-6):
        """Mask over the edge pairs: the two faces meet in UV too and the edge is no seam."""
        a, b = self.pair_a, self.pair_b
        # each loop starts at its vertex; the other end is the next loop's vertex
        va, vb = self.lv[a], self.lv[b]
        ua0, ua1 = uv[a], uv[self.nxt[a]]
        ub0, ub1 = uv[b], uv[self.nxt[b]]
        same_dir = va == vb             # (normals flipped between the two faces)
        m0 = np.where(same_dir[:, None], ub0, ub1)      # b's UV at a's start vertex
        m1 = np.where(same_dir[:, None], ub1, ub0)      # b's UV at a's end vertex
        ok = (np.abs(ua0 - m0).max(1) < eps) & (np.abs(ua1 - m1).max(1) < eps)
        return ok & ~self.seam[self.pair_edge]


def _components(n, a, b, mask=None):
    """Connected components of n items joined by the pairs (a[i], b[i]): a label per item."""
    parent = np.arange(n)
    if mask is not None:
        a, b = a[mask], b[mask]

    def find(x):
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for x, y in zip(a.tolist(), b.tolist()):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry
    for i in range(n):
        parent[i] = find(i)
    _u, lab = np.unique(parent, return_inverse=True)
    return lab


def islands(m, uv):
    """Island label per face: faces joined by non-seam edges where the UVs meet."""
    fa, fb = m.face_adjacent()
    return _components(m.nf, fa, fb, m.uv_joined(uv))


def _groups(m, faces_mask):
    """The flagged faces split into groups joined by edges: [np.array of faces]."""
    idx = np.nonzero(faces_mask)[0]
    if not len(idx):
        return []
    fa, fb = m.face_adjacent()
    keep = faces_mask[fa] & faces_mask[fb]
    lab = _components(m.nf, fa, fb, keep)[idx]
    order = np.argsort(lab, kind="stable")
    cuts = np.nonzero(np.diff(lab[order]))[0] + 1
    return np.split(idx[order], cuts)


# ---------------------------------------------------------------- the checks

def _folded(m, area_uv, isl):
    """Faces whose UV winding is against their island's (the island's area decides)."""
    n = int(isl.max()) + 1 if len(isl) else 0
    total = np.bincount(isl, area_uv, n)
    sign = np.sign(total)[isl]
    big = np.abs(area_uv) > 1e-14
    return big & (np.sign(area_uv) != sign) & (sign != 0)


def _collapsed(m, area_uv, res):
    px = np.abs(area_uv) * res * res
    return (px < 1e-3) & (m.area3 > 1e-12)


def _raster_pairs(tri_uv, tri_face, res):
    """(pixel id, face) for every pixel centre inside a triangle, on a res x res grid of
    0-1. Small triangles are done together in numpy; big ones one by one."""
    p = tri_uv * res
    lo = np.floor(p.min(1) - 0.5).astype(np.int64) + 1      # first pixel centre >= min
    hi = np.floor(p.max(1) - 0.5).astype(np.int64)          # last pixel centre <= max
    lo = np.clip(lo, 0, res - 1)
    hi = np.clip(hi, -1, res - 1)
    w = hi - lo + 1
    some = (w > 0).all(1)
    out_px, out_f = [], []

    def inside(a, b, c, px, py):
        d = (b[..., 1] - c[..., 1]) * (a[..., 0] - c[..., 0]) + \
            (c[..., 0] - b[..., 0]) * (a[..., 1] - c[..., 1])
        d = np.where(np.abs(d) < 1e-20, 1e-20, d)
        l1 = ((b[..., 1] - c[..., 1]) * (px - c[..., 0]) + (c[..., 0] - b[..., 0]) * (py - c[..., 1])) / d
        l2 = ((c[..., 1] - a[..., 1]) * (px - c[..., 0]) + (a[..., 0] - c[..., 0]) * (py - c[..., 1])) / d
        l3 = 1.0 - l1 - l2
        e = 1e-9
        return (l1 > e) & (l2 > e) & (l3 > e)     # strictly inside: shared edges never count

    K = 4
    small = some & (w <= K).all(1)
    if small.any():
        t = np.nonzero(small)[0]
        ox, oy = np.meshgrid(np.arange(K), np.arange(K))
        ox, oy = ox.ravel(), oy.ravel()
        cx = lo[t, 0][:, None] + ox[None, :]
        cy = lo[t, 1][:, None] + oy[None, :]
        valid = (cx <= hi[t, 0][:, None]) & (cy <= hi[t, 1][:, None])
        a, b, c = (p[t, i][:, None, :] for i in range(3))
        ins = valid & inside(a, b, c, cx + 0.5, cy + 0.5)
        r, k = np.nonzero(ins)
        out_px.append(cy[r, k] * res + cx[r, k])
        out_f.append(tri_face[t[r]])
    for t in np.nonzero(some & ~small)[0].tolist():
        xs = np.arange(lo[t, 0], hi[t, 0] + 1)
        ys = np.arange(lo[t, 1], hi[t, 1] + 1)
        if len(xs) * len(ys) > 4_000_000:
            continue                    # a huge broken face: Collapsed / Folded catch it
        gx, gy = np.meshgrid(xs, ys)
        gx, gy = gx.ravel(), gy.ravel()
        ins = inside(p[t, 0], p[t, 1], p[t, 2], gx + 0.5, gy + 0.5)
        out_px.append(gy[ins] * res + gx[ins])
        out_f.append(np.full(int(ins.sum()), tri_face[t]))
    if not out_px:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return np.concatenate(out_px), np.concatenate(out_f)


def _overlap(m, uv, faces_mask, res, offset_u=None):
    """Faces (mask) covering a pixel centre that another, non-neighbouring face covers too.
    offset_u: per face, subtracted from u first (a tile's square into 0-1)."""
    keep = faces_mask[m.tp]
    if not keep.any():
        return np.zeros(m.nf, bool)
    tri = uv[m.tl[keep]].copy()                     # (t, 3, 2)
    tf = m.tp[keep]
    if offset_u is not None:
        tri[:, :, 0] -= offset_u[tf][:, None]
    px, f = _raster_pairs(tri, tf, res)
    bad = np.zeros(m.nf, bool)
    if not len(px):
        return bad
    order = np.lexsort((f, px))
    px, f = px[order], f[order]
    uniq = np.ones(len(px), bool)
    uniq[1:] = (px[1:] != px[:-1]) | (f[1:] != f[:-1])
    px, f = px[uniq], f[uniq]                       # one entry per (pixel, face)
    dup = np.zeros(len(px), bool)
    dup[1:] = px[1:] == px[:-1]
    if not dup.any():
        return bad
    # pairs of faces sharing a pixel; neighbours (a shared vertex) never count
    i = np.nonzero(dup)[0]
    pa, pb = f[i - 1], f[i]
    pairs = np.unique(np.stack([np.minimum(pa, pb), np.maximum(pa, pb)], 1), axis=0)
    me = m.me
    vsets = {}

    def verts(face):
        s = vsets.get(face)
        if s is None:
            s = set(m.lv[m.ls[face]:m.ls[face] + m.lt[face]].tolist())
            vsets[face] = s
        return s

    for x, y in pairs.tolist():
        if not (verts(x) & verts(y)):
            bad[x] = bad[y] = True
    return bad


def _px_per_m(area_uv, area3, res):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.sqrt(np.abs(area_uv) / np.maximum(area3, 1e-20)) * res


def _weighted_median(values, weights):
    if not len(values):
        return 0.0
    o = np.argsort(values)
    cw = np.cumsum(weights[o])
    return float(values[o][min(np.searchsorted(cw, cw[-1] * 0.5), len(o) - 1)])


def _category(m, key, mask, res, area_uv):
    c = Category(key)
    for g in _groups(m, mask):
        px = float(np.abs(area_uv[g]).sum()) * res * res
        if key == "COLLAPSED":
            px = float(m.area3[g].sum() / m.tot3) * res * res   # what it would hold
        (c.tiny if px < TINY_PX else c.groups).append(g)
    c.groups.sort(key=len, reverse=True)
    c.area_pct = 100.0 * float(m.area3[mask].sum()) / m.tot3
    return c


def _check_map(m, uv, name, ft, ntiles, res):
    cats = []
    area_uv = m.face_area_uv(uv)
    isl = islands(m, uv)
    folded = _folded(m, area_uv, isl)
    collapsed = _collapsed(m, area_uv, res) & ~folded
    if name == tiles.UV_FINAL:
        # off tile: the face's UV box not inside [k, k+1] x [0, 1]
        umin = np.full(m.nf, np.inf)
        umax = np.full(m.nf, -np.inf)
        np.minimum.at(umin, m.lf, uv[:, 0])
        np.maximum.at(umax, m.lf, uv[:, 0])
        vmin = np.full(m.nf, np.inf)
        vmax = np.full(m.nf, -np.inf)
        np.minimum.at(vmin, m.lf, uv[:, 1])
        np.maximum.at(vmax, m.lf, uv[:, 1])
        e = 1e-5
        off = (umin < ft - e) | (umax > ft + 1 + e) | (vmin < -e) | (vmax > 1 + e)
        ok = ~off & ~collapsed
        over = np.zeros(m.nf, bool)
        for k in range(ntiles):
            sel = ok & (ft == k)
            if sel.any():
                over |= _overlap(m, uv, sel, LAYOUT_RES, offset_u=ft.astype(np.float64))
        extra = ("OFF_TILE", off)
    else:
        umin = np.full(m.nf, np.inf)
        umax = np.full(m.nf, -np.inf)
        np.minimum.at(umin, m.lf, uv[:, 0])
        np.maximum.at(umax, m.lf, uv[:, 0])
        vmin = np.full(m.nf, np.inf)
        vmax = np.full(m.nf, -np.inf)
        np.minimum.at(vmin, m.lf, uv[:, 1])
        np.maximum.at(vmax, m.lf, uv[:, 1])
        e = 1e-5
        out = (umin < -e) | (umax > 1 + e) | (vmin < -e) | (vmax > 1 + e)
        over = _overlap(m, uv, ~out & ~collapsed, PAINT_RES)
        extra = ("OUTSIDE", out)
    for key, mask in (("FOLDED", folded), ("OVERLAP", over & ~folded),
                      ("COLLAPSED", collapsed), extra):
        if mask.any():
            cats.append(_category(m, key, mask, res, area_uv))
    # notes: stretched islands (against the map's median px/m)
    d = _px_per_m(area_uv, m.area3, res)
    good = (m.area3 > 1e-12) & ~folded & ~collapsed
    if good.any():
        n = int(isl.max()) + 1
        a3 = np.bincount(isl, m.area3 * good, n)
        auv = np.bincount(isl, np.abs(area_uv) * good, n)
        with np.errstate(divide="ignore", invalid="ignore"):
            di = np.sqrt(auv / np.maximum(a3, 1e-20)) * res
        if name == tiles.UV_FINAL:
            ref = np.zeros(m.nf)
            for k in range(ntiles):
                s = good & (ft == k)
                if s.any():
                    ref[ft == k] = _weighted_median(d[s], m.area3[s])
            isl_ref = np.bincount(isl, ref * m.area3, n) / np.maximum(np.bincount(isl, m.area3, n), 1e-20)
        else:
            isl_ref = np.full(n, _weighted_median(d[good], m.area3[good]))
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = di / np.maximum(isl_ref, 1e-20)
        big = a3 > m.tot3 * 0.001         # islands under 0.1% of the surface: noise
        bad_isl = big & ((ratio < 0.5) | (ratio > 2.0))
        mask = bad_isl[isl] & good
        if mask.any():
            c = Category("STRETCHED")
            for i in np.nonzero(bad_isl)[0].tolist():
                c.groups.append(np.nonzero((isl == i) & good)[0])
            c.groups.sort(key=len, reverse=True)
            c.area_pct = 100.0 * float(m.area3[mask].sum()) / m.tot3
            cats.append(c)
    if name == tiles.UV_FINAL and ntiles > 1:
        meds = []
        for k in range(ntiles):
            s = good & (ft == k)
            if s.any():
                meds.append((k, _weighted_median(d[s], m.area3[s])))
        if len(meds) > 1:
            lo, hi = min(v for _k, v in meds), max(v for _k, v in meds)
            if lo > 0 and hi / lo > 1.25:
                c = Category("UNEVEN")
                c.text = meds
                cats.append(c)
    return cats


# ---------------------------------------------------------------- run + cache

_cache = {}         # obj name -> (key, Report)


def _key(obj, me):
    h = hashlib.md5()
    h.update(np.int64(len(me.polygons)).tobytes())
    for name in (tiles.UV_FINAL, PAINT_UV):
        layer = me.uv_layers.get(name)
        if layer is not None:
            uv = np.empty(len(me.loops) * 2, np.float32)
            layer.uv.foreach_get("vector", uv)
            h.update(uv.tobytes())
    att = me.attributes.get(tiles.TILE_ATTR)
    if att is not None and len(att.data) == len(me.polygons):
        a = np.empty(len(me.polygons), np.int32)
        att.data.foreach_get("value", a)
        h.update(a.tobytes())
    seam = np.zeros(len(me.edges), bool)
    if len(me.edges):
        me.edges.foreach_get("use_seam", seam)
    h.update(seam.tobytes())
    return h.hexdigest()


def cached(obj):
    """The last report of obj if the mesh is still the same (Object Mode), else None.
    Edit Mode: the last report while no vertex / edge / face was added or removed (UVs moved
    since may be stale - the button says so)."""
    hit = _cache.get(obj.name)
    if hit is None:
        return None
    if obj.mode == 'EDIT':
        # faces added / removed renumber the rest: the report's face numbers point next door
        return hit[1] if getattr(hit[1], "topo", None) == _edit_topo(obj) else None
    return hit[1] if hit[0] == _key(obj, obj.data) else None


def _edit_topo(obj):
    import bmesh
    bm = bmesh.from_edit_mesh(obj.data)
    return (len(bm.verts), len(bm.edges), len(bm.faces))


_gen = [0]          # bumped whenever a mesh changes (depsgraph, undo, file load)
_stale_memo = {}    # obj name -> (generation, mesh pointer, stale?) - the panel redraws
                    # often; hashing 2 UV maps each time cost ~37 ms on a 55K-face mesh


@bpy.app.handlers.persistent
def bump(*_args):
    _gen[0] += 1


@bpy.app.handlers.persistent
def _on_depsgraph(scene, depsgraph):
    for u in depsgraph.updates:
        if u.is_updated_geometry and isinstance(u.id, (bpy.types.Mesh, bpy.types.Object)):
            _gen[0] += 1
            return


def is_stale(obj):
    hit = _cache.get(obj.name)
    if hit is None:
        return True
    if obj.mode == 'EDIT':
        return True
    me = obj.data
    memo = _stale_memo.get(obj.name)
    if memo is not None and memo[0] == _gen[0] and memo[1] == me.as_pointer() \
            and memo[2] is hit:
        return memo[3]
    stale = hit[0] != _key(obj, me)
    _stale_memo[obj.name] = (_gen[0], me.as_pointer(), hit, stale)
    return stale


_HANDLERS = (("depsgraph_update_post", _on_depsgraph), ("undo_post", bump),
             ("redo_post", bump), ("load_post", bump))


def register():
    for name, fn in _HANDLERS:
        lst = getattr(bpy.app.handlers, name)
        if fn not in lst:
            lst.append(fn)


def unregister():
    for name, fn in _HANDLERS:
        lst = getattr(bpy.app.handlers, name)
        if fn in lst:
            lst.remove(fn)
    _stale_memo.clear()


def run(obj, scene=None):
    """Check both maps of obj. Edit Mode: reads the edit mesh (update_from_editmode)."""
    t0 = time.perf_counter()
    copy = None
    if obj.mode == 'EDIT':          # Edit Mode hides the mesh's UV data: check a copy
        obj.update_from_editmode()
        copy = obj.data.copy()
        sh, uv = tiles._current(copy)       # a tile shown: its layout as it really is
        if sh:
            uv[:, 0] += sh
            copy.uv_layers[tiles.UV_FINAL].uv.foreach_set("vector", uv.ravel())
    try:
        return _run(obj, copy or obj.data, scene, t0)
    finally:
        if copy is not None:
            bpy.data.meshes.remove(copy)


def _run(obj, me, scene, t0):
    m = _Mesh(me)
    from ..baking import common
    res = common.resolution(obj, scene or bpy.context.scene)
    t = tiles.tiles_of(obj)
    ntiles = len(t.tiles) if t is not None else 0
    att = me.attributes.get(tiles.TILE_ATTR)
    if att is not None and len(att.data) == m.nf:
        ft = np.empty(m.nf, np.int32)
        att.data.foreach_get("value", ft)
    else:
        ft, _o = tiles.face_tiles(obj)
    ft = ft.astype(np.int64)
    rep = Report()
    for name, r in ((tiles.UV_FINAL, res), (PAINT_UV, 1024)):
        uv = m.uv(name)
        if uv is None:
            continue
        rep.maps[name] = _check_map(m, uv, name, ft, ntiles, r)
    rep.topo = (len(me.vertices), len(me.edges), m.nf)
    rep.when = time.time()
    rep.seconds = time.perf_counter() - t0
    _cache[obj.name] = (_key(obj, me), rep)
    return rep


def forget(name=None):
    _gen[0] += 1
    if name is None:
        _cache.clear()
    else:
        _cache.pop(name, None)
