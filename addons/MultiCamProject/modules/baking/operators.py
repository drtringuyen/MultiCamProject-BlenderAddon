import os

import bpy
from bpy.props import BoolProperty, EnumProperty

from . import common, engine, gn_final, handmade, jobs, normal, route

SCOPES = (('SELECTED', "Selected", "The selected meshes"),
          ('EXPORT', "EXPORT", "Every mesh in the EXPORT collection"))


def scope_objects(context, scope, bake=True):
    """The meshes of `scope`; to bake (`bake`) never handmade ones - baked by hand."""
    objs = (common.export_objects(context.scene) if scope == 'EXPORT'
            else common.selected_meshes(context))
    return [o for o in objs if not (bake and handmade.is_handmade(o))]


def _object_mode(context):
    return context.mode == 'OBJECT' and not jobs.busy()


def _object_or_edit(context):
    """Object Mode, or Edit Mode (the operator leaves it itself: after a UV edit the
    Rebake must not be a greyed-out button)."""
    return context.mode in {'OBJECT', 'EDIT_MESH'} and not jobs.busy()


def _to_object_mode(context):
    if context.mode != 'OBJECT' and context.active_object is not None:
        bpy.ops.object.mode_set(mode='OBJECT')


ANY_MODE = {'OBJECT', 'EDIT_MESH', 'SCULPT', 'PAINT_VERTEX', 'PAINT_TEXTURE', 'PAINT_WEIGHT'}


def _any_mode(context):
    """The Bake button: also from Sculpt / Paint / Edit Mode (it bakes in Object Mode and
    goes back to the mode afterwards)."""
    return context.mode in ANY_MODE and not jobs.busy()


def _leave_mode(context):
    """Object Mode for the bake; the mode it was in comes back when the job ends."""
    obj = context.active_object
    jobs.return_mode = ((obj.name, obj.mode) if obj is not None and context.mode != 'OBJECT'
                        else None)
    _to_object_mode(context)


def _split_handmade(context):
    """(handmade meshes in a UV edit, the meshes 06 bakes). A handmade mesh without
    uv_old has nothing to bake (its textures are on uv_normal already): left out."""
    objs = common.selected_meshes(context)
    obj = context.active_object
    if obj is not None and obj.type == 'MESH' and obj not in objs:
        objs.append(obj)
    hand = [o for o in objs if handmade.is_handmade(o) and handmade.has_uv_old(o)]
    return hand, [o for o in objs if not handmade.is_handmade(o)]


def bake_objects(context, objs, albedo=True, nor_source=None, log=None):
    """bake_objects_steps, blocking."""
    return jobs.run_sync(bake_objects_steps(context, objs, albedo, nor_source, log))


def bake_objects_steps(context, objs, albedo=True, nor_source=None, log=None, only_stale=False):
    """Albedo and/or normal bake for `objs`, one object after the other (each one an item of
    the job's progress list; a stop request ends the run between objects). An object with a
    Bake Source but no current BA_ bakes from its source first; a normal map at another size
    than the albedo remakes the albedo at that size too. A texture on Load (TexOverride) is
    pointed at its file in 02.Overrides instead. `only_stale` (Finalize): a Bake texture
    that is there and current is kept. A generator (jobs); returns
    (done, [(object name, error)])."""
    done, failed = [], []
    try:
        for obj in objs:
            if jobs.stop_requested():
                jobs.skip_rest()
                break
            name = obj.name
            jobs.item_start(name)
            try:
                if handmade.is_handmade(obj):
                    raise RuntimeError("handmade - baked by hand, not by the add-on")
                # every bake passes here: a Locked Finish is never baked, whichever button
                # asked (the rebakes meant for it - Unlock & Rebake, Bake Final - unlock first)
                if common.data(obj).locked:
                    raise RuntimeError("Locked Finish - unlock it in 08 first")
                # an excluded / hidden collection bakes nothing: shown for the bake
                with common.shown(context, [obj]):
                    yield from _bake_one(context, obj, albedo, nor_source,
                                         common.resolution(obj, context.scene), log, only_stale)
                done.append(obj)
                jobs.item_end(name)
            except Exception as e:      # one object failing must not stop the others
                failed.append((name, str(e)))
                jobs.item_end(name, str(e))
    finally:
        if done:
            from . import owned
            owned.record_used(context.scene)    # the new ALB_/NOR_ are this file's own
    return done, failed


def _bake_one(context, obj, albedo, nor_source, res, log, only_stale=False):
    """bake_objects' work for one object (a generator)."""
    from ... import steps
    from ..tex_override import core as tex
    d = common.data(obj)
    tex.loads(context.scene, obj, 'NOR')      # a Load whose file is gone: back to Bake
    alb_load = tex.loads(context.scene, obj, 'ALB')
    # one resolution: a normal map alone at a new size remakes the albedo too (a loaded
    # ALB_ keeps its own size)
    with_albedo = albedo or (nor_source is not None and not alb_load
                             and d.alb_size not in (0, res))
    with_normal = nor_source is not None
    from . import tiles_bake
    tiled = tiles_bake.is_on(obj)
    if only_stale and with_albedo and not alb_load and steps.alb_fresh(obj) and             (not tiled or all(tiles_bake.kind_state(obj, k, context.scene, 'ALB') == 'ok'
                              for k, (_n, f, _s) in enumerate(tiles_bake.state(obj, context.scene))
                              if f)):
        with_albedo = False             # Finalize: a current ALB_ is kept (every tile's too)
    if with_albedo and alb_load:
        yield jobs.Step("Albedo", 0.1)
        yield from engine.bake_albedo_steps(context, obj)
        with_albedo = False
    if with_albedo:
        if not common.has_uv_normal(obj):
            raise RuntimeError(f"no {common.UV_NORMAL}")
        why = common.uv_collapsed_text(obj)
        if why:
            raise RuntimeError(why)
        if route.uses_projection(obj) and route.has_projection(obj):
            from ..camera_project import core as cp
            if not cp.keep_mode(obj):
                # a blank Mode projects nothing - Cycles would only say "no UV map"
                raise RuntimeError("projection Mode is blank - pick Sharp / Smooth / Combined "
                                   "in 04 Projection Painting, then bake again")
        if (tiles_bake.needs_processing_ba(obj) if tiled
                else engine.needs_source_bake(obj)) and log:
            log(f"{obj.name}: baked from {common.data(obj).bake_source.name} first")
        yield jobs.Step("Albedo", 0.1)
        yield from engine.bake_albedo_steps(context, obj)
    if with_normal and only_stale and d.nor_mode != 'LOAD':
        from . import cache
        cache.clear()                   # the ALB_ above may be new (its file date)
        steps.forget()
        if steps.nor_fresh(obj) and (not tiled or tiles_bake.all_fresh(obj, context.scene)):
            with_normal = False         # Finalize: a NOR_ current with its ALB_ is kept
    if with_normal:
        why = normal.problem(obj, context.scene, nor_source)
        if why:
            raise RuntimeError(why)
        yield jobs.Step("Normal", 0.6 if with_albedo else 0.0)
        yield from normal.generate_steps(context, obj, nor_source)


