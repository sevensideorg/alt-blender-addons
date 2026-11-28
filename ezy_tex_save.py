# SPDX-License-Identifier: MIT
bl_info = {
    "name": "EZY Tex Save",
    "author": "ALT Tech",
    "license": "MIT",
    "version": (1, 3, 1),
    "blender": (4, 5, 0),
    "location": "Image Editor > Sidebar > Quick Save",
    "description": "Save the image currently shown in the Image Editor with per-object names",
    "category": "Image",
}

import bpy
import os
import tempfile
import shutil
from dataclasses import dataclass
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.types import Operator, Panel

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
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


@dataclass(frozen=True)
class ImageEditorContext:
    window: object
    area: object
    region: object
    space: object


def image_editor_image(context):
    space = context.space_data
    if space is None or space.type != "IMAGE_EDITOR":
        return None
    return space.image


def get_active_object(context):
    active_object = getattr(context, "active_object", None)
    if active_object is not None:
        return active_object

    return getattr(context, "object", None)


def image_editor_override_context(context, image_name=""):
    def matching_space(area):
        for space in area.spaces:
            if space.type != "IMAGE_EDITOR":
                continue
            if not image_name or (space.image and space.image.name == image_name):
                return space
        return None

    def first_image_editor_space(area):
        for space in area.spaces:
            if space.type == "IMAGE_EDITOR":
                return space
        return None

    active_area = getattr(context, "area", None)
    active_window = getattr(context, "window", None)
    if active_area and active_area.type == "IMAGE_EDITOR" and active_window:
        active_space = matching_space(active_area)
        if active_space is None:
            active_space = first_image_editor_space(active_area)
        if active_space is not None:
            active_region = next((region for region in active_area.regions if region.type == "WINDOW"), None)
            if active_region is not None:
                return active_window, active_area, active_region, active_space

    for window in context.window_manager.windows:
        screen = window.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type != "IMAGE_EDITOR":
                continue
            space = matching_space(area)
            if space is None:
                space = first_image_editor_space(area)
            if space is None:
                continue
            region = next((region for region in area.regions if region.type == "WINDOW"), None)
            if region is not None:
                return window, area, region, space

    return None


