"""Run by refetch.py in a background Blender that opened the main file, without the add-on:
write the triangle budget of one work file's object as JSON.
Arguments after --: the JSON to write, the send-out id, then names the object may have."""
import json
import sys

import bpy

OUT_KEY = "multicamproject_out"         # linking.core.OUT_KEY

out, job_id, *names = sys.argv[sys.argv.index("--") + 1:]
# the object the work file was sent out from, whatever it is called by now
for obj in bpy.data.objects:
    try:
        if json.loads(obj.get(OUT_KEY) or "{}").get("id") == job_id:
            names.insert(0, obj.name)
    except (TypeError, ValueError):
        pass
result = {"budget": 0}
for scene in bpy.data.scenes:
    group = (scene.bl_system_properties_get() or {}).get("multicamproject_estimation")
    rows = {r.get("name"): r for r in (group.to_dict().get("rows", []) if group else [])}
    row = next((rows[n] for n in names if n in rows), None)
    if row is not None:
        result = {"budget": int(row.get("budget", 0)), "name": row["name"]}
        break
with open(out, "w", encoding="utf-8") as f:
    json.dump(result, f)
