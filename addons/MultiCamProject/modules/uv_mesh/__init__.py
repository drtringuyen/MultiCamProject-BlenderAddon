"""uvMesh: Edit Mode modelling that keeps uv_normal unfoldable - uvTube (edges to a tube),
uvExtrude (an extrusion with its seams), Close Hole (faces to a flat triangulated cap) and
Project Pin Border (a view projection with pinned island borders, also in the U menu).
Its buttons sit in 03. Mesh Editing (remesh/ui.py)."""
from . import heal_torn, operators, pin_border, tube, ui


def register():
    operators.register()
    tube.register()
    pin_border.register()
    heal_torn.register()
    ui.register()


def unregister():
    ui.unregister()
    heal_torn.unregister()
    pin_border.unregister()
    tube.unregister()
    operators.unregister()
