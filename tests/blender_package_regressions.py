"""Install the generated ZIP in isolated Blender user directories and exercise Go."""
from pathlib import Path
import platform
import os
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import bpy

assert os.environ.get("BLENDER_USER_SCRIPTS"), "Set an isolated BLENDER_USER_SCRIPTS for this installation test"
repo = Path(__file__).resolve().parents[1]
system = {"Linux": "linux", "Darwin": "darwin", "Windows": "windows"}[platform.system()]
machine = {"x86_64": "amd64", "AMD64": "amd64", "arm64": "arm64", "aarch64": "arm64"}[platform.machine()]
archive = repo / f"dist/{system}-{machine}/ezy_quik_expoter.zip"
if "--legacy-first" in sys.argv:
    with TemporaryDirectory() as directory:
        legacy = Path(directory) / "ezy_quik_expoter.py"
        legacy.write_text('bl_info = {"name": "Legacy fixture", "blender": (4, 5, 0), "category": "Image"}\n'
                          'def register(): pass\ndef unregister(): pass\n')
        bpy.ops.preferences.addon_install(filepath=str(legacy))
        bpy.ops.preferences.addon_enable(module="ezy_quik_expoter")
        bpy.ops.preferences.addon_disable(module="ezy_quik_expoter")
assert bpy.ops.preferences.addon_install(filepath=str(archive)) == {"FINISHED"}
assert bpy.ops.preferences.addon_enable(module="ezy_quik_expoter") == {"FINISHED"}
try:
    import ezy_quik_expoter as exporter
    assert Path(exporter.__file__).name == "ezy_quik_expoter.py"
    assert Path(exporter.__file__).resolve() != (repo / "ezy_quik_expoter.py")
    preferences = bpy.context.preferences.addons["ezy_quik_expoter"].preferences
    preferences.texture_backend = "GO"
    command = Path(exporter.texture_worker_path())
    assert command.is_file()
    assert command.is_relative_to(Path(exporter.__file__).parent / "_ezy_quik_expoter")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "input.png"
        image = bpy.data.images.new("Input", width=16, height=16)
        image.pixels[:] = [1, 0, 0, 1] * 256
        image.filepath_raw = str(path)
        image.file_format = "PNG"
        image.save()
        bpy.data.images.remove(image)
        image = bpy.data.images.load(str(path))
        image.colorspace_settings.name = "Non-Color"
        analysis = exporter.analyze_image_export(image, 8)
        # A missing or non-executable bundled worker would take this fallback.
        with patch.object(exporter, "save_image_copy", side_effect=AssertionError("Go did not run")):
            exporter.publish_texture(image, str(Path(directory) / "output.png"), analysis)
        decoded = bpy.data.images.load(str(Path(directory) / "output.png"), check_existing=False)
        assert tuple(decoded.size) == (8, 8)
        assert tuple(decoded.pixels[:3]) == (1, 0, 0)
finally:
    bpy.ops.preferences.addon_disable(module="ezy_quik_expoter")
print("Packaged add-on installation, preferences and bundled worker passed")