def _finisher(what, n):
    """jobs.start's finish for a (done, failed) result."""
    def finish(result, error):
        if result is None:
            return []
        done, failed = result
        lines = [('ERROR', f"{name}: {err}") for name, err in failed]
        if len(done) + len(failed) < n:
            lines.append(('WARNING', f"Stopped after {len(done) + len(failed)} of {n}"))
        if done:
            lines.append(('INFO', f"{what}: {', '.join(o.name for o in done)}"))
        return lines
    return finish


def _start_bake(op, context, title, objs, albedo, nor_source, what):
    """bake_objects as a job (the progress in the status bar and the panel)."""
    names = [o.name for o in objs]
    log = []
    finish = _finisher(what, len(objs))
    return jobs.start(op, context, title, names,
                      bake_objects_steps(context, objs, albedo, nor_source,
                                         log=lambda t: log.append(t)),
                      lambda r, e: [('INFO', t) for t in log] + finish(r, e))


def _originals_loaded(obj):
    """An offloaded Bake Source (linking/originals.py) is loaded for the bake."""
    from ... import module_manager
    if not module_manager.is_loaded("linking"):
        return []
    from ..linking import originals
    return originals.ensure_loaded(obj)


def _originals_offload(objs, scene):
    if objs:
        from ..linking import originals
        originals.offload_quiet(objs, scene)


def _source_steps(context, objs):
    done, failed = [], []
    for obj in objs:
        if jobs.stop_requested():
            jobs.skip_rest()
            break
        jobs.item_start(obj.name)
        try:
            loaded = _originals_loaded(obj)     # raises when the scan's file is not found
            yield from engine.bake_from_source_steps(context, obj, normal=False)    # BAo_ only
            done.append(obj)
            jobs.item_end(obj.name)
            _originals_offload(loaded, context.scene)   # back into their files
        except Exception as e:
            failed.append((obj.name, str(e)))
            jobs.item_end(obj.name, str(e))
    return done, failed


def source_poll_problem(obj):
    """Why 04 Bake from Source is off for `obj` ('' = it can run)."""
    if common.data(obj).locked:
        return "Locked Finish: unlock it in 08 first"
    why = engine.source_problem(obj)
    if why:
        return why
    from ... import steps
    if steps.sent_out(obj):
        return "In a work window: bake BAo_ there (or X ends the link)"
    return ""


def source_uv_warning(obj):
    """uv_normal outside 0-1 / overlapping: a warning only - Bake from Source still runs."""
    try:
        from ..export import checks
    except ImportError:
        return ""
    outside, overlap = checks.uv_stats(obj)
    if outside > 0.001:
        return f"{common.UV_NORMAL}: {outside:.1%} outside 0-1 - fix the unwrap"
    if overlap > 0.01:
        return f"{common.UV_NORMAL}: {overlap:.1%} overlapping - fix the unwrap"
    return ""


class MULTICAMPROJECT_OT_FitCage(bpy.types.Operator):
    """Fit Cage: each selected low poly's own Cage to what reaches 99% of it, measured at its
    last Bake from Source. Then bake from source again"""
    bl_idname = "multicamproject.fit_cage"
    bl_label = "Fit Cage"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and common.data(obj).ba_fit_cage > 0

    def execute(self, context):
        objs = [o for o in common.selected_meshes(context) if common.data(o).ba_fit_cage > 0]
        if context.active_object not in objs:
            objs.append(context.active_object)
        for o in objs:      # the others only grow: a smaller Cage would outdate them for nothing
            d = common.data(o)
            if o == context.active_object or d.ba_fit_cage > d.cage:
                d.cage = d.ba_fit_cage
        d = common.data(context.active_object)
        self.report({'INFO'}, f"Cage {d.cage:.3f} m - bake from source again")
        return {'FINISHED'}


class MULTICAMPROJECT_OT_BakeFromSource(bpy.types.Operator):
    """Bake BAo_ (03): the Bake Source's colors into BAo_ on uv_normal at the object's
    resolution (Selected to Active, Cage) - 2D Only Project: its own scan textures. A file in
    the bake folder, under the projection - not the final texture (05 Bake Albedo makes it).
    BNo_ (the scan's surface) is made in 07 Generate Normal"""
    bl_idname = "multicamproject.bake_from_source"
    bl_label = "Bake from Source"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not _any_mode(context):          # also Sculpt / Paint: bakes in Object Mode, back after
            return False
        objs = common.selected_meshes(context)
        if not objs:
            cls.poll_message_set("Select the low poly")
            return False
        for o in objs:
            why = source_poll_problem(o)
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        return True

    def execute(self, context):
        _leave_mode(context)
        objs = common.selected_meshes(context)
        return jobs.start(self, context, "Bake from Source", [o.name for o in objs],
                          _source_steps(context, objs),
                          _finisher("Baked from source", len(objs)))


class MULTICAMPROJECT_OT_BakeSetFinal(bpy.types.Operator):
    """Switch between the projection setup and the baked result (GN-Final)"""
    bl_idname = "multicamproject.bake_set_final"
    bl_label = "Processing / Baked"
    bl_options = {'REGISTER', 'UNDO'}

    state: BoolProperty(name="Baked", default=True)
    scope: EnumProperty(items=SCOPES, default='SELECTED')

    @classmethod
    def description(cls, context, props):
        who = "every mesh in EXPORT" if props.scope == 'EXPORT' else "the selected meshes"
        if props.state:
            return (f"Baked for {who}: the baked MAT_, Color and uv_normal only - the projection "
                    "is switched off")
        return f"Processing for {who}: the camera projection setup, editable again"

    @classmethod
    def poll(cls, context):
        return _object_mode(context)

    def execute(self, context):
        objs = scope_objects(context, self.scope)
        if not objs:
            self.report({'WARNING'}, "No meshes")
            return {'CANCELLED'}
        for obj in objs:
            gn_final.set_final(obj, context.scene, self.state)
        return {'FINISHED'}


def _alb_problem(obj, scene):
    """Why ALB_ can't be made: the route - none when it is loaded (TexOverride; a Load
    whose file is gone bakes)."""
    from ..tex_override import core as tex
    if tex.is_load(obj, 'ALB') and tex.available(scene, obj, 'ALB'):
        return ""
    return route.problem(obj)


