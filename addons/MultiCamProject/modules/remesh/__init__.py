import bpy
from bpy.app.handlers import persistent

from . import (dyntopo_guard, knife_heal, operators, poly_cut, seam_select, silhouette,
               surface_cut, tool, ui)


def _repair():
    from . import workflow
    try:
        workflow.repair_originals()     # originals made before the repairs existed
        workflow.slim_scans()           # scan normals per vertex (~20% of a scan)
        for obj in bpy.data.objects:    # undecided Decimates made before the decide-first
            if workflow.decimate_pending(obj):     # flow: their GN modifiers muted too
                workflow.set_gn(obj, False)
            elif workflow.decimate_in_window(obj):  # its window is gone: decided here
                if workflow.decimate_here(bpy.context, obj, calculate=False) is not None:
                    print(f"[MultiCamProject] {obj.name}: no work window - its Decimate "
                          "is decided here (GN muted until Apply)")
    except Exception as e:  # never block loading
        print(f"[MultiCamProject] Remesh original repair skipped: {e}")
    return None


@persistent
def _on_load(_):
    from . import decimate_session
    try:
        decimate_session.restore_all()      # saved mid Decimate Brush: modifiers back on
    except Exception as e:
        print(f"[MultiCamProject] Decimate Brush restore skipped: {e}")
    _repair()


def register():
    operators.register()
    poly_cut.register()
    surface_cut.register()
    silhouette.register()
    tool.register()
    ui.register()
    knife_heal.register()
    seam_select.register()
    dyntopo_guard.register()
    bpy.app.handlers.load_post.append(_on_load)
    bpy.app.timers.register(_repair, first_interval=0.1)


def unregister():
    from . import decimate_session
    if decimate_session.active():
        decimate_session.stop()
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    dyntopo_guard.unregister()
    seam_select.unregister()
    knife_heal.unregister()
    ui.unregister()
    tool.unregister()
    silhouette.unregister()
    surface_cut.unregister()
    poly_cut.unregister()
    operators.unregister()
