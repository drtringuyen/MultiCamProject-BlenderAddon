"""Linking panel - which work file is linked to which object - and the Send Out / Receive
buttons the EXPORT rows and Cutting & Modelling draw."""
import os

import bpy

from ... import folders, gate, roles
from . import check, core, operators as ops


def _state(obj):
    """(text, icon) of a linked object's window."""
    if core.new_send(obj, cached=True) is not None:
        return "New Send Back to receive", 'IMPORT'
    if core.sent_back(obj, cached=True) is not None:
        return "Received - up to date", 'CHECKMARK'
    return "Waiting for Send Back", 'TIME'


def _file_text(obj):
    path = core.saved_window(obj)
    return (os.path.basename(path), 'FILE_BLEND') if path else ("Unsaved work window", 'WINDOW')


# ---------------------------------------------------------------- the panel

class MULTICAMPROJECT_PT_Linking(bpy.types.Panel):
    """IO Folders & Collections: the collection roles + their folders, and the work windows
    (which work file is linked to which object)"""
    bl_label = "IO Folders & Collections"
    bl_idname = "MULTICAMPROJECT_PT_linking"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MultiCamProject"
    bl_parent_id = "MULTICAMPROJECT_PT_main"
    bl_order = 10

    def draw_header(self, context):
        self.layout.label(icon='LINKED')

    def draw(self, context):
        layout = self.layout
        if core.is_work_window(context.scene):
            draw_work(layout, context)
            return
        draw_roles(layout, context)     # file-wide, set by hand before Setup File IO too
        layout = layout.column()
        gate.lock(layout, context)      # the object's work window: greyed until Setup File IO
        from ...panels import object_ready
        obj = context.active_object if object_ready(context) else None
        if obj is not None and obj.type == 'MESH' and not obj.library and core.out_record(obj) is None:
            box = layout.box().column(align=True)
            box.label(text=f"{obj.name}: not linked", icon='UNLINKED')
            row = box.row(align=True)
            row.operator(ops.MULTICAMPROJECT_OT_WorkSendOut.bl_idname, text="Send Out",
                         icon='WINDOW').object_name = obj.name
            row.operator(ops.MULTICAMPROJECT_OT_WorkRelink.bl_idname, text="Relink File...",
                         icon='FILEBROWSER').object_name = obj.name
        linked = core.linked_objects()
        if not linked:
            layout.label(text="No object is linked to a work window", icon='INFO')
            return
        layout.label(text=f"Linked objects ({len(linked)})")
        lost = sum(1 for o in linked if not core.saved_window(o))
        if lost:
            row = layout.row(align=True)
            row.label(text=f"{lost} without a work file here", icon='ERROR')
            row.operator(ops.MULTICAMPROJECT_OT_WorkFind.bl_idname, text="Find Work Files",
                         icon='VIEWZOOM')
        for o in linked:
            box = layout.box().column(align=True)
            row = box.row(align=True)
            op = row.operator(ops.MULTICAMPROJECT_OT_WorkSelect.bl_idname, text=o.name,
                              icon='RESTRICT_SELECT_OFF', depress=o == obj, emboss=o != obj)
            op.object_name = o.name
            text, icon = _state(o)
            box.label(text=text, icon=icon)
            ftext, ficon = _file_text(o)
            row = box.row(align=True)
            sub = row.row(align=True)
            sub.active = bool(core.saved_window(o))
            sub.label(text=ftext, icon=ficon)
            draw_row_button(row, o, relink=True)


def draw_roles(layout, context):
    """Which collection plays which role (the EXPORT header's buttons, 07, Remesh) - picked
    here, or found by the usual name when empty - and the role's folder + Reload
    (folders.py). Wide sidebar: the folder sits next to the collection, else below it."""
    scene, vl = context.scene, context.view_layer
    props = scene.multicamproject_props
    wide = context.region.width / context.preferences.system.ui_scale > 560
    box = layout.box().column(align=True)
    head = box.row(align=True)
    head.label(text="Collections + Folders", icon='OUTLINER_COLLECTION')
    head.operator("multicamproject.project_setup", text="Project Setup", icon='PREFERENCES')
    for role in roles.ORDER:
        attr, label, icon, _names = roles.ROLES[role]
        row = box.row(align=True)
        if wide:
            split = row.split(factor=0.2, align=True)
            split.label(text=label, icon=icon)
            split = split.split(factor=0.36, align=True)
            _draw_picker(split.row(align=True), scene, vl, props, role, attr)
            _draw_folder(split.row(align=True), scene, role, wide)
        else:
            split = row.split(factor=0.38, align=True)
            split.label(text=label, icon=icon)
            _draw_picker(split.row(align=True), scene, vl, props, role, attr)
            _draw_folder(box.row(align=True), scene, role, wide)
        if getattr(props, attr) is None:
            hint = box.row()
            hint.active = False
            hint.label(text=f"auto: {roles.auto_text(scene, vl, role)}")
        if role != roles.ORDER[-1]:
            box.separator(factor=0.6)
    box.separator(factor=0.6)
    row = box.row(align=True)       # finished ALB_ / NOR_ that replace the bakes
    split = row.split(factor=0.38, align=True)
    split.label(text="Overrides", icon='FILE_FOLDER')
    cell = split.row(align=True)
    from ..tex_override import core as tov
    path = tov.folder(scene)
    cell.alert = bool(path) and not folders.exists(path)
    if tov.main_file(scene):        # a work window: the room's folder, set in the main file
        cell.label(text=check._short(path) if path else "off", icon='LOCKED')
    else:
        cell.prop(props, "texture_override_folder", text="")
    box.separator(factor=0.6)
    row = box.row(align=True)
    row.scale_y = 1.2
    split = row.split(factor=0.38, align=True)
    # the originals' scan materials only (folders.original_normal_nodes); greyed: none has one
    sub = split.row(align=True)
    sub.active = bool(folders.original_normal_nodes(scene, vl))
    sub.prop(props, "original_normal_strength", text="Normal")
    split.operator(check.MULTICAMPROJECT_OT_CheckProject.bl_idname, icon='VIEWZOOM')


