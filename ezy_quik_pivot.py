# SPDX-License-Identifier: MIT
bl_info = {
    "name": "EZY Quik Pivot",
    "author": "ALT Tech",
    "license": "MIT",
    "version": (1, 6, 1),
    "blender": (4, 2, 0),
    "location": "View3D > Tool Header (near Options) & Shortcut",
    "description": "Simply Quick Pivot Tool.",
    "warning": "",
    "doc_url": "",
    "category": "Mesh",
}

from contextlib import ExitStack

import bpy
from mathutils import Vector


KEYMAP_NAME = "3D View"
VIEW3D_AREA_TYPE = "VIEW_3D"
WINDOW_REGION_TYPE = "WINDOW"
OBJECT_MODE = "OBJECT"
EDIT_MESH_MODE = "EDIT_MESH"
EDIT_MODE_SET = "EDIT"
OPERATOR_IDNAME = "mesh.quic_pivot"
BOTTOM_OPERATOR_IDNAME = "mesh.quic_pivot_bottom"
DEFAULT_KEY_TYPE = "Q"
OPERATOR_FINISHED = "FINISHED"
SUPPORTED_MODES = {OBJECT_MODE, EDIT_MESH_MODE}
ZERO_LOCATION = (0.0, 0.0, 0.0)


def find_view3d_window_context(context):
    window = context.window
    screen = context.screen

    if window and screen:
        for area in screen.areas:
            if area.type != VIEW3D_AREA_TYPE:
                continue

            for region in area.regions:
                if region.type == WINDOW_REGION_TYPE:
                    return {
                        "window": window,
                        "screen": screen,
                        "area": area,
                        "region": region,
                    }

    wm = context.window_manager
    if not wm:
        return None

    for window in wm.windows:
        screen = window.screen
        if not screen:
            continue

        for area in screen.areas:
            if area.type != VIEW3D_AREA_TYPE:
                continue

            for region in area.regions:
                if region.type == WINDOW_REGION_TYPE:
                    return {
                        "window": window,
                        "screen": screen,
                        "area": area,
                        "region": region,
                    }

    return None


def get_cursor_state(cursor):
    return cursor.location.copy(), cursor.rotation_euler.copy()


def restore_cursor_state(cursor, state):
    location, rotation = state
    cursor.location = location
    cursor.rotation_euler = rotation


def zero_object_location(obj):
    obj.location = ZERO_LOCATION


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
    return OPERATOR_FINISHED in result


def set_mode(mode):
    return bpy.ops.object.mode_set(mode=mode)


def can_apply_origin_to_geometry_bounds():
    return bpy.ops.object.origin_set.poll()


def apply_origin(objects, **options):
    # origin_set changes the underlying geometry for curves and surfaces too.
    with ExitStack() as rollback:
        for obj in objects:
            geometry = obj.data
            if geometry is None or geometry.users - int(geometry.use_fake_user) <= 1:
                continue
            if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META", "ARMATURE", "LATTICE"}:
                raise RuntimeError(f"Cannot isolate shared {obj.type} data on {obj.name}")
            single_user = geometry.copy()
            rollback.callback(bpy.data.batch_remove, ids=(single_user,))
            obj.data = single_user
            rollback.callback(setattr, obj, "data", geometry)
        result = bpy.ops.object.origin_set(**options)
        if is_operator_finished(result):
            rollback.pop_all()
        return result


def restore_edit_mode(context, operator, original_mode, applied):
    if context.mode == original_mode:
        return True
    try:
        if is_operator_finished(set_mode(EDIT_MODE_SET)) and context.mode == original_mode:
            return True
    except RuntimeError:
        pass
    detail = "Pivot applied. " if applied else ""
    operator.report({"WARNING"}, f"{detail}Failed to restore Edit Mode. Current mode: {context.mode}")
    return False


def can_apply_origin_to_cursor():
    return bpy.ops.object.origin_set.poll()


def can_snap_cursor_to_selection():
    return bpy.ops.view3d.snap_cursor_to_selected.poll()


def snap_cursor_to_selection():
    return bpy.ops.view3d.snap_cursor_to_selected()


def find_keymap_item(keyconfigs, keymap_name, idname):
    if not keyconfigs:
        return None, None

    keymap = keyconfigs.keymaps.get(keymap_name)
    if not keymap:
        return None, None

    for item in keymap.keymap_items:
        if item.idname == idname:
            return keymap, item

    return keymap, None


def find_matching_keymap_item(keymap, idname, key_type, value, ctrl=False, alt=False):
    if not keymap:
        return None

    for item in keymap.keymap_items:
        if (
            item.idname == idname
            and item.type == key_type
            and item.value == value
            and item.ctrl == ctrl
            and item.alt == alt
        ):
            return item

    return None


