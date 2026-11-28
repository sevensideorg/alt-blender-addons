"""Compare Go and Blender decoded PNG pixels. Run in Blender with -- --worker ... --output ..."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ezy_quik_expoter as exporter

parser = argparse.ArgumentParser()
parser.add_argument("--worker", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
args.worker = args.worker.resolve()
results = []
exporter.register()
try:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        width, height = 512, 320
        y, x = np.mgrid[:height, :width]
        rng = np.random.default_rng(1001)
        patterns = {}
        patterns["gradient"] = np.stack((x / (width-1), y / (height-1), np.zeros_like(x), np.ones_like(x)), axis=-1)
        checker = ((x // 7 + y // 7) % 2).astype(float)
        patterns["checker"] = np.stack((checker, checker, checker, np.ones_like(x)), axis=-1)
        patterns["noise"] = rng.random((height, width, 4))
        patterns["noise"][:, :, 3] = 1
        patterns["jpeg_noise"] = patterns["noise"].copy()
        patterns["half_alpha"] = np.broadcast_to([0.8, 0.4, 0.2, 0.5], (height, width, 4)).copy()
        patterns["alpha_edge"] = patterns["gradient"].copy()
        patterns["alpha_edge"][:, :, 3] = checker
        patterns["fractional"] = patterns["gradient"].copy()
        patterns["data"] = patterns["gradient"].copy()
        patterns["data"][:, :, 2] = 1
        for name, pixels in patterns.items():
            source = root / (name + ".png")
            image = bpy.data.images.new(name, width=width, height=height, alpha=True)
            image.pixels.foreach_set(pixels.astype(np.float32).reshape(-1))
            image.file_format = "PNG"
            image.filepath_raw = str(source)
            image.save()
            bpy.data.images.remove(image)
            image = bpy.data.images.load(str(source), check_existing=False)
            if name == "data":
                image.colorspace_settings.name = "Non-Color"
            maximum = 127 if name == "fractional" else 128
            file_format = "JPEG" if name == "jpeg_noise" else "PNG"
            extension = ".jpg" if file_format == "JPEG" else ".png"
            analysis = exporter.ImageExportAnalysis(file_format, extension, str(source), False, maximum, True)
            worker_used = False
            decoded = {}
            sizes = {}
            for backend in ("BLENDER", "GO"):
                if backend == "GO":
                    os.environ["EZY_TEXTURE_WORKER"] = str(args.worker)
                else:
                    os.environ.pop("EZY_TEXTURE_WORKER", None)
                output = root / f"{name}-{backend}{extension}"
                if backend == "GO":
                    worker_used = exporter.try_worker_resize(image, str(output), analysis)
                    if not worker_used:
                        os.environ.pop("EZY_TEXTURE_WORKER", None)
                        exporter.save_resized_image_copy(image, str(output), analysis)
                else:
                    exporter.save_resized_image_copy(image, str(output), analysis)
                output_image = bpy.data.images.load(str(output), check_existing=False)
                assert tuple(output_image.size) == ((127, 79) if name == "fractional" else (128, 80))
                values = np.empty(len(output_image.pixels), dtype=np.float32)
                output_image.pixels.foreach_get(values)
                decoded[backend] = values.reshape(-1, 4) * 255
                sizes[backend] = output.stat().st_size
                bpy.data.images.remove(output_image)
            diff = np.abs(decoded["GO"] - decoded["BLENDER"])
            result = dict(pattern=name, go_worker_used=worker_used, max_code_value_error=float(diff.max()),
                          rmse_code_values=float(np.sqrt(np.mean(diff**2))),
                          p99_code_value_error=float(np.quantile(diff, 0.99)), output_bytes=sizes)
            if file_format == "PNG":
                assert result["max_code_value_error"] <= 3, result
            assert worker_used == (name not in {"half_alpha", "alpha_edge", "fractional"}), result
            results.append(result)
            bpy.data.images.remove(image)
finally:
    os.environ.pop("EZY_TEXTURE_WORKER", None)
    exporter.unregister()
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(dict(blender=bpy.app.version_string, results=results), indent=2))
print(json.dumps(results, indent=2))