class MULTICAMPROJECT_OT_BakeAlbedo(bpy.types.Operator):
    """Bake the Processing material (BAo_ + projection, by the Bake Route) into ALB_<name> on uv_normal and
    build MAT_. Each object then switches to Baked"""
    bl_idname = "multicamproject.bake_albedo"
    bl_label = "Bake Albedo"
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(items=SCOPES, default='SELECTED')
    with_normal: BoolProperty(name="With Normal", default=False,
                              description="Make NOR_ right after, with the Normal Source")

    @classmethod
    def poll(cls, context):
        if not _any_mode(context):        # also from Texture Paint / Sculpt / Edit
            return False
        objs = common.selected_meshes(context)
        if not objs:
            cls.poll_message_set("Select meshes")
            return False
        if not all(common.has_uv_normal(o) for o in objs):
            cls.poll_message_set(f"Every selected mesh needs a '{common.UV_NORMAL}' UV map")
            return False
        for o in objs:
            why = ("Locked Finish: unlock it in 08 first" if common.data(o).locked
                   else _alb_problem(o, context.scene))
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        return True

    def execute(self, context):
        _leave_mode(context)            # bakes in Object Mode, then back to the mode
        objs = scope_objects(context, self.scope)
        src = common.settings(context.scene).nor_source if self.with_normal else None
        return _start_bake(self, context, "Bake Albedo", objs, True, src, "Baked")


class MULTICAMPROJECT_OT_BakeNormal(bpy.types.Operator):
    """07 Generate Normal: NOR_<name> (16-bit PNG) from the latest ALB_ - its inpaint when
    there is one - by High-pass / AI, or with Bake from Scan the scan's surface where the
    projection mask is 0. An outdated or missing ALB_ is baked first (05). Into MAT_"""
    bl_idname = "multicamproject.bake_normal"
    bl_label = "Generate Normal"
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(items=SCOPES, default='SELECTED')

    @classmethod
    def poll(cls, context):
        if not _any_mode(context):        # also from Texture Paint / Sculpt / Edit
            return False
        objs = common.selected_meshes(context)
        if not objs:
            cls.poll_message_set("Select meshes")
            return False
        src = common.settings(context.scene).nor_source
        from ... import steps
        for o in objs:
            why = normal.problem(o, context.scene, src) or steps.why_locked(o, 7, context.scene)
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        return True

    def execute(self, context):
        from ... import steps
        _leave_mode(context)            # bakes in Object Mode, then back to the mode
        s = common.settings(context.scene)
        objs = scope_objects(context, self.scope)
        # NOR_ always from the latest ALB_: an outdated / missing one is baked first
        stale = [o for o in objs if not steps.alb_fresh(o)]
        fresh = [o for o in objs if o not in stale]
        log = []

        def run():
            done, failed = [], []
            for group, albedo in ((stale, True), (fresh, False)):
                if group:
                    d2, f2 = yield from bake_objects_steps(context, group, albedo, s.nor_source,
                                                           log=lambda t: log.append(t))
                    done, failed = done + d2, failed + f2
            return done, failed
        finish = _finisher("Normal map", len(objs))
        title = "Bake Albedo + Make Normal" if stale else "Make Normal"
        return jobs.start(self, context, title, [o.name for o in stale + fresh], run(),
                          lambda r, e: [('INFO', t) for t in log] + finish(r, e))


class MULTICAMPROJECT_OT_ReloadAlbedo(bpy.types.Operator):
    """Reload ALB_ (and its inpaint) from disk - after editing the file outside Blender.
    Blender keeps the pixels it loaded; 07 Generate Normal also reads the file again itself.
    An ALB_ with unsaved changes in Blender is kept as it is"""
    bl_idname = "multicamproject.reload_albedo"
    bl_label = "Reload ALB_ from Disk"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type == 'MESH' and not jobs.busy()
                and bool(normal.alb_images(obj)))

    def execute(self, context):
        from ... import steps
        from . import cache
        objs = common.selected_meshes(context)
        if context.active_object not in objs:
            objs.append(context.active_object)
        done, kept = [], []
        for o in objs:
            for img in normal.alb_images(o):
                what = normal.reload_from_disk(img)
                if what == "reloaded":
                    done.append(img.name)
                elif what == "unsaved":
                    kept.append(img.name)
        cache.clear()
        steps.forget()
        if kept:
            self.report({'WARNING'}, f"Unsaved changes in Blender, not reloaded: "
                                     f"{', '.join(kept)} (save or revert it first)")
        self.report({'INFO'}, f"Reloaded from disk: {', '.join(done)}" if done
                    else "Nothing loaded yet - the next use reads the file anyway")
        return {'FINISHED'}


class MULTICAMPROJECT_OT_BakeNormalMode(bpy.types.Operator):
    """Lite: normal map from the albedo's high-pass (seconds).
AI: predicted from the albedo by an AI model (minutes at 8K on the CPU)"""
    bl_idname = "multicamproject.bake_normal_mode"
    bl_label = "Normal Mode"
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(items=(('LITE', "Lite", "High-pass from the albedo"),
                              ('AI', "AI", "AI model from the albedo")))

    @classmethod
    def description(cls, context, props):
        if props.mode == 'AI':
            need = normal.ai.missing()
            return ("Normal map predicted from the albedo by the AI model - minutes at 8K on the "
                    "CPU. Compare with Lite using the times below"
                    + (f". Needs {need}: Set up AI first" if need else ""))
        return "Normal map from the albedo's high-pass - seconds"

    @classmethod
    def poll(cls, context):
        return True

    def execute(self, context):
        s = common.settings(context.scene)
        if self.mode == 'AI':
            need = normal.ai.missing()
            if need:
                self.report({'ERROR'}, f"AI needs {need} - click Set up AI")
                return {'CANCELLED'}
            if s.nor_source != 'AI':
                s.nor_lite_source = s.nor_source        # Lite comes back to this method
            s.nor_source = 'AI'
        elif s.nor_source == 'AI':
            lite = {k for k, _l, _d in normal.available_sources()} - {'AI'}
            s.nor_source = s.nor_lite_source if s.nor_lite_source in lite else 'HIGHPASS'
        return {'FINISHED'}


