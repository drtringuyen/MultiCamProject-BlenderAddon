"""Heal Torn UVs (Edit Mode): faces whose corners sit in two islands, and vertices split
apart inside an island.

Then every vertex gets one UV on each side of the seams (weld): its corners on one side -
faces joined by edges that are no seam - that sit apart (teeth along an island border)
are welded onto one spot.

A torn face has some corners in one island and the others far away - in another island, or
out in the empty space. It shows as a long sliver or a spike out of an island border, and
it cannot be split off by hand: each group of its corners is shared with the faces around
it, so moving one drags the face. Project Pin Border can leave them where an island borders
one that was not projected again (Blender's unwrap also moves pinned faces that are not
selected).

A face is torn when one of its UV edges is far longer than the same edge in 3D, compared
with the mesh's median UV / 3D length (sound faces on WALL_Left stay under 8x, torn ones
are 48x - 380x). Its corners split into groups joined by normal edges; the face keeps the
group it belongs to:
  1. uv_tiles: the group on the face's own tile (MCP_TILE),
  2. else the group joined to its neighbours by edges that are no seam,
  3. else the bigger group.
The other corners are laid out again from the face's 3D shape next to the kept ones (on the
island's side, not mirrored), and snapped onto the island's own UV of that vertex where one
is close. A move is kept only when the face's longest stretch gets smaller and the
face is not mirrored against its island."""
import math
import statistics

import bmesh
import bpy

_SAME = 1e-5            # UV corners closer than this are one point (UV units)
_TORN = 15.0            # an edge this many times longer than usual: torn
TILE_ATTR = "MCP_TILE"
TILES_UV = "uv_tiles"


def _match(a, b):
    return (a - b).length_squared < _SAME * _SAME


def _edge_ratios(f, uv):
    """UV length / 3D length of each edge of f (edge i: loop i -> loop i + 1)."""
    out = []
    for lp in f.loops:
        d3 = (lp.vert.co - lp.link_loop_next.vert.co).length
        du = (lp[uv].uv - lp.link_loop_next[uv].uv).length
        out.append(du / d3 if d3 > 1e-12 else 0.0)
    return out


def _worst(f, uv, med):
    return max(_edge_ratios(f, uv)) / med


def _signed_area(f, uv):
    pts = [lp[uv].uv for lp in f.loops]
    return sum(a.x * b.y - b.x * a.y for a, b in zip(pts, pts[1:] + pts[:1])) / 2.0


def _groups(f, uv, med):
    """The face's corners (loop positions) in groups joined by normal-length edges."""
    loops = list(f.loops)
    n = len(loops)
    r = _edge_ratios(f, uv)
    groups, cur = [], [0]
    for i in range(n - 1):
        if r[i] / med > _TORN:
            groups.append(cur)
            cur = [i + 1]
        else:
            cur.append(i + 1)
    if groups and r[n - 1] / med <= _TORN:      # the last group runs on into the first
        groups[0] = cur + groups[0]
    else:
        groups.append(cur)
    return groups


def _score(f, uv, group, tile_layer, tiles_map):
    """How surely the face belongs with this group of its corners."""
    loops = list(f.loops)
    s = len(group)
    if tile_layer is not None and tiles_map:
        k = f[tile_layer]
        if all(math.floor(loops[i][uv].uv.x) == k for i in group):
            s += 1000
    for i in group:                     # its edges to the neighbours: no seam, same UVs
        lp = loops[i]
        if (i + 1) % len(loops) in group or len(group) == 1:
            e = lp.edge
            other = lp.link_loop_radial_next
            if (not e.seam and other != lp
                    and _match(lp[uv].uv, other.link_loop_next[uv].uv)
                    and _match(lp.link_loop_next[uv].uv, other[uv].uv)):
                s += 100
    return s


def _side(f, uv, kept, med):
    """+1 when the island around the kept corners is laid out as seen from the face's
    normal, -1 when mirrored."""
    area = 0.0
    seen = {f}
    for lp in kept:
        for o in lp.vert.link_loops:
            g = o.face
            if g in seen or g.hide or not _match(o[uv].uv, lp[uv].uv):
                continue
            seen.add(g)
            if _worst(g, uv, med) <= _TORN:
                area += _signed_area(g, uv)
    return -1.0 if area < 0.0 else 1.0


def _place(f, uv, kept, c, side):
    """Where corner c goes: the face's 3D shape laid on the two kept corners farthest
    apart."""
    best, pair = -1.0, None
    for i, a in enumerate(kept):
        for b in kept[i + 1:]:
            d = (a.vert.co - b.vert.co).length
            if d > best:
                best, pair = d, (a, b)
    if pair is None or best < 1e-12:
        return None
    a, b = pair
    ab3 = b.vert.co - a.vert.co
    n3 = f.normal
    left3 = n3.cross(ab3)
    if left3.length < 1e-12:
        return None
    left3.normalize()
    d = c.vert.co - a.vert.co
    t = d.dot(ab3) / ab3.length_squared
    h = d.dot(left3) / ab3.length
    ua, ub = a[uv].uv, b[uv].uv
    abu = ub - ua
    leftu = abu.copy()
    leftu.x, leftu.y = -abu.y, abu.x
    return ua + abu * t + leftu * (h * side)


