"""Run with Blender 4.5 LTS, --factory-startup and --python-exit-code 1."""
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import unquote

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ezy_quik_expoter as exporter
import ezy_tex_save as tex_save


def make_fixture(root):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for tile, color in [(1001, (1, 0, 0, 1)), (1002, (0, 1, 0, 1))]:
        image = bpy.data.images.new(str(tile), width=16, height=16)
        image.pixels[:] = list(color) * 256
        image.filepath_raw = str(root / f"Albedo.{tile}.png")
        image.file_format = "PNG"
        image.save()
        bpy.data.images.remove(image)
    image = bpy.data.images.load(str(root / "Albedo.1001.png"))
    image.source = "TILED"
    image.filepath = str(root / "Albedo.<UDIM>.png")
    image.reload()

    mesh = bpy.data.meshes.new("TwoTiles")
    mesh.from_pydata(
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0),
         (2, 0, 0), (3, 0, 0), (3, 1, 0), (2, 1, 0)],
        [], [(0, 1, 2, 3), (4, 5, 6, 7)],
    )
    uv = mesh.uv_layers.new()
    for face in mesh.polygons:
        for index, coord in zip(face.loop_indices, [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]):
            uv.data[index].uv = coord[0] + face.index, coord[1]
    obj = bpy.data.objects.new("TwoTiles", mesh)
    bpy.context.collection.objects.link(obj)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    material = bpy.data.materials.new("Tiles")
    material.use_nodes = True
    node = material.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = image
    material.node_tree.links.new(node.outputs["Color"], material.node_tree.nodes.get("Principled BSDF").inputs["Base Color"])
    mesh.materials.append(material)
    return image, node


def pixel(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        assert tuple(image.size) == (8, 8)
        return tuple(image.pixels[:3])
    finally:
        bpy.data.images.remove(image)


def check_gltf(path):
    model = json.loads(path.read_text())
    primitives = [primitive for mesh in model["meshes"] for primitive in mesh["primitives"]]
    assert len(primitives) == 2
    colors = set()
    for primitive in primitives:
        material = model["materials"][primitive["material"]]
        texture = model["textures"][material["pbrMetallicRoughness"]["baseColorTexture"]["index"]]
        colors.add(pixel(path.parent / unquote(model["images"][texture["source"]]["uri"])))
        accessor = model["accessors"][primitive["attributes"]["TEXCOORD_0"]]
        assert accessor["type"] == "VEC2" and accessor["componentType"] == 5126
        view = model["bufferViews"][accessor["bufferView"]]
        payload = (path.parent / unquote(model["buffers"][view["buffer"]]["uri"])).read_bytes()
        offset = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        for index in range(accessor["count"]):
            uv = struct.unpack_from("<ff", payload, offset + index * view.get("byteStride", 8))
            assert all(0 <= value <= 1 for value in uv), uv
    assert colors == {(1, 0, 0), (0, 1, 0)}, colors


def test_quick_save_tile(image, directory):
    directory.mkdir()
    wm = bpy.context.window_manager
    wm.quick_save_directory = str(directory)
    wm.quick_save_format = "PNG"
    wm.quick_save_size = "ORIGINAL"
    area = next(area for area in bpy.context.screen.areas if area.type == "VIEW_3D")
    original_area = area.type
    try:
        area.type = "IMAGE_EDITOR"
        region = next(region for region in area.regions if region.type == "WINDOW")
        with bpy.context.temp_override(area=area, region=region):
            area.spaces.active.image = image
            for index, expected in enumerate(((1, 0, 0), (0, 1, 0))):
                image.tiles.active_index = index
                path = directory / f"selected-{index}.png"
                assert bpy.ops.image.quick_save(target_path=str(path)) == {"FINISHED"}
                saved = bpy.data.images.load(str(path), check_existing=False)
                assert tuple(saved.size) == (16, 16) and tuple(saved.pixels[:3]) == expected
                bpy.data.images.remove(saved)
                assert image.tiles.active_index == index and area.spaces.active.image == image
    finally:
        area.type = original_area
        image.tiles.active_index = 0
    assert len(list(directory.iterdir())) == 2


exporter.register()
tex_save.register()
try:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        image, node = make_fixture(root)
        test_quick_save_tile(image, root / "quick-save")
        blocked = root / "fbx"
        bpy.context.window_manager.scene_texture_batch_save_directory = str(blocked)
        bpy.context.scene.scene_texture_batch_save_model_format = "FBX"
        assert bpy.ops.image.single_texture_model_save() == {"CANCELLED"}
        assert not list(blocked.iterdir())
        assert bpy.ops.image.single_texture_save_textures() == {"FINISHED"}
        assert len(list(blocked.glob("*.png"))) == 2
        uv_before = [tuple(loop.uv) for loop in bpy.context.object.data.uv_layers.active.data]
        bpy.context.scene.scene_texture_batch_save_max_dimension = 8
        bpy.context.scene.scene_texture_batch_save_model_format = "GLTF"
        output = root / "gltf"
        bpy.context.window_manager.scene_texture_batch_save_directory = str(output)
        before_images = set(bpy.data.images)
        assert bpy.ops.image.single_texture_model_save() == {"FINISHED"}
        check_gltf(next(output.glob("*.gltf")))
        assert node.image == image and set(bpy.data.images) == before_images
        assert uv_before == [tuple(loop.uv) for loop in bpy.context.object.data.uv_layers.active.data]

        # A failed model encoder must restore temporary image bindings as well.
        with patch.object(exporter, "export_selected_model", side_effect=RuntimeError("injected")):
            severity, message, _ = exporter.run_scene_batch_save(bpy.context, True, exporter.TARGET_OBJECT)
            assert severity != {"INFO"} and "injected" in message
        assert node.image == image and set(bpy.data.images) == before_images

        # Clean UDIM takes the file-backed path; packed/dirty UDIM preserves live pixels.
        for mode in ("clean", "packed", "dirty"):
            if mode == "packed":
                image.pack()
                assert image.packed_files
            elif mode == "dirty":
                image.unpack(method="REMOVE")
                assert not image.packed_files
                image.pixels[:] = [0, 0, 1, 1] * 256
                assert image.is_dirty
            directory = root / mode
            directory.mkdir()
            analysis = exporter.analyze_image_export(image, 8)
            exporter.publish_texture(image, str(directory / "test.<UDIM>.png"), analysis)
            assert pixel(directory / "test.1001.png") == ((0, 0, 1) if mode == "dirty" else (1, 0, 0))
            assert pixel(directory / "test.1002.png") == (0, 1, 0)
            assert node.image == image and set(bpy.data.images) == before_images

        # A publish failure after the first tile leaves no partial output set.
        directory = root / "failure"
        directory.mkdir()
        original = exporter.os.replace
        calls = []
        def fail_second(source, destination):
            calls.append(destination)
            if len(calls) == 2:
                raise OSError("injected publish failure")
            return original(source, destination)
        with patch.object(exporter.os, "replace", side_effect=fail_second):
            try:
                exporter.publish_texture(image, str(directory / "test.<UDIM>.png"), analysis)
            except OSError:
                pass
            else:
                raise AssertionError("Expected publish failure")
        assert not list(directory.iterdir())
finally:
    tex_save.unregister()
    exporter.unregister()
print("UDIM pixels, UVs, packed/dirty images and failure recovery passed")
