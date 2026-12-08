"""Camera boxes: RealityCapture exports a small closed box at every camera into the scan mesh
(2026-12-08, 15.Curtains01: 152 boxes of 8 vertices / 12 triangles, each centred on its
camera within 1-8 cm, textured from the photos). Not scan data: they clutter the view, cost
faces and survive a Decimate. Import Scan Folder deletes them; 01 Setup's button deletes them
from a file made before.

A box is found by where it is, not by its shape (a decimated copy has broken boxes): a
connected piece of at most MAX_VERTS vertices, every vertex close to one camera, its centre
inside the piece's own size of that camera. The scan around a camera never qualifies: it
reaches past the search radius, so the piece is not closed."""
import bpy
import numpy as np

MAX_VERTS = 64          # a box is 8; a decimated or split one fewer; a bigger piece is scan
CAP = 400               # more vertices near a camera than this: no box there, the scan is
ATTR = "_mcp_camera_box"


def _cameras(scene):
    return np.array([list(o.matrix_world.translation) for o in scene.objects
                     if o.type == 'CAMERA'], dtype=np.float64).reshape(-1, 3)


def _keys(ijk):
    """One int64 per grid cell (21 bits per axis, offset to stay positive)."""
    ijk = ijk + (1 << 20)
    return (ijk[:, 0] << 42) | (ijk[:, 1] << 21) | ijk[:, 2]


def _cell(cams, co):
    """The grid cell: 2.5% of the scan's size (15.Curtains01: 19 cm for its 15 cm boxes;
    the cameras can stand closer than a box is big, 7 cm there, so not their spacing)."""
    diag = float(np.linalg.norm(np.ptp(co, 0))) or 1.0
    return max(0.025 * diag, 1e-6)


