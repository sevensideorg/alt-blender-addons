# SPDX-License-Identifier: MIT
bl_info = {
    "name": "EZY Quik Expoter",
    "author": "ALT Tech",
    "license": "MIT",
    "version": (1, 11, 1),
    "blender": (4, 5, 0),
    "location": "View3D > Sidebar > Quik Exporter",
    "description": "Export collection or single-object textures and models",
    "category": "Image",
}

import filecmp
import glob
import os
import re
import json
import platform
import struct
import subprocess
import zlib
import shutil
from contextlib import ExitStack
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote, unquote

import numpy as np
from dataclasses import dataclass

import bpy
from bpy.props import EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel


WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
}

IMAGE_NODE_TYPES = {"TEX_IMAGE"}
SKIPPED_IMAGE_SOURCES = {"MOVIE", "SEQUENCE", "VIEWER"}
COLOR_EXPORT_FORMAT = "JPEG"
DATA_EXPORT_FORMAT = "PNG"
JPEG_QUALITY = 90
ALPHA_OPAQUE_THRESHOLD = 0.999999
DEFAULT_MAX_EXPORT_IMAGE_DIMENSION = 2048
OBJECT_NAME_LABEL_LIMIT = 2
TARGET_COLLECTION = "COLLECTION"
TARGET_OBJECT = "OBJECT"
MODEL_EXPORT_FORMAT_FBX = "FBX"
MODEL_EXPORT_FORMAT_GLTF = "GLTF"
MODEL_EXPORT_FORMAT_EXTENSIONS = {
    MODEL_EXPORT_FORMAT_FBX: ".fbx",
    MODEL_EXPORT_FORMAT_GLTF: ".gltf",
}
MODEL_EXPORT_FORMAT_ITEMS = (
    (MODEL_EXPORT_FORMAT_FBX, "FBX", "FBX file (choose glTF for UDIM textures)"),
    (MODEL_EXPORT_FORMAT_GLTF, "glTF", "glTF files"),
)
MODEL_EXPORTABLE_OBJECT_TYPES = {"MESH", "ARMATURE", "EMPTY"}
GLTF_EXPORT_IMAGE_FORMAT = "AUTO"
FBX_PATH_MODE = "AUTO"
REACHABLE_OUTPUT_NODE_TYPES = {"OUTPUT_MATERIAL", "GROUP_OUTPUT"}
EXPORTED_IMAGE_MARKER_KEY = "_collection_texture_batch_save_exported"
EXPORTED_IMAGE_SOURCE_BASE_NAME_KEY = "_collection_texture_batch_save_source_base_name"
KNOWN_IMAGE_EXTENSIONS = {
    ".bmp",
    ".cin",
    ".dpx",
    ".exr",
    ".hdr",
    ".jp2",
    ".jpg",
    ".jpeg",
    ".png",
    ".rgb",
    ".tga",
    ".tif",
    ".tiff",
    ".webp",
}
EXPORT_FORMAT_EXTENSIONS = {
    COLOR_EXPORT_FORMAT: ".jpg",
    DATA_EXPORT_FORMAT: ".png",
}
EXPORT_FORMAT_SOURCE_EXTENSIONS = {
    COLOR_EXPORT_FORMAT: {".jpg", ".jpeg"},
    DATA_EXPORT_FORMAT: {".png"},
}
ALPHALESS_IMAGE_EXTENSIONS = {".jpg", ".jpeg"}
LOSSLESS_IMAGE_FILE_FORMATS = {"HDR", "OPEN_EXR", "OPEN_EXR_MULTILAYER"}


@dataclass(frozen=True)
class ImageReference:
    stable_key: tuple
    object_names: tuple
    material: object
    group_path: tuple
    node_name: str
    image: object


@dataclass(frozen=True)
class ImageExportAnalysis:
    export_format: str
    extension: str
    source_path: str
    can_copy_source: bool
    max_dimension: int
    needs_resize: bool


