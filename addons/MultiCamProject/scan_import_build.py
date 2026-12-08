"""Import Scan Folder, the background part: run by scan_import in its own Blender
(`blender -b --python scan_import_build.py -- plan.json`), never imported by the add-on.

One RealityCapture delivery (an FBX holding the mesh AND every camera, named like its
undistorted photo `00000.jpg`, a CSV of the same cameras, the photos) becomes a main file:
  1. the files move into the room layout (00.Scan/00.Photos, 00.Scan/01.FBX/fbx) - resumable,
     a file already moved is skipped
  2. a new .blend is saved at the folder's root, the FBX is imported into it
  3. the CSV is checked against the cameras (row i = camera i, one similarity transform)
  4. the floor (RANSAC over the lowest points) is levelled to Z=0, the main object's long
     axis (densest strip seen from above) goes along X, the cameras' side to -Y
  5. the scale is a guess: RealityCapture units are arbitrary per scan. The photographer
     shoots in height rows; the 90th percentile of the camera heights is taken as
     TOP_ROW_M. Fixed later in 01 Setup (Rescale) without a rebuild
  6. the scale and alignment are applied: mesh and cameras at scale 1, no parent
  7. cameras: clip for metres, their photo as background (FRONT 0.5 FIT); collections
     OBJECTS / CAMERAS, prefix, Project Setup with the folders; saved

Progress: `MCPSTEP <0-1> <text>` lines on stdout; the end: `MCPRESULT <json>`.
"""
import json
import os
import shutil
import sys
import time

import bpy
import numpy as np
from mathutils import Matrix, Vector

TOP_ROW_M = 1.65        # the camera height row taken as the photographer's top row (metres)


def step(frac, text):
    print(f"MCPSTEP {frac:.3f} {text}", flush=True)


def move_files(plan):
    moves = plan["moves"]
    for i, (src, dst) in enumerate(moves):
        if i % 25 == 0:
            step(0.02 + 0.28 * i / max(len(moves), 1), f"Moving files {i}/{len(moves)}")
        if not os.path.exists(src):
            continue                # moved by an earlier, stopped run
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            continue
        shutil.move(src, dst)
    for d in plan.get("cleanup", []):           # deepest first: emptied delivery folders
        try:
            left = [f for f in os.listdir(d) if f.lower() != "desktop.ini"]
            if not left:
                ini = os.path.join(d, "desktop.ini")
                if os.path.exists(ini):
                    os.remove(ini)
                os.rmdir(d)
        except OSError:
            pass


def umeyama(A, B):
    """s, R, t with B ~ s R A + t."""
    ma, mb = A.mean(0), B.mean(0)
    A0, B0 = A - ma, B - mb
    U, S, Vt = np.linalg.svd(B0.T @ A0 / len(A))
    D = np.eye(3)
    D[2, 2] = np.sign(np.linalg.det(U @ Vt))
    R = U @ D @ Vt
    s = np.trace(np.diag(S) @ D) / A0.var(0).sum()
    return s, R, mb - s * R @ ma


def check_csv(path, cams):
    """Row i of the CSV is camera i: one similarity maps every CSV position onto its camera.
    Returns a short report line."""
    if not path or not os.path.isfile(path):
        return "no CSV"
    import csv
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != len(cams):
        return f"CSV has {len(rows)} rows for {len(cams)} cameras - not checked"
    try:
        Q = np.array([[float(r["x"]), float(r["y"]), float(r["alt"])] for r in rows])
    except (KeyError, ValueError):
        return "CSV columns x/y/alt not found - not checked"
    P = np.array([list(c.matrix_world.translation) for c in cams])
    s, R, t = umeyama(Q, P)
    err = np.linalg.norm((s * (R @ Q.T)).T + t - P, axis=1).max() / max(np.ptp(P, 0).max(), 1e-9)
    return (f"CSV matches all {len(rows)} cameras" if err < 1e-4 else
            f"CSV does NOT match the cameras (error {err:.1%} of the spread)")


