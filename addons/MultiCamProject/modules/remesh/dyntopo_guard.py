"""Seams and UVs survive Ctrl+Z after the Decimate Brush.

Blender (5.2.2): Ctrl+Z back past the end of a Dyntopo session switches Dyntopo on again
from a copy of the mesh without its attributes. Nothing shows yet; the next time Dyntopo goes
off (leaving Sculpt Mode, another tool, a save) the mesh is left with no seams, no UVs, no
colors, no face sets.

undo_post   Dyntopo came on through an undo: the mesh data still has everything at that
            moment, so it is remembered, and a short timer waits for Dyntopo to go off
remember()  the Decimate Brush remembers the mesh it starts from: strokes undone after that
            bring back faces only this one knows
settle()    Dyntopo is off and the attributes are gone: put back. A face at the same place
            as a remembered one gets exactly what that had; one that is nowhere remembered
            gets its UVs from the nearest remembered face."""
import bpy
import numpy as np
from bpy.app.handlers import persistent
from mathutils import Vector
from mathutils.bvhtree import BVHTree

TICK = 0.2
_start = {}         # object name -> snapshot when the Decimate Brush began
_armed = {}         # object name -> snapshot when an undo switched Dyntopo on
_was_on = False     # Dyntopo on the active object before the undo

# attribute type -> (the property foreach_get reads, numbers per element, number type)
_TYPES = {
    'FLOAT': ("value", 1, np.float32), 'INT': ("value", 1, np.int32),
    'BOOLEAN': ("value", 1, bool), 'INT8': ("value", 1, np.int32),
    'FLOAT2': ("vector", 2, np.float32), 'FLOAT_VECTOR': ("vector", 3, np.float32),
    'FLOAT_COLOR': ("color_srgb", 4, np.float32), 'BYTE_COLOR': ("color_srgb", 4, np.float32),
}


def _kept(a):
    return not a.name.startswith(".") and a.name != "position" and a.data_type in _TYPES


def _flat(data, prop, n, kind):
    out = np.zeros(len(data) * n, kind)
    data.foreach_get(prop, out)
    return out.reshape(-1, n) if n > 1 else out


def _keys(mesh):
    """Vertices, edges, faces and corners named by position."""
    co = _flat(mesh.vertices, "co", 3, np.float32)
    at = [c.tobytes() for c in np.round(co, 5) + 0.0]       # + 0.0: no minus zero
    ev = _flat(mesh.edges, "vertices", 2, np.int32).tolist()
    cv = _flat(mesh.loops, "vertex_index", 1, np.int32).tolist()
    edges = [(at[a], at[b]) if at[a] <= at[b] else (at[b], at[a]) for a, b in ev]
    starts = _flat(mesh.polygons, "loop_start", 1, np.int32).tolist()
    totals = _flat(mesh.polygons, "loop_total", 1, np.int32).tolist()
    faces, corners = [], [None] * len(cv)
    for s, n in zip(starts, totals):
        key = tuple(sorted(at[cv[i]] for i in range(s, s + n)))
        faces.append(key)
        for i in range(s, s + n):
            corners[i] = (key, at[cv[i]])
    return co, cv, starts, totals, {'POINT': at, 'EDGE': edges, 'FACE': faces,
                                    'CORNER': corners}


class Snapshot:
    """A mesh's attributes and vertex weights, as plain arrays (an undo can't take them)."""

    def __init__(self, obj):
        m = obj.data
        co, cv, starts, totals, keys = _keys(m)
        self.co, self.corner_verts, self.starts, self.totals = co, cv, starts, totals
        self.index = {d: {k: i for i, k in reversed(list(enumerate(ks)))}
                      for d, ks in keys.items()}
        self.attrs = [(a.name, a.data_type, a.domain, _flat(a.data, *_TYPES[a.data_type]))
                      for a in m.attributes if _kept(a)]
        self.names = {a[0] for a in self.attrs}
        uvs = m.uv_layers
        self.uv_names = [u.name for u in uvs]
        self.uv_active = uvs.active.name if uvs.active else None
        self.uv_render = next((u.name for u in uvs if u.active_render), None)
        colors = m.color_attributes
        self.color_active = colors.active_color.name if colors.active_color else None
        self.weights = {i: [(g.group, g.weight) for g in v.groups]
                        for i, v in enumerate(m.vertices) if v.groups}


def _has_data(obj):
    return any(_kept(a) for a in obj.data.attributes)


