# SPDX-License-Identifier: MIT
bl_info = {
    "name": "EZY Quik Expoter",
    "author": "ALT Tech",
    "license": "MIT",
    "version": (1, 8, 2),
    "blender": (4, 5, 0),
    "location": "View3D > Sidebar > Quik Exporter",
    "description": "Export collection or single-object textures and models",
    "category": "Image",
}

import glob
import os
import re
import shutil
from array import array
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
    (MODEL_EXPORT_FORMAT_FBX, "FBX", "FBX file"),
    (MODEL_EXPORT_FORMAT_GLTF, "glTF", "glTF files"),
)
MODEL_EXPORTABLE_OBJECT_TYPES = {"MESH", "ARMATURE", "EMPTY"}
GLTF_EXPORT_IMAGE_FORMAT = "AUTO"
FBX_PATH_MODE = "AUTO"
REACHABLE_OUTPUT_NODE_TYPES = {"OUTPUT_MATERIAL", "GROUP_OUTPUT"}
EXPORTED_IMAGE_MARKER_KEY = "_collection_texture_batch_save_exported"
EXPORTED_IMAGE_OUTPUT_PATH_KEY = "_collection_texture_batch_save_output_path"
EXPORTED_IMAGE_SOURCE_BASE_NAME_KEY = "_collection_texture_batch_save_source_base_name"
EXPORTED_IMAGE_REPORT_LIMIT = 3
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


DEBUG_LOG = False


def debug_log(message):
    if DEBUG_LOG:
        print(f"[EZY Quik Expoter] {message}")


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
    export_width: int
    export_height: int
    needs_resize: bool


@dataclass(frozen=True)
class ImageExportJob:
    reference: ImageReference
    references: tuple
    analysis: ImageExportAnalysis
    output_base_name: str
    output_path: str


def sanitize_filename(name):
    invalid_chars = '<>:"/\\|?*'
    sanitized = "".join("_" if char in invalid_chars else char for char in name).strip()
    sanitized = sanitized.rstrip(". ")
    if sanitized.upper() in WINDOWS_RESERVED_NAMES:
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
    return bpy.path.abspath(raw_path)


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


def mark_image_as_tool_exported(image, output_path, source_base_name=""):
    if image is None:
        return

    try:
        image[EXPORTED_IMAGE_MARKER_KEY] = True
        image[EXPORTED_IMAGE_OUTPUT_PATH_KEY] = bpy.path.abspath(output_path)
        if source_base_name:
            image[EXPORTED_IMAGE_SOURCE_BASE_NAME_KEY] = source_base_name
    except Exception:
        pass


def collect_tool_exported_images(images):
    exported_images = []
    seen_image_keys = set()

    for image in images:
        if not is_tool_exported_image(image):
            continue

        image_key = datablock_key(image)
        if image_key in seen_image_keys:
            continue

        seen_image_keys.add(image_key)
        exported_images.append(image)

    return exported_images


def format_reported_image_names(images, limit=EXPORTED_IMAGE_REPORT_LIMIT):
    image_names = [image.name for image in images[:limit]]
    remaining = len(images) - len(image_names)
    if remaining > 0:
        image_names.append(f"+{remaining} more")
    return ", ".join(image_names)


def export_format_for_image(image):
    colorspace_settings = getattr(image, "colorspace_settings", None)
    if colorspace_settings is not None and getattr(colorspace_settings, "is_data", False):
        return DATA_EXPORT_FORMAT
    if image_requires_lossless_export(image):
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
    if image_cannot_have_alpha(image):
        return False

    try:
        pixel_values = image.pixels
        pixel_count = len(pixel_values)
    except Exception:
        return None

    if pixel_count < 4:
        return False

    buffer = array("f", [0.0]) * pixel_count
    pixel_values.foreach_get(buffer)

    for alpha in buffer[3::4]:
        if alpha < ALPHA_OPAQUE_THRESHOLD:
            return True

    return False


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


