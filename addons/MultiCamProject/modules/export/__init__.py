"""Export: the active scene's EXPORT collection as FBX for Unity (URP), with a status
list, checks and fixes. Needs the baking module."""
from . import live, props, operators, split, tiles, ui, uv_check_ui, uv_fix, textures_panel, uv_guard


def register():
    props.register()
    operators.register()
    split.register()
    tiles.register()
    uv_check_ui.register()
    uv_fix.register()
    textures_panel.register()
    uv_guard.register()
    ui.register()
    live.register()


def unregister():
    live.unregister()
    ui.unregister()
    uv_guard.unregister()
    textures_panel.unregister()
    uv_fix.unregister()
    uv_check_ui.unregister()
    tiles.unregister()
    split.unregister()
    operators.unregister()
    props.unregister()
