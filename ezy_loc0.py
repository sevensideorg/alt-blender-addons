# SPDX-License-Identifier: MIT
bl_info = {
    "name": "EZY loc0",
    "author": "ALT Tech",
    "license": "MIT",
    "version": (1, 2, 0),
    "blender": (4, 5, 0),
    "location": "View3D > Tool Header (near Options)",
    "description": "Zero the location of selected objects.",
    "warning": "",
    "doc_url": "",
    "category": "Object",
}

import bpy


OBJECT_MODE = "OBJECT"
ZERO_LOCATION = (0.0, 0.0, 0.0)


def get_selected_objects(context):
    return list(getattr(context, "selected_objects", ()) or ())


def zero_object_location(obj):
    obj.location = ZERO_LOCATION


def zero_selected_object_locations(selected_objects):
    failed_objects = []

    for obj in selected_objects:
        try:
            zero_object_location(obj)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            failed_objects.append((obj.name, str(exc)))

    return len(selected_objects) - len(failed_objects), failed_objects


class OBJECT_OT_zero_selected_location(bpy.types.Operator):
    """Sets selected objects' locations to zero."""

    bl_idname = "object.zero_selected_location"
    bl_label = "EZY loc0"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.mode == OBJECT_MODE and bool(get_selected_objects(context))

    def execute(self, context):
        selected_objects = get_selected_objects(context)
        if not selected_objects:
            self.report({"WARNING"}, "No selected objects found.")
            return {"CANCELLED"}

        success_count, failed_objects = zero_selected_object_locations(selected_objects)

        if success_count == 0:
            self.report({"ERROR"}, "Unable to zero the selected objects.")
            return {"CANCELLED"}

        if failed_objects:
            self.report(
                {"WARNING"},
                f"Zeroed location for {success_count} object(s); "
                f"{len(failed_objects)} failed.",
            )
            return {"FINISHED"}

        self.report({"INFO"}, f"Zeroed location for {success_count} selected object(s).")
        return {"FINISHED"}


def draw_tool_header_button(self, context):
    layout = self.layout
    row = layout.row()
    row.operator(
        OBJECT_OT_zero_selected_location.bl_idname,
        text="EZY loc0",
        icon="FILE_REFRESH",
    )


classes = (
    OBJECT_OT_zero_selected_location,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_HT_tool_header.append(draw_tool_header_button)


def unregister():
    bpy.types.VIEW3D_HT_tool_header.remove(draw_tool_header_button)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
