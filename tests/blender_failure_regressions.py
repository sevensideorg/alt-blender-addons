"""Run in a factory-startup Blender. POSIX also exercises real encoder short writes."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ezy_loc0 as loc
import ezy_quik_expoter as exporter
import ezy_quik_pivot as pivot
import ezy_tex_save as tex_save


@contextmanager
def limit_file_size(size):
    import resource
    import signal
    previous = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, previous[1]))
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, previous)
        signal.signal(signal.SIGXFSZ, handler)


def test_short_writes(root):
    wm = bpy.context.window_manager
    for fmt in ("FBX", "GLTF"):
        directory = root / fmt
        wm.scene_texture_batch_save_directory = str(directory)
        bpy.context.scene.scene_texture_batch_save_model_format = fmt
        with limit_file_size(256):
            assert bpy.ops.image.single_texture_model_save() == {"CANCELLED"}
        assert not list(directory.iterdir())
        assert bpy.ops.image.single_texture_model_save() == {"FINISHED"}
        assert (directory / f"Cube.{fmt.lower()}").stat().st_size > 256

    area = next(area for area in bpy.context.screen.areas if area.type == "VIEW_3D")
    try:
        area.type = "IMAGE_EDITOR"
        region = next(region for region in area.regions if region.type == "WINDOW")
        with bpy.context.temp_override(area=area, region=region):
            image = bpy.data.images.new("Color", width=16, height=16)
            image.pixels[:] = [1, 0, 0, 1] * 256
            destination = root / "existing.png"
            image.filepath_raw = str(destination)
            image.file_format = "PNG"
            image.save()
            original = destination.read_bytes()
            area.spaces.active.image = image
            wm.quick_save_directory = str(root)
            wm.quick_save_size = "2048"
            wm.quick_save_format = "PNG"
            try:
                with limit_file_size(1024):
                    bpy.ops.image.quick_save(target_path=str(destination))
            except RuntimeError as exc:
                assert "Failed to save image" in str(exc), exc
            else:
                raise AssertionError("Truncated overwrite reported success")
            assert destination.read_bytes() == original
    finally:
        area.type = "VIEW_3D"


def test_ground_rollback(obj):
    obj.location = (2, 3, 7)
    obj.scale = (2, 2, 2)
    child = bpy.data.objects.new("Child", None)
    bpy.context.scene.collection.objects.link(child)
    child.parent = obj
    child.location.z = 1
    mesh = obj.data

    def snapshot():
        bpy.context.view_layer.update()
        return (obj.data, obj.matrix_basis.copy(), [v.co.copy() for v in obj.data.vertices],
                child.matrix_world.copy(), child.matrix_parent_inverse.copy())

    driver = obj.driver_add("location", 2)
    driver.driver.expression = "7"
    before = snapshot()
    assert bpy.ops.object.bottom_selected_location() == {"CANCELLED"}
    assert snapshot() == before
    assert bpy.ops.object.zero_selected_location() == {"CANCELLED"}
    assert snapshot() == before
    obj.driver_remove("location", 2)
    before = snapshot()
    with patch.object(loc, "apply_origin_to_cursor", side_effect=RuntimeError("injected after bake")):
        assert bpy.ops.object.bottom_selected_location() == {"CANCELLED"}
    assert snapshot() == before and obj.data == mesh


def test_shared_curve_and_mode():
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    set_mode = pivot.set_mode
    def fail_reentry(mode):
        return {"CANCELLED"} if mode == "EDIT" else set_mode(mode)
    with patch.object(pivot, "set_mode", side_effect=fail_reentry):
        assert bpy.ops.mesh.quic_pivot_bottom() == {"CANCELLED"}
    assert bpy.context.mode == "OBJECT"
    bpy.ops.object.select_all(action="DESELECT")
    data = bpy.data.curves.new("Guide", "CURVE")
    data.dimensions = "3D"
    points = data.splines.new("POLY").points
    points.add(1)
    points[0].co = (2, 0, 4, 1)
    points[1].co = (4, 2, 6, 1)
    a = bpy.data.objects.new("Selected guide", data)
    b = bpy.data.objects.new("Shared guide", data)
    for guide in (a, b):
        bpy.context.collection.objects.link(guide)
    bpy.context.view_layer.objects.active = a
    a.select_set(True)
    b.location.x = 8
    bpy.context.view_layer.update()
    before = b.matrix_world @ points[0].co.to_3d()
    assert bpy.ops.mesh.quic_pivot_bottom() == {"FINISHED"}
    bpy.context.view_layer.update()
    assert a.data != data and b.data == data and b.matrix_world @ points[0].co.to_3d() == before


def test_corrupt_source(obj, root):
    material = bpy.data.materials.new("Broken source")
    material.use_nodes = True
    obj.data.materials.clear()
    obj.data.materials.append(material)
    tree = material.node_tree
    node = tree.nodes.new("ShaderNodeTexImage")
    tree.links.new(node.outputs["Color"], tree.nodes["Principled BSDF"].inputs["Base Color"])
    source = root / "broken.jpg"
    image = bpy.data.images.new("Source", width=8, height=8)
    image.filepath_raw = str(source)
    image.file_format = "JPEG"
    image.save()
    bpy.data.images.remove(image)
    node.image = bpy.data.images.load(str(source))
    source.write_bytes(b"")
    node.image.reload()
    output = root / "broken"
    bpy.context.window_manager.scene_texture_batch_save_directory = str(output)
    for _ in range(2):
        _, _, status = exporter.run_scene_batch_save(bpy.context, False, exporter.TARGET_OBJECT)
        assert status == {"CANCELLED"} and not list(output.iterdir())


def test_short_native_texture(obj, root):
    import numpy as np
    node = next(n for n in obj.active_material.node_tree.nodes if n.type == "TEX_IMAGE")
    image = bpy.data.images.new("Generated", width=256, height=256)
    pixels = np.random.default_rng(7).random(256*256*4, dtype=np.float32)
    image.pixels.foreach_set(pixels)
    node.image = image
    output = root / "short-texture"
    bpy.context.scene.scene_texture_batch_save_max_dimension = 512
    bpy.context.window_manager.scene_texture_batch_save_directory = str(output)
    with limit_file_size(2048):
        _, _, status = exporter.run_scene_batch_save(bpy.context, False, exporter.TARGET_OBJECT)
    assert status == {"CANCELLED"} and not list(output.iterdir())


modules = (exporter, tex_save, loc, pivot)
for module in modules:
    module.register()
try:
    cube = bpy.context.active_object
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        if os.name == "posix":
            test_short_writes(root)
        test_corrupt_source(cube, root)
        if os.name == "posix":
            test_short_native_texture(cube, root)
        test_ground_rollback(cube)
        test_shared_curve_and_mode()
finally:
    for module in reversed(modules):
        module.unregister()
print("Failure recovery regression checks passed")
