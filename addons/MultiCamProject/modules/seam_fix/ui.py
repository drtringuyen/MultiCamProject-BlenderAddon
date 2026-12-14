import json

import bpy

from . import geometry as geo
from . import direct, operators, shader


def draw_direct(layout, context):
    """Level Seam / Blur Seam straight on ALB_: the toggles preview, Apply writes the file."""
    obj = context.active_object
    st = operators.settings(context)
    box = layout.box()
    on = direct.target()
    try:
        from ..export import tiles
        if tiles.is_on(obj):        # Texture Tiles: which tile's ALB_
            box.prop(st, "tile_target", text="Texture", icon='TEXTURE')
    except ImportError:
        pass
    why = direct.why_not(obj)
    head = box.row()
    if on is not None and on != obj:
        head.label(text=f"Preview on {on.name}", icon='INFO')
    elif why:
        head.alert = True
        head.label(text=why, icon='ERROR')
    else:
        img = direct.albedo(obj)
        head.label(text=f"On {img.name} ({direct.kind_label(obj)}) · {img.size[0]}px",
                   icon='IMAGE_DATA')
    col = box.column(align=True)
    col.enabled = not why or on is not None
    col.scale_y = 1.2
    row = col.row(align=True)
    row.prop(st, "q_level", toggle=True, icon='MOD_SMOOTH')
    sub = row.row(align=True)
    sub.scale_x = 0.8
    sub.prop(st, "level_px", text="Falloff")
    sub.prop(st, "max_jump", text="Max Jump")
    row = col.row(align=True)
    row.prop(st, "q_blur", toggle=True, icon='MATFLUID')
    sub = row.row(align=True)
    sub.scale_x = 0.8
    sub.prop(st, "blur_px", text="Radius")
    if on is not None:
        row = box.row(align=True)
        row.scale_y = 1.2
        row.operator("multicamproject.seamfix_direct_view", icon='HIDE_OFF',
                     text="After" if on.get(direct.VIEW, 1) else "Before",
                     depress=bool(on.get(direct.VIEW, 1)))
        row.prop(st, "q_tint", text="Seams", toggle=True, icon='OVERLAY')
        sub = row.row(align=True)
        sub.alert = True
        sub.operator("multicamproject.seamfix_direct_apply", icon='FILE_TICK')
        row.operator("multicamproject.seamfix_direct_cancel", text="", icon='X')
    n = direct.undo_count(obj)
    row = box.row(align=True)
    row.operator("multicamproject.seamfix_direct_undo", icon='LOOP_BACK',
                 text=f"Undo ({n})" if n else "Undo")
    if direct.status:
        line = box.row()
        line.active = False
        line.label(text=direct.status)