def analyze_image_export(image, analysis_cache, max_dimension):
    image_key = (datablock_key(image), max_dimension)
    cached_analysis = analysis_cache.get(image_key)
    if cached_analysis is not None:
        return cached_analysis

    export_format = export_format_for_image(image)
    source_path = resolve_image_source_path(image)
    export_width, export_height, needs_resize = target_export_size(image, max_dimension)
    analysis = ImageExportAnalysis(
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
        export_width=export_width,
        export_height=export_height,
        needs_resize=needs_resize,
    )
    analysis_cache[image_key] = analysis
    return analysis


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


def collection_export_base_name(collection):
    return target_export_base_name(collection)


def normalize_output_filepath(filepath):
    return os.path.normcase(os.path.abspath(filepath))


def marked_image_output_path(image):
    if image is None:
        return ""

    try:
        output_path = image.get(EXPORTED_IMAGE_OUTPUT_PATH_KEY, "")
    except Exception:
        return ""

    if not output_path:
        return ""

    return bpy.path.abspath(output_path)


def is_same_output_directory(filepath, output_directory):
    if not filepath or not output_directory:
        return False

    return normalize_output_filepath(os.path.dirname(filepath)) == normalize_output_filepath(
        output_directory
    )


def is_reusable_exported_image(image, output_directory):
    if not is_tool_exported_image(image):
        return False

    output_path = marked_image_output_path(image)
    if not output_path or not os.path.isfile(output_path):
        return False

    return is_same_output_directory(output_path, output_directory)


def collect_reusable_exported_images(images, output_directory):
    exported_images = []
    seen_image_keys = set()

    for image in images:
        if not is_reusable_exported_image(image, output_directory):
            continue

        image_key = datablock_key(image)
        if image_key in seen_image_keys:
            continue

        seen_image_keys.add(image_key)
        exported_images.append(image)

    return exported_images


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


def iter_collection_objects(collection):
    stack = [collection]
    visited_collections = set()
    visited_objects = set()

    while stack:
        current_collection = stack.pop()
        if current_collection is None:
            continue

        try:
            collection_key = current_collection.as_pointer()
        except ReferenceError:
            continue

        if collection_key in visited_collections:
            continue

        visited_collections.add(collection_key)

        for obj in current_collection.objects:
            try:
                object_key = obj.as_pointer()
            except ReferenceError:
                continue

            if object_key in visited_objects:
                continue

            visited_objects.add(object_key)
            yield obj

        for child_collection in current_collection.children:
            stack.append(child_collection)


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


def iter_image_node_references_from_socket(
    input_socket,
    group_path,
    active_tree_keys,
    visited_node_keys,
):
    if input_socket is None or not getattr(input_socket, "is_linked", False):
        return

    for link in input_socket.links:
        yield from iter_image_node_references_from_node(
            link.from_node,
            link.from_socket,
            group_path,
            active_tree_keys,
            visited_node_keys,
        )


def iter_image_node_references_from_node(
    node,
    output_socket,
    group_path,
    active_tree_keys,
    visited_node_keys,
):
    try:
        node_key = node.as_pointer()
    except ReferenceError:
        return

    if node_key in visited_node_keys:
        return

    visited_node_keys.add(node_key)

    if node.type in IMAGE_NODE_TYPES:
        image = getattr(node, "image", None)
        if image is not None:
            yield group_path, node, image
        return

    if node.type == "GROUP":
        sub_tree = getattr(node, "node_tree", None)
        if sub_tree is None:
            return

        inner_socket = resolve_group_output_input_socket(sub_tree, output_socket)
        if inner_socket is None:
            return

        yield from iter_image_node_references(
            sub_tree,
            group_path + (node.name,),
            active_tree_keys,
            start_socket=inner_socket,
        )
        return

    for input_socket in iter_linked_input_sockets(node):
        yield from iter_image_node_references_from_socket(
            input_socket,
            group_path,
            active_tree_keys,
            visited_node_keys,
        )


