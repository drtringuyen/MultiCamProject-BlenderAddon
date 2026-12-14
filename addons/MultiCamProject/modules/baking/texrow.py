"""One texture row for every texture list (05-06-07 Textures' Advanced, the tiles' rows, 06
Inpainting) - the Advanced row is the standard:

    [name]   [edit x3] [switch v] [folder/file] [export] [show in folder] [refresh]
     30%      Inpaint   Bake|Load
              Undo ...

The name is a button: a click shows the image in the UV Editor (show_image). Missing parts
keep their room, so the columns line up from row to row.
"""
EDIT_SLOTS = 3
SWITCH_UNITS = 5


def draw(col, *, text, img, icon='IMAGE_DATA', icon_kw=None, show=None, edit=None,
         switch=None, export=None, refresh=None, file_show=None, alert=False):
    """`show(left, text, kw)`: the name button (default: show_image of img). `edit(row)`:
    draws up to EDIT_SLOTS buttons, returns how many. `switch(row)`: the Bake|Load
    dropdown. `export(row)`: buttons right after the file. `refresh(row)`: the last button.
    `file_show`: (data, property) for an original / _inpaint dropdown in place of the file.
    Returns the column (notes go under it)."""
    from . import ui as bake_ui
    kw = icon_kw or {"icon": icon}
    split = col.split(factor=0.3, align=True)
    left = split.row(align=True)
    left.alert = alert
    left.alignment = 'LEFT'
    if img is not None:
        if show is not None:
            show(left, text, kw)
        else:
            left.operator("multicamproject.show_image", text=text, emboss=False,
                          **kw).image_name = img.name
    else:
        left.label(text=text, **kw)
    right = split.row(align=True)
    sub = right.row(align=True)
    n = (edit(sub) or 0) if edit is not None else 0
    for _i in range(max(EDIT_SLOTS - n, 0)):
        sub.label(text="", icon='BLANK1')
    right.separator(factor=0.5)
    sw = right.row(align=True)
    sw.ui_units_x = SWITCH_UNITS
    if switch is not None:
        switch(sw)
    else:
        sw.label(text="")
    right.separator(factor=0.5)
    if img is not None:
        bake_ui.draw_file(right, img, show=file_show, extra=export)
    else:
        right.label(text="(none yet)")
    if refresh is not None:
        refresh(right)
    else:
        right.label(text="", icon='BLANK1')
    return col