def measure(verts, cam_pos):
    """Floor plane, main direction and the side the cameras are on, in the FBX's units."""
    rng = np.random.default_rng(0)
    diag = np.linalg.norm(np.ptp(verts, 0))
    tol = 0.002 * diag
    low = verts[verts[:, 2] < np.percentile(verts[:, 2], 25)]
    best = None
    for _ in range(600):
        p = low[rng.choice(len(low), 3, replace=False)]
        n = np.cross(p[1] - p[0], p[2] - p[0])
        ln = np.linalg.norm(n)
        if ln < 1e-12:
            continue
        n = n / ln * np.sign(n[2] or 1)
        if n[2] < 0.9:              # RealityCapture exports Z up: the floor is near level
            continue
        k = int((np.abs((low - p[0]) @ n) < tol).sum())
        if best is None or k > best[0]:
            best = (k, n, p[0])
    if best is None:
        raise RuntimeError("no floor found (is Z up in the FBX?)")
    _k, n, p0 = best
    inl = low[np.abs((low - p0) @ n) < tol]
    fc = inl.mean(0)
    n = np.linalg.svd(inl - fc, full_matrices=False)[2][2]
    n *= np.sign(n[2])
    h = (verts - fc) @ n
    sel = verts[h > 0.01 * diag]
    H, xe, ye = np.histogram2d(sel[:, 0], sel[:, 1], bins=120)
    ix, iy = np.nonzero(H > np.percentile(H[H > 0], 90))
    pts = np.c_[(xe[ix] + xe[ix + 1]) / 2, (ye[iy] + ye[iy + 1]) / 2]
    cc = pts.mean(0)
    d = np.linalg.svd(pts - cc, full_matrices=False)[2][0]
    perp = np.array([-d[1], d[0]])
    if ((cam_pos[:, :2] - cc) @ perp > 0).sum() < len(cam_pos) / 2:
        d = -d                      # the cameras' side is +perp of d
    cam_h = (cam_pos - fc) @ n
    return dict(n=n, fc=fc, d=d, cc=cc, cam_h=cam_h,
                tilt=float(np.degrees(np.arccos(min(n[2], 1.0)))))


def align_matrix(m, scale):
    """Floor normal -> +Z, -d -> X (cameras on -Y), the floor point under the strip's centre
    -> origin, then the uniform scale."""
    n, d = m["n"], np.array([m["d"][0], m["d"][1], 0.0])
    x = -d - n * (-d @ n)
    x /= np.linalg.norm(x)
    R = np.vstack([x, np.cross(n, x), n])
    o = np.array([m["cc"][0], m["cc"][1], 0.0])
    o[2] = m["fc"][2] - (n[0] * (o[0] - m["fc"][0]) + n[1] * (o[1] - m["fc"][1])) / n[2]
    M = np.eye(4)
    M[:3, :3] = scale * R
    M[:3, 3] = -scale * R @ o
    return Matrix(M.tolist())


def top_collection(scene, name):
    col = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if col.name not in scene.collection.children:
        scene.collection.children.link(col)
    return col


def _addon_module(name):
    import importlib
    addon = next(m for m in bpy.context.preferences.addons.keys()
                 if m.split(".")[-1] == "MultiCamProject")
    return importlib.import_module(f"{addon}.{name}")


def delete_camera_boxes(scene, mesh):
    """RealityCapture's small box at every camera, in the mesh: deleted (camera_boxes.py).
    Returns how many."""
    try:
        cb = _addon_module("camera_boxes")
        mask, boxes = cb.find(mesh, cb._cameras(scene))
        if boxes:
            cb.delete(mesh, mask)
        return boxes
    except Exception as e:      # never fail the build over it: 01 Setup has the button
        print(f"camera boxes not deleted: {e}", flush=True)
        return 0


def light_file(mesh):
    """The main file opens light (2026-12-08: a 15M-face scan was barely touchable): every
    3D View in Solid (Material Preview loads each 8K scan texture and redraws the scan with
    it), every Spreadsheet on the original mesh and the selection only (Evaluated, it reads
    the whole evaluated mesh again on each change), and the scan without what it carries
    for nothing (UV selection flags, custom normals the same on every corner - the add-on's
    slim_scan). Returns report lines."""
    out = []
    shaded = sheets = 0
    for screen in bpy.data.screens:
        for area in screen.areas:
            for space in area.spaces:
                if space.type == 'VIEW_3D' and space.shading.type not in {'SOLID', 'WIREFRAME'}:
                    space.shading.type = 'SOLID'
                    shaded += 1
                elif space.type == 'SPREADSHEET':
                    space.object_eval_state = 'ORIGINAL'
                    space.show_only_selected = True
                    sheets += 1
    if shaded:
        out.append(f"{shaded} 3D View(s) to Solid")
    if sheets:
        out.append(f"{sheets} Spreadsheet(s) on Original, selected only")
    try:
        wf = _addon_module("modules.remesh.workflow")
        if wf.slim_scan(mesh):
            out.append("scan slimmed (normals per vertex, no UV selection)")
    except Exception as e:      # never fail the build over it: the add-on slims on load too
        out.append(f"scan not slimmed: {e}")
    return out


