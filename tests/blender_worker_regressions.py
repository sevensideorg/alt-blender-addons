"""Run with Blender 4.5 and EZY_TEXTURE_WORKER pointing to the built worker."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
import zlib

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ezy_quik_expoter as exporter


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png_file(path, width, height, color, transparent_rgb=None):
    compressor = zlib.compressobj()
    payload = bytearray()
    row = b"\0" + bytes(color) * width
    for _ in range(height):
        payload.extend(compressor.compress(row))
    payload.extend(compressor.flush())
    transparency = chunk(b"tRNS", struct.pack(">HHH", *transparent_rgb)) if transparent_rgb else b""
    color_type = {3: 2, 4: 6}[len(color)]
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)) + transparency +
                     chunk(b"IDAT", bytes(payload)) + chunk(b"IEND", b""))


exporter.register()
try:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / "large.png"
        png_file(path, 8192, 4096, (255, 0, 0, 255))
        image = bpy.data.images.load(str(path), check_existing=False)
        assert not image.has_data, "fixture must be lazily loaded"
        assert exporter.cache_identity(image, str(root), "large", 2048)
        analysis = exporter.analyze_image_export(image, 2048)
        assert analysis.needs_resize and analysis.export_format == "PNG"
        assert not image.has_data, "metadata analysis decoded the large PNG"
        image.scale(32, 16)
        assert image.is_dirty
        assert exporter.cache_identity(image, str(root), "large", 2048) is None
        bpy.data.images.remove(image)

        for transparent in (False, True):
            path = root / f"large-rgb-{transparent}.png"
            rgb = (255, 0, 0)
            png_file(path, 2049, 2049, rgb, rgb if transparent else None)
            image = bpy.data.images.load(str(path), check_existing=False)
            analysis = exporter.analyze_image_export(image, 683)
            assert analysis.export_format == ("PNG" if transparent else "JPEG")
            assert not image.has_data
            if transparent:
                for backend in ("GO", "BLENDER"):
                    destination = root / f"rgba-{backend}.png"
                    worker = os.environ["EZY_TEXTURE_WORKER"] if backend == "GO" else ""
                    with patch.dict(os.environ, EZY_TEXTURE_WORKER=worker):
                        exporter.publish_texture(image, str(destination), analysis)
                    decoded = bpy.data.images.load(str(destination), check_existing=False)
                    assert tuple(decoded.size) == (683, 683) and decoded.pixels[3] == 0
                    bpy.data.images.remove(decoded)
            bpy.data.images.remove(image)

        # Reject hidden or unlinked targets before touching the original selection.
        original = tuple(bpy.context.selected_objects)
        hidden = bpy.data.objects.new("Hidden", None)
        bpy.context.collection.objects.link(hidden)
        hidden.hide_set(True)
        unlinked = bpy.data.objects.new("Unlinked", None)
        for target in (hidden, unlinked):
            try:
                exporter.validate_export_objects(bpy.context, [target])
            except RuntimeError:
                pass
            else:
                raise AssertionError("unavailable target was accepted")
            assert tuple(bpy.context.selected_objects) == original

        for tile, color in [(1001, (255, 0, 0, 255)), (1002, (0, 255, 0, 255))]:
            png_file(root / f"tile.{tile}.png", 16, 16, color)
        image = bpy.data.images.load(str(root / "tile.1001.png"))
        image.source = "TILED"
        image.filepath = str(root / "tile.<UDIM>.png")
        image.reload()
        analysis = exporter.analyze_image_export(image, 8)
        real_run = subprocess.run
        calls = []
        def timeout_second(*args, **kwargs):
            calls.append(args)
            if len(calls) == 2:
                job = json.loads(kwargs["input"])
                Path(job["destination"]).write_bytes(b"interrupted")
                raise subprocess.TimeoutExpired(args[0], 120)
            return real_run(*args, **kwargs)
        output = root / "output"
        output.mkdir()
        with patch.object(exporter.subprocess, "run", side_effect=timeout_second):
            exporter.publish_texture(image, str(output / "test.<UDIM>.png"), analysis)
        assert len(calls) == 2
        for tile, expected in [(1001, (1, 0, 0)), (1002, (0, 1, 0))]:
            decoded = bpy.data.images.load(str(output / f"test.{tile}.png"), check_existing=False)
            assert tuple(decoded.size) == (8, 8)
            assert tuple(decoded.pixels[:3]) == expected
            bpy.data.images.remove(decoded)
        # A malformed success response must not publish the worker's incorrect pixels.
        invalid_output = root / "invalid"
        invalid_output.mkdir()
        def invalid_response(*args, **kwargs):
            job = json.loads(kwargs["input"])
            png_file(Path(job["destination"]), 8, 8, (0, 0, 0, 255))
            return SimpleNamespace(returncode=0, stdout=json.dumps(
                dict(version=1, format="PNG", width=8, height=0)), stderr="")
        with patch.object(exporter.subprocess, "run", side_effect=invalid_response):
            exporter.publish_texture(image, str(invalid_output / "test.<UDIM>.png"), analysis)
        decoded = bpy.data.images.load(str(invalid_output / "test.1001.png"), check_existing=False)
        assert tuple(decoded.pixels[:3]) == (1, 0, 0)
        bpy.data.images.remove(decoded)
        def truncated_success(*args, **kwargs):
            job = json.loads(kwargs["input"])
            Path(job["destination"]).touch()
            return SimpleNamespace(returncode=0, stdout=json.dumps(
                dict(version=1, format="PNG", width=8, height=8)), stderr="")

        with patch.object(exporter.subprocess, "run", side_effect=truncated_success):
            exporter.publish_texture(image, str(output / "recover.<UDIM>.png"), analysis)
        for number, expected in ((1001, (1, 0, 0)), (1002, (0, 1, 0))):
            decoded = bpy.data.images.load(str(output / f"recover.{number}.png"), check_existing=False)
            assert tuple(decoded.size) == (8, 8) and tuple(decoded.pixels[:3]) == expected
            bpy.data.images.remove(decoded)
        assert image.source == "TILED" and not image.is_dirty
finally:
    exporter.unregister()
print("Lazy metadata, unavailable selection, worker timeout and tile rollback passed")