def sanitize_filename(name):
    invalid_chars = '<>:"/\\|?*'
    sanitized = "".join("_" if char in invalid_chars else char for char in name).strip()
    sanitized = sanitized.rstrip(". ")
    if sanitized.partition(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
        sanitized = f"_{sanitized}"
    return sanitized


def normalize_filename_base(name):
    sanitized = sanitize_filename(name)
    if not sanitized:
        return ""

    root, ext = os.path.splitext(sanitized)
    if ext.lower() in KNOWN_IMAGE_EXTENSIONS:
        return root
    return sanitized


def default_object_filename(obj):
    if obj is None:
        return ""

    return sanitize_filename(obj.name) or "texture"


def default_filename_base(image):
    if image and image.filepath:
        return normalize_filename_base(bpy.path.display_name_from_filepath(image.filepath))
    if image:
        return normalize_filename_base(image.name)
    return ""


def is_data_image(image):
    colorspace_settings = getattr(image, "colorspace_settings", None)
    return bool(colorspace_settings is not None and getattr(colorspace_settings, "is_data", False))


def resolve_export_format(image, requested_format):
    if is_data_image(image):
        return "PNG"
    return requested_format


def get_quick_save_filename(context, image):
    active_object = get_active_object(context)
    if active_object is not None and hasattr(active_object, "texture_quick_save_filename"):
        return active_object.texture_quick_save_filename or default_object_filename(active_object)

    wm = context.window_manager
    return getattr(wm, "quick_save_filename", "") or default_filename_base(image) or "texture"


def ensure_quick_save_filename(context, image):
    active_object = get_active_object(context)
    if active_object is not None and hasattr(active_object, "texture_quick_save_filename"):
        if not active_object.texture_quick_save_filename:
            active_object.texture_quick_save_filename = default_object_filename(active_object)
        return active_object.texture_quick_save_filename

    wm = context.window_manager
    if not getattr(wm, "quick_save_filename", ""):
        wm.quick_save_filename = default_filename_base(image) or "texture"
    return wm.quick_save_filename


def is_valid_directory(directory):
    if not directory:
        return False
    return os.path.isdir(bpy.path.abspath(directory))


def build_output_path(image, directory, custom_name, file_format):
    if not is_valid_directory(directory):
        return ""

    base_directory = bpy.path.abspath(directory)
    filename = normalize_filename_base(custom_name) or default_filename_base(image) or "texture"
    file_format = resolve_export_format(image, file_format)
    return bpy.path.ensure_ext(
        os.path.normpath(os.path.join(base_directory, filename)),
        IMAGE_OT_quick_save._filename_ext(file_format),
    )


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


class IMAGE_OT_quick_save(Operator):
    bl_idname = "image.quick_save"
    bl_label = "Save Texture"
    bl_description = "Save the current image using the Quick Save settings"
    bl_options = {"REGISTER"}
    target_path: StringProperty(default="", options={"HIDDEN"})
    target_tile: IntProperty(default=0, options={"HIDDEN"})
    target_image_name: StringProperty(default="", options={"HIDDEN"})

    def invoke(self, context, event):
        image = image_editor_image(context)
        if image is None:
            self.report({"ERROR"}, "No image is shown in the Image Editor")
            return {"CANCELLED"}

        self.target_image_name = image.name
        self.target_tile = image.tiles.active.number if image.source == "TILED" else 0
        filename = ensure_quick_save_filename(context, image)
        export_format, export_size, jpeg_quality = self._resolve_export_settings(context, image)

        save_dir = context.window_manager.quick_save_directory
        if not is_valid_directory(save_dir):
            self.report({"ERROR"}, "Directory is invalid")
            return {"CANCELLED"}

        self.target_path = build_output_path(
            image,
            save_dir,
            filename,
            export_format,
        )

        if os.path.exists(bpy.path.abspath(self.target_path)):
            return context.window_manager.invoke_props_dialog(self, width=360)

        return self.execute(context)

    def execute(self, context):
        image = self._resolve_target_image(context)
        if image is None:
            self.report({"ERROR"}, "The image to save is no longer available")
            return {"CANCELLED"}

        target_path = self._resolve_target_path(context, image)
        if not target_path:
            self.report({"ERROR"}, "Directory is invalid")
            return {"CANCELLED"}

        export_format, export_size, jpeg_quality = self._resolve_export_settings(context, image)
        editor_context = self._find_image_editor_context(context, image.name)
        if editor_context is None:
            self.report({"ERROR"}, "No Image Editor is available for saving")
            return {"CANCELLED"}

        try:
            tile_number = self.target_tile
            if image.source == "TILED" and not tile_number:
                tile_number = image.tiles.active.number
            self._save_formatted_from_view(
                context, editor_context, image, target_path, export_format, jpeg_quality,
                None if export_size == "ORIGINAL" else int(export_size), tile_number,
            )
        except (OSError, RuntimeError) as exc:
            self.report({"ERROR"}, f"Failed to save image: {exc}")
            return {"CANCELLED"}

        self.report({"INFO"}, f"Saved image to {target_path}")
        return {"FINISHED"}

    def draw(self, context):
        layout = self.layout
        layout.label(text="A file with the same name already exists.")
        layout.label(text="Save Texture will overwrite it.")
        layout.label(text=self.target_path, icon="FILE_FOLDER")

    @staticmethod
    def _filename_ext(file_format):
        if file_format == "PNG":
            return ".png"
        return ".jpg"

    @staticmethod
    def _scaled_size(size, longest_edge_target):
        width, height = size
        if width <= 0 or height <= 0:
            return longest_edge_target, longest_edge_target

        longest_edge = max(width, height)
        scale = longest_edge_target / longest_edge
        scaled_width = max(1, round(width * scale))
        scaled_height = max(1, round(height * scale))
        return scaled_width, scaled_height

    def _resolve_target_path(self, context, image):
        save_dir = context.window_manager.quick_save_directory
        if not is_valid_directory(save_dir):
            return ""

        if self.target_path:
            return self.target_path

        filename = get_quick_save_filename(context, image)
        export_format, _, _ = self._resolve_export_settings(context, image)
        return build_output_path(
            image,
            save_dir,
            filename,
            export_format,
        )

    @staticmethod
    def _resolve_export_settings(context, image):
        return (
            resolve_export_format(image, context.window_manager.quick_save_format),
            context.window_manager.quick_save_size,
            context.window_manager.quick_save_jpeg_quality,
        )

    @staticmethod
    def _find_image_editor_context(context, image_name=""):
        editor = image_editor_override_context(context, image_name)
        if editor is None:
            return None
        window, area, region, space = editor
        return ImageEditorContext(window=window, area=area, region=region, space=space)

    @staticmethod
    def _run_in_image_editor(context, editor_context, image, operation):
        override = context.copy()
        override["window"] = editor_context.window
        override["screen"] = editor_context.window.screen
        override["area"] = editor_context.area
        override["region"] = editor_context.region
        override["space_data"] = editor_context.space

        previous_image = editor_context.space.image
        try:
            editor_context.space.image = image
            with context.temp_override(**override):
                return operation()
        finally:
            editor_context.space.image = previous_image

    @classmethod
    def _save_original_from_view(cls, context, editor_context, image, filepath):
        # Use the Image Editor operator so the exported pixels match the visible image.
        result = cls._run_in_image_editor(
            context,
            editor_context,
            image,
            lambda: bpy.ops.image.save_as(
                copy=True,
                filepath=filepath,
                relative_path=False,
                check_existing=False,
            ),
        )

        if "FINISHED" not in result:
            raise RuntimeError("Image Editor save operator did not finish")

    @classmethod
    def _save_temp_image(
        cls,
        temp_path,
        target_path,
        export_format,
        jpeg_quality,
        longest_edge_target=None,
    ):
        temp_image = None
        try:
            temp_image = bpy.data.images.load(temp_path, check_existing=False)
            if len(temp_image.pixels) == 0:
                raise RuntimeError("Temporary image has no pixel data")
            if longest_edge_target is not None:
                width, height = cls._scaled_size(temp_image.size, longest_edge_target)
                temp_image.scale(width, height)
            # Keep the existing texture in place until the replacement is complete.
            with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(target_path))) as staging:
                staged = os.path.join(staging, os.path.basename(target_path))
                temp_image.file_format = export_format
                temp_image.save(filepath=staged, quality=jpeg_quality if export_format == "JPEG" else 0,
                                save_copy=True)
                validate_image_file(staged, export_format, tuple(temp_image.size))
                if os.path.isfile(target_path):
                    shutil.copymode(target_path, staged)
                os.replace(staged, target_path)
        finally:
            cls._remove_image_if_exists(temp_image)

    @classmethod
    def _save_formatted_from_view(
        cls,
        context,
        editor_context,
        source_image,
        target_path,
        export_format,
        jpeg_quality,
        longest_edge_target=None,
        tile_number=0,
    ):
        with tempfile.TemporaryDirectory() as directory:
            extension = ".exr" if tile_number and source_image.is_float else ".png"
            filename = ("source.<UDIM>" if tile_number else "source") + extension
            template = os.path.join(directory, filename)
            if tile_number:
                # The Image Editor save_as operator rewrites UDIM source paths
                # even with copy=True. Save the live tiles through the Image API.
                original_format = source_image.file_format
                try:
                    source_image.file_format = "OPEN_EXR" if source_image.is_float else "PNG"
                    source_image.save(filepath=template, save_copy=True)
                finally:
                    source_image.file_format = original_format
            else:
                cls._save_original_from_view(context, editor_context, source_image, template)
            tile_path = template.replace("<UDIM>", str(tile_number))
            cls._save_temp_image(tile_path, target_path, export_format, jpeg_quality, longest_edge_target)

    def _resolve_target_image(self, context):
        if self.target_image_name:
            return bpy.data.images.get(self.target_image_name)
        return image_editor_image(context)

    @staticmethod
    def _remove_image_if_exists(image):
        if image is not None:
            bpy.data.images.remove(image)


