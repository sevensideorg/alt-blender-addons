"""Run with blender -b --factory-startup --python-exit-code 1 -P tests/blender_regressions.py."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ezy_loc0 as loc
import ezy_quik_expoter as exporter
import ezy_quik_pivot as pivot
import ezy_tex_save as tex_save


def test_grounding(obj):
    parent = bpy.data.objects.new("Parent", None)
    bpy.context.collection.objects.link(parent)
    parent.location = (2, 3, 5)
    parent.rotation_euler.y = 0.5
    obj.parent = parent
    bpy.context.view_layer.update()
    assert bpy.ops.object.bottom_selected_location() == {"FINISHED"}
    bpy.context.view_layer.update()
    assert abs(loc.get_object_bottom_center_world_location(obj).z) < 1e-5
    assert pivot.get_object_bottom_center_world_location(parent) is None
    parent.select_set(True)
    assert bpy.ops.mesh.quic_pivot_bottom() == {"FINISHED"}
    assert set(bpy.context.selected_objects) == {parent, obj}
    parent.select_set(False)


def make_image(directory, name):
    path = directory / (name + ".png")
    image = bpy.data.images.new(name, width=8, height=8)
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)
    image = bpy.data.images.load(str(path))
    image.colorspace_settings.name = "Non-Color"
    return image


def test_export(obj, root):
    directory = root / "exports"
    wm = bpy.context.window_manager
    wm.scene_texture_batch_save_directory = str(directory)
    mat = bpy.data.materials.new("Shared")
    mat.use_nodes = True
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    other = obj.copy()
    bpy.context.collection.objects.link(other)
    other.select_set(False)
    tree = mat.node_tree
    shader = tree.nodes.get("Principled BSDF")
    group = bpy.data.node_groups.new("Channels", "ShaderNodeTree")
    instance = tree.nodes.new("ShaderNodeGroup")
    instance.node_tree = group
    output = group.nodes.new("NodeGroupOutput")
    images = []
    for label, dest in [("A", "Base Color"), ("B", "Emission Color")]:
        group.interface.new_socket(name=label, in_out="OUTPUT", socket_type="NodeSocketColor")
        node = group.nodes.new("ShaderNodeTexImage")
        node.image = make_image(root, label)
        images.append(node.image)
        group.links.new(node.outputs["Color"], output.inputs[label])
        tree.links.new(instance.outputs[label], shader.inputs[dest])

    assert set(exporter.collect_object_images(other)) == set(images)
    assert bpy.ops.image.single_texture_save_textures() == {"FINISHED"}
    assert len(list(directory.glob("*.png"))) == 2
    assert bpy.ops.image.single_texture_save_textures() == {"FINISHED"}
    assert len(list(directory.glob("*.png"))) == 2

    # Put a direct reference on the shader so the glTF material translator can
    # represent it. Keep the second output of the shared group connected.
    direct = tree.nodes.new("ShaderNodeTexImage")
    direct.image = images[0]
    tree.links.new(direct.outputs["Color"], shader.inputs["Base Color"])
    image = images[0]
    image.pixels[:] = [1, 0, 0, 1] * 64
    bpy.context.scene.scene_texture_batch_save_max_dimension = 2
    before_images = set(bpy.data.images)
    for fmt, extension in [("FBX", "fbx"), ("GLTF", "gltf")]:
        bpy.context.scene.scene_texture_batch_save_model_format = fmt
        assert bpy.ops.image.single_texture_model_save() == {"FINISHED"}
        path, = directory.glob("*." + extension)
        assert path.stat().st_size > 100
        if fmt == "GLTF":
            from urllib.parse import unquote
            data = json.loads(path.read_text())
            assert {entry["name"] for entry in data["nodes"]} >= {obj.name}
            color = data["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"]
            src = data["textures"][color["index"]]["source"]
            exported = directory / unquote(data["images"][src]["uri"])
            assert exported.resolve().parent == directory.resolve()
            decoded = bpy.data.images.load(str(exported), check_existing=False)
            try:
                assert tuple(decoded.size) == (2, 2)
                assert tuple(decoded.pixels[:3]) == (1, 0, 0), (exported, tuple(decoded.pixels[:4]), tuple(image.pixels[:4]))
            finally:
                bpy.data.images.remove(decoded)
        assert set(exporter.collect_object_images(other)) == set(images)
        assert set(bpy.data.images) == before_images
        assert bpy.context.view_layer.objects.active == obj
        assert bpy.context.selected_objects == [obj]
        assert image.is_dirty and tuple(image.size) == (8, 8)

    with patch.object(exporter, "export_selected_model", side_effect=RuntimeError("injected")):
        severity, message, _ = exporter.run_scene_batch_save(bpy.context, True, exporter.TARGET_OBJECT)
        assert severity != {"INFO"} and "injected" in message
    assert direct.image == image and set(bpy.data.images) == before_images


modules = (loc, pivot, exporter, tex_save)
for module in modules:
    module.register()
try:
    obj = bpy.context.active_object
    test_grounding(obj)
    with TemporaryDirectory() as root:
        test_export(obj, Path(root))
    assert tex_save.normalize_filename_base("CON.png") == "_CON"
    assert tex_save.normalize_filename_base("normal.png") == "normal"
finally:
    for module in reversed(modules):
        module.unregister()
print("All add-on regression checks passed")