def build(plan):
    t0 = time.time()
    res = {"blend": plan["blend"]}
    move_files(plan)
    step(0.30, "New file")
    bpy.ops.wm.read_homefile(use_empty=True)
    bpy.ops.wm.save_as_mainfile(filepath=plan["blend"])
    step(0.32, "Importing the FBX (the longest step)")
    bpy.ops.import_scene.fbx(filepath=plan["fbx"])
    scene = bpy.context.scene
    meshes = [o for o in bpy.data.objects if o.type == 'MESH']
    cams = sorted((o for o in bpy.data.objects if o.type == 'CAMERA'), key=lambda o: o.name)
    if len(meshes) != 1 or not cams:
        raise RuntimeError(f"expected one mesh and its cameras, got {len(meshes)} meshes, "
                           f"{len(cams)} cameras")
    mesh = meshes[0]
    step(0.70, "Checking the CSV")
    res["csv"] = check_csv(plan.get("csv"), cams)

    step(0.72, "Measuring floor and direction")
    me = mesh.data
    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(np.float64)
    W = np.array(mesh.matrix_world)
    stride = max(1, len(co) // 400000)
    verts = co[::stride] @ W[:3, :3].T + W[:3, 3]
    cam_pos = np.array([list(c.matrix_world.translation) for c in cams])
    m = measure(verts, cam_pos)
    scale = float(f"{TOP_ROW_M / np.percentile(m['cam_h'], 90):.3g}")
    res.update(scale=scale, tilt=round(m["tilt"], 2),
               cam_height_m=[round(float(v) * scale, 2) for v in
                             (m["cam_h"].min(), np.median(m["cam_h"]), m["cam_h"].max())])

    step(0.76, f"Levelling + scale {scale}")
    M = align_matrix(m, scale)
    me.transform(M @ mesh.matrix_world)
    mesh.matrix_world = Matrix.Identity(4)
    me.update()
    for c in cams:
        loc, rot, _s = (M @ c.matrix_world).decompose()
        c.matrix_world = Matrix.LocRotScale(loc, rot, Vector((1, 1, 1)))
    Mn = np.array(M)
    res["height_m"] = round(float(np.percentile(verts @ Mn[2, :3] + Mn[2, 3], 99.5)), 2)

    step(0.78, "Deleting the camera boxes")
    res["camera_boxes"] = delete_camera_boxes(scene, mesh)

    step(0.80, "Collections and camera photos")
    objects, cameras = top_collection(scene, "OBJECTS"), top_collection(scene, "CAMERAS")
    for ob, col in [(mesh, objects)] + [(c, cameras) for c in cams]:
        for uc in list(ob.users_collection):
            uc.objects.unlink(ob)
        col.objects.link(ob)
    mesh.name = me.name = plan["object_name"]
    missing = []
    for c in cams:
        cd = c.data
        cd.clip_start, cd.clip_end = 0.01, 100.0
        cd.display_size = 0.1
        path = os.path.join(plan["photos"], c.name)
        if not os.path.isfile(path):
            missing.append(c.name)
            continue
        cd.background_images.clear()
        bg = cd.background_images.new()
        bg.image = bpy.data.images.load(path, check_existing=True)
        bg.display_depth, bg.alpha, bg.frame_method = 'FRONT', 0.5, 'FIT'
        cd.show_background_images = True
    scene.camera = cams[0]
    res.update(cameras=len(cams), photos_missing=len(missing), faces=len(me.polygons))

    step(0.85, "Project Setup")
    props = scene.multicamproject_props
    props.cameras_collection, props.objects_collection = cameras, objects
    scene.multicamproject_export.name_prefix = plan["prefix"]
    bpy.ops.wm.save_mainfile()
    bpy.ops.multicamproject.project_setup(
        'EXEC_DEFAULT', coll_objects="OBJECTS", coll_cameras="CAMERAS", template_meshes=False,
        dir_objects="//00.Scan/01.FBX/", dir_originals="//01.Bake/", dir_export="//Export/",
        dir_cameras="//00.Scan/00.Photos/", dir_override="//02.Overrides/")
    bpy.ops.file.make_paths_relative()
    step(0.93, "Light view")
    res["light"] = light_file(mesh)
    res["seconds"] = round(time.time() - t0)
    scene["multicamproject_scan_import"] = json.dumps(res)
    step(0.97, "Saving")
    bpy.ops.wm.save_mainfile()
    return res


def main():
    plan = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
    try:
        res = build(plan)
    except Exception as e:      # the add-on shows it; the exit code alone says nothing
        import traceback
        traceback.print_exc()
        print("MCPRESULT " + json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)
        sys.exit(1)
    print("MCPRESULT " + json.dumps(res), flush=True)


if __name__ == "__main__":      # run by --python only, never on an import
    main()