def iter_image_node_references(
    node_tree,
    group_path=(),
    active_tree_keys=None,
    start_socket=None,
):
    if node_tree is None:
        return

    if active_tree_keys is None:
        active_tree_keys = set()

    try:
        tree_key = node_tree.as_pointer()
    except ReferenceError:
        return

    if tree_key in active_tree_keys:
        return

    next_active_tree_keys = set(active_tree_keys)
    next_active_tree_keys.add(tree_key)

    visited_node_keys = set()
    if start_socket is not None:
        for reference in iter_image_node_references_from_socket(
            start_socket,
            group_path,
            next_active_tree_keys,
            visited_node_keys,
        ):
            yield reference
        return

    for output_node in iter_active_output_nodes(node_tree):
        for input_socket in iter_linked_input_sockets(output_node):
            for reference in iter_image_node_references_from_socket(
                input_socket,
                group_path,
                next_active_tree_keys,
                visited_node_keys,
            ):
                yield reference


def iter_image_nodes(node_tree):
    for _, _, image in iter_image_node_references(node_tree):
        yield image


def reference_key(material, group_path, node_name):
    return datablock_key(material), group_path, node_name


def collect_image_references_from_objects(objects):
    references = {}
    reference_order = []

    if objects is None:
        return []

    for obj in objects:
        for material_slot in obj.material_slots:
            material = material_slot.material
            if material is None or not material.use_nodes or material.node_tree is None:
                continue

            for group_path, node, image in iter_image_node_references(material.node_tree):
                key = reference_key(material, group_path, node.name)
                if key not in references:
                    references[key] = {
                        "material": material,
                        "group_path": group_path,
                        "node_name": node.name,
                        "image": image,
                        "object_names": [],
                    }
                    reference_order.append(key)

                object_names = references[key]["object_names"]
                if obj.name not in object_names:
                    object_names.append(obj.name)

    result = []
    for key in reference_order:
        reference_data = references[key]
        object_names = tuple(sorted(reference_data["object_names"], key=str.casefold))
        stable_key = (
            getattr(reference_data["material"], "name_full", "") or getattr(reference_data["material"], "name", ""),
            reference_data["group_path"],
            reference_data["node_name"],
            object_names,
        )
        result.append(
            ImageReference(
                stable_key=stable_key,
                object_names=object_names,
                material=reference_data["material"],
                group_path=reference_data["group_path"],
                node_name=reference_data["node_name"],
                image=reference_data["image"],
            )
        )

    return result


def collect_collection_image_references(collection):
    if collection is None:
        return []

    return collect_image_references_from_objects(iter_collection_objects(collection))


def collect_object_image_references(obj):
    if obj is None:
        return []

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


def collect_exported_images_from_references(references):
    return collect_tool_exported_images(reference.image for reference in references)


def split_references_by_export_state(references, output_directory):
    pending_references = []
    exported_references = []

    for reference in references:
        if is_reusable_exported_image(reference.image, output_directory):
            exported_references.append(reference)
            continue

        pending_references.append(reference)

    return pending_references, exported_references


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


def build_output_path(base_name, image, allocator, extension):
    return allocator.allocate(base_name, image, extension)


def build_model_output_path(target, output_directory, model_export_format, allocator):
    extension = MODEL_EXPORT_FORMAT_EXTENSIONS.get(model_export_format)
    if extension is None:
        raise RuntimeError(f"Unsupported model export format: {model_export_format}")

    base_name = target_export_base_name(target)
    filepath = os.path.join(output_directory, f"{base_name}{extension}")
    if model_export_format == MODEL_EXPORT_FORMAT_GLTF:
        return allocator.allocate_with_related_extensions(filepath, (".bin",))

    return allocator.allocate_regular(filepath)


def build_export_jobs(references, output_directory, max_dimension):
    analysis_cache = {}
    jobs = []
    allocator = OutputPathAllocator(output_directory)

    for grouped_references in sorted(
        group_image_references_by_image(references),
        key=lambda items: (
            base_name_for_references(items),
            items[0].stable_key,
        ),
    ):
        reference = grouped_references[0]
        analysis = analyze_image_export(reference.image, analysis_cache, max_dimension)
        output_base_name = base_name_for_references(grouped_references)
        jobs.append(
            ImageExportJob(
                reference=reference,
                references=grouped_references,
                analysis=analysis,
                output_base_name=output_base_name,
                output_path=build_output_path(
                    output_base_name,
                    reference.image,
                    allocator,
                    analysis.extension,
                ),
            )
        )

    return jobs