class MULTICAMPROJECT_OT_BakeSetupAI(bpy.types.Operator):
    """Make the AI normal source available: install onnxruntime (download from PyPI, ~15 MB,
    into Blender's user modules folder) and copy an .onnx color-to-normal model (e.g.
    DeepBump's deepbump256.onnx) into Blender's user data folder"""
    bl_idname = "multicamproject.bake_setup_ai"
    bl_label = "Set up AI"
    bl_options = {'REGISTER'}

    @classmethod
    def description(cls, context, props):
        need = normal.ai.missing()
        return (f"AI needs {need}.\n" if need else "") + cls.__doc__

    filepath: bpy.props.StringProperty(name="Model", subtype='FILE_PATH',
                                       description="The .onnx model file (skip when already set up)")
    filter_glob: bpy.props.StringProperty(default="*.onnx", options={'HIDDEN'})

    def invoke(self, context, event):
        if not normal.ai.has_runtime() or not os.path.isfile(normal.ai.model_path()):
            if not os.path.isfile(normal.ai.model_path()):
                context.window_manager.fileselect_add(self)     # pick the model first
                return {'RUNNING_MODAL'}
        return context.window_manager.invoke_confirm(
            self, event, title="Install onnxruntime?",
            message="Downloads onnxruntime (~15 MB) from PyPI into Blender's user modules folder. "
                    "Blender waits until it is done.", confirm_text="Install")

    def execute(self, context):
        ai = normal.ai
        if self.filepath:
            if not self.filepath.lower().endswith(".onnx") or not os.path.isfile(self.filepath):
                self.report({'ERROR'}, "Pick an .onnx model file")
                return {'CANCELLED'}
            self.report({'INFO'}, f"Model copied to {ai.install_model(self.filepath)}")
        if not ai.has_runtime():
            context.window_manager.progress_begin(0, 1)
            try:
                ok, msg = ai.install_runtime()
            finally:
                context.window_manager.progress_end()
            self.report({'INFO'} if ok else {'ERROR'}, msg)
            if not ok:
                return {'CANCELLED'}
        need = ai.missing()
        if need:
            self.report({'WARNING'}, f"Still missing: {need}")
            return {'CANCELLED'}
        common.settings(context.scene).nor_source = 'AI'
        self.report({'INFO'}, "AI normal maps ready")
        return {'FINISHED'}


class MULTICAMPROJECT_OT_Bake(bpy.types.Operator):
    """Bake the selected meshes with the options above: Albedo, Normal or Both, the normal
    map with the chosen method, each at its own texture size (A = the scene's resolution, set in
    front of Export). Each object ends in Final"""
    bl_idname = "multicamproject.bake"
    bl_label = "Bake"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not _any_mode(context):
            return False
        hand, objs = _split_handmade(context)
        if not objs and not hand:
            cls.poll_message_set("Select meshes (a handmade one: Edit UV in 03 first)")
            return False
        for o in hand:
            why = handmade.rebake_problem(o)
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        for o in objs:
            why = ("Locked Finish: unlock it in 08 first" if common.data(o).locked
                   else route.problem(o))
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        s = common.settings(context.scene)
        if s.bake_what in {'ALBEDO', 'BOTH'}:
            missing =[o.name for o in objs if not common.has_uv_normal(o)]
            if missing:
                cls.poll_message_set(f"No '{common.UV_NORMAL}' UV map on {', '.join(missing[:3])}")
                return False
        if s.bake_what in {'NORMAL', 'BOTH'}:
            for o in objs:
                why = normal.problem(o, context.scene, s.nor_source)
                if why and not (s.bake_what == 'BOTH' and why == "Bake the albedo first"):
                    cls.poll_message_set(f"{o.name}: {why}")
                    return False
        return True

    def execute(self, context):
        _leave_mode(context)
        s = common.settings(context.scene)
        hand, objs = _split_handmade(context)
        albedo = s.bake_what in {'ALBEDO', 'BOTH'}
        src = s.nor_source if s.bake_what in {'NORMAL', 'BOTH'} else None
        if not hand:
            return _start_bake(self, context, "Bake", objs, albedo, src, "Baked")
        # handmade: ALB_ + NOR_ carried over from uv_old (always both: one layout)
        log = []

        def steps():
            done, failed = yield from _rebake_steps(context, hand)
            if objs:
                d2, f2 = yield from bake_objects_steps(context, objs, albedo, src,
                                                       log=lambda t: log.append(t))
                done, failed = done + d2, failed + f2
            return done, failed
        finish = _finisher("Baked / rebaked", len(hand) + len(objs))
        return jobs.start(self, context, "Bake", [o.name for o in hand + objs], steps(),
                          lambda r, e: [('INFO', t) for t in log] + finish(r, e))


class MULTICAMPROJECT_OT_BakeResolution(bpy.types.Operator):
    """The resolution of every baked texture (ALB_, NOR_ and the work textures BAo_/BNo_/BAp_/BNp_) of the objects set to A"""
    bl_idname = "multicamproject.bake_resolution"
    bl_label = "Bake Resolution"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    size: bpy.props.IntProperty(default=1024)

    @classmethod
    def description(cls, context, props):
        return (f"Bake ALB_, NOR_ and the work textures at {props.size} x {props.size} px (the whole "
                "scene). Textures baked at another size count as outdated")

    def execute(self, context):
        common.settings(context.scene).resolution = self.size
        return {'FINISHED'}


def _handmade_selected(context, need_old=False):
    objs = [o for o in common.selected_meshes(context) if handmade.is_handmade(o)]
    obj = context.active_object
    if obj is not None and obj not in objs and obj.type == 'MESH' and handmade.is_handmade(obj):
        objs.append(obj)
    return [o for o in objs if handmade.has_uv_old(o)] if need_old else objs


class MULTICAMPROJECT_OT_HandmadeEditUV(bpy.types.Operator):
    """Handmade: keep the UV layout the textures were painted on as uv_old (and the
    textures in <bake folder>/_previous), then edit uv_normal in Edit Mode. Rebake carries
    the textures over"""
    bl_idname = "multicamproject.handmade_edit_uv"
    bl_label = "Edit UV"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not _object_mode(context):
            cls.poll_message_set("Object Mode only")
            return False
        if not _handmade_selected(context):
            cls.poll_message_set("Select a handmade mesh")
            return False
        return True

    def execute(self, context):
        objs = _handmade_selected(context)
        for o in objs:
            try:
                made = handmade.start_uv_edit(o, context.scene)
            except RuntimeError as e:
                self.report({'ERROR'}, f"{o.name}: {e}")
                return {'CANCELLED'}
            if not made:
                self.report({'INFO'}, f"{o.name}: uv_old kept (the layout the textures are on)")
        for o in context.selected_objects:
            o.select_set(o in objs)
        if context.view_layer.objects.active not in objs:
            context.view_layer.objects.active = objs[0]
        bpy.ops.object.mode_set(mode='EDIT')
        self.report({'INFO'}, "Edit uv_normal, then Rebake (Object Mode)")
        return {'FINISHED'}