def heal(faces, uv, tile_layer=None, tiles_map=False, passes=3):
    """Lay the torn faces among `faces` back into one island each - again on what is still
    torn (a face with its corners in three places: one corner per pass). Returns (torn faces
    found, corners moved, torn faces left)."""
    ratios = [r for f in faces for r in _edge_ratios(f, uv) if r > 0.0]
    if not ratios:
        return 0, 0, 0
    med = statistics.median(ratios)
    if med <= 0.0:
        return 0, 0, 0
    todo = [f for f in faces if _worst(f, uv, med) > _TORN]
    orig = {f: [lp[uv].uv.copy() for lp in f.loops] for f in todo}
    found = len(todo)
    for _p in range(passes):
        m = _heal_pass(todo, uv, med, tile_layer, tiles_map)
        todo = [f for f in todo if _worst(f, uv, med) > _TORN]
        if not m or not todo:
            break
    # what is still torn, or came out mirrored against its island: as it was
    moved = left = 0
    for f, was in orig.items():
        now = [lp[uv].uv.copy() for lp in f.loops]
        if now == was:
            left += 1
            continue
        if _worst(f, uv, med) > _TORN or _mirrored(f, uv):
            for lp, v in zip(f.loops, was):
                lp[uv].uv = v
            left += 1
            continue
        moved += sum(a != b for a, b in zip(now, was))
    return found, moved, left


def _mirrored(f, uv):
    """f is laid out the other way round than the faces it shares a whole UV edge with."""
    a = _signed_area(f, uv)
    agree = disagree = 0
    for lp in f.loops:
        other = lp.link_loop_radial_next
        if other == lp:
            continue
        if (_match(lp[uv].uv, other.link_loop_next[uv].uv)
                and _match(lp.link_loop_next[uv].uv, other[uv].uv)):
            if _signed_area(other.face, uv) * a < 0.0:
                disagree += 1
            else:
                agree += 1
    return disagree > agree


def _heal_pass(faces, uv, med, tile_layer, tiles_map):
    found = moved = left = 0
    for f in faces:
        before = _worst(f, uv, med)
        if before <= _TORN:
            continue
        found += 1
        loops = list(f.loops)
        groups = _groups(f, uv, med)
        if len(groups) < 2:
            left += 1
            continue
        keep = max(groups, key=lambda g: _score(f, uv, g, tile_layer, tiles_map))
        kept = [loops[i] for i in keep]
        side = _side(f, uv, kept, med)
        old = {lp: lp[uv].uv.copy() for lp in loops}
        new = {}
        for i, c in enumerate(loops):
            if i in keep:
                continue
            p = None
            if len(kept) >= 2:
                p = _place(f, uv, kept, c, side)
            if p is None:           # one corner kept: the vertex's UV nearest a sane length
                a = kept[0]
                d3 = (a.vert.co - c.vert.co).length * med
                cands = [o[uv].uv.copy() for o in c.vert.link_loops if o.face != f]
                if not cands:
                    continue
                p = min(cands, key=lambda q: abs((q - a[uv].uv).length - d3))
            # the island's own UV of this vertex, when it is right there: one point again
            near = [o[uv].uv for o in c.vert.link_loops
                    if o.face != f and (o[uv].uv - p).length < 0.25 * max(
                        (c.vert.co - kept[0].vert.co).length * med, 1e-6)]
            if near:
                p = min(near, key=lambda q: (q - p).length).copy()
            new[c] = p
        for c, p in new.items():
            c[uv].uv = p
        after = _worst(f, uv, med)
        if not new or after >= before:
            for lp, v in old.items():
                lp[uv].uv = v
            left += 1
            continue
        moved += len(new)
        if after > _TORN:
            left += 1
    return moved