def describe_reference(reference):
    object_label = ", ".join(sorted(reference.object_names, key=str.casefold))
    material_label = getattr(reference.material, "name_full", "") or reference.material.name
    if reference.group_path:
        return f"{object_label} / {material_label} / {' > '.join(reference.group_path)} / {reference.node_name}"
    return f"{object_label} / {material_label} / {reference.node_name}"


def save_selection_state(context):
    view_layer = getattr(context, "view_layer", None)
    if view_layer is None:
        return (), None

    selected_objects = []
    for obj in view_layer.objects:
        try:
            if obj.select_get():
                selected_objects.append(obj)
        except Exception:
            continue

    active_object = getattr(view_layer.objects, "active", None)
    return tuple(selected_objects), active_object


def restore_selection_state(context, selected_objects, active_object):
    view_layer = getattr(context, "view_layer", None)
    if view_layer is None:
        return

    for obj in view_layer.objects:
        try:
            obj.select_set(False)
        except Exception:
            continue

    for obj in selected_objects:
        try:
            obj.select_set(True)
        except Exception:
            continue

    if active_object is not None:
        try:
            view_layer.objects.active = active_object
        except Exception:
            pass


def select_export_objects(context, export_objects):
    if not export_objects:
        raise RuntimeError("No exportable model objects were found")

    view_layer = getattr(context, "view_layer", None)
    if view_layer is None:
        raise RuntimeError("No view layer is available for model export")

    for obj in view_layer.objects:
        try:
            obj.select_set(False)
        except Exception:
            continue

    for obj in export_objects:
        try:
            obj.select_set(True)
        except Exception:
            continue

    try:
        view_layer.objects.active = export_objects[0]
    except Exception:
        pass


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


def export_gltf_model(output_path):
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
        export_keep_originals=True,
        will_save_settings=False,
    )
    ensure_export_operator_finished(result, "glTF")


def export_selected_model(output_path, model_export_format):
    if model_export_format == MODEL_EXPORT_FORMAT_FBX:
        export_fbx_model(output_path)
        return

    if model_export_format == MODEL_EXPORT_FORMAT_GLTF:
        export_gltf_model(output_path)
        return

    raise RuntimeError(f"Unsupported model export format: {model_export_format}")


def export_target_model(context, target, export_objects, output_directory, model_export_format):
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

    selected_objects, active_object = save_selection_state(context)
    try:
        select_export_objects(context, export_objects)
        export_selected_model(output_path, model_export_format)
    finally:
        restore_selection_state(context, selected_objects, active_object)

    return output_path


def load_exported_image(output_path, source_image):
    loaded_image = bpy.data.images.load(output_path, check_existing=True)

    try:
        loaded_image.reload()
    except Exception:
        pass

    source_colorspace_settings = getattr(source_image, "colorspace_settings", None)
    if source_colorspace_settings is not None:
        loaded_colorspace_settings = getattr(loaded_image, "colorspace_settings", None)
        if loaded_colorspace_settings is not None:
            source_colorspace_name = getattr(source_colorspace_settings, "name", "")
            if source_colorspace_name:
                try:
                    loaded_colorspace_settings.name = source_colorspace_name
                except Exception:
                    pass

    source_alpha_mode = getattr(source_image, "alpha_mode", None)
    if source_alpha_mode is not None and hasattr(loaded_image, "alpha_mode"):
        try:
            loaded_image.alpha_mode = source_alpha_mode
        except Exception:
            pass

    mark_image_as_tool_exported(
        loaded_image,
        output_path,
        source_base_name=base_name_for_image(source_image),
    )

    return loaded_image