def get_selected_editable_objects(context):
    selected_editable_objects = getattr(context, "selected_editable_objects", None)
    if selected_editable_objects is not None:
        return list(selected_editable_objects)

    selected_objects = getattr(context, "selected_objects", None)
    if selected_objects is not None:
        return list(selected_objects)

    return []


def deselect_current_objects(context):
    for obj in list(getattr(context, "selected_objects", [])):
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


class MESH_OT_quick_pivot_lts(bpy.types.Operator):
    """Sets the pivot point."""

    bl_idname = OPERATOR_IDNAME
    bl_label = "Quick Pivot"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.mode in SUPPORTED_MODES

    def execute(self, context):
        if context.mode == OBJECT_MODE:
            return self.execute_object_mode(context)

        if context.mode == EDIT_MESH_MODE:
            return self.execute_edit_mesh_mode(context)

        self.report({"WARNING"}, f"Unsupported mode: {context.mode}")
        return {"CANCELLED"}

    def execute_object_mode(self, context):
        if not can_apply_origin_to_geometry_bounds():
            self.report(
                {"WARNING"},
                f"Pivot is not available for object type: {context.active_object.type}",
            )
            return {"CANCELLED"}

        try:
            result = apply_origin(get_selected_editable_objects(context), type="ORIGIN_GEOMETRY", center="BOUNDS")
        except (RuntimeError, TypeError) as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        if not is_operator_finished(result):
            self.report({"WARNING"}, "Unable to set pivot from the object bounds.")
            return {"CANCELLED"}

        return {"FINISHED"}

    def execute_edit_mesh_mode(self, context):
        override_context = find_view3d_window_context(context)
        if not override_context:
            self.report({"WARNING"}, "No 3D View window found to calculate pivot.")
            return {"CANCELLED"}

        cursor = context.scene.cursor
        cursor_state = get_cursor_state(cursor)
        original_mode = context.mode
        should_restore_mode = False
        applied = False
        restored = True

        try:
            with context.temp_override(**override_context):
                if not can_snap_cursor_to_selection():
                    self.report(
                        {"WARNING"},
                        "Unable to snap the cursor to the current mesh selection.",
                    )
                    return {"CANCELLED"}

                snap_result = snap_cursor_to_selection()
                if not is_operator_finished(snap_result):
                    self.report(
                        {"WARNING"},
                        "No mesh selection found. Pivot was not changed.",
                    )
                    return {"CANCELLED"}

            mode_result = set_mode(OBJECT_MODE)
            if not is_operator_finished(mode_result):
                self.report({"ERROR"}, "Failed to switch to Object Mode.")
                return {"CANCELLED"}

            should_restore_mode = True

            if not can_apply_origin_to_cursor():
                self.report(
                    {"ERROR"},
                    "Unable to apply the pivot from the snapped cursor position.",
                )
                return {"CANCELLED"}

            origin_result = apply_origin(get_selected_editable_objects(context), type="ORIGIN_CURSOR")
            if not is_operator_finished(origin_result):
                self.report(
                    {"ERROR"},
                    "Failed to apply the pivot from the snapped cursor position.",
                )
                return {"CANCELLED"}
            applied = True
        except RuntimeError as exc:
            self.report({"ERROR"}, f"Quick Pivot Error: {exc}")
            return {"CANCELLED"}
        finally:
            if should_restore_mode:
                restored = restore_edit_mode(context, self, original_mode, applied)
            restore_cursor_state(cursor, cursor_state)

        return {"FINISHED"} if restored else {"CANCELLED"}


