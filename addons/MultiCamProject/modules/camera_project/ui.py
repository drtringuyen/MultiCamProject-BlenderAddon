import bpy
from bl_ui.space_toolsystem_common import ToolSelectPanelHelper

from ... import gate, thumbs
from . import core, paint_session, paint_tex
from .operators import (CAM_BRUSHES, VIEW_MODE_ICONS, cameras_hidden, flood_ready,
                        highlight_camera, is_solo, view_mode)


def _liquify_loaded():
    from ... import module_manager
    return bool(module_manager.is_loaded("image_editor"))


def _draw_liquify(layout, cam):
    """Nudge (Liquify) / Cut (Lasso) this camera's photo in solo view (image_editor module;
    hidden when it is off)."""
    if not _liquify_loaded():
        return
    from ..image_editor import camera_op
    op = layout.operator("multicamproject.liquify_camera", text="", icon='MOD_WARP',
                         depress=camera_op.running == cam.name)
    op.camera = cam.name
    from ..image_editor import lasso_ops
    op = layout.operator("multicamproject.lasso_camera", text="",
                         depress=lasso_ops.running_camera() == cam.name,
                         **_icon("file:lasso"))
    op.camera = cam.name


def _draw_bake_row(context, layout, obj):
    """Under the slots, in one box: Processing | Final (as in 06) and 06's bake row
    ([Auto Resolution v] [Bake ...] [mixture] [gear]) - bake right after picking cameras.
    Without the baking module: Bake Camera Mixture alone."""
    try:
        from ..baking import ui as bake_ui
    except ImportError:
        if paint_tex.mode(obj) != 'TEXTURE':
            layout.operator("multicamproject.bake_view_mix", text="Bake Camera Mixture",
                            icon='RENDER_STILL')
        return
    bake_ui.draw_bake_box(context, layout, obj, route_rows=True, switches=True)


def _inpaint_ready(obj):
    from ... import module_manager
    if not module_manager.is_loaded("image_editor"):
        return False
    from ..image_editor import sources
    return sources.draw_ready(obj)


def _draw_inpaint(layout, kind, owner):
    from ..image_editor import sources
    sources.draw_button(layout, kind, owner)


def _icon(icon):
    """Keyword for layout.operator: a UI icon name, "file:<name>" for one of the add-on's
    icons, or "tool:<handle>" for a toolbar icon."""
    if icon.startswith("file:"):
        from ... import addon_icons
        return addon_icons.kw(icon[5:])
    if icon.startswith("tool:"):
        value = ToolSelectPanelHelper._icon_value_from_icon_handle(icon[5:])
        if value:
            return {"icon_value": value}
        return {"icon": 'QUESTION'}
    return {"icon": icon}


TOOL_SCALE = 1.4     # Paint / Flood / Erase buttons and the shift fields next to them
TOOL_WIDTH = 1.0     # units per tool button: narrow, the X / Y shift fields need the room
THUMB_UNITS = 1.25 * (1 + TOOL_SCALE)   # the selected cameras' photo: the box's two lines
POPUP_UNITS = 12.0   # the photo once clicked (its popup), before jumping to the camera