def find(obj, cams):
    """(vertex mask, number of boxes) of obj's camera boxes. `cams`: (n, 3) world positions."""
    me = obj.data
    n = len(me.vertices)
    if not n or not len(cams):
        return np.zeros(n, bool), 0
    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    W = np.array(obj.matrix_world)
    inv = np.linalg.inv(W)
    local = cams @ inv[:3, :3].T + inv[:3, 3]           # cameras in the mesh's space
    scale = float(np.cbrt(abs(np.linalg.det(W[:3, :3])))) or 1.0
    # only the vertices in a coarse grid cell next to a camera's (a box is smaller than the
    # cameras' spacing): ~1 s on 7.5M vertices, one pass per camera on all of them was 44 s
    h = _cell(local, co)
    key = _keys(np.floor(co / h).astype(np.int64))
    cc = np.floor(local / h).astype(np.int64)
    offs = np.array([(a, b, c) for a in (-1, 0, 1) for b in (-1, 0, 1) for c in (-1, 0, 1)])
    sub = np.nonzero(np.isin(key, _keys((cc[:, None, :] + offs[None]).reshape(-1, 3))))[0]
    cand = np.zeros(n, bool)
    if not len(sub):
        return cand, 0
    sco = co[sub]
    for c in local:
        d = np.einsum("ij,ij->i", sco - c, sco - c)
        d0 = float(d.min())
        if d0 > h * h:
            continue                    # nothing within a cell: no box at this camera
        # a box's corners are all about as far as its nearest one: 3x covers a flat box
        near = sub[d <= d0 * 9.0 + 1e-12]
        if len(near) <= CAP:
            cand[near] = True
    if not cand.any():
        return cand, 0
    nl, nf = len(me.loops), len(me.polygons)
    cv = np.empty(nl, np.int32)
    me.loops.foreach_get("vertex_index", cv)
    tot = np.empty(nf, np.int32)
    me.polygons.foreach_get("loop_total", tot)
    face_of = np.repeat(np.arange(nf, dtype=np.int32), tot)
    faces = np.unique(face_of[cand[cv]])
    loops = np.isin(face_of, faces)
    # union-find over the gathered faces' vertices
    parent = {}

    def root(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    fv = {}
    for f, v in zip(face_of[loops].tolist(), cv[loops].tolist()):
        fv.setdefault(f, []).append(v)
    for vs in fv.values():
        r0 = root(vs[0])
        for v in vs[1:]:
            r = root(v)
            if r != r0:
                parent[r] = r0
    pieces = {}
    for v in list(parent):
        pieces.setdefault(root(v), []).append(v)
    for v in np.nonzero(cand)[0].tolist():      # loose vertices near a camera: pieces of one
        if v not in parent:
            pieces[v] = [v]
    mask = np.zeros(n, bool)
    boxes = 0
    for vs in pieces.values():
        if len(vs) > MAX_VERTS or not cand[vs].all():
            continue                    # big, or reaches past the camera's radius: scan
        p = co[vs]
        centre = p.mean(0)
        size = max(float(np.linalg.norm(np.ptp(p, 0))), 1e-6)
        dist = float(np.sqrt(np.einsum("ij,ij->i", local - centre, local - centre).min()))
        if dist <= size or dist * scale <= 0.02:
            mask[vs] = True
            boxes += 1
    return mask, boxes


def delete(obj, mask):
    """Delete the masked vertices (their faces too) without Edit Mode (a minute on a scan):
    a Delete Geometry modifier, first in the stack, applied. UVs, colours, materials and
    normals stay as they are on the rest."""
    me = obj.data
    attr = me.attributes.get(ATTR) or me.attributes.new(ATTR, 'BOOLEAN', 'POINT')
    attr.data.foreach_set("value", mask)
    ng = bpy.data.node_groups.new("_MCP Delete Camera Boxes", 'GeometryNodeTree')
    ng.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    gi = ng.nodes.new("NodeGroupInput")
    go = ng.nodes.new("NodeGroupOutput")
    sel = ng.nodes.new("GeometryNodeInputNamedAttribute")
    sel.data_type = 'BOOLEAN'
    sel.inputs["Name"].default_value = ATTR
    dg = ng.nodes.new("GeometryNodeDeleteGeometry")
    dg.domain = 'POINT'
    ng.links.new(gi.outputs[0], dg.inputs["Geometry"])
    ng.links.new(sel.outputs["Attribute"], dg.inputs["Selection"])
    ng.links.new(dg.outputs[0], go.inputs[0])
    mod = obj.modifiers.new("_MCP Delete Camera Boxes", 'NODES')
    mod.node_group = ng
    name = mod.name             # after the apply `mod` points at freed memory
    obj.modifiers.move(len(obj.modifiers) - 1, 0)
    try:
        with bpy.context.temp_override(object=obj, active_object=obj, selected_objects=[obj],
                                       selected_editable_objects=[obj]):
            bpy.ops.object.modifier_apply(modifier=name)
    finally:
        left = obj.modifiers.get(name)
        if left is not None:
            obj.modifiers.remove(left)
        bpy.data.node_groups.remove(ng)
        a = obj.data.attributes.get(ATTR)
        if a is not None:
            obj.data.attributes.remove(a)


def targets(scene):
    """The scene's own meshes (not linked) that may hold boxes."""
    return [o for o in scene.objects if o.type == 'MESH' and not o.library
            and not o.data.library]


def scan(scene):
    """[(object, mask, boxes)] with at least one box."""
    cams = _cameras(scene)
    out = []
    for o in targets(scene):
        mask, boxes = find(o, cams)
        if boxes:
            out.append((o, mask, boxes))
    return out


class MULTICAMPROJECT_OT_DeleteCameraBoxes(bpy.types.Operator):
    """Find the small boxes RealityCapture put at every camera into the scan mesh, and delete
    them (every mesh of the scene: the scan, its Remesh copy). They are not scan data"""
    bl_idname = "multicamproject.delete_camera_boxes"
    bl_label = "Delete Camera Boxes"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if context.mode != 'OBJECT':
            cls.poll_message_set("Object Mode")
            return False
        if not any(o.type == 'CAMERA' for o in context.scene.objects):
            cls.poll_message_set("No cameras in the scene")
            return False
        return True

    def invoke(self, context, event):
        self._found = scan(context.scene)
        if not self._found:
            self.report({'INFO'}, "No camera boxes found")
            return {'CANCELLED'}
        self._select(context)
        return context.window_manager.invoke_props_dialog(
            self, width=420, title="Delete Camera Boxes", confirm_text="Delete")

    def _select(self, context):
        """The objects that hold boxes selected (the boxes are part of their mesh)."""
        for o in context.selected_objects:
            o.select_set(False)
        for o, _m, _b in self._found:
            if context.view_layer.objects.get(o.name) is not None:
                o.select_set(True)
                context.view_layer.objects.active = o

    def draw(self, context):
        col = self.layout.column(align=True)
        for o, _m, b in self._found:
            col.label(text=f"{o.name}: {b} box(es), {int(_m.sum()):,} vertices",
                      icon='OUTLINER_OB_MESH')
        linked = [o.name for o, _m, _b in self._found if _linked(o)]
        if linked:
            warn = col.row()
            warn.alert = True
            warn.label(text="Sent out (skipped): " + ", ".join(linked), icon='ERROR')
        note = col.row()
        note.active = False
        note.label(text="Bakes made before keep their pixels; Ctrl+Z brings the boxes back",
                   icon='INFO')

    def execute(self, context):
        found = getattr(self, "_found", None) or scan(context.scene)
        done = []
        for o, mask, boxes in found:
            if _linked(o):
                self.report({'WARNING'}, f"{o.name}: sent out to a work window - skipped")
                continue
            delete(o, mask)
            done.append(f"{o.name} {boxes}")
        if not done:
            return {'CANCELLED'}
        self.report({'INFO'}, "Camera boxes deleted: " + ", ".join(done))
        return {'FINISHED'}


def _linked(obj):
    try:
        from .modules.linking import core as lk
    except ImportError:
        return False
    return lk.out_record(obj) is not None


def register():
    bpy.utils.register_class(MULTICAMPROJECT_OT_DeleteCameraBoxes)


def unregister():
    bpy.utils.unregister_class(MULTICAMPROJECT_OT_DeleteCameraBoxes)
