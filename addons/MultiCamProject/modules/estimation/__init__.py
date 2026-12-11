"""Estimation: a triangle budget for the OBJECTS collection, split by surface area. Lists
each object's world-space area, its share of the budget, its current triangle count and
how many triangles are left (+) or to remove (-)."""
from . import props, operators, automate, refetch, ui


def register():
    props.register()
    operators.register()
    automate.register()
    refetch.register()
    ui.register()


def unregister():
    ui.unregister()
    refetch.unregister()
    automate.unregister()
    operators.unregister()
    props.unregister()
