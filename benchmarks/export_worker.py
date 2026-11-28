"""Blender worker for run_export_benchmark.py."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
import functools
import json
import os
from pathlib import Path
import resource
import sys
import time

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ezy_quik_expoter as exporter


def emit(event, **values):
    with (args.work / "events.jsonl").open("a") as stream:
        stream.write(json.dumps(dict(event=event, **values)) + "\n")


def rss_mib():
    return int(Path("/proc/self/statm").read_text().split()[1]) * resource.getpagesize() / 2**20


@contextmanager
def measure(name):
    emit("begin", stage=name)
    start = time.perf_counter()
    frame = [name, 0.0]
    stack.append(frame)
    try:
        yield
    finally:
        elapsed = time.perf_counter() - start
        stack.pop()
        timings[name]["inclusive_s"] += elapsed
        timings[name]["exclusive_s"] += elapsed - frame[1]
        timings[name]["calls"] += 1
        if stack:
            stack[-1][1] += elapsed
        emit("end", stage=name)


def instrument(name, stage):
    original = getattr(exporter, name)

    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        with measure(stage):
            return original(*args, **kwargs)

    setattr(exporter, name, wrapped)


def create_texture(path, size, seed):
    image = bpy.data.images.new(path.stem, width=size, height=size, alpha=True)
    # Deterministic patterned bytes avoid benchmarking only blank, highly compressed images.
    rng = np.random.default_rng(seed)
    pixels = rng.integers(0, 256, (size, size, 4), dtype=np.uint8)
    pixels[:, :, 3] = 255
    values = pixels.astype(np.float32)
    values /= 255.0
    image.pixels.foreach_set(values.reshape(-1))
    del pixels, values
    image.file_format = "PNG"
    image.filepath_raw = str(path)
    image.save()
    bpy.data.images.remove(image)


def fixture(args):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    directory = args.work / "inputs"
    directory.mkdir(parents=True)
    size = 8192 if args.profile == "shared8k" else 4096
    tiled = args.profile == "udim4k"
    for tile in ([1001, 1002] if tiled else [1001]):
        create_texture(directory / f"Albedo.{tile}.png", size, tile)
    image = bpy.data.images.load(str(directory / "Albedo.1001.png"))
    if tiled:
        image.source = "TILED"
        image.filepath = str(directory / "Albedo.<UDIM>.png")
        image.reload()
    material = bpy.data.materials.new("SharedMaterial")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    material.node_tree.links.new(tex.outputs["Color"], nodes.get("Principled BSDF").inputs["Base Color"])
    bpy.ops.mesh.primitive_cube_add()
    base = bpy.context.object
    base.data.materials.append(material)
    for i in range(1, args.objects):
        obj = base.copy()
        obj.location = (i % 100 * 3, i // 100 * 3, 0)
        bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.update()
    bpy.context.scene.scene_texture_batch_save_max_dimension = 2048
    bpy.context.scene.scene_texture_batch_save_model_format = args.format
    bpy.context.window_manager.scene_texture_batch_save_directory = str(args.work / "output")
    return image, tex


parser = argparse.ArgumentParser()
parser.add_argument("--objects", type=int, required=True)
parser.add_argument("--profile", choices=("shared4k", "shared8k", "udim4k"), required=True)
parser.add_argument("--format", choices=("FBX", "GLTF"), required=True)
parser.add_argument("--work", type=Path, required=True)
args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
args.work.mkdir(parents=True, exist_ok=True)
timings = defaultdict(lambda: dict(inclusive_s=0.0, exclusive_s=0.0, calls=0))
stack = []
exporter.register()
image, node = fixture(args)
original_popen = exporter.subprocess.Popen
def tracked_popen(*args, **kwargs):
    child = original_popen(*args, **kwargs)
    emit("child", pid=child.pid)
    return child
exporter.subprocess.Popen = tracked_popen
for name, stage in [
    ("collect_collection_image_references", "image_collection"),
    ("collect_collection_model_export_objects", "model_collection"),
    ("iter_texture_groups", "naming"),
    ("analyze_image_export", "analysis"),
    ("cache_identity", "cache_check"),
    ("select_export_objects", "selection"),
    ("try_worker_resize", "worker"),
    ("publish_texture", "texture_publish"),
    ("save_resized_image_copy", "resize"),
    ("save_image_copy", "image_save"),
    ("bind_exported_image", "bind"),
    ("export_target_model", "model_export"),
    ("export_selected_model", "model_encoder"),
]:
    instrument(name, stage)

worker_counts = {"succeeded": 0, "fallback": 0}
original_worker = exporter.try_worker_resize
def counted_worker(*args, **kwargs):
    result = original_worker(*args, **kwargs)
    if os.environ.get("EZY_TEXTURE_WORKER"):
        worker_counts["succeeded" if result else "fallback"] += 1
    return result
exporter.try_worker_resize = counted_worker

result = {
    "objects": args.objects, "triangles": args.objects * 12,
    "unique_meshes": 1, "unique_materials": 1,
    "profile": args.profile, "format": args.format,
    "blender": bpy.app.version_string, "python": sys.version.split()[0],
    "baseline_rss_mib": rss_mib(),
}
with measure("export_total"):
    severity, message, status = exporter.run_scene_batch_save(bpy.context, True)
result.update(severity=sorted(severity), status=sorted(status), message=message,
              timings=dict(timings), process_hwm_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
success = severity == {"INFO"} and status == {"FINISHED"}
result["export_success"] = success
result["worker_counts"] = worker_counts
assert node.image == image and image.size[0] == (8192 if args.profile == "shared8k" else 4096)
output = args.work / "output"
models = list(output.glob("*.fbx" if args.format == "FBX" else "*.gltf"))
if success:
    assert len(models) == 1
if success and args.format == "GLTF":
    model = json.loads(models[0].read_text())
    assert len(model["nodes"]) == args.objects
    result["model_texture_count"] = len(model.get("textures", []))
    result["model_image_count"] = len(model.get("images", []))
    from urllib.parse import unquote
    for entry in model.get("images", []) + model.get("buffers", []):
        path = (output / unquote(entry["uri"])).resolve()
        assert path.is_relative_to(output.resolve()) and path.is_file(), entry
elif success:
    from io_scene_fbx import parse_fbx
    document, _ = parse_fbx.parse(str(models[0]))
    objects = next(element for element in document.elems if element.id == b"Objects")
    assert sum(element.id == b"Model" for element in objects.elems) == args.objects
    videos = [element for element in objects.elems if element.id == b"Video"]
    assert videos
    for video in videos:
        filename = next(field.props[0] for field in video.elems if field.id == b"RelativeFilename")
        path = (output / os.fsdecode(filename).replace("\\", "/")).resolve()
        assert path.is_relative_to(output.resolve()) and path.is_file(), path
textures = list(output.glob("*.png"))
assert len(textures) == (2 if args.profile == "udim4k" else 1), textures
for texture in textures:
    decoded = bpy.data.images.load(str(texture), check_existing=False)
    assert tuple(decoded.size) == (2048, 2048), (texture, tuple(decoded.size))
    bpy.data.images.remove(decoded)
result["output_mib"] = sum(p.stat().st_size for p in output.iterdir() if p.is_file()) / 2**20
result["validated"] = success
result["textures_validated"] = True
(args.work / "result.json").write_text(json.dumps(result, indent=2))
emit("result", **result)
exporter.unregister()