class MESH_OT_quick_pivot_bottom(bpy.types.Operator):
    """Sets the pivot to each selected object's bottom center."""

    bl_idname = BOTTOM_OPERATOR_IDNAME
    bl_label = "Quick Pivot Bottom"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.mode in SUPPORTED_MODES

    def execute(self, context):
        target_objects = get_selected_editable_objects(context)
        if not target_objects:
            self.report({"WARNING"}, "No selected objects found.")
            return {"CANCELLED"}

        cursor = context.scene.cursor
        cursor_state = get_cursor_state(cursor)
        original_mode = context.mode
        original_selected_objects = list(getattr(context, "selected_objects", []))
        original_active_object = context.view_layer.objects.active
        should_restore_mode = False
        restored = True
        processed_count = 0
        failed_objects = []

        try:
            if context.mode != OBJECT_MODE:
                mode_result = set_mode(OBJECT_MODE)
                if not is_operator_finished(mode_result):
                    self.report({"ERROR"}, "Failed to switch to Object Mode.")
                    return {"CANCELLED"}
                should_restore_mode = True

            for obj in target_objects:
                bottom_center = get_object_bottom_center_world_location(obj)
                if bottom_center is None:
                    failed_objects.append(obj.name)
                    continue

                try:
                    set_single_active_object(context, obj)
                    cursor.location = bottom_center

                    if not can_apply_origin_to_cursor():
                        failed_objects.append(obj.name)
                        continue

                    origin_result = apply_origin((obj,), type="ORIGIN_CURSOR")
                    if not is_operator_finished(origin_result):
                        failed_objects.append(obj.name)
                        continue

                except (ReferenceError, RuntimeError, TypeError, ValueError):
                    failed_objects.append(obj.name)
                    continue

                processed_count += 1
        except RuntimeError as exc:
            self.report({"ERROR"}, f"Quick Pivot Bottom Error: {exc}")
            return {"CANCELLED"}
        finally:
            if context.mode == OBJECT_MODE:
                restore_object_selection(
                    context,
                    original_selected_objects,
                    original_active_object,
                )
            if should_restore_mode:
                restored = restore_edit_mode(context, self, original_mode, processed_count > 0)
            restore_cursor_state(cursor, cursor_state)

        if not restored:
            return {"CANCELLED"}
        if processed_count == 0:
            self.report({"ERROR"}, "Failed to apply the bottom pivot.")
            return {"CANCELLED"}

        if failed_objects:
            self.report(
                {"WARNING"},
                f"Applied bottom pivot to {processed_count} object(s); "
                f"{len(failed_objects)} failed.",
            )
            return {"FINISHED"}

        return {"FINISHED"}


class QuickPivotPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    def draw(self, context):
        layout = self.layout
        wm = context.window_manager

        _, keymap_item = find_keymap_item(
            wm.keyconfigs.user, KEYMAP_NAME, MESH_OT_quick_pivot_lts.bl_idname
        )

        if not keymap_item:
            _, keymap_item = find_keymap_item(
                wm.keyconfigs.addon, KEYMAP_NAME, MESH_OT_quick_pivot_lts.bl_idname
            )

        layout.label(text="Shortcut Settings (Default: Ctrl + Alt + Q):")

        if not keymap_item:
            layout.label(text="Shortcut configuration not found.", icon="ERROR")
            return

        box = layout.box()
        row = box.row()
        row.prop(keymap_item, "type", text="", full_event=True)
        row.prop(
            keymap_item,
            "active",
            text="",
            icon="CHECKBOX_HLT" if keymap_item.active else "CHECKBOX_DEHLT",
        )
        box.label(text=f"Current: {keymap_item.to_string()}")


def draw_tool_header_button(self, context):
    layout = self.layout
    row = layout.row(align=True)
    row.operator(
        MESH_OT_quick_pivot_lts.bl_idname,
        text="Pivot",
        icon="PIVOT_ACTIVE",
    )
    row.operator(
        MESH_OT_quick_pivot_bottom.bl_idname,
        text="Bottom",
        translate=False,
        icon="TRIA_DOWN",
    )


addon_keymaps = []


def register_keymaps():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if not kc:
        return

    km = kc.keymaps.new(name=KEYMAP_NAME, space_type=VIEW3D_AREA_TYPE)
    existing_item = find_matching_keymap_item(
        km,
        MESH_OT_quick_pivot_lts.bl_idname,
        DEFAULT_KEY_TYPE,
        "PRESS",
        ctrl=True,
        alt=True,
    )
    if existing_item:
        return

    kmi = km.keymap_items.new(
        MESH_OT_quick_pivot_lts.bl_idname,
        DEFAULT_KEY_TYPE,
        "PRESS",
        ctrl=True,
        alt=True,
    )
    addon_keymaps.append((km, kmi))


def unregister_keymaps():
    for km, kmi in addon_keymaps:
        try:
            km.keymap_items.remove(kmi)
        except (ReferenceError, RuntimeError, ValueError):
            pass
    addon_keymaps.clear()


def register():
    bpy.utils.register_class(MESH_OT_quick_pivot_lts)
    bpy.utils.register_class(MESH_OT_quick_pivot_bottom)
    bpy.utils.register_class(QuickPivotPreferences)
    bpy.types.VIEW3D_HT_tool_header.append(draw_tool_header_button)
    register_keymaps()


def unregister():
    unregister_keymaps()
    bpy.types.VIEW3D_HT_tool_header.remove(draw_tool_header_button)
    bpy.utils.unregister_class(QuickPivotPreferences)
    bpy.utils.unregister_class(MESH_OT_quick_pivot_bottom)
    bpy.utils.unregister_class(MESH_OT_quick_pivot_lts)


if __name__ == "__main__":
    register()