class IMAGE_PT_quick_save(Panel):
    bl_label = "Quick Save"
    bl_space_type = "IMAGE_EDITOR"
    bl_region_type = "UI"
    bl_category = "Quick Save"

    @classmethod
    def poll(cls, context):
        return image_editor_image(context) is not None

    def draw(self, context):
        layout = self.layout
        image = image_editor_image(context)
        wm = context.window_manager
        active_object = get_active_object(context)
        effective_format = resolve_export_format(image, wm.quick_save_format)
        output_path = build_output_path(
            image,
            wm.quick_save_directory,
            get_quick_save_filename(context, image),
            effective_format,
        )

        if active_object is not None and hasattr(active_object, "texture_quick_save_filename"):
            layout.prop(active_object, "texture_quick_save_filename", text="Filename")
        else:
            layout.prop(wm, "quick_save_filename", text="Filename")

        layout.prop(wm, "quick_save_directory", text="Directory")
        if is_data_image(image):
            layout.label(text="Format: PNG (Auto)", icon="INFO")
        else:
            layout.prop(wm, "quick_save_format", text="Format")

        if effective_format == "JPEG":
            layout.prop(wm, "quick_save_jpeg_quality", text="JPEG Quality", slider=True)
        layout.prop(wm, "quick_save_size", text="Size")

        preview_col = layout.column(align=True)
        preview_col.label(text="Output Path")
        preview_col.label(text=output_path or "Invalid directory", icon="FILE_FOLDER")

        button_row = layout.row()
        button_row.enabled = bool(output_path)
        label = f"Save Tile {image.tiles.active.number}" if image.source == "TILED" else "Save Texture"
        button_row.operator(IMAGE_OT_quick_save.bl_idname, text=label, icon="FILE_TICK")