def _fans(v, faces_ok, tile_layer):
    """v's corners grouped by side: faces around v joined by an edge through v that is no
    seam (and, with tiles, on the same tile) are on one side."""
    loops = [lp for lp in v.link_loops if lp.face in faces_ok]
    index = {lp.face: i for i, lp in enumerate(loops)}
    parent = list(range(len(loops)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for e in v.link_edges:
        if e.seam or len(e.link_faces) != 2:
            continue
        f1, f2 = e.link_faces
        if f1 not in index or f2 not in index:
            continue
        if tile_layer is not None and f1[tile_layer] != f2[tile_layer]:
            continue
        a, b = find(index[f1]), find(index[f2])
        if a != b:
            parent[a] = b
    groups = {}
    for i, lp in enumerate(loops):
        groups.setdefault(find(i), []).append(lp)
    return list(groups.values())


_WELD_REACH = 1.0       # weld corners at most this many of the vertex's edge lengths apart


def weld(faces, uv, tile_layer=None):
    """One UV per vertex on each side of the seams: corners of a vertex on the same side
    (joined by no-seam edges) that sit a little apart - teeth along an island border - are
    welded onto the spot most of them share, else their middle. Farther apart than about
    one of its edges is a real split (no seam marked): left alone, and so is a weld that
    would turn a face over. Returns the vertices welded."""
    faces_ok = set(faces)
    ratios = [r for f in faces for r in _edge_ratios(f, uv) if r > 0.0]
    if not ratios:
        return 0
    med = statistics.median(ratios)
    verts = {v for f in faces for v in f.verts}
    welded = 0
    for v in verts:
        lens = [e.calc_length() for e in v.link_edges]
        reach = _WELD_REACH * med * (sum(lens) / len(lens) if lens else 0.0)
        for group in _fans(v, faces_ok, tile_layer):
            if len(group) < 2:
                continue
            spots = []
            for lp in group:
                for sp in spots:
                    if _match(sp[0], lp[uv].uv):
                        sp[1].append(lp)
                        break
                else:
                    spots.append((lp[uv].uv.copy(), [lp]))
            if len(spots) < 2:
                continue
            if max((a[0] - b[0]).length for a in spots for b in spots) > reach:
                continue                    # a real split, not teeth
            spots.sort(key=lambda sp: len(sp[1]), reverse=True)
            if len(spots[0][1]) * 2 > len(group):
                target = spots[0][0]
            else:
                target = sum((lp[uv].uv for lp in group), group[0][uv].uv * 0.0) / len(group)
            was = [(lp, lp[uv].uv.copy(), _signed_area(lp.face, uv)) for lp in group]
            for lp in group:
                lp[uv].uv = target
            if any(a * _signed_area(lp.face, uv) < 0.0 for lp, _u, a in was):
                for lp, u, _a in was:       # it would turn a face over
                    lp[uv].uv = u
                continue
            welded += 1
    return welded


class MULTICAMPROJECT_OT_HealTornUV(bpy.types.Operator):
    """Faces stretched across two islands (a sliver or a spike out of an island border) laid
    back into their own island, and a vertex split apart on one side of a seam welded into
    one point. The UV Check button: the whole layout (uv_tiles); in Edit Mode otherwise the
    selected faces (none: all visible) in the active UV map"""
    bl_idname = "multicamproject.heal_torn_uv"
    bl_label = "Heal Torn UVs"
    bl_options = {'REGISTER', 'UNDO'}

    layout: bpy.props.BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'},
        description="The whole layout (uv_tiles) of the active object, from any mode")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            return False
        if context.mode != 'EDIT_MESH' and obj.mode != 'OBJECT':
            cls.poll_message_set("Object or Edit Mode")
            return False
        return True

    def execute(self, context):
        obj = context.active_object
        was = obj.mode
        if self.layout and obj.data.uv_layers.get(TILES_UV) is None:
            self.report({'ERROR'}, "No uv_tiles")
            return {'CANCELLED'}
        if was != 'EDIT':
            bpy.ops.object.mode_set(mode='EDIT')
        try:
            found, moved, left, welded = self._run(context, obj)
        finally:
            if was != 'EDIT':
                bpy.ops.object.mode_set(mode=was)
        try:
            from ..export import uv_check
            uv_check.forget(obj.name)
        except ImportError:
            pass
        if not found and not welded:
            self.report({'INFO'}, "Heal Torn UVs: nothing torn, every vertex in one piece")
            return {'CANCELLED'}
        msg = (f"Heal Torn UVs: {found} torn face(s), {moved} corner(s) moved back, "
               f"{welded} split vertex(es) welded")
        if left:
            msg += f", {left} still torn"
        self.report({'WARNING'} if left else {'INFO'}, msg)
        return {'FINISHED'}

    def _run(self, context, active):
        found = moved = left = welded = 0
        objs = [active] if self.layout else list(context.objects_in_mode_unique_data)
        for obj in objs:
            if obj.type != 'MESH' or obj.data.uv_layers.active is None:
                continue
            bm = bmesh.from_edit_mesh(obj.data)
            name = TILES_UV if self.layout else obj.data.uv_layers.active.name
            uv = bm.loops.layers.uv.get(name)
            if uv is None:
                continue
            faces = [f for f in bm.faces if not f.hide]
            if not self.layout and any(f.select for f in faces):
                faces = [f for f in faces if f.select]
            tiles_map = name == TILES_UV
            tl = bm.faces.layers.int.get(TILE_ATTR)
            a, b, c = heal(faces, uv, tl, tiles_map)
            found, moved, left = found + a, moved + b, left + c
            w = weld(faces, uv, tl if tiles_map else None)
            welded += w
            if b or w:
                bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        return found, moved, left, welded


def register():
    bpy.utils.register_class(MULTICAMPROJECT_OT_HealTornUV)


def unregister():
    bpy.utils.unregister_class(MULTICAMPROJECT_OT_HealTornUV)