def _draw_picker(row, scene, vl, props, role, attr):
    """The collection field; + a create button when Original Mesh / EXPORT is not there, a
    rename one when its name is not the add-on's (OBJECTS, ...)."""
    row.prop(props, attr, text="")
    colls = roles.collections(scene, vl, role)
    if role in roles.CREATABLE and not colls:
        row.operator(ops.MULTICAMPROJECT_OT_CreateRoleCollection.bl_idname, text="",
                     icon='FILE_REFRESH').role = role
    elif colls and colls[0][0].name != roles.default_name(role):
        row.operator(ops.MULTICAMPROJECT_OT_RenameRoleCollection.bl_idname, text="",
                     icon='SORTALPHA').role = role


def _draw_folder(row, scene, role, wide):
    """'<label>' [folder] [reload] of one role."""
    label = folders.LABELS[role]
    pg, attr = folders.holder(scene, role)
    if pg is None:
        row.active = False
        row.label(text=f"{label}: {attr}", icon='INFO')
        return
    split = row.split(factor=0.3 if wide else 0.38, align=True)
    split.label(text=label, icon='FILE_FOLDER')
    cell = split.row(align=True)
    cell.alert = not folders.exists(folders.folder(scene, role))
    cell.prop(pg, attr, text="")
    cell.operator(ops.MULTICAMPROJECT_OT_ReloadFolder.bl_idname, text="",
                  icon='FILE_REFRESH').role = role


# ---------------------------------------------------------------- pieces for other panels

def draw_row_button(layout, obj, relink=False):
    """Send Out, or Receive (blue once sent back) [+ open] [+ relink] + X - the EXPORT rows,
    the Linking list. Always the same width (empty places first), so the columns after it
    line up on every row, linked or not."""
    slots = 3 + relink                  # the most a row can show: Receive, open, (relink,) X
    cell = layout.row(align=True)
    cell.ui_units_x = 1.1 * slots
    rec = core.out_record(obj)
    if rec is None:
        last = core.last_window(obj)
        for _i in range(slots - 1 - bool(last)):
            cell.label(text="", icon='BLANK1')     # an empty place, one icon wide
        if last:        # after X: the earlier work file again, with the current mesh
            cell.operator(ops.MULTICAMPROJECT_OT_WorkReopen.bl_idname, text="",
                          icon='FILE_BLEND').object_name = obj.name
        cell.operator(ops.MULTICAMPROJECT_OT_WorkSendOut.bl_idname, text="",
                      icon='WINDOW').object_name = obj.name
        return
    ready = core.new_send(obj, cached=True) is not None
    saved = bool(core.saved_window(obj))
    for _i in range(slots - 2 - saved - relink):
        cell.label(text="", icon='BLANK1')
    sub = cell.row(align=True)
    sub.enabled = ready
    sub.operator(ops.MULTICAMPROJECT_OT_WorkReceive.bl_idname, text="", icon='IMPORT',
                 depress=ready).object_name = obj.name
    if saved:
        cell.operator(ops.MULTICAMPROJECT_OT_WorkOpen.bl_idname, text="",
                      icon='FILE_BLEND').object_name = obj.name
    if relink:
        cell.operator(ops.MULTICAMPROJECT_OT_WorkRelink.bl_idname, text="",
                      icon='FILEBROWSER').object_name = obj.name
    cell.operator(ops.MULTICAMPROJECT_OT_WorkCancel.bl_idname, text="",
                  icon='X').object_name = obj.name


