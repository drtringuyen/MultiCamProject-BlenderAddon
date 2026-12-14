"""Texture Tiles: a tiled object always lands on uv_tiles.

The UV Editor shows and edits the ACTIVE UV map. On a tiled object that must be the layout
(uv_tiles), not the paint UV (uv_normal) - edits there land in the wrong map. Texture Paint
makes uv_normal active (it paints through it) and nothing switched back, so the user found
themselves on uv_normal later, in Edit Mode.

Whenever a tiled object becomes the active object, or enters Object or Edit Mode, uv_tiles
is made active. Not in the paint modes (they paint through uv_normal) and not while a bake
runs. A click on uv_normal in the UV Maps list is the user's choice: it stays until the
next mode or object change (03 shows a warning meanwhile)."""
import bpy
from bpy.app.handlers import persistent

_last = {"key": None}
_pending = {"on": False}


def _target(obj):
    """The uv_tiles layer obj should be on now, or None (nothing to do)."""
    if obj is None or obj.type != 'MESH' or obj.mode not in {'OBJECT', 'EDIT'}:
        return None
    from . import tiles
    try:
        if not tiles.is_on(obj):
            return None
    except (AttributeError, ReferenceError):
        return None
    uvs = obj.data.uv_layers
    layer = uvs.get(tiles.UV_FINAL)
    if layer is None or uvs.active == layer:
        return None
    return layer


def land(obj):
    """uv_tiles active on a tiled obj (Object / Edit Mode). True when it switched."""
    layer = _target(obj)
    if layer is None:
        return False
    try:
        from ..baking import jobs
        if jobs.busy():
            return False
    except ImportError:
        pass
    was = obj.data.uv_layers.active.name if obj.data.uv_layers.active else ""
    obj.data.uv_layers.active = layer
    print(f"[MultiCamProject] {obj.name}: {was or 'no UV map'} was active - on uv_tiles now "
          "(Texture Tiles: the layout is the map to work on)")
    from . import tiles
    tiles._drop_batches(obj.name)
    tiles._redraw()
    return True


def _run():
    _pending["on"] = False
    ctx = bpy.context
    obj = getattr(ctx, "active_object", None)
    land(obj)
    return None


@persistent
def _on_depsgraph(scene, depsgraph):
    """Only on a change of active object or mode: the user's own pick in between stays."""
    obj = getattr(bpy.context, "active_object", None)
    key = (obj.name, obj.mode) if obj is not None else None
    if key == _last["key"]:
        return
    _last["key"] = key
    if _target(obj) is None or _pending["on"]:
        return
    _pending["on"] = True       # not inside the handler: data changes there re-trigger it
    bpy.app.timers.register(_run, first_interval=0.0)


@persistent
def _on_load(_dummy=None):
    _last["key"] = None


def register():
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    bpy.app.handlers.load_post.append(_on_load)


def unregister():
    for lst, fn in ((bpy.app.handlers.depsgraph_update_post, _on_depsgraph),
                    (bpy.app.handlers.load_post, _on_load)):
        if fn in lst:
            lst.remove(fn)
    if bpy.app.timers.is_registered(_run):
        bpy.app.timers.unregister(_run)
    _pending["on"] = False