def resolve_material_reference_node(reference, prepared_group_paths):
    material = reference.material
    node_tree = material.node_tree
    group_path = reference.group_path

    if node_tree is None:
        raise RuntimeError(f"Material has no node tree: {material.name}")

    if group_path:
        material_key = datablock_key(material)

        for index, group_name in enumerate(group_path, start=1):
            path_key = (material_key, group_path[:index])
            cached_tree = prepared_group_paths.get(path_key)
            if cached_tree is not None:
                node_tree = cached_tree
                continue

            group_node = node_tree.nodes.get(group_name)
            if group_node is None or group_node.type != "GROUP":
                raise RuntimeError(f"Group node not found: {group_name}")

            source_tree = getattr(group_node, "node_tree", None)
            if source_tree is None:
                raise RuntimeError(f"Group node has no node tree: {group_name}")

            # Copy nested group trees so rewiring stays scoped to this material.
            copied_tree = source_tree.copy()
            group_node.node_tree = copied_tree
            prepared_group_paths[path_key] = copied_tree
            node_tree = copied_tree

    node = node_tree.nodes.get(reference.node_name)
    if node is None or node.type not in IMAGE_NODE_TYPES:
        raise RuntimeError(f"Image node not found: {reference.node_name}")

    return node


def replace_material_image_reference(reference, output_path, prepared_group_paths):
    loaded_image = load_exported_image(output_path, reference.image)
    target_node = resolve_material_reference_node(reference, prepared_group_paths)
    target_node.image = loaded_image


def save_resized_image_copy(image, output_path, analysis):
    temp_image = image.copy()
    try:
        temp_image.scale(analysis.export_width, analysis.export_height)
        temp_image.file_format = analysis.export_format
        temp_image.save(
            filepath=output_path,
            quality=JPEG_QUALITY if analysis.export_format == COLOR_EXPORT_FORMAT else 0,
            save_copy=True,
        )
    finally:
        bpy.data.images.remove(temp_image)


def export_image(image, output_path, analysis):
    if analysis.can_copy_source:
        if not os.path.isfile(analysis.source_path):
            raise RuntimeError(f"Source file not found: {analysis.source_path}")
        shutil.copy2(analysis.source_path, output_path)
        return

    if image.source in SKIPPED_IMAGE_SOURCES:
        raise RuntimeError(f"Unsupported image source: {image.source}")

    if image.source == "TILED" and ".<UDIM>" not in output_path:
        raise RuntimeError("UDIM export path is missing the <UDIM> token")

    if analysis.needs_resize:
        save_resized_image_copy(image, output_path, analysis)
        return

    original_file_format = image.file_format
    try:
        image.file_format = analysis.export_format
        image.save(
            filepath=output_path,
            quality=JPEG_QUALITY if analysis.export_format == COLOR_EXPORT_FORMAT else 0,
            save_copy=True,
        )
    finally:
        image.file_format = original_file_format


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


def build_result_details(
    reused_images,
    skipped_images,
    replacement_failures,
    model_export_failure,
):
    detail_parts = []
    if reused_images:
        detail_parts.append(f"reused: {len(reused_images)}")
    if skipped_images:
        detail_parts.append(f"skipped: {len(skipped_images)}")
    if replacement_failures:
        detail_parts.append(f"rewire failed: {len(replacement_failures)}")
    if model_export_failure:
        detail_parts.append("model failed")
    return detail_parts