def draw_main(layout, context, obj):
    """Cutting & Modelling in the main file: Send Out, or Receive (Replace / Add) + X."""
    rec = core.out_record(obj)
    if rec is None:
        layout.operator(ops.MULTICAMPROJECT_OT_WorkSendOut.bl_idname,
                        text="Send Out to Work Window", icon='WINDOW').object_name = obj.name
        return
    ready = core.new_send(obj, cached=True) is not None
    col = layout.column(align=True)
    info = col.row()
    info.active = False
    info.label(text=core.link_text(obj), icon='LINKED')
    row = col.row(align=True)
    sub = row.row(align=True)
    sub.enabled = ready
    op = sub.operator(ops.MULTICAMPROJECT_OT_WorkReceive.bl_idname,
                      text="Receive" if ready else "Waiting for Send Back",
                      icon='IMPORT', depress=ready)
    op.object_name, op.action = obj.name, 'REPLACE'
    add = sub.row(align=True)
    add.ui_units_x = 3.0
    op = add.operator(ops.MULTICAMPROJECT_OT_WorkReceive.bl_idname, text="Add", icon='ADD')
    op.object_name, op.action = obj.name, 'ADD'
    if core.saved_window(obj):
        row.operator(ops.MULTICAMPROJECT_OT_WorkOpen.bl_idname, text="",
                     icon='FILE_BLEND').object_name = obj.name
    row.operator(ops.MULTICAMPROJECT_OT_WorkCancel.bl_idname, text="",
                 icon='X').object_name = obj.name


def _budget(context):
    """(budget, triangles now) of the window's object, None without one."""
    try:
        from ..estimation import core as est
    except ImportError:
        return None
    return est.window_budget(context)


def _send_back_text(context, budget):
    """'Send Back to Main File · 38K / 33K tris': the object now / its Estimation budget.
    A locked object (Bake Final): 'Send Back Final', Receive locks it in the main file."""
    text = ops.MULTICAMPROJECT_OT_WorkSendBack.bl_label
    obj = core.work_object(context.scene)
    if getattr(getattr(obj, "multicamproject_bake", None), "locked", False):
        text = text.replace("Send Back", "Send Back Final")
    if obj is not None and obj.mode == 'OBJECT' and ops._outdated(obj, context.scene, cached=True):
        text = "Bake outdated + " + text
    if budget is None:
        return text
    from ..estimation import core as est
    return f"{text} · {est.short(budget[1])} / {est.short(budget[0])} tris"


def _budget_block(row):
    """A green (within the budget) / orange (over) block beside Send Back."""
    cell = row.row(align=True)
    cell.ui_units_x = 1
    cell.prop(bpy.context.scene, "multicamproject_budget_color", text="")


def _draw_split(layout, context, obj):
    """Split Parts (Export) of the work object, folded like a sub-panel - the same list and
    buttons as Object Data > Split Parts."""
    from ... import module_manager
    if obj is None or obj.type != 'MESH' or not module_manager.is_loaded("export"):
        return
    from ..export import split
    header, body = layout.panel("multicamproject_work_split", default_closed=False)
    n = len(split.part_names(obj.data))
    header.label(text=f"Split Parts (Export){f' · {n}' if n else ''}", icon='MOD_EXPLODE')
    if body is not None:
        split.draw_parts(body, context, obj)


def draw_work(layout, context):
    """A work window: Split Parts (export) of its object, where it came from, Send Back,
    where its bakes go."""
    scene = context.scene
    _draw_split(layout, context, core.work_object(scene))
    box = layout.box().column(align=True)
    main = scene.get(core.WORK_KEY, "").replace("\\", "/").rsplit("/", 1)[-1]
    box.label(text=f"Work window: {scene.get(core.WORK_OBJECT_KEY, '')} of {main}",
              icon='LINKED')
    row = box.row(align=True)
    row.scale_y = 1.4
    budget = _budget(context)
    colored = budget is not None and hasattr(scene, "multicamproject_budget_color")
    if colored:
        _budget_block(row)
    obj = core.work_object(scene)
    if obj is not None and hasattr(bpy.types, "MULTICAMPROJECT_OT_lock_finish"):
        from ..baking import ui as bake_ui      # 08's lock: locked = Send Back Final
        bake_ui.draw_lock(row, obj)
    row.operator(ops.MULTICAMPROJECT_OT_WorkSendBack.bl_idname, icon='EXPORT',
                 text=_send_back_text(context, budget))
    if colored:
        _budget_block(row)
    try:
        from ..estimation import refetch
        refetch.draw(row)           # the main file's budget again
    except ImportError:
        pass
    info = box.column(align=True)
    info.active = False
    info.label(text="Mesh, painting, cameras + bakes made here · Send Back any time",
               icon='INFO')
    target = core.save_target(scene)
    if target:      # the 0C / 0D button's file: saved on Ctrl+S / here, not on opening
        row = box.row(align=True)
        row.operator(ops.MULTICAMPROJECT_OT_WorkSave.bl_idname,
                     text=f"Save as {os.path.basename(target)} (Ctrl+S)", icon='FILE_TICK')
    if bpy.data.filepath:
        info.label(text=f"Saved: {os.path.basename(bpy.data.filepath)} (main file can open it)",
                   icon='FILE_BLEND')
    elif target:
        info.label(text="Not saved yet - Send Back works without it", icon='WINDOW')
    else:
        info.label(text="Unsaved · saving keeps it linked (bakes -> bake folder)",
                   icon='WINDOW')


def register():
    bpy.utils.register_class(MULTICAMPROJECT_PT_Linking)


def unregister():
    bpy.utils.unregister_class(MULTICAMPROJECT_PT_Linking)