class MULTICAMPROJECT_PT_CameraProject(bpy.types.Panel):
    """04 Projection Painting: go through the cameras and paint CMX1_ / CMX2_ (or VCMix /
    VCMix2) - which camera shows where, and (alpha) projection or BAo_. Optional: 05 Bake
    Albedo does not wait for it"""
    bl_label = "04. Projection Painting"
    bl_idname = "MULTICAMPROJECT_PT_camera_project"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MultiCamProject"
    bl_parent_id = "MULTICAMPROJECT_PT_main"
    bl_order = 3

    @classmethod
    def poll(cls, context):
        from ...panels import object_ready
        obj = context.active_object
        return object_ready(context) and obj.type == 'MESH' and core.data(obj).is_setup

    def draw_header(self, context):
        self.layout.label(icon='BRUSH_DATA')

    def draw(self, context):
        layout, _open = gate.step_box(self.layout, context, 4)
        obj = context.active_object
        d = core.data(obj)
        from ... import module_manager
        if module_manager.is_loaded("export"):     # Texture Tiles: the UV Check, always
            from ..export import uv_check_ui
            uv_check_ui.draw_status(layout, obj)

        mod = core.get_modifier(obj)
        if mod is None or mod.node_group is None:
            layout.alert = True
            layout.label(text="Projection modifier missing", icon='ERROR')
            layout.alert = False
            layout.operator("multicamproject.setup", text="Rebuild Setup", icon='FILE_REFRESH')
            return

        self._draw_foreign(layout, obj)
        self._draw_mode(layout, obj)
        # straight in the panel: Folder, Clip + Mode, blend row, then the camera sections
        self._draw_box(context, layout, obj, d, mod)

    @staticmethod
    def _draw_foreign(layout, obj):
        """Modifiers above the projection (a timelapse playback): the cameras project onto
        what they make at this frame, not the mesh - one click moves them below."""
        mods = core.foreign_above(obj)
        if not mods:
            return
        row = layout.row(align=True)
        row.alert = True
        names = ", ".join(m.name for m in mods)
        row.label(text=f"{names} above the projection - paint follows the frame", icon='ERROR')
        row.operator("multicamproject.move_below_projection", text="Move Below",
                     icon='TRIA_DOWN_BAR')

    @staticmethod
    def _draw_mode(layout, obj):
        """What the Processing material blends (the VCMix layers decide where)."""
        ba, _bn = core.baked_images(obj)
        row = layout.row(align=True)
        row.active = False
        route = getattr(getattr(obj, "multicamproject_bake", None), "route", 'MIXED')
        if route == 'ORIGINAL':
            row.label(text="BAo_ only: the projection is off (Bake Route From Original)",
                      icon='NODE_MATERIAL')
        elif route == 'PROJECTION':
            row.label(text="Projection only (Bake Route From Projection)", icon='NODE_MATERIAL')
        elif ba is not None:
            row.label(text="Mix: projection over BAo_ (by the mask, Bake Route Mixed)", icon='NODE_MATERIAL')
        else:
            row.label(text="Projection only (grey where erased)", icon='NODE_MATERIAL')

    LABEL_UNITS = 2.6      # width of the Folder / Clip / Blend label column
    MODE_SPLIT = 0.66      # Clip | Mode and Blend | Occlusion share this split

    @classmethod
    def _labeled(cls, context, layout, label):
        """A row with its label in a narrow fixed column: every field starts right after it,
        at the same x. The split comes from the region's pixel width (ui_units_x on a label
        gets stretched when the row holds a file path field)."""
        unit = 20 * context.preferences.system.ui_scale
        avail = max(1.0, context.region.width - 3.6 * unit)     # panel margins + indent
        split = layout.split(factor=min(0.4, cls.LABEL_UNITS * unit / avail), align=True)
        split.label(text=label)
        return split.row(align=True)

    def _draw_box(self, context, box, obj, d, mod):
        # indented to the Selected / Other Cameras arrows below
        outer = box.row()
        outer.separator(factor=1.6)
        col = outer.column()

        row = self._labeled(context, col, "Folder")
        row.prop(d, "image_folder", text="")
        row.operator("multicamproject.reload_all", text="", icon='FILE_REFRESH')
        # clipping of every camera + where the paint goes (Vertex Sharp / Smooth, Texture
        # Mask): picking another converts the paint as it shows
        row = self._labeled(context, col, "Clip")
        split = row.split(factor=self.MODE_SPLIT, align=True)
        clip = split.row(align=True)
        clip.prop(d, "clip_start")
        clip.prop(d, "clip_end")
        pick = next(i for i in paint_tex.CHOICES if i[0] == paint_tex.choice(obj))
        split.operator_menu_enum("multicamproject.paint_mode_set", "mode", text=pick[1],
                                 icon=pick[3])

        # blend controls - vertex paint only (Texture Mask: CMX1_ / CMX2_ replace them)
        if paint_tex.mode(obj) != 'TEXTURE':
            row = self._labeled(context, col, "Blend")
            split = row.split(factor=self.MODE_SPLIT, align=True)     # Occlusion under Mode
            blend = split.row(align=True)
            blend.prop(core.input_socket(mod, "Previous Bake"), "value", text="Previous Bake")
            split.prop(d, "project_through", text="Project through", toggle=True,
                       icon='XRAY')
        why = paint_tex.problem(obj, context.scene) if paint_tex.mode(obj) == 'TEXTURE' else ""
        if why:
            col.label(text=why + " - painting the vertices (VCMix) meanwhile", icon='INFO')

        box.separator(type='LINE')
        if not d.cameras:
            box.label(text="No camera sees this object - Reload All", icon='INFO')
            return

        debug = context.scene.multicamproject_props.debug_mode
        solo_cam = highlight_camera(context)    # Freestyle: the camera of the last tool
        flood = flood_ready(context, obj)
        top, rest = core.display_order(obj)
        # always drawn: its header holds the slot count
        header, body = box.panel("multicamproject_selected_cams", default_closed=False)
        title = header.row()
        title.alignment = 'LEFT'        # the modes right after the label, no gap
        title.label(text=f"Selected Cameras ({len(top)})", icon='VIEW_CAMERA')
        # how the tools move the view: Focus / Lock / Freestyle - a group of its own
        modes = title.row(align=True)
        current = view_mode(context)
        for mode in ('FOCUS', 'LOCK', 'FREE'):
            modes.operator("multicamproject.view_mode_set", text="", icon=VIEW_MODE_ICONS[mode],
                           depress=current == mode).mode = mode
        # Resort (score all cameras, pick the best), slot count dropdown, Refresh (check the
        # material's Cam textures against the slots) at the end, like Other Cameras
        sub = header.row(align=True)
        sub.alignment = 'RIGHT'
        # Isolate (solo shows only this object) · Airbrush (camera Paint / Erase)
        props = context.scene.multicamproject_props
        sub.prop(props, "solo_isolate", text="", toggle=True,
                 icon='SOLO_ON' if props.solo_isolate else 'SOLO_OFF')
        sub.prop(props, "airbrush", text="", toggle=True, icon='OUTLINER_DATA_META')
        # Clear All Projection: every camera's paint off the whole object (BAo_ shows)
        sub.operator("multicamproject.mask_fill", text="", icon='X').value = 0.0
        # yellow: keep the cameras as picked - Resort no longer red
        sub.operator("multicamproject.confirm_cameras", text="", icon='CHECKMARK',
                     depress=d.resorted)
        resort = sub.row(align=True)
        resort.alert = not d.resorted       # red until the cameras were resorted once
        resort.operator("multicamproject.auto_pick", text="", icon='SORTSIZE')
        cnt = sub.row(align=True)
        cnt.ui_units_x = 3.2
        cnt.prop(d, "slot_count", text="")
        sub.operator("multicamproject.check_slots", text="", icon='FILE_REFRESH')
        if body:
            self._draw_source_block(context, body, obj, debug)
            for item in top:
                self._draw_block(context, body, obj, item, debug, solo_cam, shift=True, flood=flood)
            _draw_bake_row(context, body, obj)
        # always drawn, also when every camera is in a slot: its header holds the coverage
        # filter, Restore Removed and Measure
        header, body = box.panel("multicamproject_all_cams", default_closed=False)
        slots = core.get_slots(d)
        total = sum(1 for it in d.cameras if it.camera and it.camera not in slots)
        removed = f" - {len(d.removed)} removed" if len(d.removed) else ""
        # the cameras not in a slot; "shown/total" only while the coverage filter hides some
        count = str(total) if len(rest) == total else f"{len(rest)}/{total}"
        header.label(text=f"Other Cameras ({count}{removed})", icon='VIEW_CAMERA_UNSELECTED')
        # camera collection eye, coverage filter (how much of the object a camera must see),
        # restore removed
        flt = header.row(align=True)
        from ... import steps       # every camera's collections per redraw: memoized
        hidden = steps.memo(("cameras_hidden", obj.name), lambda: cameras_hidden(context, obj))
        flt.operator("multicamproject.toggle_camera_folder", text="", depress=not hidden,
                     icon='HIDE_ON' if hidden else 'HIDE_OFF')
        drop = flt.row(align=True)
        drop.ui_units_x = 3.2
        drop.prop(d, "coverage_filter", text="")
        flt.operator("multicamproject.restore_cameras", text="", icon='LOOP_BACK')
        if body and len(d.cameras) and not core.measured(d):
            r = body.row()      # every camera shown until then: the filter needs the measure
            r.active = False
            r.label(text="Coverage not measured - Resort scores the cameras and picks",
                    icon='INFO')
        if body and not total:
            body.label(text="No other camera - every camera seeing the object is in a slot",
                       icon='INFO')
        elif body:
            # a list widget: it scrolls itself to its active row = the soloed camera;
            # up / down / resort next to it, the search under it (as in EXPORT)
            row = body.row()
            lst = row.column(align=True)
            if rest or d.cam_search:        # kept while searching: the search is in its bar
                lst.template_list("MULTICAMPROJECT_UL_cameras", "", d, "cameras", d, "cam_index",
                                  rows=12)
            else:
                lst.label(text="No camera passes the coverage filter", icon='INFO')
            side = row.column(align=True)
            side.operator("multicamproject.cam_step", text="", icon='TRIA_UP').step = -1
            side.operator("multicamproject.cam_step", text="", icon='TRIA_DOWN').step = 1
            side.separator()
            side.operator("multicamproject.measure_coverage", text="", icon='SORTSIZE')
            # the solo keys (mouse over this sidebar, a camera soloed)
            hint = body.column(align=True)
            hint.active = False
            hint.label(text="Solo: ↑↓ step · ←→ 5 · 1-6 slot · X remove · Num . find")
            hint.label(text="Solo view: Ctrl+Alt+L liquify · Ctrl+Alt+K lasso")

    @staticmethod
    def _metrics(context, debug, n, margin=2.8, extra=0):
        """Split factors for a camera block. Blender scales ui_units_x down in narrow
        panels, so fixed widths are made with splits from the region's pixel width:
        name and slot buttons keep their size, the image field absorbs the rest."""
        unit = 20 * context.preferences.system.ui_scale
        avail = max(1.0, context.region.width - margin * unit)   # boxes, panel, list frame
        per = 1.4 if n == 3 else 1.15                             # width of one slot button
        slots_f = min(0.6, (n + 1 + extra) * per * unit / avail)  # 1..n + global (+ remove)
        left_w = max(1.0, avail * (1.0 - slots_f) - unit)       # minus eye button
        name_f = min(0.6, (5.5 if debug else 4.5) * unit / left_w)
        image_x = (unit + name_f * left_w) / avail               # where the image field starts
        return slots_f, name_f, image_x

    def _draw_source_block(self, context, layout, obj, debug):
        """Above the cameras, laid out as a camera row: "Baked Source" (greyed) where a
        camera's name is, BAo_'s Inpaint + its file (original / _inpaint, the switch) where a
        camera's photo is, 03's Bake from Scan BAo_ over the slot buttons - BAo_ shows where
        the mask leaves the projection out."""
        try:
            from ..baking import common as bake_common
        except ImportError:
            return
        col = layout.box().column()
        col.scale_y = 1.25
        slots_f, name_f = self._metrics(context, debug, core.slot_count(core.data(obj)))[:2]
        split = col.row().split(factor=1.0 - slots_f, align=True)
        left, right = split.row(align=True), split.row(align=True)
        left.label(text="", icon='IMAGE_RGB')               # where a camera's eye is
        nsplit = left.split(factor=name_f, align=True)
        name = nsplit.row(align=True)
        name.active = False
        name.label(text="Baked Source")
        mid = nsplit.row(align=True)
        d = bake_common.data(obj)
        if d.ba_image is not None and _inpaint_ready(obj):
            _draw_inpaint(mid, 'BAO', obj)
        if d.ba_image is not None:
            mid.prop(d, "ba_show", text="")
        else:
            sub = mid.row(align=True)
            sub.active = False
            sub.label(text="(no BAo_ yet)")
        n = bake_common.resolution(obj, context.scene)
        size = f"{n // 1024}K" if n % 1024 == 0 else f"{n}"
        right.operator("multicamproject.bake_from_source", text=f"03. BAo_ {size}",
                       icon='RENDER_STILL')

    def _draw_block(self, context, layout, obj, item, debug, solo_cam, shift, flood):
        """One camera = one box. While a camera is soloed every other box is dimmed, so
        the soloed one stands out (Blender can only tint a whole block red). With its shift
        line: [the photo, two lines tall] [eye name / tools] [photo field  slots / X Y]."""
        col = layout.box().column()
        col.scale_y = 1.25
        solo = item.camera == solo_cam
        col.active = solo_cam is None or solo
        m = self._metrics(context, debug, core.slot_count(core.data(obj)))
        inpaint = _inpaint_ready(obj)
        it = core.shift_holder(obj, item.camera) if shift else None
        if it is None:
            self._draw_row(col, obj, item, debug, m, solo, inpaint=inpaint)
            return
        cam = item.camera
        # fixed widths from the region's pixels (as _metrics): the photo, the names column and
        # the slot buttons keep their size - the photo field and X / Y take the rest
        unit = 20 * context.preferences.system.ui_scale
        avail = max(1.0, context.region.width - 2.8 * unit)
        thumb_w = THUMB_UNITS * unit
        left_w = (5.5 if debug else 4.0) * unit     # the name / the tools, no room around
        rest_w = max(1.0, avail - thumb_w)
        # the photo first, a square as tall as the box's two lines (its height is scaled by
        # col.scale_y, its width is the column's): thumbs makes it a centred square crop
        outer = col.split(factor=min(0.4, thumb_w / avail), align=True)
        pic = outer.column(align=True)
        cd = getattr(cam, "multicamproject_camera", None)
        if cd is not None:      # a click: the photo bigger, a click on it looks through it
            pic.template_icon_view(cd, "photo_jump", show_labels=False,
                                   scale=THUMB_UNITS / col.scale_y, scale_popup=POPUP_UNITS)
        else:
            pic.template_icon(icon_value=thumbs.icon(core.cam_image(cam))
                              or bpy.types.UILayout.icon('IMAGE_DATA'),
                              scale=THUMB_UNITS / col.scale_y)
        rest = outer.split(factor=min(0.5, left_w / rest_w), align=True)
        names = rest.column(align=True)
        fields = rest.column(align=True)

        self._draw_eye_name(names.row(align=True), cam, item, debug, solo)
        self._draw_tools(names.row(align=True), obj, cam, flood)
        split = fields.row().split(
            factor=max(0.1, 1.0 - m[0] * avail / max(1.0, rest_w - left_w)), align=True)
        self._draw_photo(split.row(align=True), cam, solo, inpaint, thumb=False)
        self._draw_slots(split.row(align=True), obj, cam, False)
        self._draw_xy(fields.row(align=True), it, cam)

    @classmethod
    def _draw_row(cls, col, obj, item, debug, m, solo, removable=False, inpaint=False):
        """One line: [photo] [eye] [name] [photo field] [slots] - Other Cameras' list rows."""
        slots_f, name_f = m[:2]
        cam = item.camera
        split = col.row().split(factor=1.0 - slots_f, align=True)
        left, right = split.row(align=True), split.row(align=True)
        left.label(text="", **thumbs.kw(core.cam_image(cam)))
        cls._draw_eye_name(left.row(align=True), cam, None, debug, solo)
        nsplit = left.split(factor=name_f, align=True)
        nsplit.label(text=f"{cam.name} {item.score:.2f} {item.coverage:.0%}" if debug else cam.name)
        cls._draw_photo(nsplit.row(align=True), cam, solo, inpaint, thumb=False)
        cls._draw_slots(right, obj, cam, removable)

    @staticmethod
    def _draw_eye_name(row, cam, item, debug, solo):
        """The solo eye - and the camera's name, unless item is None (the caller places it)."""
        eye = row.row(align=True)
        eye.active = True       # never dimmed: clicking another eye switches the solo camera
        op = eye.operator("multicamproject.solo_camera", text="", depress=solo,
                          icon='HIDE_OFF' if solo else 'HIDE_ON')
        op.camera = cam.name
        if item is not None:
            row.label(text=f"{cam.name} {item.score:.2f} {item.coverage:.0%}" if debug
                      else cam.name)

    @staticmethod
    def _draw_photo(mid, cam, solo, inpaint, thumb=True):
        """[Overlays] [Liquify / Lasso] [Inpaint] [photo field] [Load]."""
        space = bpy.context.space_data
        if solo and space is not None and space.type == 'VIEW_3D':
            # the header's Overlays = the camera photo; kept as set across camera switches and brushes
            mid.prop(space.overlay, "show_overlays", text="", icon='OVERLAY')
        if solo:        # Liquify / Lasso work in the solo view: only the soloed camera has them
            _draw_liquify(mid, cam)
        if inpaint and core.image_ok(core.cam_image(cam)):
            _draw_inpaint(mid, 'BG', cam)       # 06: inpaint this photo (all its objects)

        # image field takes all remaining width
        bg = core.bg_entry(cam)
        if bg:
            mid.prop(bg, "image", text="", **(thumbs.kw(bg.image) if thumb else {}))
        else:
            mid.label(text="(no background)")

        sub = mid.row(align=True)
        sub.alert = not core.image_ok(core.cam_image(cam))
        op = sub.operator("multicamproject.load_cam_image", text="", icon='FILE_FOLDER')
        op.camera = cam.name

    @staticmethod
    def _draw_slots(right, obj, cam, removable):
        """[1] .. [n] [global] (+ [remove])."""
        count = core.slot_count(core.data(obj))
        # equal columns: the global toggle gets the same width as a slot button
        slots = right.grid_flow(row_major=True, columns=count + 1 + removable, even_columns=True,
                                align=True)
        current = core.slot_of(obj, cam)
        for n in range(1, count + 1):
            op = slots.operator("multicamproject.assign_slot", text=str(n), depress=current == n)
            op.camera = cam.name
            op.slot = n
        glob = core.is_global(cam)
        op = slots.operator("multicamproject.toggle_global", text="",
                            icon='WORLD' if glob else 'OBJECT_DATA', depress=glob)
        op.camera = cam.name
        if removable:
            op = slots.operator("multicamproject.remove_camera", text="", icon='X')
            op.camera = cam.name

    @staticmethod
    def _draw_tools(tools, obj, cam, flood):
        """Vertex paint VCMix with this camera's color: narrow icon buttons (their icons are
        the add-on's own, centred), then Clear this camera's paint."""
        tools.scale_y = TOOL_SCALE
        tools.scale_x = TOOL_WIDTH
        using = paint_session.current(obj)     # (camera, tool) the viewport paints with
        for mode, _name, icon in CAM_BRUSHES:
            sub = tools.row(align=True)
            sub.enabled = mode != 'FLOOD' or flood
            op = sub.operator("multicamproject.cam_paint", text="", depress=using == (cam.name, mode),
                              **_icon(icon))
            op.camera, op.mode = cam.name, mode
        # next to Erase: this camera's paint off the whole object (Clear All is in the header)
        tools.operator("multicamproject.clear_camera", text="", icon='X').camera = cam.name

    @staticmethod
    def _draw_xy(row, it, cam):
        """The X / Y shift (a global camera's is shared by every object), then Load Shift."""
        row.scale_y = TOOL_SCALE                 # same height: bottoms line up with the buttons
        row.prop(it, "shift", index=0, text="X", slider=True)
        row.prop(it, "shift", index=1, text="Y", slider=True)
        op = row.operator("multicamproject.load_shift", text="", icon='PASTEDOWN')
        op.camera = cam.name
        # the camera's own lens shift (Metashape's principal point), not the X / Y nudge above
        sx, sy = core.lens_shift(cam)
        if abs(sx) > 5e-4 or abs(sy) > 5e-4:
            lens = row.row(align=True)
            lens.alert = max(abs(sx), abs(sy)) > core.LENS_SHIFT_BIG
            lens.active = lens.alert
            lens.label(text=f"Lens {sx:+.2f} {sy:+.2f}")