def build_result_report(
    saved_count,
    target_name,
    model_output_path,
    reused_images,
    skipped_images,
    replacement_failures,
    model_export_failure,
):
    summary = build_export_summary(saved_count, target_name, model_output_path)
    detail_parts = build_result_details(
        reused_images,
        skipped_images,
        replacement_failures,
        model_export_failure,
    )

    if detail_parts:
        if skipped_images or replacement_failures or model_export_failure:
            return {"WARNING"}, f"{summary} ({', '.join(detail_parts)})"
        return {"INFO"}, f"{summary} ({', '.join(detail_parts)})"

    return {"INFO"}, summary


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

    pending_references, exported_references = split_references_by_export_state(
        references,
        output_directory,
    )
    reused_images = collect_exported_images_from_references(exported_references)

    if include_model:
        has_nothing_to_export = not pending_references and not model_objects
    else:
        has_nothing_to_export = not pending_references

    if has_nothing_to_export:
        if reused_images:
            return (
                {"WARNING"},
                f"Already exported: {format_reported_image_names(reused_images)}",
                {"CANCELLED"},
            )
        return {"WARNING"}, "Nothing to export", {"CANCELLED"}

    jobs = (
        build_export_jobs(pending_references, output_directory, max_dimension)
        if pending_references
        else []
    )
    saved_count = 0
    skipped_images = []
    replacement_failures = []
    prepared_group_paths = {}
    model_output_path = None
    model_export_failure = None

    for job in jobs:
        reference = job.reference
        image = reference.image
        try:
            export_image(image, job.output_path, job.analysis)
        except Exception as exc:
            skipped_images.append((image.name, str(exc)))
            debug_log(f"Skipped {image.name}: {exc}")
            continue

        saved_count += 1
        debug_log(f"Saved: {job.output_path}")

        for grouped_reference in job.references:
            try:
                replace_material_image_reference(
                    grouped_reference,
                    job.output_path,
                    prepared_group_paths,
                )
            except Exception as exc:
                replacement_failures.append((image.name, str(exc)))
                debug_log(f"Replacement failed for {image.name}: {exc}")
            else:
                debug_log(
                    "Rewired: "
                    f"{describe_reference(grouped_reference)} -> {job.output_path}"
                )

    if include_model and model_objects:
        try:
            model_output_path = export_target_model(
                context,
                target,
                model_objects,
                output_directory,
                model_export_format,
            )
        except Exception as exc:
            model_export_failure = str(exc)
            debug_log(f"Model export failed: {exc}")
        else:
            debug_log(f"Model exported: {model_output_path}")

    if saved_count == 0 and model_output_path is None:
        if model_export_failure is not None:
            return {"ERROR"}, f"Model failed: {model_export_failure}", {"CANCELLED"}
        return {"ERROR"}, "Nothing exported", {"CANCELLED"}

    report_type, report_message = build_result_report(
        saved_count,
        target_name,
        model_output_path,
        reused_images,
        skipped_images,
        replacement_failures,
        model_export_failure,
    )
    return report_type, report_message, {"FINISHED"}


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
        output_directory = bpy.path.abspath(directory) if directory else ""

        active_object = get_active_object(context)
        target_collection = resolve_target_collection(context)
        images = collect_collection_images(target_collection)
        model_objects = collect_collection_model_export_objects(target_collection)
        exported_images = collect_reusable_exported_images(images, output_directory)
        pending_image_count = max(0, len(images) - len(exported_images))
        single_images = collect_object_images(active_object)
        single_exported_images = collect_reusable_exported_images(
            single_images,
            output_directory,
        )
        single_pending_image_count = max(0, len(single_images) - len(single_exported_images))
        single_model_objects = collect_object_model_export_objects(active_object)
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
        layout.label(text=f"Images: {pending_image_count}")

        if exported_images:
            layout.label(
                text=f"Reused: {len(exported_images)}",
                icon="FILE_TICK",
            )

        row = layout.row()
        row.enabled = bool(pending_image_count) and bool(wm.scene_texture_batch_save_directory)
        row.operator(TEXTURE_OT_scene_batch_save_textures.bl_idname, icon="FILE_TICK")

        row = layout.row()
        row.enabled = bool(single_pending_image_count) and bool(wm.scene_texture_batch_save_directory)
        row.operator(TEXTURE_OT_single_object_batch_save_textures.bl_idname, icon="FILE_TICK")

        row = layout.row()
        row.enabled = bool(model_objects) and bool(wm.scene_texture_batch_save_directory)
        row.operator(TEXTURE_OT_scene_batch_save.bl_idname, icon="EXPORT")

        row = layout.row()
        row.enabled = bool(wm.scene_texture_batch_save_directory) and bool(single_model_objects)
        row.operator(TEXTURE_OT_single_object_batch_save.bl_idname, icon="OBJECT_DATA")


classes = (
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