def draw(layout, context):
    """Level / Blur Seam on ALB_, then Fix Seam / Seam-leveling / Bake, the view toggle,
    Reset / Apply - same in the 3D view and the UV editor."""
    draw_direct(layout, context)
    active = context.active_object
    if direct.installed(active):    # the preview group sits after ALB_: Fix Seam waits
        return
    from . import tile_helper
    obj = operators.subject(context)
    from ... import steps       # memo: it reads the tile of every face per redraw otherwise
    act = context.active_object
    why = steps.memo(("seam_why", act.name if act else ""),
                     lambda: operators.why_not_active(context))
    if obj is not None and tile_helper.is_helper(obj):
        row = layout.row()
        row.label(text=f"Fix Seam on tile {obj.name} (the rest shows as wire)",
                  icon='TEXTURE')
    elif obj is None:               # a tile, not started: Fix Seam / Seam-leveling start it
        obj = active
        if not why:
            hint = layout.row()
            hint.active = False
            hint.label(text="On the tile chosen above (Texture)", icon='TEXTURE')
    if why:
        col = layout.column()
        col.alert = True
        col.label(text=why, icon='ERROR')
        if obj is None or obj.type != 'MESH' or not shader.installed(obj):
            return
    st = operators.settings(context)
    state = obj.get("seamfix_state", "")
    report = json.loads(obj.get("seamfix_report", "{}"))

    col = layout.column(align=True)
    col.scale_y = 1.25
    row = col.row(align=True)
    row.operator("multicamproject.seamfix_fix", icon='UV_SYNC_SELECT',
                 depress=bool(obj.get("seamfix_fixed")))
    sub = row.row(align=True)
    sub.scale_x = 0.8
    sub.prop(st, "blend_px", text="")
    row.prop(st, "shrink", text="", icon='FULLSCREEN_EXIT')
    row = col.row(align=True)
    row.operator("multicamproject.seamfix_level", icon='MOD_SMOOTH',
                 depress=bool(obj.get("seamfix_leveled")))
    sub = row.row(align=True)
    sub.scale_x = 0.8
    sub.prop(st, "level_px", text="")
    sub.prop(st, "max_jump", text="")
    row = col.row(align=True)
    row.operator("multicamproject.seamfix_bake", icon='RENDER_STILL',
                 depress=state == "baked")
    sub = row.row(align=True)
    sub.scale_x = 0.8
    sub.prop(st, "bake_margin", text="")

    if shader.installed(obj):
        mode = shader.get_mode(obj)
        row = layout.row(align=True)
        for k, name in enumerate(shader.MODES):
            cell = row.row(align=True)
            cell.enabled = k != 3 or state == "baked"
            cell.operator("multicamproject.seamfix_mode", text=name,
                          depress=mode == k).mode = k
        if obj.get("seamfix_stale"):
            warn = layout.row()
            warn.alert = True
            warn.label(text="Changed after the bake - bake again", icon='ERROR')

    fix, level = report.get("fix"), report.get("level")
    if fix or level:
        info = layout.column(align=True)
        info.active = False
        if fix:
            info.label(text=f"{fix['seam_edges_used']}/{fix['seam_edges']} seam edges · "
                            f"{fix.get('shrunk', 0)} islands shrunk "
                            f"(min {fix.get('min_scale', 1):.2f})")
            info.label(text=f"Reads in margin {fix.get('reads_in_margin', 0):.0%} · "
                            f"faded out {fix.get('reads_suppressed', 0):.0%}")
        if level:
            info.label(text=f"Leveled {level['seam_sides']} seam edges · jump median "
                            f"{level['jump_median_255']:.0f}/255")
            if level.get("skipped_colour_edges"):
                info.label(text=f"{level['skipped_colour_edges']} edges on a colour edge "
                                "left alone")
        left = (fix or {}).get("left_out_islands") or (level or {}).get("left_out_islands", 0)
        if left:
            row = layout.row(align=True)
            row.alert = True
            row.label(text=f"{left} overlapping island(s) left out", icon='ERROR')
            row.operator("multicamproject.seamfix_select_overlaps", text="", icon='RESTRICT_SELECT_OFF')

    row = layout.row(align=True)
    row.operator("multicamproject.seamfix_reset", icon='LOOP_BACK')
    sub = row.row(align=True)
    sub.alert = True
    sub.operator("multicamproject.seamfix_apply", text="Apply to Files", icon='FILE_TICK')


STEP_PANEL = "MULTICAMPROJECT_PT_inpainting"     # 06. Final Texture Fix (image_editor)


class MULTICAMPROJECT_PT_SeamFix(bpy.types.Panel):
    """Hide UV seams: Fix Seam (the source's continuation across the seam), Seam-leveling
    (both sides meet at their average colour), Bake, Apply. A sub-panel of 06. Final
    Texture Fix - of the main panel when the Image Editor module is off"""
    bl_label = "Seam Fix"
    bl_idname = "MULTICAMPROJECT_PT_seam_fix"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MultiCamProject"
    bl_parent_id = "MULTICAMPROJECT_PT_main"
    bl_order = 11

    def draw_header(self, context):
        self.layout.label(icon='UV_SYNC_SELECT')

    def draw(self, context):
        if self.bl_parent_id == STEP_PANEL:     # greyed while 06 is locked (its line says why)
            from ... import gate
            gate.lock(self.layout, context, 6)
        draw(self.layout, context)


class MULTICAMPROJECT_PT_SeamFixUV(bpy.types.Panel):
    bl_label = "Seam Fix"
    bl_idname = "MULTICAMPROJECT_PT_seam_fix_uv"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "MultiCamProject"

    @classmethod
    def poll(cls, context):
        from ...panels import object_ready
        return object_ready(context)

    def draw_header(self, context):
        self.layout.label(icon='UV_SYNC_SELECT')

    def draw(self, context):
        draw(self.layout, context)


classes = (MULTICAMPROJECT_PT_SeamFix, MULTICAMPROJECT_PT_SeamFixUV)


def register():
    MULTICAMPROJECT_PT_SeamFix.bl_parent_id = (
        STEP_PANEL if hasattr(bpy.types, STEP_PANEL) else "MULTICAMPROJECT_PT_main")
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