def _lost(obj, snap):
    """The mesh has lost all its UV maps and seams that the snapshot had."""
    have = {a.name for a in obj.data.attributes}
    mark = set(snap.uv_names) | ({"uv_seam"} & snap.names)
    return bool(mark) and not (mark & have)


def remember(obj):
    """The Decimate Brush begins on obj."""
    if obj.mode != 'EDIT' and _has_data(obj):
        _start.clear()          # one object at a time: a snapshot is not small
        _start[obj.name] = Snapshot(obj)


# ----------------------------------------------------------------------------------- restore

def _guess_uvs(snap, values, co, cv, starts, totals, todo):
    """UVs for the corners of faces nobody remembers: each from the plane of the nearest
    remembered face's UVs. todo: face numbers. Returns {corner: uv} per array in values."""
    tris, src = [], []
    for s, n in zip(snap.starts, snap.totals):
        for i in range(1, n - 1):
            tris.append((snap.corner_verts[s], snap.corner_verts[s + i],
                         snap.corner_verts[s + i + 1]))
            src.append((s, s + i, s + i + 1))
    tree = BVHTree.FromPolygons(snap.co.tolist(), tris)
    out = [{} for _ in values]
    for f in todo:
        loops = range(starts[f], starts[f] + totals[f])
        mid = co[[cv[i] for i in loops]].mean(axis=0)
        _hit, _n, t, _d = tree.find_nearest(Vector(mid))
        if t is None:
            continue
        a, b, c = (snap.co[v].astype(float) for v in tris[t])
        e1, e2 = b - a, c - a
        d11, d12, d22 = e1 @ e1, e1 @ e2, e2 @ e2
        den = d11 * d22 - d12 * d12
        if abs(den) < 1e-20:
            continue
        for i in loops:
            p = co[cv[i]] - a
            p1, p2 = p @ e1, p @ e2
            v = (d22 * p1 - d12 * p2) / den
            w = (d11 * p2 - d12 * p1) / den
            # a corner far off the face: its nearest point on it, not a wild guess
            v, w = min(max(v, -1.0), 2.0), min(max(w, -1.0), 2.0)
            for k, uv in enumerate(values):
                u0, u1, u2 = uv[src[t][0]], uv[src[t][1]], uv[src[t][2]]
                out[k][i] = u0 + v * (u1 - u0) + w * (u2 - u0)
    return out


def _restore(obj, snaps):
    """Put the attributes back (Object Mode). snaps: newest first. Returns the number of
    faces whose UVs had to be guessed."""
    m = obj.data
    co, cv, starts, totals, keys = _keys(m)
    main = snaps[0]
    count = {d: len(k) for d, k in keys.items()}
    where = []      # per snapshot and domain: the element there for each one here, -1 = none
    for s in snaps:
        where.append({d: np.array([s.index[d].get(k, -1) for k in ks], np.int64)
                      for d, ks in keys.items()})
    todo = np.ones(count['FACE'], bool)
    for w in where:
        todo &= w['FACE'] < 0
    todo = np.nonzero(todo)[0].tolist()
    uv_values = [a[3] for a in main.attrs if a[0] in main.uv_names]
    guessed = _guess_uvs(main, uv_values, co, cv, starts, totals, todo) if todo else []
    out = {}
    for name, kind, domain, _values in main.attrs:
        _prop, n, num = _TYPES[kind]
        new = np.zeros((count[domain], n) if n > 1 else count[domain], num)
        for s, w in reversed(list(zip(snaps, where))):      # the newest has the last word
            old = next((a[3] for a in s.attrs if a[:3] == (name, kind, domain)), None)
            if old is None:
                continue
            at = w[domain]
            new[at >= 0] = old[at[at >= 0]]
        if name in main.uv_names and guessed:
            for i, uv in guessed[main.uv_names.index(name)].items():
                new[i] = uv
        out[name] = (kind, domain, new)
    # UV maps first, in their order
    for name in main.uv_names:
        if name not in m.uv_layers:
            m.uv_layers.new(name=name, do_init=False)
    for name, (kind, domain, new) in out.items():
        a = m.attributes.get(name)
        if a is not None and (a.data_type, a.domain) != (kind, domain):
            continue
        if a is None:
            a = m.attributes.new(name, kind, domain)
        # by name again: adding an attribute can move the others
        m.attributes[a.name].data.foreach_set(_TYPES[kind][0], new.ravel())
    if main.uv_active in m.uv_layers:
        m.uv_layers.active = m.uv_layers[main.uv_active]
    if main.uv_render in m.uv_layers:
        m.uv_layers[main.uv_render].active_render = True
    if main.color_active in m.color_attributes:
        m.color_attributes.active_color = m.color_attributes[main.color_active]
    if not any(v.groups for v in m.vertices):
        for s, w in zip(reversed(snaps), reversed(where)):
            for i, j in enumerate(w['POINT'].tolist()):
                for g, weight in s.weights.get(j, ()):
                    if g < len(obj.vertex_groups):
                        obj.vertex_groups[g].add((i,), weight, 'REPLACE')
    m.update()
    return len(todo)


