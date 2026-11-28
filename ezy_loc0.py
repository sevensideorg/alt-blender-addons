# SPDX-License-Identifier: MIT
bl_info = {
    "name": "EZY loc0",
    "author": "ALT Tech",
    "license": "MIT",
    "version": (1, 4, 0),
    "blender": (4, 5, 0),
    "location": "View3D > Tool Header (near Options)",
    "description": "Zero the location of selected objects.",
    "warning": "",
    "doc_url": "",
    "category": "Object",
}

import bpy
from mathutils import Vector


OBJECT_MODE = "OBJECT"
EDIT_MODE_SET = "EDIT"
ZERO_LOCATION = (0.0, 0.0, 0.0)


def get_selected_objects(context):
    return list(getattr(context, "selected_objects", ()) or ())


def zero_object_location(obj):
    obj.location = ZERO_LOCATION


def zero_object_z_location(obj):
    world = obj.matrix_world.copy()
    world.translation.z = 0.0
    obj.matrix_world = world


def constraint_allows_ground_origin(obj, view_layer):
    if not any(c.is_valid and not c.mute and c.influence for c in obj.constraints):
        return True
    # Test the requested world-space origin before baking transforms into geometry.
    # Only change translation, and restore the exact local channel afterwards.
    target = obj.matrix_world.copy()
    target.translation.z = 0.0
    local = obj.convert_space(matrix=target, from_space="WORLD", to_space="LOCAL")
    original = obj.location.copy()
    try:
        obj.location += local.translation - obj.matrix_basis.translation
        view_layer.update()
        return abs(obj.matrix_world.translation.z) <= 1e-5
    finally:
        obj.location = original
        view_layer.update()


def get_cursor_state(cursor):
    return cursor.location.copy(), cursor.rotation_euler.copy()


def restore_cursor_state(cursor, state):
    location, rotation = state
    cursor.location = location
    cursor.rotation_euler = rotation