def _rebake_steps(context, objs):
    done, failed = [], []
    for obj in objs:
        if jobs.stop_requested():
            jobs.skip_rest()
            break
        jobs.item_start(obj.name)
        try:
            yield from handmade.rebake_steps(context, obj)
            done.append(obj)
            jobs.item_end(obj.name)
        except Exception as e:
            failed.append((obj.name, str(e)))
            jobs.item_end(obj.name, str(e))
    return done, failed


class MULTICAMPROJECT_OT_HandmadeRebake(bpy.types.Operator):
    """Handmade: carry ALB_ and NOR_ over from uv_old onto the new uv_normal, at the
    object's texture size, into the same files. It reads the copies Edit UV put into
    <bake folder>/_previous, so Rebake can run again after more UV changes"""
    bl_idname = "multicamproject.handmade_rebake"
    bl_label = "Rebake from uv_old"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not _object_or_edit(context):
            return False
        objs = _handmade_selected(context, need_old=True)
        if not objs:
            cls.poll_message_set("Select a handmade mesh with uv_old (Edit UV first)")
            return False
        for o in objs:
            why = handmade.rebake_problem(o)
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        return True

    def execute(self, context):
        _to_object_mode(context)        # writes the UV edit into the mesh
        objs = _handmade_selected(context, need_old=True)
        for o in objs:
            why = handmade.rebake_problem(o)
            if why:
                self.report({'ERROR'}, f"{o.name}: {why}")
                return {'CANCELLED'}
        return jobs.start(self, context, "Rebake", [o.name for o in objs],
                          _rebake_steps(context, objs), _finisher("Rebaked", len(objs)))


class MULTICAMPROJECT_OT_HandmadeFinishUV(bpy.types.Operator):
    """Handmade: done with the new UVs - uv_old goes; the old textures stay in _previous.
    The next Edit UV starts from the textures as they are now"""
    bl_idname = "multicamproject.handmade_finish_uv"
    bl_label = "Finish"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not _object_or_edit(context):
            return False
        objs = _handmade_selected(context, need_old=True)
        if not objs:
            return False
        for o in objs:
            why = handmade.finish_problem(o)
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        return True

    def execute(self, context):
        _to_object_mode(context)
        objs = _handmade_selected(context, need_old=True)
        for o in objs:
            why = handmade.finish_problem(o)       # a UV change made in Edit Mode just now
            if why:
                self.report({'ERROR'}, f"{o.name}: {why}")
                return {'CANCELLED'}
        for o in objs:
            handmade.finish_uv_edit(o, context.scene)
        return {'FINISHED'}


class MULTICAMPROJECT_OT_HandmadeCancelUV(bpy.types.Operator):
    """Handmade: give up the UV edit - uv_normal goes back to uv_old and, if a Rebake
    already wrote ALB_ / NOR_, the copies in _previous are put back into those files"""
    bl_idname = "multicamproject.handmade_cancel_uv"
    bl_label = "Cancel UV Edit"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _object_or_edit(context) and bool(_handmade_selected(context, need_old=True))

    def invoke(self, context, event):
        objs = _handmade_selected(context, need_old=True)
        files = any(common.data(o).rebaked for o in objs)
        return context.window_manager.invoke_confirm(
            self, event, title="Cancel the UV edit?",
            message="uv_normal goes back to uv_old"
                    + (" and ALB_ / NOR_ get their _previous files back (Ctrl+Z does not "
                       "bring the files back)." if files else "."),
            confirm_text="Cancel UV Edit", icon='WARNING')

    def execute(self, context):
        _to_object_mode(context)
        for o in _handmade_selected(context, need_old=True):
            for n in handmade.cancel_uv_edit(o, context.scene):
                self.report({'INFO'}, f"{o.name}: {n}")
        return {'FINISHED'}


last_refresh = {}       # object name -> what the last Refresh fixed (shown in the panel)


class MULTICAMPROJECT_OT_MaterialRefresh(bpy.types.Operator):
    """Check and fix the materials: every object its own MCP_ (projection) and MAT_ (final),
    named after it, in slots 1 and 2, wired into GN-CameraProject and GN-Final. A copy
    (Shift+D) gets its own; materials of deleted objects are removed. The Bake Source's
    scan materials get image -> Principled BSDF -> Material Output (unlit scans bake black)"""
    bl_idname = "multicamproject.material_refresh"
    bl_label = "Refresh Materials"
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(items=SCOPES, default='EXPORT')

    @classmethod
    def poll(cls, context):
        return _object_or_edit(context)

    def execute(self, context):
        # Edit Mode: out for the refresh (the slots / GN change), back in afterwards
        edit = context.mode == 'EDIT_MESH'
        _to_object_mode(context)
        try:
            return self._refresh(context)
        finally:
            if edit and context.active_object is not None:
                bpy.ops.object.mode_set(mode='EDIT')

    def _refresh(self, context):
        from . import cache, matsync
        scene = context.scene
        objs = [o for o in scope_objects(context, self.scope, bake=False) if matsync.in_scope(o)]
        if self.scope == 'SELECTED' and context.active_object is not None \
                and context.active_object not in objs and matsync.in_scope(context.active_object):
            objs.append(context.active_object)
        last_refresh.clear()
        for o in matsync._duplicates(objs):     # copies first: the owners keep theirs
            last_refresh.setdefault(o.name, []).extend(matsync.sync(o, scene))
        for t in matsync.sync_names():
            self.report({'INFO'}, f"Renamed {t}")
        for o in objs:
            lines = last_refresh.setdefault(o.name, [])
            lines.extend(matsync.sync(o, scene, full=True))
            left = matsync.problems(o)
            lines.extend(f"still: {t}" for _k, t in left)
            if not lines:
                lines.append("materials OK")
        for n in matsync.remove_orphans(everything=True):
            self.report({'INFO'}, f"Removed {n} (its object is gone)")
        cache.clear()
        self.report({'INFO'}, f"Materials refreshed on {len(objs)} object(s)")
        return {'FINISHED'}


def renamable_uv(obj):
    """The UV map 'Rename to uv_normal' takes: the active one (else the first) that is not
    the add-on's (UV_cam*, uv_old). None when there is uv_normal already or no such map."""
    if obj is None or obj.type != 'MESH' or common.has_uv_normal(obj):
        return None
    from ..camera_project import core as cp_core
    uvs = [u for u in obj.data.uv_layers
           if not cp_core.ours_uv(u.name) and u.name != handmade.UV_OLD]
    active = obj.data.uv_layers.active
    return active if active in uvs else (uvs[0] if uvs else None)


