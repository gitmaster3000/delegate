"""Turn an asset's GLB (from the three.js build) into a .blend and an FBX that Unreal imports.

Usage: blender -b -P tools/blender/glb_to_unreal.py -- <asset.glb> <outdir> <name>
glTF is Y up and in metres; Blender's importer makes it Z up. The FBX is written with X forward and Z up, in
Unreal's centimetres, mesh names kept. Writes <outdir>/<name>.blend and <outdir>/<name>.fbx, and prints one line
per mesh with its size and a last line `exported <path> <bytes> bytes`.
"""
import os
import sys

import bpy

glb, outdir, name = sys.argv[sys.argv.index("--") + 1:][:3]
os.makedirs(outdir, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)

meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if not meshes:
    sys.exit("no mesh in " + glb)
for o in meshes:
    d = o.dimensions
    print(f"mesh {o.name}: {d.x:.2f} x {d.y:.2f} x {d.z:.2f} m")

bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(os.path.join(outdir, name + ".blend")))
bpy.ops.object.select_all(action="SELECT")
fbx = os.path.abspath(os.path.join(outdir, name + ".fbx"))
bpy.ops.export_scene.fbx(filepath=fbx, use_selection=True, apply_unit_scale=True,
                         apply_scale_options="FBX_SCALE_UNITS", axis_forward="X", axis_up="Z",
                         object_types={"MESH", "EMPTY"}, mesh_smooth_type="FACE", path_mode="COPY",
                         embed_textures=True)
print("exported", fbx, os.path.getsize(fbx), "bytes")