def get_object_bottom_center_world_location(obj):
    if obj is None or obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META", "ARMATURE", "LATTICE"}:
        return None
    if not obj.bound_box or all(tuple(corner) == (-1.0, -1.0, -1.0) for corner in obj.bound_box):
        return None

    world_corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    min_x = min(corner.x for corner in world_corners)
    max_x = max(corner.x for corner in world_corners)
    min_y = min(corner.y for corner in world_corners)
    max_y = max(corner.y for corner in world_corners)
    min_z = min(corner.z for corner in world_corners)

    return Vector(((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, min_z))


def is_operator_finished(result):
    return "FINISHED" in result


def set_mode(mode):
    return bpy.ops.object.mode_set(mode=mode)


def can_apply_origin_to_cursor():
    return bpy.ops.object.origin_set.poll()


def apply_origin_to_cursor():
    return bpy.ops.object.origin_set(type="ORIGIN_CURSOR")


def can_apply_all_transforms():
    return bpy.ops.object.transform_apply.poll()


def apply_all_transforms():
    return bpy.ops.object.transform_apply(
        location=True,
        rotation=True,
        scale=True,
    )


def deselect_current_objects(context):
    for obj in list(getattr(context, "selected_objects", []) or []):
        try:
            obj.select_set(False)
        except (ReferenceError, RuntimeError):
            pass


def set_single_active_object(context, obj):
    deselect_current_objects(context)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def restore_object_selection(context, selected_objects, active_object):
    deselect_current_objects(context)

    for obj in selected_objects:
        try:
            obj.select_set(True)
        except (ReferenceError, RuntimeError):
            pass

    if active_object is not None:
        try:
            context.view_layer.objects.active = active_object
        except (ReferenceError, RuntimeError, TypeError):
            pass


def zero_selected_object_locations(selected_objects):
    failed_objects = []

    for obj in selected_objects:
        try:
            zero_object_location(obj)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            failed_objects.append((obj.name, str(exc)))

    return len(selected_objects) - len(failed_objects), failed_objects


def bottom_and_zero_selected_object_locations(context, selected_objects):
    failed_objects = []
    cursor = context.scene.cursor
    cursor_state = get_cursor_state(cursor)
    original_mode = context.mode
    original_selected_objects = list(getattr(context, "selected_objects", []) or [])
    original_active_object = context.view_layer.objects.active
    should_restore_mode = False
    processed_count = 0

    try:
        if context.mode != OBJECT_MODE:
            mode_result = set_mode(OBJECT_MODE)
            if not is_operator_finished(mode_result):
                failed_objects.append(("", "Failed to switch to Object Mode."))
                return 0, failed_objects
            should_restore_mode = True

        def parent_depth(obj):
            depth = 0
            while obj.parent:
                depth += 1
                obj = obj.parent
            return depth

        for obj in sorted(selected_objects, key=parent_depth):
            try:
                context.view_layer.update()
                if get_object_bottom_center_world_location(obj) is None:
                    failed_objects.append((obj.name, "No geometry bounds found."))
                    continue
                if not constraint_allows_ground_origin(obj, context.view_layer):
                    failed_objects.append((obj.name, "Constraints prevent the origin from reaching world Z=0."))
                    continue
                set_single_active_object(context, obj)

                if not can_apply_all_transforms():
                    failed_objects.append((obj.name, "Unable to apply all transforms."))
                    continue

                transform_result = apply_all_transforms()
                if not is_operator_finished(transform_result):
                    failed_objects.append((obj.name, "Failed to apply all transforms."))
                    continue

                bottom_center = get_object_bottom_center_world_location(obj)
                if bottom_center is None:
                    failed_objects.append((obj.name, "No bounding box found."))
                    continue

                cursor.location = bottom_center

                if not can_apply_origin_to_cursor():
                    failed_objects.append((obj.name, "Unable to apply the pivot from cursor."))
                    continue

                origin_result = apply_origin_to_cursor()
                if not is_operator_finished(origin_result):
                    failed_objects.append((obj.name, "Failed to apply the pivot from cursor."))
                    continue

                context.view_layer.update()
                zero_object_z_location(obj)
                context.view_layer.update()
                bottom = get_object_bottom_center_world_location(obj)
                if bottom is None or abs(bottom.z) > 1e-5:
                    failed_objects.append((obj.name, "Evaluated bottom did not reach world Z=0."))
                    continue
            except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
                failed_objects.append((obj.name, str(exc)))
                continue

            processed_count += 1
    finally:
        if context.mode == OBJECT_MODE:
            restore_object_selection(context, original_selected_objects, original_active_object)
        if should_restore_mode and context.mode != original_mode:
            try:
                set_mode(EDIT_MODE_SET)
            except RuntimeError:
                pass
        restore_cursor_state(cursor, cursor_state)

    return processed_count, failed_objects


class OBJECT_OT_zero_selected_location(bpy.types.Operator):
    """Sets selected objects' locations to zero."""

    bl_idname = "object.zero_selected_location"
    bl_label = "xyz0"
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


class OBJECT_OT_bottom_selected_location(bpy.types.Operator):
    """Applies transforms, then sets selected objects' pivot to bottom and zeroes Z."""

    bl_idname = "object.bottom_selected_location"
    bl_label = "btm"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.mode == OBJECT_MODE and bool(get_selected_objects(context))

    def execute(self, context):
        selected_objects = get_selected_objects(context)
        if not selected_objects:
            self.report({"WARNING"}, "No selected objects found.")
            return {"CANCELLED"}

        success_count, failed_objects = bottom_and_zero_selected_object_locations(
            context,
            selected_objects,
        )

        detail = ": ".join(filter(None, failed_objects[0])) if failed_objects else ""
        if success_count == 0:
            self.report({"WARNING"}, f"Unable to apply the bottom pivot. {detail}")
            return {"CANCELLED"}

        if failed_objects:
            self.report(
                {"WARNING"},
                f"Applied bottom pivot for {success_count} object(s); "
                f"{len(failed_objects)} failed. {detail}",
            )
            return {"FINISHED"}

        self.report({"INFO"}, f"Applied bottom pivot for {success_count} selected object(s).")
        return {"FINISHED"}


def draw_tool_header_button(self, context):
    layout = self.layout
    row = layout.row(align=True)
    row.operator(
        OBJECT_OT_zero_selected_location.bl_idname,
        text="xyz0",
        icon="FILE_REFRESH",
    )
    row.operator(
        OBJECT_OT_bottom_selected_location.bl_idname,
        text="btm",
        icon="TRIA_DOWN",
    )


classes = (
    OBJECT_OT_zero_selected_location,
    OBJECT_OT_bottom_selected_location,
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