class MULTICAMPROJECT_OT_RenameUVNormal(bpy.types.Operator):
    """Use the UV map the mesh already has as uv_normal (renamed, not unwrapped again).
    It must be non-overlapping and inside 0-1 for the bakes. A scan UV renamed here no
    longer shows the original scan textures in the Processing material - BAo_ does"""
    bl_idname = "multicamproject.rename_uv_normal"
    bl_label = "Rename UV to uv_normal"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if renamable_uv(context.active_object) is None:
            cls.poll_message_set("No UV map to rename (or uv_normal is there already)")
            return False
        return True

    def execute(self, context):
        obj = context.active_object
        uv = renamable_uv(obj)
        old = uv.name
        uv.name = common.UV_NORMAL
        from . import cache
        cache.clear(obj)
        self.report({'INFO'}, f"{obj.name}: '{old}' is uv_normal now")
        return {'FINISHED'}


def draw_uv_fix(layout, obj):
    """Under a 'No uv_normal' warning: Rename the mesh's UV map, or (none) Make by Smart UV."""
    uv = renamable_uv(obj)
    if uv is not None:
        layout.operator(MULTICAMPROJECT_OT_RenameUVNormal.bl_idname,
                        text=f"Rename '{uv.name}' to uv_normal", icon='UV')
    elif hasattr(bpy.types, "MULTICAMPROJECT_OT_export_make_uv"):     # the export module
        layout.operator("multicamproject.export_make_uv", text="Make uv_normal (Smart UV)",
                        icon='UV').scope = 'SELECTED'


def lock_final(obj, scene, copy=True):
    """08 Lock Finish for `obj`: '' when locked, else why not. `copy`: ALB_ / NOR_ go into
    the Export folder (a work window leaves that to the main file's Receive)."""
    from ... import steps
    from . import cache
    cache.clear()
    steps.forget()
    if 7 not in steps.state(obj, scene, fresh=True).done:
        return "Finish 07 first: ALB_ and NOR_ baked and current (or loaded)"
    from . import tiles_bake
    if tiles_bake.is_on(obj) and not tiles_bake.all_fresh(obj, scene):
        return "Texture Tiles: a tile's ALB_ / NOR_ is outdated or not baked (07)"
    folder = common.export_textures_dir(scene) if copy else ""
    if folder:          # the Export folder holds them from now on
        from ..export import fbx
        fbx.copy_textures([obj], os.path.dirname(folder))
    common.data(obj).locked = True
    steps.forget()
    return ""


def outdated_bakes(obj, scene, cached=False):
    """What a Finalize would bake for `obj`: ['ALB_', 'NOR_', 'tiles Bed, Blanket'] - []
    when everything is current (handmade: never). `cached`: for a panel (the steps memo,
    the tiles' 2 s cache)."""
    from ... import steps
    from . import tiles_bake
    if common.data(obj).handmade:
        return []
    if not cached:
        steps.forget()
    out = []
    if not steps._merged(obj):          # Texture Tiles: the tiles' line below says it all
        if not steps.alb_fresh(obj):
            out.append("ALB_")
        if not steps.nor_fresh(obj):
            out.append("NOR_")
    if tiles_bake.is_on(obj) and obj.mode == 'OBJECT':
        if cached:
            from ..export import tiles
            t = tiles.tiles_of(obj)
            old = [t.tiles[k].name for k, st in tiles._bake_states(obj, scene).items()
                   if st not in ('ok', 'empty') and k < len(t.tiles)]
        else:
            old = [n for n, _f, st in tiles_bake.state(obj, scene)
                   if st not in ('ok', 'empty')]
        if old:
            out.append("tiles " + ", ".join(old))
    return out


def drop_alb_inpaint(obj, scene):
    """Bake Final takes the new ALB_ as it is: a saved ALB_ inpaint goes (Recycle Bin)."""
    if getattr(common.data(obj), "alb_inpaint", None) is None:
        return False
    try:
        from ..image_editor import sources
    except ImportError:
        common.data(obj).alb_inpaint = None
        return True
    sources.remove(sources.Source('ALB', obj), scene)
    return True


def _in_work_window(scene, obj):
    """`obj` is this work window's object (its Send Back goes to the main file)."""
    try:
        from ..linking import core as linking
    except ImportError:
        return False
    return linking.is_work_window(scene) and linking.work_object(scene) == obj


def lock_and_send(objs):
    """After a final bake: each object Locked Finish (ALB_ / NOR_ into Export); in a work
    window locked and sent back instead. Returns the report lines."""
    lines = []
    sc = bpy.context.scene
    for obj in objs:
        window = _in_work_window(sc, obj)
        why = lock_final(obj, sc, copy=not window)
        if why:
            lines.append(('WARNING', f"{obj.name}: not locked - {why}"))
            continue
        if not window:
            lines.append(('INFO', f"{obj.name}: Locked Finish"))
            continue
        from ..linking import core as linking
        try:
            linking.send_back(bpy.context)
            lines.append(('INFO', f"{obj.name}: final sent back - Receive in the "
                                  "main file locks it there"))
        except Exception as e:
            lines.append(('ERROR', f"{obj.name}: Send Back failed - {e}"))
    return lines


class MULTICAMPROJECT_OT_FinalInpaintDone(bpy.types.Operator):
    """Inpaint Final saved: NOR_ made again from the inpainted ALB_, then Lock Finish again
    (ALB_ inpaint + NOR_ into Export; a work window: sent back)"""
    bl_idname = "multicamproject.final_inpaint_done"
    bl_label = "Inpaint Final: Normal + Lock"
    bl_options = {'INTERNAL'}

    object_name: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        obj = bpy.data.objects.get(self.object_name)
        if obj is None:
            return {'CANCELLED'}
        if jobs.busy():         # stays locked: its NOR_ is made again by hand
            self.report({'WARNING'}, f"{obj.name}: a job is running - 07 Generate Normal "
                                     "and Lock by hand afterwards")
            return {'CANCELLED'}
        d = common.data(obj)
        d.locked = False        # 07 runs on it; Lock Finish below locks it again
        finish = _finisher("Normal map (Inpaint Final)", 1)

        def final(result, error):
            lines = finish(result, error)
            if result is not None and result[0]:
                lines += lock_and_send(result[0])
            else:
                lines.append(('WARNING', f"{obj.name}: left unlocked - 07 Generate Normal, "
                                         "then lock it in 08"))
            return lines
        return jobs.start(self, context, "Inpaint Final", [obj.name],
                          bake_objects_steps(context, [obj], False,
                                             common.settings(context.scene).nor_source),
                          final)