def _mode(obj, mode):
    """obj (the active object) into `mode`, from a timer or a handler too."""
    if obj.mode == mode:
        return True
    if bpy.context.view_layer.objects.active is not obj:
        return False
    wm = bpy.context.window_manager
    over = {"object": obj, "active_object": obj}
    if wm and wm.windows and bpy.context.window is None:
        over["window"] = wm.windows[0]
    try:
        with bpy.context.temp_override(**over):
            bpy.ops.object.mode_set(mode=mode)
    except RuntimeError as e:
        print(f"[MultiCamProject] seams not restored: {e}")
        return False
    return obj.mode == mode


def settle(leave=False):
    """Put back what a Dyntopo undo took, on every object where Dyntopo is off again.
    leave: an object still in Dyntopo leaves Sculpt Mode first (a save, Send Back)."""
    for name in list(_armed):
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != 'MESH':
            del _armed[name]
            continue
        if obj.use_dynamic_topology_sculpting:
            if not leave or not _mode(obj, 'OBJECT'):
                continue
        snap = _armed[name]
        if not _lost(obj, snap):
            del _armed[name]
            continue
        was = obj.mode
        if not _mode(obj, 'OBJECT'):
            continue
        del _armed[name]        # one try: never again and again from the timer
        snaps = [snap] + [s for s in (_start.get(name),) if s is not None]
        guessed = _restore(obj, snaps)
        if was == 'EDIT':
            _mode(obj, was)
        seams = "uv_seam" in snap.names
        print(f"[MultiCamProject] {name}: {'seams and ' if seams else ''}UVs put back after "
              f"the undo ({guessed} faces' UVs guessed)")
        _push_undo()


def _push_undo():
    wm = bpy.context.window_manager
    if wm and wm.windows:
        try:
            with bpy.context.temp_override(window=bpy.context.window or wm.windows[0]):
                bpy.ops.ed.undo_push(message="Seams and UVs Put Back")
        except RuntimeError:
            pass


# ---------------------------------------------------------------------------------- handlers

def _dyntopo_object():
    obj = getattr(bpy.context, "active_object", None)
    if obj is None:
        vl = getattr(bpy.context, "view_layer", None)
        obj = vl.objects.active if vl else None
    if obj is not None and obj.type == 'MESH' and obj.use_dynamic_topology_sculpting:
        return obj
    return None


@persistent
def _on_undo_pre(*_):
    global _was_on
    _was_on = _dyntopo_object() is not None


@persistent
def _on_undo(*_):
    try:
        obj = _dyntopo_object()
        if obj is None or _was_on or not _has_data(obj):
            return
        _armed[obj.name] = Snapshot(obj)
        if not bpy.app.timers.is_registered(_watch):
            bpy.app.timers.register(_watch, first_interval=TICK)
    except Exception as e:      # an undo must never fail because of this
        print(f"[MultiCamProject] Dyntopo undo guard: {e}")


def _busy():
    from . import decimate_session
    return decimate_session._busy()


def _watch():
    try:
        if not _busy():
            settle()
    except Exception as e:
        print(f"[MultiCamProject] Dyntopo undo guard: {e}")
        _armed.clear()
    return TICK if _armed else None


@persistent
def _on_save(*_):
    try:
        settle(leave=True)
    except Exception as e:
        print(f"[MultiCamProject] Dyntopo undo guard: {e}")


@persistent
def _on_load(*_):
    _armed.clear()
    _start.clear()


_HANDLERS = (("undo_pre", _on_undo_pre), ("undo_post", _on_undo),
             ("save_pre", _on_save), ("load_pre", _on_load))


def register():
    for where, fn in _HANDLERS:
        getattr(bpy.app.handlers, where).append(fn)


def unregister():
    for where, fn in _HANDLERS:
        handlers = getattr(bpy.app.handlers, where)
        if fn in handlers:
            handlers.remove(fn)
    if bpy.app.timers.is_registered(_watch):
        bpy.app.timers.unregister(_watch)
    _on_load()