_filter_opened = set()      # list ids whose filter bar was opened once this session


class MULTICAMPROJECT_UL_cameras(bpy.types.UIList):
    """Other Cameras: the cameras not in a slot that pass the coverage filter and the search,
    most coverage first. Its active row is the soloed camera; clicking a name solos that camera."""

    def draw_filter(self, context, layout):
        """The list's own filter bar (as in EXPORT), holding the camera search - stored on
        the object, so the up / down buttons and arrow keys step through what it shows."""
        obj = context.active_object
        if obj is not None:
            layout.row().prop(core.data(obj), "cam_search", text="", icon='VIEWZOOM')

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        if item.camera is None:
            return
        panel = MULTICAMPROJECT_PT_CameraProject
        debug = context.scene.multicamproject_props.debug_mode
        solo = is_solo(context, item.camera)
        col = layout.column()
        col.active = solo or not is_solo(context, context.scene.camera)
        panel._draw_row(col, context.active_object, item, debug,
                        panel._metrics(context, debug, core.slot_count(data), margin=6.0, extra=1),
                        solo, removable=True)   # margin: + list frame, scrollbar, side buttons

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        slots = core.get_slots(data)
        if self.list_id not in _filter_opened:      # the search bar starts open
            _filter_opened.add(self.list_id)
            self.use_filter_show = True
        pattern = self.filter_name.lower()
        search = data.cam_search.lower()
        ok = core.coverage_test(data)       # once per list, not per camera
        flags = []
        for it in items:
            cam = it.camera
            name = cam.name.lower() if cam else ""
            flags.append(self.bitflag_filter_item
                         if cam and cam not in slots and ok(it) and search in name
                         and pattern in name else 0)
        # most coverage first, by name before a measure (the order the arrow keys step through)
        order = bpy.types.UI_UL_list.sort_items_helper(
            [(i, core.sort_key(it)) for i, it in enumerate(items)], lambda e: e[1])
        return flags, order


_classes = (MULTICAMPROJECT_PT_CameraProject, MULTICAMPROJECT_UL_cameras)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
    from ... import addon_icons
    addon_icons.free()