class MULTICAMPROJECT_OT_BakeFinal(bpy.types.Operator):
    """05+07 Finalize: each ALB_ / NOR_ by its mode (TexOverride) - Load points it at its
    file in 02.Overrides, Bake makes it when missing or outdated (a current one is kept; a
    saved ALB_ inpaint goes when ALB_ is baked new) - then Lock Finish. In a work window
    the object is locked and sent back: Receive locks it in the main file"""
    bl_idname = "multicamproject.bake_final"
    bl_label = "Bake Final"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not MULTICAMPROJECT_OT_BakeAlbedo.poll(context):
            return False
        src = common.settings(context.scene).nor_source
        for o in common.selected_meshes(context):
            why = normal.problem(o, context.scene, src)
            if why:
                cls.poll_message_set(f"{o.name}: {why}")
                return False
        return True

    def execute(self, context):
        _leave_mode(context)            # bakes in Object Mode, then back to the mode
        scene = context.scene
        objs = scope_objects(context, 'SELECTED')
        if not objs:
            self.report({'WARNING'}, "No meshes to bake (handmade ones are baked by hand)")
            return {'CANCELLED'}
        for o in objs:      # a work window: the origin to the bottom center (Export's check),
            if _in_work_window(scene, o):       # Receive centers the main file's too
                from ..linking import core as linking
                linking.center_origin_kept(o)
        from ... import steps
        steps.forget()
        # the one-texture ALB_ baked new drops its _inpaint (tiles: each tile's own mode)
        rebake = [o for o in objs if not steps._merged(o)
                  and common.data(o).alb_mode != 'LOAD' and not steps.alb_fresh(o)]
        dropped = [o.name for o in rebake if drop_alb_inpaint(o, scene)]
        log = [f"ALB_ inpaint dropped: {', '.join(dropped)}"] if dropped else []
        finish = _finisher("Baked Final", len(objs))

        def final(result, error):
            lines = [('INFO', t) for t in log] + finish(result, error)
            if result is not None:
                lines += lock_and_send(result[0])
            return lines
        return jobs.start(self, context, "Bake Final", [o.name for o in objs],
                          bake_objects_steps(context, objs, True, common.settings(scene).nor_source,
                                             log=lambda t: log.append(t), only_stale=True),
                          final)


class MULTICAMPROJECT_OT_LockFinish(bpy.types.Operator):
    """08 Lock Finish: the active object is final - ALB_ / NOR_ are copied into the Export
    folder, never removed by a clean-up, and every step is locked until Unlock"""
    bl_idname = "multicamproject.lock_finish"
    bl_label = "Lock Finish"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(
        items=(('LOCK', "Lock", "Lock the object as final"),
               ('UNLOCK', "Unlock", "Back to Baked: the steps can change it again"),
               ('REBAKE', "Unlock & Rebake", "Unlock, then bake ALB_ (05) and NOR_ (07) again")),
        default='LOCK', options={'SKIP_SAVE'})
    object_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
        description="The object (a list row's toggle); empty = the active object")

    @classmethod
    def description(cls, context, props):
        if props.object_name:
            return {'LOCK': f"Lock Finish {props.object_name}: copy ALB_ / NOR_ into Export, "
                            "then nothing changes it",
                    'UNLOCK': f"Unlock {props.object_name}: back to Baked"}.get(
                        props.action, cls.__doc__)
        return {'LOCK': cls.__doc__, 'UNLOCK': "Unlock: back to Baked - the steps can change "
                                               "the object again",
                'REBAKE': "Unlock, then bake ALB_ (05) and NOR_ (07) again"}[props.action]

    @classmethod
    def poll(cls, context):
        return not jobs.busy()      # any mode: the 05 row's lock works while painting too

    def execute(self, context):
        from ... import steps
        obj = (bpy.data.objects.get(self.object_name) if self.object_name
               else context.active_object)
        if self.action == 'REBAKE':
            _leave_mode(context)    # bakes in Object Mode, then back to the mode
        if obj is None or obj.type != 'MESH' or obj.library:
            self.report({'WARNING'}, "No mesh to lock")
            return {'CANCELLED'}
        d = common.data(obj)
        steps.forget()
        if self.action == 'LOCK':
            why = lock_final(obj, context.scene)
            if why:
                self.report({'WARNING'}, why)
                return {'CANCELLED'}
            self.report({'INFO'}, f"{obj.name}: Locked Finish")
            return {'FINISHED'}
        d.locked = False
        steps.forget()
        if self.action == 'UNLOCK':
            self.report({'INFO'}, f"{obj.name}: unlocked")
            return {'FINISHED'}
        steps.forget()
        s = common.settings(context.scene)
        return _start_bake(self, context, "Rebake", [obj], True, s.nor_source, "Rebaked")


def uv_editor(context):
    """The UV Editor to show an image in: one of this window (the biggest), else its biggest
    Image Editor turned into a UV Editor, else a new window with one. (window, area)."""
    win = context.window
    if win is None:                     # no window (background): nowhere to show it
        return None, None
    areas = [a for a in win.screen.areas if a.type == 'IMAGE_EDITOR']
    if areas:
        uv = [a for a in areas if a.ui_type == 'UV']
        area = max(uv or areas, key=lambda a: a.width * a.height)
        if area.ui_type != 'UV':
            area.ui_type = 'UV'
        return win, area
    before = set(context.window_manager.windows[:])
    try:
        bpy.ops.wm.window_new()
    except RuntimeError:
        return None, None
    new = [w for w in context.window_manager.windows if w not in before]
    if not new:
        return None, None
    win = new[0]
    area = max(win.screen.areas, key=lambda a: a.width * a.height)
    area.ui_type = 'UV'
    return win, area


class MULTICAMPROJECT_OT_ShowImage(bpy.types.Operator):
    """Show this image in the UV Editor (this window's, else a new window with one)"""
    bl_idname = "multicamproject.show_image"
    bl_label = "Show in UV Editor"
    bl_options = {'INTERNAL'}

    image_name: bpy.props.StringProperty()

    def execute(self, context):
        img = bpy.data.images.get(self.image_name)
        if img is None:
            self.report({'WARNING'}, f"{self.image_name} is gone")
            return {'CANCELLED'}
        win, area = uv_editor(context)
        if area is None:
            self.report({'WARNING'}, "Could not open a UV Editor")
            return {'CANCELLED'}
        sp = area.spaces.active
        sp.image = img
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is not None:
            with context.temp_override(window=win, area=area, region=region,
                                       space_data=sp):
                try:
                    bpy.ops.image.view_all(fit_view=True)
                except RuntimeError:
                    pass
        area.tag_redraw()
        return {'FINISHED'}