def sanitize_filename(name):
    invalid_chars = '<>:"/\\|?*'
    sanitized = "".join("_" if char in invalid_chars else char for char in name).strip()
    sanitized = sanitized.rstrip(". ")
    if sanitized.partition(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
        sanitized = f"_{sanitized}"
    return sanitized


def strip_known_image_extension(name):
    root, ext = os.path.splitext(name)
    if ext.lower() in KNOWN_IMAGE_EXTENSIONS:
        return root
    return name


def strip_udim_suffix(name):
    if not name:
        return ""

    cleaned = name.replace("<UDIM>", "").replace("<udim>", "")
    cleaned = cleaned.rstrip("._- ")
    cleaned = re.sub(r"([._-])\d{4}$", "", cleaned)
    return cleaned.rstrip("._- ")


def resolve_image_source_path(image):
    raw_path = getattr(image, "filepath", "") or getattr(image, "filepath_raw", "")
    if not raw_path:
        return ""
    return bpy.path.abspath(raw_path, library=image.library)


def stored_original_image_base_name(image):
    if image is None:
        return ""

    try:
        stored_name = image.get(EXPORTED_IMAGE_SOURCE_BASE_NAME_KEY, "")
    except Exception:
        return ""

    if not stored_name:
        return ""

    return sanitize_filename(strip_known_image_extension(str(stored_name)))


def base_name_for_image(image):
    if image is None:
        return ""

    stored_base_name = stored_original_image_base_name(image)
    if stored_base_name:
        return stored_base_name

    if image.source == "TILED":
        # UDIM file paths need a template token, so keep the base name simple.
        source_path = resolve_image_source_path(image)
        raw_name = ""
        if source_path:
            raw_name = bpy.path.display_name_from_filepath(source_path)
        if not raw_name:
            raw_name = image.name
        base_name = sanitize_filename(strip_udim_suffix(strip_known_image_extension(raw_name)))
        return base_name

    source_path = resolve_image_source_path(image)
    if source_path:
        return sanitize_filename(bpy.path.display_name_from_filepath(source_path))

    return sanitize_filename(strip_known_image_extension(image.name))


def strip_repeated_object_label(texture_label, object_label):
    if not texture_label or not object_label:
        return texture_label

    prefix = f"{object_label}__"
    if texture_label.startswith(prefix):
        return texture_label[len(prefix):] or texture_label

    return texture_label


def base_name_for_references(references):
    object_names = []
    seen_object_names = set()

    for reference in references:
        for object_name in reference.object_names:
            if object_name in seen_object_names:
                continue
            seen_object_names.add(object_name)
            object_names.append(object_name)

    object_names = tuple(sorted(object_names, key=str.casefold))
    sanitized_object_names = []
    for name in object_names:
        sanitized_name = sanitize_filename(name)
        if sanitized_name:
            sanitized_object_names.append(sanitized_name)

    if len(sanitized_object_names) > OBJECT_NAME_LABEL_LIMIT:
        extra_count = len(sanitized_object_names) - OBJECT_NAME_LABEL_LIMIT
        sanitized_object_names = (
            sanitized_object_names[:OBJECT_NAME_LABEL_LIMIT] + [f"etc{extra_count}"]
        )

    object_label = "__".join(sanitized_object_names)
    image = references[0].image if references else None
    texture_label = base_name_for_image(image) if image else ""
    if image is not None and is_tool_exported_image(image) and not stored_original_image_base_name(image):
        texture_label = strip_repeated_object_label(texture_label, object_label)

    if object_label and texture_label:
        return f"{object_label}__{texture_label}"
    if object_label:
        return object_label
    if texture_label:
        return texture_label
    return "texture"


def datablock_key(datablock):
    try:
        return datablock.as_pointer()
    except ReferenceError:
        return id(datablock)


def is_tool_exported_image(image):
    if image is None:
        return False

    try:
        return bool(image.get(EXPORTED_IMAGE_MARKER_KEY, False))
    except Exception:
        return False


def export_format_for_image(image):
    colorspace_settings = getattr(image, "colorspace_settings", None)
    if colorspace_settings is not None and getattr(colorspace_settings, "is_data", False):
        return DATA_EXPORT_FORMAT
    if image.source == "TILED" or image_requires_lossless_export(image):
        return DATA_EXPORT_FORMAT
    has_transparent_pixels = image_has_transparent_pixels(image)
    if has_transparent_pixels is None:
        return DATA_EXPORT_FORMAT
    if has_transparent_pixels:
        return DATA_EXPORT_FORMAT
    return COLOR_EXPORT_FORMAT


def image_requires_lossless_export(image):
    if getattr(image, "is_float", False):
        return True

    return getattr(image, "file_format", "") in LOSSLESS_IMAGE_FILE_FORMATS


def image_has_transparent_pixels(image):
    if image_cannot_have_alpha(image) or (image.depth == 24 and not image.is_dirty):
        return False

    try:
        pixel_values = image.pixels
        pixel_count = len(pixel_values)
    except Exception:
        return None

    if pixel_count < 4:
        return False

    # Above 64 MiB keep alpha losslessly without materializing the full RGBA buffer.
    if pixel_count > 16 * 1024 * 1024:
        return None
    buffer = np.empty(pixel_count, dtype=np.float32)
    pixel_values.foreach_get(buffer)

    return buffer[3::4].min() < ALPHA_OPAQUE_THRESHOLD


def image_cannot_have_alpha(image):
    source_path = resolve_image_source_path(image)
    if not source_path:
        return False

    source_extension = os.path.splitext(source_path)[1].lower()
    return (
        getattr(image, "source", "") == "FILE"
        and not getattr(image, "is_dirty", False)
        and source_extension in ALPHALESS_IMAGE_EXTENSIONS
    )


def target_export_size(image, max_dimension):
    try:
        width, height = (int(image.size[0]), int(image.size[1]))
    except Exception:
        return 0, 0, False

    return scaled_size(width, height, max_dimension)


def scaled_size(width, height, max_dimension):
    if width <= 0 or height <= 0:
        return 0, 0, False

    if max_dimension <= 0:
        return width, height, False

    longest_edge = max(width, height)
    if longest_edge <= max_dimension:
        return width, height, False

    scale = max_dimension / float(longest_edge)
    export_width = max(1, min(max_dimension, int(round(width * scale))))
    export_height = max(1, min(max_dimension, int(round(height * scale))))
    return export_width, export_height, True


def png_metadata(path):
    """Return width, height and possible transparency without decoding IDAT."""
    try:
        with open(path, "rb") as stream:
            header = stream.read(33)
            if (len(header) != 33 or header[:8] != b"\x89PNG\r\n\x1a\n"
                    or header[8:16] != b"\x00\x00\x00\x0dIHDR"
                    or zlib.crc32(header[12:29]) != struct.unpack(">I", header[29:33])[0]
                    or header[24] != 8 or header[25] not in {2, 6}):
                return None
            width, height = struct.unpack(">II", header[16:24])
            if not width or not height:
                return None
            if header[25] == 6:
                return width, height, True
            # RGB PNGs can specify a transparent color anywhere before IDAT.
            while len(chunk := stream.read(8)) == 8:
                length, kind = struct.unpack(">I4s", chunk)
                if kind == b"tRNS":
                    return width, height, True
                if kind == b"IDAT":
                    return width, height, False
                stream.seek(length + 4, os.SEEK_CUR)
    except OSError:
        pass
    return None


def clean_file_image(image):
    return image.source in {"FILE", "TILED"} and not image.is_dirty and not image.packed_files


def analyze_image_export(image, max_dimension):
    source_path = resolve_image_source_path(image)
    header = png_metadata(source_path) if clean_file_image(image) else None
    if image.source == "TILED":
        export_format, needs_resize = DATA_EXPORT_FORMAT, True
    elif header and header[0] * header[1] > 4 * 1024 * 1024:
        preserve = header[2] or image.colorspace_settings.is_data
        export_format = DATA_EXPORT_FORMAT if preserve else COLOR_EXPORT_FORMAT
        needs_resize = max(header[:2]) > max_dimension > 0
    else:
        export_format = export_format_for_image(image)
        _, _, needs_resize = target_export_size(image, max_dimension)
    return ImageExportAnalysis(
        export_format=export_format,
        extension=EXPORT_FORMAT_EXTENSIONS.get(export_format, ".png"),
        source_path=source_path,
        can_copy_source=(
            image.source == "FILE"
            and image.packed_file is None
            and not image.is_dirty
            and not needs_resize
            and source_file_matches_export_format(source_path, export_format)
        ),
        max_dimension=max_dimension,
        needs_resize=needs_resize,
    )


def source_file_matches_export_format(source_path, export_format):
    if not source_path:
        return False

    source_extension = os.path.splitext(source_path)[1].lower()
    return source_extension in EXPORT_FORMAT_SOURCE_EXTENSIONS.get(export_format, set())


def ensure_directory(directory):
    resolved_directory = bpy.path.abspath(directory)
    if not resolved_directory:
        return ""

    try:
        if os.path.exists(resolved_directory):
            if not os.path.isdir(resolved_directory):
                raise RuntimeError(f"Output path is not a directory: {resolved_directory}")
        else:
            os.makedirs(resolved_directory, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(
            f"Could not prepare output directory: {resolved_directory} ({exc})"
        ) from exc

    return resolved_directory


def get_active_object(context):
    active_object = getattr(context, "active_object", None)
    if active_object is not None:
        return active_object

    return getattr(context, "object", None)


def target_export_base_name(target):
    target_name = getattr(target, "name", "") or "target"
    base_name = sanitize_filename(target_name)
    return base_name or "target"


def normalize_output_filepath(filepath):
    return os.path.normcase(os.path.abspath(filepath))


# Only clean, file-backed inputs can be reused across operators. Store no Blender
# objects here: opening another .blend can invalidate every RNA handle.
_export_cache = {}


def file_stamp(path):
    try:
        stat = os.stat(path)
        return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except OSError:
        return None


def cache_identity(image, directory, basename, max_dimension):
    if image.source != "FILE" or image.packed_file or image.is_dirty:
        return None
    source = normalize_output_filepath(resolve_image_source_path(image))
    stamp = file_stamp(source)
    if stamp is None:
        return None
    return (normalize_output_filepath(directory), basename, source, stamp, max_dimension,
            image.colorspace_settings.name, image.alpha_mode, texture_backend_key())


class OutputPathAllocator:
    def __init__(self, output_directory):
        self.output_directory = output_directory
        self.reserved_paths = set()

    def _is_taken(self, filepath):
        return os.path.exists(filepath) or normalize_output_filepath(filepath) in self.reserved_paths

    def _reserve(self, filepath):
        self.reserved_paths.add(normalize_output_filepath(filepath))
        return filepath

    def _reserve_many(self, filepaths):
        for filepath in filepaths:
            self.reserved_paths.add(normalize_output_filepath(filepath))

    def _udim_pattern(self, filepath):
        root, suffix = filepath.split(".<UDIM>", 1)
        return f"{glob.escape(root)}.[0-9][0-9][0-9][0-9]{glob.escape(suffix)}"

    def _is_tiled_taken(self, filepath):
        if os.path.exists(filepath) or normalize_output_filepath(filepath) in self.reserved_paths:
            return True
        return bool(glob.glob(self._udim_pattern(filepath)))

    def allocate_regular(self, filepath):
        candidate = filepath
        if not self._is_taken(candidate):
            return self._reserve(candidate)

        root, ext = os.path.splitext(filepath)
        index = 1
        while True:
            candidate = f"{root}_{index:03d}{ext}"
            if not self._is_taken(candidate):
                return self._reserve(candidate)
            index += 1

    def allocate_with_related_extensions(self, filepath, related_extensions):
        root, ext = os.path.splitext(filepath)
        index = 0

        while True:
            suffix = "" if index == 0 else f"_{index:03d}"
            candidate = f"{root}{suffix}{ext}"
            candidate_root, _ = os.path.splitext(candidate)
            related_paths = tuple(
                f"{candidate_root}{related_extension}"
                for related_extension in related_extensions
            )
            candidate_paths = (candidate,) + related_paths

            if not any(self._is_taken(candidate_path) for candidate_path in candidate_paths):
                self._reserve_many(candidate_paths)
                return candidate

            index += 1

    def allocate_tiled(self, filepath):
        candidate = filepath
        if not self._is_tiled_taken(candidate):
            return self._reserve(candidate)

        root, suffix = filepath.split(".<UDIM>", 1)
        index = 1
        while True:
            candidate = f"{root}_{index:03d}.<UDIM>{suffix}"
            if not self._is_tiled_taken(candidate):
                return self._reserve(candidate)
            index += 1

    def allocate(self, base_name, image, extension):
        base_name = base_name or "texture"

        if image.source == "TILED":
            path = os.path.join(self.output_directory, f"{base_name}.<UDIM>{extension}")
            return self.allocate_tiled(path)

        return self.allocate_regular(os.path.join(self.output_directory, f"{base_name}{extension}"))


def resolve_target_collection(context):
    scene = getattr(context, "scene", None)
    if scene is None:
        return None

    selected_collection = getattr(scene, "scene_texture_batch_save_collection", None)
    if selected_collection is not None:
        try:
            _ = selected_collection.name
            return selected_collection
        except ReferenceError:
            pass

    return scene.collection


def iter_collection_objects(collection, *, include_instances=False):
    pending = [collection]
    seen_collections = set()
    seen_objects = set()
    while pending:
        current = pending.pop()
        if current is None or current in seen_collections:
            continue
        seen_collections.add(current)
        pending.extend(current.children)
        for obj in current.objects:
            if obj in seen_objects:
                continue
            seen_objects.add(obj)
            yield obj
            if include_instances and obj.instance_type == "COLLECTION":
                pending.append(obj.instance_collection)


def iter_active_output_nodes(node_tree):
    if node_tree is None:
        return ()

    active_output_nodes = []
    fallback_output_nodes = []

    for node in node_tree.nodes:
        if node.type not in REACHABLE_OUTPUT_NODE_TYPES:
            continue

        fallback_output_nodes.append(node)
        if getattr(node, "is_active_output", False):
            active_output_nodes.append(node)

    return active_output_nodes or fallback_output_nodes


def iter_linked_input_sockets(node):
    for socket in getattr(node, "inputs", ()):
        if getattr(socket, "is_linked", False):
            yield socket


def resolve_group_output_input_socket(group_tree, outer_output_socket):
    outer_identifier = getattr(outer_output_socket, "identifier", "") or getattr(
        outer_output_socket, "name", ""
    )
    outer_name = getattr(outer_output_socket, "name", "")

    for output_node in iter_active_output_nodes(group_tree):
        for socket in output_node.inputs:
            if getattr(socket, "identifier", "") == outer_identifier:
                return socket

        for socket in output_node.inputs:
            if socket.name == outer_name:
                return socket

    return None


def iter_image_node_references(node_tree):
    # A group output maps to an internal socket; a group input leads back out
    # to the corresponding instance. Include the instance path in the visit key.
    pending = [((), socket) for output in iter_active_output_nodes(node_tree)
               for socket in iter_linked_input_sockets(output)]
    visited = set()
    while pending:
        parents, socket = pending.pop()
        for link in socket.links:
            node = link.from_node
            output = link.from_socket
            key = (parents, output)
            if key in visited:
                continue
            visited.add(key)
            if node.type in IMAGE_NODE_TYPES and node.image:
                yield tuple(group.name for group in parents), node, node.image
            if node.type == "GROUP" and node.node_tree:
                inner = resolve_group_output_input_socket(node.node_tree, output)
                if inner and node not in parents:
                    pending.append((parents + (node,), inner))
            elif node.type == "GROUP_INPUT" and parents:
                for outer in parents[-1].inputs:
                    if outer.identifier == output.identifier and outer.is_linked:
                        pending.append((parents[:-1], outer))
                        break
            else:
                pending.extend((parents, input_socket) for input_socket in iter_linked_input_sockets(node))


def collect_image_references_from_objects(objects):
    # Traverse each shared material once, independent of the number of mesh instances.
    materials = {}
    for obj in objects or ():
        for slot in obj.material_slots:
            mat = slot.material
            if mat and mat.use_nodes and mat.node_tree:
                materials.setdefault(mat, set()).add(obj.name)

    result = []
    for material, names in materials.items():
        object_names = tuple(sorted(names, key=str.casefold))
        seen = set()
        for group_path, node, image in iter_image_node_references(material.node_tree):
            key = (group_path, node.name)
            if key in seen:
                continue
            seen.add(key)
            result.append(ImageReference(
                stable_key=(material.name_full, *key, object_names),
                object_names=object_names, material=material, group_path=group_path,
                node_name=node.name, image=image,
            ))

    return result


def collect_collection_image_references(collection):
    if collection is None:
        return []

    return collect_image_references_from_objects(iter_collection_objects(collection, include_instances=True))


def collect_object_image_references(obj):
    if obj is None:
        return []

    if obj.instance_type == "COLLECTION":
        return collect_image_references_from_objects(chain(
            (obj,), iter_collection_objects(obj.instance_collection, include_instances=True),
        ))
    return collect_image_references_from_objects((obj,))


def collect_images_from_references(references):
    unique_images = []
    seen_image_keys = set()

    for reference in references:
        image_key = datablock_key(reference.image)
        if image_key in seen_image_keys:
            continue
        seen_image_keys.add(image_key)
        unique_images.append(reference.image)

    return unique_images


def collect_collection_images(collection):
    return collect_images_from_references(collect_collection_image_references(collection))


def collect_object_images(obj):
    return collect_images_from_references(collect_object_image_references(obj))


def collect_model_export_objects_from_objects(objects):
    export_objects = []
    seen_object_keys = set()

    if objects is None:
        return export_objects

    for obj in objects:
        if getattr(obj, "type", "") not in MODEL_EXPORTABLE_OBJECT_TYPES:
            continue

        object_key = datablock_key(obj)
        if object_key in seen_object_keys:
            continue

        seen_object_keys.add(object_key)
        export_objects.append(obj)

    return export_objects


def collect_collection_model_export_objects(collection):
    if collection is None:
        return []

    return collect_model_export_objects_from_objects(iter_collection_objects(collection))


def collect_object_model_export_objects(obj):
    if obj is None:
        return []

    return collect_model_export_objects_from_objects((obj,))


def group_image_references_by_image(references):
    grouped_references = {}
    reference_order = []

    for reference in references:
        image_key = datablock_key(reference.image)
        if image_key not in grouped_references:
            grouped_references[image_key] = []
            reference_order.append(image_key)
        grouped_references[image_key].append(reference)

    grouped_jobs = []
    for image_key in reference_order:
        grouped_job_references = tuple(
            sorted(grouped_references[image_key], key=lambda item: item.stable_key)
        )
        grouped_jobs.append(grouped_job_references)

    return grouped_jobs


def build_model_output_path(target, output_directory, model_export_format, allocator):
    extension = MODEL_EXPORT_FORMAT_EXTENSIONS.get(model_export_format)
    if extension is None:
        raise RuntimeError(f"Unsupported model export format: {model_export_format}")

    base_name = target_export_base_name(target)
    filepath = os.path.join(output_directory, f"{base_name}{extension}")
    if model_export_format == MODEL_EXPORT_FORMAT_GLTF:
        return allocator.allocate_with_related_extensions(filepath, (".bin",))

    return allocator.allocate_regular(filepath)


def iter_texture_groups(references):
    groups = [(base_name_for_references(refs), refs)
              for refs in group_image_references_by_image(references)]
    return sorted(groups, key=lambda group: (group[0], group[1][0].stable_key))


def validate_export_objects(context, export_objects):
    view_layer = context.view_layer
    available = set(view_layer.objects)
    # Validate before changing selection; RNA name lookup is linear in large layers.
    for obj in export_objects:
        if obj not in available or not obj.visible_get(view_layer=view_layer):
            raise RuntimeError(f"Object is unavailable in the active view layer: {obj.name}")


def select_export_objects(context, export_objects):
    for obj in context.selected_objects:
        obj.select_set(False)
    for obj in export_objects:
        obj.select_set(True)
        if not obj.select_get():
            raise RuntimeError(f"Could not select object: {obj.name}")
    context.view_layer.objects.active = export_objects[0]


def ensure_export_operator_finished(result, label):
    if result is None or "FINISHED" not in result:
        raise RuntimeError(f"{label} export did not finish")


def export_fbx_model(output_path):
    if not hasattr(bpy.ops.export_scene, "fbx"):
        raise RuntimeError("FBX exporter is unavailable")

    result = bpy.ops.export_scene.fbx(
        filepath=output_path,
        use_selection=True,
        bake_anim=False,
        path_mode=FBX_PATH_MODE,
        axis_forward="-Z",
        axis_up="Y",
    )
    ensure_export_operator_finished(result, "FBX")


def export_gltf_model(output_path, has_udim=False):
    if not hasattr(bpy.ops.export_scene, "gltf"):
        raise RuntimeError("glTF exporter is unavailable")

    result = bpy.ops.export_scene.gltf(
        filepath=output_path,
        export_format="GLTF_SEPARATE",
        use_selection=True,
        export_apply=True,
        export_animations=False,
        export_cameras=False,
        export_lights=False,
        export_image_format=GLTF_EXPORT_IMAGE_FORMAT,
        # Blender 4.5 must split UDIM materials per tile and encode their images.
        export_keep_originals=not has_udim,
        will_save_settings=False,
    )
    ensure_export_operator_finished(result, "glTF")


def export_selected_model(output_path, model_export_format, has_udim=False):
    if model_export_format == MODEL_EXPORT_FORMAT_FBX:
        export_fbx_model(output_path)
        return

    if model_export_format == MODEL_EXPORT_FORMAT_GLTF:
        export_gltf_model(output_path, has_udim=has_udim)
        return

    raise RuntimeError(f"Unsupported model export format: {model_export_format}")


def publish_new_files(files, *, use_creation_mode=False):
    # Exclusive creation protects other exporters. Roll back only files this
    # operation reserved. Callers put the model last, after its dependencies.
    with ExitStack() as rollback:
        for staged, destination in files:
            with open(destination, "xb"):
                pass
            rollback.callback(os.remove, destination)
            if use_creation_mode:
                shutil.copymode(destination, staged)
            os.replace(staged, destination)
        rollback.pop_all()


def staged_gltf_files(staged, destination):
    with staged.open(encoding="utf-8") as stream:
        model = json.load(stream)
    directory = destination.parent
    allocator = OutputPathAllocator(str(directory))
    files = []
    relocated = {}
    for entry in model.get("buffers", []) + model.get("images", []):
        uri = entry.get("uri", "")
        if not uri or uri.startswith("data:"):
            continue
        source = (staged.parent / unquote(uri)).resolve()
        if not source.is_file() or source.stat().st_size == 0:
            raise RuntimeError(f"Missing glTF resource: {uri}")
        if "byteLength" in entry and source.stat().st_size != entry["byteLength"]:
            raise RuntimeError(f"Incomplete glTF buffer: {uri}")
        if source not in relocated:
            if source.is_relative_to(staged.parent):
                candidate = directory / source.name
                if entry.get("mimeType") in {"image/png", "image/jpeg"}:
                    fmt = "PNG" if entry["mimeType"] == "image/png" else "JPEG"
                    validate_image_file(str(source), fmt)
                if candidate.is_file() and filecmp.cmp(source, candidate, shallow=False):
                    final = candidate
                else:
                    final = Path(allocator.allocate_regular(str(candidate)))
                    files.append((source, final))
            elif source.is_relative_to(directory):
                final = source  # A texture already published by this operator.
            else:
                raise RuntimeError(f"glTF resource outside the export directory: {uri}")
            relocated[source] = quote(final.relative_to(directory).as_posix())
        entry["uri"] = relocated[source]
    with staged.open("w", encoding="utf-8") as stream:
        json.dump(model, stream, ensure_ascii=False, separators=(",", ":"))
    return [*files, (staged, destination)]


def stage_and_publish_model(output_path, model_export_format, has_udim):
    destination = Path(output_path).resolve()
    if model_export_format == MODEL_EXPORT_FORMAT_FBX:
        # FBX bakes both absolute and relative texture paths. Its temporary
        # file must be in the final directory for both forms to stay valid.
        with NamedTemporaryFile(dir=destination.parent, prefix=".ezy-", suffix=".fbx", delete=False) as temp:
            staged = Path(temp.name)
        try:
            export_selected_model(str(staged), model_export_format, has_udim=has_udim)
            with staged.open("rb") as stream:
                stream.seek(-16, os.SEEK_END)
                if stream.read() != bytes.fromhex("f85a8c6adef5d97eece90ce3758f290b"):
                    raise RuntimeError("Incomplete FBX file")
            # NamedTemporaryFile starts owner-only. Publish with normal export permissions.
            publish_new_files([(staged, destination)], use_creation_mode=True)
        finally:
            staged.unlink(missing_ok=True)
    else:
        with TemporaryDirectory(dir=destination.parent) as directory:
            staged = Path(directory) / destination.name
            export_selected_model(str(staged), model_export_format, has_udim=has_udim)
            publish_new_files(staged_gltf_files(staged, destination))


def export_target_model(
    context, target, export_objects, output_directory, model_export_format, has_udim=False
):
    if not export_objects:
        raise RuntimeError(
            f"No exportable model objects were found in {getattr(target, 'name', 'target')}"
        )

    allocator = OutputPathAllocator(output_directory)
    output_path = build_model_output_path(
        target,
        output_directory,
        model_export_format,
        allocator,
    )

    selected_objects = tuple(context.selected_objects)
    active_object = context.view_layer.objects.active
    try:
        select_export_objects(context, export_objects)
        stage_and_publish_model(output_path, model_export_format, has_udim)
    finally:
        for obj in context.selected_objects:
            obj.select_set(False)
        for obj in selected_objects:
            obj.select_set(True)
        context.view_layer.objects.active = active_object

    return output_path


def bind_exported_image(stack, refs, output_path):
    source = refs[0].image
    load_path = output_path
    if source.source == "TILED":
        load_path = output_path.replace("<UDIM>", str(source.tiles[0].number))
    image = bpy.data.images.load(load_path, check_existing=False)
    stack.callback(bpy.data.images.remove, image)
    if source.source == "TILED":
        image.source = "TILED"
        image.filepath = output_path
        image.reload()
    image.colorspace_settings.name = source.colorspace_settings.name
    image.alpha_mode = source.alpha_mode
    for ref in refs:
        tree = ref.material.node_tree
        for name in ref.group_path:
            tree = tree.nodes[name].node_tree
        node = tree.nodes[ref.node_name]
        if node.image == image:
            continue
        previous = node.image
        node.image = image
        stack.callback(setattr, node, "image", previous)


def validate_image_file(path, file_format, expected_size=None, max_dimension=None):
    # Blender can report a successful save after a short write. Check the
    # on-disk container and read the saved image through a fresh datablock.
    signature, trailer = {
        "PNG": (b"\x89PNG\r\n\x1a\n", b"\x00\x00\x00\x00IEND\xaeB\x60\x82"),
        "JPEG": (b"\xff\xd8", b"\xff\xd9"),
    }[file_format]
    with open(path, "rb") as stream:
        if stream.read(len(signature)) != signature:
            raise RuntimeError(f"Invalid {file_format} file: {os.path.basename(path)}")
        stream.seek(-len(trailer), os.SEEK_END)
        if stream.read() != trailer:
            raise RuntimeError(f"Incomplete {file_format} file: {os.path.basename(path)}")
    probe = bpy.data.images.load(path, check_existing=False)
    try:
        size = tuple(probe.size)
        if (min(size) <= 0 or probe.file_format != file_format
                or (expected_size is not None and size != expected_size)
                or (max_dimension is not None and max(size) > max_dimension)):
            raise RuntimeError(f"Invalid {file_format} dimensions {size}: {os.path.basename(path)}")
    finally:
        bpy.data.images.remove(probe)


def save_image_copy(image, path, file_format):
    original_format = image.file_format
    try:
        image.file_format = file_format
        options = dict(filepath=path, quality=JPEG_QUALITY if file_format == "JPEG" else 0)
        image.save(**options, save_copy=True)
        if file_format in {"PNG", "JPEG"} and image.source != "TILED":
            validate_image_file(path, file_format, tuple(image.size))
    finally:
        image.file_format = original_format


def texture_worker_path():
    override = os.environ.get("EZY_TEXTURE_WORKER")
    if override:
        return os.path.abspath(override)
    addon = bpy.context.preferences.addons.get(__name__)
    if addon is None or addon.preferences.texture_backend != "GO":
        return ""
    configured = addon.preferences.texture_worker
    if configured:
        return bpy.path.abspath(configured)
    system = {"Linux": "linux", "Windows": "windows", "Darwin": "darwin"}.get(platform.system())
    machine = {"x86_64": "amd64", "AMD64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine())
    suffix = ".exe" if system == "windows" else ""
    path = os.path.join(os.path.dirname(__file__), "_ezy_quik_expoter", "bin", f"{system}-{machine}", "ezy-texture-worker" + suffix)
    # Python ZIP extraction may discard Unix executable bits.
    if os.name != "nt" and os.path.isfile(path) and not os.access(path, os.X_OK):
        try:
            os.chmod(path, os.stat(path).st_mode | 0o100)
        except OSError:
            pass
    return path


def texture_backend_key():
    path = texture_worker_path()
    return ("GO", path, file_stamp(path)) if path else ("BLENDER",)


def worker_expected_size(image, source, maximum):
    header = png_metadata(source)
    if header:
        return scaled_size(header[0], header[1], maximum)[:2]
    if image.source != "TILED":
        return target_export_size(image, maximum)[:2]
    tile = bpy.data.images.load(source, check_existing=False)
    try:
        return target_export_size(tile, maximum)[:2]
    finally:
        bpy.data.images.remove(tile)


def try_worker_resize(image, output_path, analysis):
    command = texture_worker_path()
    if not command or not clean_file_image(image) or image.alpha_mode != "STRAIGHT":
        return False
    if image.colorspace_settings.name not in {"sRGB", "Non-Color"}:
        return False
    numbers = [tile.number for tile in image.tiles] if image.source == "TILED" else [0]
    completed = []
    succeeded = False
    try:
        for number in numbers:
            source = analysis.source_path.replace("<UDIM>", str(number))
            destination = output_path.replace("<UDIM>", str(number))
            stamp = os.stat(source)
            job = dict(version=1, source=source, destination=destination,
                       max_dimension=analysis.max_dimension, format=analysis.export_format,
                       quality=JPEG_QUALITY, color_space=image.colorspace_settings.name,
                       source_size=stamp.st_size, source_mtime_ns=stamp.st_mtime_ns)
            if os.path.lexists(destination):
                raise RuntimeError("worker destination already exists")
            completed.append(destination)
            process = subprocess.run([command], input=json.dumps(job), text=True,
                                     capture_output=True, timeout=120, check=False)
            if process.returncode != 0:
                raise RuntimeError(process.stderr.strip() or "worker failed")
            result = json.loads(process.stdout)
            if result["version"] != 1 or result["format"] != analysis.export_format:
                raise RuntimeError("worker returned an unsupported response")
            if (not os.path.isfile(destination) or min(result["width"], result["height"]) <= 0
                    or max(result["width"], result["height"]) > analysis.max_dimension):
                raise RuntimeError("worker returned invalid output")
            expected = worker_expected_size(image, source, analysis.max_dimension)
            if (result["width"], result["height"]) != expected:
                raise RuntimeError("worker returned unexpected dimensions")
            validate_image_file(destination, analysis.export_format, expected)
        succeeded = True
        return True
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f"[EZY Quik Expoter] Go worker fallback: {exc}")
        return False
    finally:
        # Roll back a partially completed tile set before the Blender fallback.
        if not succeeded:
            for destination in completed:
                if os.path.isfile(destination):
                    os.remove(destination)


def save_resized_image_copy(image, output_path, analysis):
    # Serialize the live buffer before scaling. Image.copy() drops unsaved edits.
    # EXR keeps float values; PNG keeps byte pixels and alpha losslessly.
    if try_worker_resize(image, output_path, analysis):
        return
    with TemporaryDirectory() as directory:
        tiled = image.source == "TILED"
        source_tiles = [analysis.source_path.replace("<UDIM>", str(tile.number))
                        for tile in image.tiles] if tiled else [analysis.source_path]
        if clean_file_image(image) and all(os.path.isfile(path) for path in source_tiles):
            template = analysis.source_path
        else:
            intermediate_format = "OPEN_EXR" if image.is_float else "PNG"
            extension = ".exr" if image.is_float else ".png"
            template = os.path.join(directory, ("source.<UDIM>" if tiled else "source") + extension)
            save_image_copy(image, template, intermediate_format)
        for number in ([tile.number for tile in image.tiles] if tiled else [0]):
            temp = bpy.data.images.load(template.replace("<UDIM>", str(number)), check_existing=False)
            try:
                temp.colorspace_settings.name = image.colorspace_settings.name
                temp.alpha_mode = image.alpha_mode
                width, height, resize = target_export_size(temp, analysis.max_dimension)
                if resize:
                    temp.scale(width, height)
                save_image_copy(temp, output_path.replace("<UDIM>", str(number)), analysis.export_format)
            finally:
                bpy.data.images.remove(temp)


def export_image(image, output_path, analysis):
    if analysis.can_copy_source:
        if not os.path.isfile(analysis.source_path):
            raise RuntimeError(f"Source file not found: {analysis.source_path}")
        shutil.copy2(analysis.source_path, output_path)
        validate_image_file(output_path, analysis.export_format, max_dimension=analysis.max_dimension)
        return

    if image.source in SKIPPED_IMAGE_SOURCES:
        raise RuntimeError(f"Unsupported image source: {image.source}")

    if image.source == "TILED" and ".<UDIM>" not in output_path:
        raise RuntimeError("UDIM export path is missing the <UDIM> token")

    if analysis.needs_resize or image.source == "TILED":
        save_resized_image_copy(image, output_path, analysis)
        return

    save_image_copy(image, output_path, analysis.export_format)


def publish_texture(image, path, analysis):
    # Validate every tile in staging before publishing the set.
    directory = os.path.dirname(path)
    with TemporaryDirectory(dir=directory) as staging:
        staged = os.path.join(staging, os.path.basename(path))
        export_image(image, staged, analysis)
        numbers = [tile.number for tile in image.tiles] if image.source == "TILED" else [0]
        publish_new_files([(staged.replace("<UDIM>", str(number)), path.replace("<UDIM>", str(number)))
                           for number in numbers])


def build_export_summary(saved_count, target_name, model_output_path):
    if saved_count and model_output_path:
        return (
            f"Saved {saved_count} texture(s) from {target_name} "
            f"and exported model to {model_output_path}"
        )

    if saved_count:
        return f"Saved {saved_count} texture(s) from {target_name}"

    if model_output_path:
        return f"Exported model to {model_output_path}"

    return f"Saved {saved_count} texture(s) from {target_name}"


def run_scene_batch_save(context, include_model, target_kind=TARGET_COLLECTION):
    directory = context.window_manager.scene_texture_batch_save_directory
    if not directory:
        return {"ERROR"}, "No directory", {"CANCELLED"}

    max_dimension = context.scene.scene_texture_batch_save_max_dimension
    if max_dimension < 1:
        return {"ERROR"}, "Invalid max size", {"CANCELLED"}

    model_export_format = context.scene.scene_texture_batch_save_model_format

    try:
        output_directory = ensure_directory(directory)
    except RuntimeError as exc:
        return {"ERROR"}, str(exc), {"CANCELLED"}

    if not output_directory:
        return {"ERROR"}, "Invalid directory", {"CANCELLED"}

    if target_kind == TARGET_OBJECT:
        target = get_active_object(context)
        if target is None:
            return {"ERROR"}, "No active object", {"CANCELLED"}
        target_name = getattr(target, "name", "") or "target"
        references = collect_object_image_references(target)
        model_objects = collect_object_model_export_objects(target) if include_model else []
    else:
        target = resolve_target_collection(context)
        if target is None:
            return {"ERROR"}, "No collection", {"CANCELLED"}
        target_name = getattr(target, "name", "") or "collection"
        references = collect_collection_image_references(target)
        model_objects = collect_collection_model_export_objects(target) if include_model else []

    if include_model and not model_objects:
        return {"WARNING"}, "No exportable model objects", {"CANCELLED"}
    if not references and not model_objects:
        return {"WARNING"}, "Nothing to export", {"CANCELLED"}

    has_udim = any(ref.image.source == "TILED" for ref in references)
    if include_model:
        if has_udim and model_export_format == MODEL_EXPORT_FORMAT_FBX:
            return ({"WARNING"}, "FBX does not preserve UDIM tile assignments. "
                    "Choose glTF or Save Textures.", {"CANCELLED"})
        try:
            validate_export_objects(context, model_objects)
        except RuntimeError as exc:
            return {"WARNING"}, str(exc), {"CANCELLED"}

    allocator = OutputPathAllocator(output_directory)
    saved = 0
    reused = 0
    failures = []
    outputs = []
    model_path = None
    for basename, refs in iter_texture_groups(references):
        image = refs[0].image
        key = cache_identity(image, output_directory, basename, max_dimension)
        cached = _export_cache.get(key)
        if cached and file_stamp(cached[0]) == cached[1]:
            outputs.append((refs, cached[0]))
            reused += 1
            continue
        try:
            analysis = analyze_image_export(image, max_dimension)
            # A scene saved by an older version can already reference its exported file.
            if (key and is_tool_exported_image(image) and analysis.can_copy_source
                    and os.path.isfile(analysis.source_path)
                    and normalize_output_filepath(os.path.dirname(analysis.source_path))
                    == normalize_output_filepath(output_directory)):
                validate_image_file(analysis.source_path, analysis.export_format, max_dimension=max_dimension)
                outputs.append((refs, analysis.source_path))
                reused += 1
                continue
            path = allocator.allocate(basename, image, analysis.extension)
            publish_texture(image, path, analysis)
        except Exception as exc:
            failures.append(f"{image.name}: {exc}")
            continue
        outputs.append((refs, path))
        saved += 1
        stamp = file_stamp(path)
        if key and stamp:
            _export_cache[key] = (path, stamp)

    if include_model and not failures:
        try:
            with ExitStack() as stack:
                for refs, output_path in outputs:
                    bind_exported_image(stack, refs, output_path)
                model_path = export_target_model(
                    context, target, model_objects, output_directory, model_export_format,
                    has_udim=has_udim,
                )
        except Exception as exc:
            failures.append(f"Model: {exc}")

    summary = build_export_summary(saved, target_name, model_path)
    if reused:
        summary += f" (reused: {reused})"
    if failures:
        if include_model and model_path is None:
            summary += "; model not exported"
        summary += f"; {len(failures)} failed: {failures[0]}"
        if include_model:
            return {"WARNING"}, summary, {"CANCELLED"}
        if not saved:
            return {"ERROR"}, summary, {"CANCELLED"}
        return {"WARNING"}, summary, {"FINISHED"}
    return {"INFO"}, summary, {"FINISHED"}


class TEXTURE_OT_scene_batch_save(Operator):
    bl_idname = "image.scene_texture_batch_save"
    bl_label = "Save Textures & Model"
    bl_description = "Export collection textures and model"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        report_type, report_message, operator_result = run_scene_batch_save(
            context,
            include_model=True,
        )
        self.report(report_type, report_message)

        return operator_result


class TEXTURE_OT_scene_batch_save_textures(Operator):
    bl_idname = "image.scene_texture_batch_save_textures"
    bl_label = "Save Textures"
    bl_description = "Export collection textures"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        report_type, report_message, operator_result = run_scene_batch_save(
            context,
            include_model=False,
        )
        self.report(report_type, report_message)
        return operator_result


class TEXTURE_OT_single_object_batch_save_textures(Operator):
    bl_idname = "image.single_texture_save_textures"
    bl_label = "Single Save Textures"
    bl_description = "Export active object textures"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        report_type, report_message, operator_result = run_scene_batch_save(
            context,
            include_model=False,
            target_kind=TARGET_OBJECT,
        )
        self.report(report_type, report_message)
        return operator_result


class TEXTURE_OT_single_object_batch_save(Operator):
    bl_idname = "image.single_texture_model_save"
    bl_label = "Single Tex & Model"
    bl_description = "Export active object textures and model"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        report_type, report_message, operator_result = run_scene_batch_save(
            context,
            include_model=True,
            target_kind=TARGET_OBJECT,
        )
        self.report(report_type, report_message)
        return operator_result


class TEXTURE_PT_scene_batch_save(Panel):
    bl_label = "Quik Exporter"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Quik Exporter"

    @classmethod
    def poll(cls, context):
        return context.scene is not None

    def draw(self, context):
        layout = self.layout
        wm = context.window_manager
        scene = context.scene
        directory = wm.scene_texture_batch_save_directory

        active_object = get_active_object(context)
        target_collection = resolve_target_collection(context)
        # RNA graph traversal and filesystem checks belong to the export operator.
        has_directory = bool(directory)


        layout.prop(scene, "scene_texture_batch_save_collection", text="Collection")
        layout.prop(scene, "scene_texture_batch_save_max_dimension", text="Max Size")
        layout.prop(scene, "scene_texture_batch_save_model_format", text="Model")
        layout.label(
            text=f"Target: {target_collection.name}" if target_collection else "Target: unavailable",
            icon="OUTLINER_COLLECTION",
        )
        layout.label(
            text=f"Object: {active_object.name}" if active_object else "Object: unavailable",
            icon="OBJECT_DATA",
        )
        layout.prop(wm, "scene_texture_batch_save_directory", text="Directory")


        row = layout.row()
        row.enabled = has_directory and target_collection is not None
        row.operator(TEXTURE_OT_scene_batch_save_textures.bl_idname, icon="FILE_TICK")

        row = layout.row()
        row.enabled = has_directory and active_object is not None
        row.operator(TEXTURE_OT_single_object_batch_save_textures.bl_idname, icon="FILE_TICK")

        row = layout.row()
        row.enabled = has_directory and target_collection is not None
        row.operator(TEXTURE_OT_scene_batch_save.bl_idname, icon="EXPORT")

        row = layout.row()
        row.enabled = has_directory and active_object is not None
        row.operator(TEXTURE_OT_single_object_batch_save.bl_idname, icon="OBJECT_DATA")


class QuikExporterPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    texture_backend: EnumProperty(
        name="Texture Processing",
        items=(("BLENDER", "Blender", "Use Blender image processing"),
               ("GO", "Go (Experimental)", "Use the worker for supported file images")),
        default="BLENDER",
    )
    texture_worker: StringProperty(
        name="Worker Executable", subtype="FILE_PATH",
        description="Optional override for the bundled worker", default="",
    )

    def draw(self, context):
        self.layout.prop(self, "texture_backend")
        if self.texture_backend == "GO":
            self.layout.prop(self, "texture_worker")
            self.layout.label(text="Opaque PNG/JPEG integer downscale; fast lossless PNG compression.")
            self.layout.label(text="Unsupported images use Blender.")


classes = (
    QuikExporterPreferences,
    TEXTURE_OT_scene_batch_save_textures,
    TEXTURE_OT_single_object_batch_save_textures,
    TEXTURE_OT_scene_batch_save,
    TEXTURE_OT_single_object_batch_save,
    TEXTURE_PT_scene_batch_save,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    if hasattr(bpy.types.Scene, "scene_texture_batch_save_collection"):
        del bpy.types.Scene.scene_texture_batch_save_collection
    if hasattr(bpy.types.Scene, "scene_texture_batch_save_max_dimension"):
        del bpy.types.Scene.scene_texture_batch_save_max_dimension
    if hasattr(bpy.types.Scene, "scene_texture_batch_save_model_format"):
        del bpy.types.Scene.scene_texture_batch_save_model_format
    if hasattr(bpy.types.WindowManager, "scene_texture_batch_save_directory"):
        del bpy.types.WindowManager.scene_texture_batch_save_directory

    bpy.types.Scene.scene_texture_batch_save_collection = PointerProperty(
        name="Collection",
        description="Target collection",
        type=bpy.types.Collection,
    )
    bpy.types.Scene.scene_texture_batch_save_max_dimension = IntProperty(
        name="Max Size",
        description="Max texture size",
        default=DEFAULT_MAX_EXPORT_IMAGE_DIMENSION,
        min=1,
        soft_min=256,
        soft_max=8192,
        subtype="PIXEL",
    )
    bpy.types.Scene.scene_texture_batch_save_model_format = EnumProperty(
        name="Model",
        description="Model format",
        items=MODEL_EXPORT_FORMAT_ITEMS,
        default=MODEL_EXPORT_FORMAT_FBX,
    )
    bpy.types.WindowManager.scene_texture_batch_save_directory = StringProperty(
        name="Directory",
        description="Output directory",
        subtype="DIR_PATH",
        default="",
    )


def unregister():
    _export_cache.clear()
    if hasattr(bpy.types.Scene, "scene_texture_batch_save_collection"):
        del bpy.types.Scene.scene_texture_batch_save_collection
    if hasattr(bpy.types.Scene, "scene_texture_batch_save_max_dimension"):
        del bpy.types.Scene.scene_texture_batch_save_max_dimension
    if hasattr(bpy.types.Scene, "scene_texture_batch_save_model_format"):
        del bpy.types.Scene.scene_texture_batch_save_model_format
    if hasattr(bpy.types.WindowManager, "scene_texture_batch_save_directory"):
        del bpy.types.WindowManager.scene_texture_batch_save_directory

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