classes = (
    IMAGE_OT_quick_save,
    IMAGE_PT_quick_save,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    if hasattr(bpy.types.Object, "texture_quick_save_filename"):
        del bpy.types.Object.texture_quick_save_filename
    bpy.types.Object.texture_quick_save_filename = StringProperty(
        name="Texture Quick Save Filename",
        description="Per-object filename used by Texture Quick Save",
        default="",
    )
    bpy.types.WindowManager.quick_save_format = EnumProperty(
        name="Format",
        items=(
            ("JPEG", "JPG", "Export as JPEG"),
            ("PNG", "PNG", "Export as PNG"),
        ),
        default="JPEG",
    )
    bpy.types.WindowManager.quick_save_directory = StringProperty(
        name="Directory",
        description="Directory used as the initial export location",
        subtype="DIR_PATH",
        default="",
    )
    bpy.types.WindowManager.quick_save_filename = StringProperty(
        name="Filename",
        description="Optional export filename without extension",
        default="",
    )
    bpy.types.WindowManager.quick_save_size = EnumProperty(
        name="Size",
        items=(
            ("ORIGINAL", "Original", "Keep the original image size"),
            ("512", "512", "Resize so the longest edge becomes 512"),
            ("2048", "2K", "Resize so the longest edge becomes 2048"),
            ("4096", "4K", "Resize so the longest edge becomes 4096"),
        ),
        default="2048",
    )
    bpy.types.WindowManager.quick_save_jpeg_quality = IntProperty(
        name="JPEG Quality",
        description="Quality used when saving JPEG files",
        default=90,
        min=0,
        max=100,
        subtype="PERCENTAGE",
    )


def unregister():
    if hasattr(bpy.types.Object, "texture_quick_save_filename"):
        del bpy.types.Object.texture_quick_save_filename
    if hasattr(bpy.types.WindowManager, "quick_save_jpeg_quality"):
        del bpy.types.WindowManager.quick_save_jpeg_quality
    if hasattr(bpy.types.WindowManager, "quick_save_size"):
        del bpy.types.WindowManager.quick_save_size
    if hasattr(bpy.types.WindowManager, "quick_save_filename"):
        del bpy.types.WindowManager.quick_save_filename
    if hasattr(bpy.types.WindowManager, "quick_save_directory"):
        del bpy.types.WindowManager.quick_save_directory
    if hasattr(bpy.types.WindowManager, "quick_save_format"):
        del bpy.types.WindowManager.quick_save_format
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