class MULTICAMPROJECT_OT_AlbUndo(bpy.types.Operator):
    """Undo the last write into this ALB_ file (07's Inpaint or Seam Fix's Apply): its copy
    in _previous goes back"""
    bl_idname = "multicamproject.alb_undo"
    bl_label = "Undo ALB_"
    bl_options = {'REGISTER'}

    object_name: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, props):
        from . import alb_history
        obj = bpy.data.objects.get(props.object_name)
        n = alb_history.count(obj)
        return cls.__doc__ + (f" ({n} step{'s' if n != 1 else ''})" if n else
                              " - nothing written yet")

    def execute(self, context):
        from . import alb_history
        obj = bpy.data.objects.get(self.object_name)
        if not alb_history.count(obj):
            self.report({'INFO'}, "Nothing to undo")
            return {'CANCELLED'}
        try:
            from ..image_editor import inpaint
            if inpaint.active() is not None:
                self.report({'WARNING'}, "An Inpaint is open - Save or Discard it first")
                return {'CANCELLED'}
        except ImportError:
            pass
        try:
            from ..seam_fix import direct
            if direct.target() == obj:
                direct.stop(obj)        # its preview was made on the file being replaced
            direct._cache.clear()
        except ImportError:
            pass
        try:
            msg = alb_history.undo(obj)
        except (RuntimeError, OSError) as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        self.report({'INFO'}, msg)
        return {'FINISHED'}


def _inpaint_merge_paths(obj):
    """(ALB_ file, its _inpaint file) when both are there and differ, else (why, None)."""
    d = common.data(obj)
    alb = common.image_file(d.alb_image) if d.alb_image is not None else ""
    ip = common.image_file(d.alb_inpaint) if d.alb_inpaint is not None else ""
    if not ip or not os.path.isfile(ip):
        return "No ALB_ _inpaint (06 Inpainting makes one)", None
    if not alb or not os.path.isfile(alb):
        return "ALB_ has no file", None
    if os.path.normcase(alb) == os.path.normcase(ip):
        return "ALB_ is its _inpaint already", None
    return alb, ip


class MULTICAMPROJECT_OT_AlbMergeInpaint(bpy.types.Operator):
    """Write ALB_'s _inpaint (06 Inpainting) into the ALB_ file itself - on Load the
    02.Overrides file, which 07 and Export use (they ignore the _inpaint there). The old
    ALB_ goes to _previous (Undo next to this button); the _inpaint is then switched off in
    06, its file kept"""
    bl_idname = "multicamproject.alb_merge_inpaint"
    bl_label = "_inpaint into ALB_"
    bl_options = {'REGISTER'}

    object_name: bpy.props.StringProperty()

    def _paths(self):
        obj = bpy.data.objects.get(self.object_name)
        if obj is None:
            return obj, "No object", None
        return (obj, *_inpaint_merge_paths(obj))

    def invoke(self, context, event):
        _obj, alb, ip = self._paths()
        if ip is None:
            self.report({'WARNING'}, alb)
            return {'CANCELLED'}
        return context.window_manager.invoke_props_dialog(self, width=520,
                                                          confirm_text="Write into ALB_")

    def draw(self, context):
        import time as _t
        _obj, alb, ip = self._paths()
        if ip is None:
            return
        col = self.layout.column(align=True)
        for label, p in (("From", ip), ("Over", alb)):
            col.label(text=f"{label}: {os.path.basename(os.path.dirname(p))}/"
                           f"{os.path.basename(p)}  ·  "
                           f"{_t.strftime('%m-%d %H:%M', _t.localtime(os.path.getmtime(p)))}")
        note = self.layout.column(align=True)
        note.active = False
        note.label(text="Everything in ALB_ that is not in the _inpaint is replaced", icon='INFO')
        note.label(text="Old ALB_ to _previous - Undo puts it back")

    def execute(self, context):
        import shutil
        from . import alb_history
        from ..camera_project import imgsize
        obj, alb, ip = self._paths()
        if ip is None:
            self.report({'WARNING'}, alb)
            return {'CANCELLED'}
        d = common.data(obj)
        a, b = imgsize.size(d.alb_image), imgsize.size(d.alb_inpaint)
        if a and b and tuple(a) != tuple(b):
            self.report({'ERROR'}, f"Sizes differ: ALB_ {a[0]}px, _inpaint {b[0]}px")
            return {'CANCELLED'}
        try:
            from ..seam_fix import direct
            if direct.target() == obj:
                direct.stop(obj)
            direct._cache.clear()
        except ImportError:
            pass
        try:
            alb_history.push(obj, alb, context.scene)
            shutil.copyfile(ip, alb)        # both 8-bit PNGs of this add-on: the bytes as they are
        except OSError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        handmade._reload_file(alb)
        d.alb_use_inpaint = False           # 06: the original (= merged now), as its dropdown
        try:
            from ..image_editor import sources
            sources.relink(sources.Source('ALB', obj), context.scene)
        except ImportError:
            pass
        self.report({'INFO'}, f"{os.path.basename(ip)} written into {os.path.basename(alb)} - "
                              "old one in _previous, the _inpaint switched off")
        return {'FINISHED'}


_classes = (MULTICAMPROJECT_OT_LockFinish, MULTICAMPROJECT_OT_BakeFinal,
            MULTICAMPROJECT_OT_FinalInpaintDone, MULTICAMPROJECT_OT_Bake, MULTICAMPROJECT_OT_BakeFromSource, MULTICAMPROJECT_OT_FitCage,
            MULTICAMPROJECT_OT_BakeSetFinal, MULTICAMPROJECT_OT_BakeAlbedo,
            MULTICAMPROJECT_OT_BakeNormal, MULTICAMPROJECT_OT_ReloadAlbedo,
            MULTICAMPROJECT_OT_BakeNormalMode,
            MULTICAMPROJECT_OT_BakeSetupAI, MULTICAMPROJECT_OT_BakeResolution,
            MULTICAMPROJECT_OT_MaterialRefresh, MULTICAMPROJECT_OT_HandmadeEditUV,
            MULTICAMPROJECT_OT_HandmadeRebake, MULTICAMPROJECT_OT_HandmadeFinishUV,
            MULTICAMPROJECT_OT_HandmadeCancelUV, MULTICAMPROJECT_OT_RenameUVNormal,
            MULTICAMPROJECT_OT_ShowImage, MULTICAMPROJECT_OT_AlbUndo,
            MULTICAMPROJECT_OT_AlbMergeInpaint)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
