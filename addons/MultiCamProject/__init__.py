bl_info = {
    "name": "MultiCamProject",
    "version": (0, 1, 1),
    "blender": (5, 2, 0),
    "category": "Material",
    "description": "Project camera background photos onto meshes with blended UVs and vertex-colour weights",
    "author": "",
    "doc_url": "",
    "tracker_url": "",
}


def register():
    from . import properties, infos, panels, folders, view_keys, quality, project_setup, steps, thumbs, scan_import, camera_boxes
    properties.register()
    steps.register()
    quality.register()
    project_setup.register()
    scan_import.register()
    camera_boxes.register()
    infos.register()
    panels.register()
    folders.register()
    view_keys.register()
    thumbs.register()

    from . import module_manager
    module_manager.load_all()


def unregister():
    from . import module_manager
    module_manager.unload_all()

    from . import properties, infos, panels, folders, view_keys, quality, project_setup, steps, thumbs, scan_import, camera_boxes
    thumbs.unregister()
    steps.unregister()
    view_keys.unregister()
    folders.unregister()
    panels.unregister()
    infos.unregister()
    camera_boxes.unregister()
    scan_import.unregister()
    project_setup.unregister()
    quality.unregister()
    properties.unregister()
