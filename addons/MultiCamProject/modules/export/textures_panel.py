"""05-06-07 Textures: one panel for a Texture Tiles object in place of 05, 06 and 07
(docs/PLAN_texture_tiles_v2.md 14.6-14.7). The steps keep their numbers on their buttons:

    UV status line (always shown while something is to fix)
    05. Bake Albedo         the 05 panel as it is (materials, route, bake + Finalize)
    06. Final Texture Fix   inpaint sources (BAo_, BG photos, each tile's ALB_), Seam Fix
    07. Generate Normal     the button only - every tile's NOR_ is in the list below
    Textures                ALB_ / NOR_ of every tile: show, inpaint, Bake|Load, export...
    Advanced (closed)       One texture for the whole object (debug): the old 05/06/07 back

The whole-object ALB_ / NOR_ rows that 07 showed (and that could not Load a tile's file
from 02.Overrides) are not drawn here: each tile's row has its own Bake|Load.
"""
import bpy

from . import tiles


class _As:
    """Draws another panel class's draw() into this panel's layout."""

    def __init__(self, cls, layout):
        self._cls, self.layout = cls, layout

    def __getattr__(self, name):
        return getattr(self._cls, name)


def _loaded(name):
    from ... import module_manager
    return module_manager.is_loaded(name)


def _draw_07(layout, context, obj):
    from ... import gate
    from ..baking import common, normal
    from ..baking import ui as bake_ui
    layout, _open = gate.step_box(layout, context, 7)
    s = common.settings(context.scene)
    mode = ("Bake from Scan" if normal.from_scan(obj)
            else normal.LABELS.get(normal.usable(s.nor_source), "High-pass"))
    row = layout.row(align=True)
    row.scale_y = 1.5
    bake_ui.draw_object_size(row, obj)
    row.separator(factor=0.5)
    row.operator("multicamproject.reload_albedo", text="", icon='FILE_REFRESH')
    row.operator("multicamproject.bake_normal", text=f"07. Generate Normal ({mode})",
                 icon='NORMALS_FACE')
    row.popover(panel="MULTICAMPROJECT_PT_normal_settings", text="", icon='PREFERENCES')
    why = normal.problem(obj, context.scene, s.nor_source)
    if why:
        layout.label(text=why, icon='ERROR')
    hint = layout.row()
    hint.active = False
    hint.label(text="Each tile's NOR_ (Load: its file in 02.Overrides) - in Textures below",
               icon='INFO')


def _fold(layout, key, label, icon, closed=False):
    header, body = layout.panel(f"multicamproject_tex_{key}", default_closed=closed)
    header.label(text=label, icon=icon)
    return body


def draw_advanced(layout, obj):
    """Advanced (closed): the object's own ALB_ / NOR_ on uv_normal - shown, opened,
    exported like any texture row - and whether the bakes make them too."""
    body = _fold(layout, "advanced", "Advanced", 'PREFERENCES', closed=True)
    if body is None:
        return
    t = tiles.tiles_of(obj)
    body.prop(t, "whole_object")
    from ..baking import common
    d = common.data(obj)
    col = body.column(align=True)
    col.label(text="One texture for the whole object (uv_normal)", icon='TEXTURE')
    from ... import module_manager
    if module_manager.is_loaded("tex_override"):
        from ..tex_override import ui as tex_ui
        alb = common.alb_source(obj)
        tex_ui.draw_row(col, obj, 'ALB', "ALB_", 'IMAGE_RGB', alb)
        tex_ui.draw_row(col, obj, 'NOR', "NOR_", 'NORMALS_FACE', d.nor_image)
    else:
        from ..baking import ui as bake_ui
        for label, img in (("ALB_", d.alb_image), ("NOR_", d.nor_image)):
            row = col.split(factor=0.3, align=True)
            row.label(text=label)
            if img is not None:
                bake_ui.draw_file(row.row(align=True), img)
            else:
                row.label(text="(none yet)")
    if not t.whole_object:
        hint = body.row()
        hint.active = False
        hint.label(text="Not baked with the tiles - tick above to keep them current",
                   icon='INFO')


class MULTICAMPROJECT_PT_Textures(bpy.types.Panel):
    """05-06-07 Textures: bake, fix and generate the textures of a Texture Tiles object -
    the actions on top, every tile's ALB_ / NOR_ below"""
    bl_label = "05-06-07 Textures"
    bl_idname = "MULTICAMPROJECT_PT_textures"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MultiCamProject"
    bl_parent_id = "MULTICAMPROJECT_PT_main"
    bl_order = 4

    @classmethod
    def poll(cls, context):
        from ...panels import object_ready
        return (object_ready(context) and _loaded("baking")
                and tiles.merged(context.active_object))

    def draw_header(self, context):
        self.layout.label(icon='TEXTURE')

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        from ..baking import jobs
        if jobs.busy():
            jobs.draw(layout)
            return
        from . import uv_check_ui
        uv_check_ui.draw_status(layout, obj)
        from ..baking import ui as bake_ui
        body = _fold(layout, "05", "05. Bake Albedo", 'RENDER_STILL')
        if body is not None:
            bake_ui.MULTICAMPROJECT_PT_Baking.draw(_As(bake_ui.MULTICAMPROJECT_PT_Baking, body),
                                                   context)
        if _loaded("image_editor"):
            body = _fold(layout, "06", "06. Final Texture Fix", 'ANCHOR_CENTER', closed=True)
            if body is not None:
                from ..image_editor import ui as ie_ui
                ie_ui.MULTICAMPROJECT_PT_Inpainting.draw(
                    _As(ie_ui.MULTICAMPROJECT_PT_Inpainting, body), context)
                if _loaded("seam_fix"):
                    from ..seam_fix import ui as sf_ui
                    sub = _fold(body, "06_seam", "Seam Fix", 'UV_SYNC_SELECT', closed=True)
                    if sub is not None:
                        sf_ui.draw(sub, context)
        body = _fold(layout, "07", "07. Generate Normal", 'NORMALS_FACE')
        if body is not None:
            _draw_07(body, context, obj)
        if obj.data.uv_layers.get(tiles.UV_FINAL) is not None:
            tiles.draw_tile_textures(layout, context, obj)
        else:
            layout.label(text="No uv_tiles yet: Auto Layout in 03", icon='ERROR')
        draw_advanced(layout, obj)


def register():
    bpy.utils.register_class(MULTICAMPROJECT_PT_Textures)


def unregister():
    bpy.utils.unregister_class(MULTICAMPROJECT_PT_Textures)
