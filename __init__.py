# -----------------------------------------------------------------------------
# 3D Cursor Transform
#
# Brings Blender's native transform system to the 3D Cursor.
# Supports translation, rotation, transform constraints, snapping, and ghost previews.
#
# SPDX-License-Identifier: GPL-3.0-or-later
# -----------------------------------------------------------------------------

import hashlib
import json
import math
import os
import tempfile
import time

import bpy
import gpu
import numpy as np
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Quaternion, Vector


# ─────────────────────────────────────────────────────────────────────────────
# Globals
# ─────────────────────────────────────────────────────────────────────────────

# ── Module constants ─────────────────────────────────────────────────────────

# Transform constraints and orientation
AXIS_ROT = {
    "X": Matrix.Rotation(math.radians(90.0), 4, "Y"),
    "Y": Matrix.Rotation(math.radians(-90.0), 4, "X"),
    "Z": Matrix.Identity(4),
}

AXIS_INDEX = {
    "X": 0,
    "Y": 1,
    "Z": 2,
}

AXIS_CONSTRAINT = {
    "X": (True, False, False),
    "Y": (False, True, False),
    "Z": (False, False, True),
}

PLANE_CONSTRAINT = {
    "XY": (True, True, False),
    "XZ": (True, False, True),
    "YZ": (False, True, True),
}

PLANE_OFFSET = {
    "XY": Vector((5.0, 5.0, 0.0)),
    "XZ": Vector((5.0, 0.0, 5.0)),
    "YZ": Vector((0.0, 5.0, 5.0)),
}

PLANE_ROT = {
    "XY": Matrix.Identity(4),
    "XZ": Matrix.Rotation(math.radians(90.0), 4, "X"),
    "YZ": Matrix.Rotation(math.radians(90.0), 4, "Y"),
}

PLANE_NORMAL_AXIS = {
    "XY": "Z",
    "XZ": "Y",
    "YZ": "X",
}

# Modal operator identifiers and input mapping
_NATIVE_ROTATE_IDNAMES = frozenset({
    "TRANSFORM_OT_rotate",
    "TRANSFORM_OT_trackball",
})

_TRANSLATE_MODAL_IDNAMES = frozenset({
    "TRANSFORM_OT_translate",
    "CURSORTRANSFORM_OT_translate_modal",
})

_NUMERIC_DIGIT_MAP = {
    'ZERO': '0', 'ONE': '1', 'TWO': '2', 'THREE': '3', 'FOUR': '4',
    'FIVE': '5', 'SIX': '6', 'SEVEN': '7', 'EIGHT': '8', 'NINE': '9',
    'NUMPAD_0': '0', 'NUMPAD_1': '1', 'NUMPAD_2': '2', 'NUMPAD_3': '3',
    'NUMPAD_4': '4', 'NUMPAD_5': '5', 'NUMPAD_6': '6', 'NUMPAD_7': '7',
    'NUMPAD_8': '8', 'NUMPAD_9': '9',
}

# Modifier keys whose press or release changes rotation snapping
_ROTATE_SNAP_MODIFIER_KEYS = frozenset({
    'LEFT_CTRL',
    'RIGHT_CTRL',
    'LEFT_SHIFT',
    'RIGHT_SHIFT',
})

# Shared gizmo opacity
AXIS_IDLE_ALPHA = 0.6
AXIS_ACTIVE_ALPHA = 1.0

GHOST_AXIS_ALPHA = 0.5
GHOST_PLANE_FILL_ALPHA = 0.18
GHOST_PLANE_OUTLINE_ALPHA = 0.5

# Translation plane handles
PLANE_FILL_ALPHA = 0.30
PLANE_OUTLINE_ALPHA = 0.5
PLANE_FILL_HOVER_ALPHA = 0.55
PLANE_OUTLINE_HOVER_ALPHA = 1.0
PLANE_LINE_WIDTH = 1.04
PLANE_SCALE_BASIS = 0.14

# Rotation guide overlay
ROTATE_GUIDE_COLOR = (1.0, 1.0, 1.0, 0.85)
ROTATE_GUIDE_DASH_LENGTH = 4.0
ROTATE_GUIDE_GAP_LENGTH = 4.0
ROTATE_GUIDE_LINE_WIDTH = 1.0

ROTATE_GUIDE_SHADOW_COLOR = (0.0, 0.0, 0.0, 0.8)
ROTATE_GUIDE_SHADOW_OFFSET = Vector((3.0, -2.0))
ROTATE_GUIDE_SHADOW_LINE_WIDTH = 1.0

# Trackball mouse cursor
TRACKBALL_CURSOR_LINE_WIDTH = 2.0

# Rotation sector visuals
ROTATE_SECTOR_FILL_COLOR = (0.8, 0.8, 0.8, 0.2)
ROTATE_SECTOR_STEPS = 64
ROTATE_SECTOR_START_RADIUS_WIDTH = 1.0
ROTATE_SECTOR_END_RADIUS_WIDTH = 3.0

# Rotation guide sizing
ROTATE_RING_PIXEL_RADIUS = 2.12
ROTATE_VIEW_RING_PIXEL_RADIUS = 2.12
ROTATE_RING_BASIS_SAMPLE = 0.25

# Blender-style 3D constraint line rendering
CONSTRAINT_LINE_WIDTH = 2.0
CONSTRAINT_LINE_ACTIVE_BASE = (220, 220, 220)

# Middle-mouse axis picking
MMB_AXIS_SAMPLE = 0.25

# Rotation ring and free-rotate layout
ROTATE_SECTOR_SCALE_FACTOR = 0.97
ROTATE_VIEW_SECTOR_SCALE_FACTOR = 0.99
FREE_ROTATE_DISC_SCALE_FACTOR = 1.0
FREE_ROTATE_DISC_ALPHA_FACTOR = 0.05
FREE_ROTATE_DISC_CENTER_DEADZONE_FACTOR = 0.36

# Rotation snapping and tick marks
ROTATE_SNAP_STEP = math.radians(5.0)
ROTATE_SNAP_PRECISION_STEP = math.radians(1.0)
ROTATE_TICK_COLOR = (1.0, 1.0, 1.0, 0.95)

# Tick geometry: offsets and lengths are relative to ring radius; widths are in pixels.
ROTATE_TICK_OFFSET_LOCAL = 0.10
ROTATE_TICK_LENGTH_LOCAL = 0.10
ROTATE_TICK_WIDTH_PX = 1.0

ROTATE_VIEW_TICK_OFFSET_LOCAL = 0.10
ROTATE_VIEW_TICK_LENGTH_LOCAL = 0.10
ROTATE_VIEW_TICK_WIDTH_PX = 1.0

# Modes where the global controls can tell selected from unselected elements.
GLOBAL_CURSOR_MODES = frozenset({
    'OBJECT',
    'POSE',
    'EDIT_MESH',
    'EDIT_CURVE',
    'EDIT_SURFACE',
    'EDIT_ARMATURE',
    'EDIT_LATTICE',
    'EDIT_METABALL',
    'EDIT_CURVES',
    'EDIT_POINTCLOUD',
    'EDIT_GREASE_PENCIL',
})


# ── Runtime state ────────────────────────────────────────────────────────────

# Translation modal state
_TRANSLATE_GHOST_START_LOC = None
_TRANSLATE_GHOST_START_ORIENT = None
_TRANSLATE_ACTIVE_ORIENT = None


class RotationDrawState:
    """Shared state used by the rotation modal and gizmo drawing."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.active_orient = None
        self.active_view = None
        self.start_angle = 0.0
        self.total_angle = 0.0
        self.snap_active = False
        self.snap_step = ROTATE_SNAP_STEP


_ROTATE_DRAW_STATE = RotationDrawState()
_ROTATE_TRACKBALL_HANDOFF = None

# Previous constraint restored when leaving trackball rotation
_ROTATE_PREVIOUS_AXIS = None

# Region of the 3D View running the current cursor transform
_TRANSFORM_REGION_POINTER = None


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

# ── Context, viewport, and modal state ───────────────────────────────────────


def active_tool_is_cursor(context):
    """Return whether the 3D Cursor tool is active in the current mode."""
    workspace = getattr(context, "workspace", None)
    mode = getattr(context, "mode", None)

    if workspace is None or mode is None:
        return False

    tool = workspace.tools.from_space_view3d_mode(
        mode,
        create=False,
    )

    return tool is not None and tool.idname == "builtin.cursor"


def cursor_transform_context_valid(context):
    """Return whether cursor transforms can run in the active 3D View."""
    return (
        context.area is not None
        and context.area.type == 'VIEW_3D'
        and context.region is not None
        and context.region.type == 'WINDOW'
        and context.region_data is not None
        and cursor_controls_available(context)
    )


def cursor_controls_available(context):
    """Return whether the cursor operators may run: Cursor tool, global shortcuts or global gizmos."""
    return (
        active_tool_is_cursor(context)
        or global_shortcuts_available(context)
        or global_gizmos_available(context)
    )


def addon_preferences(context):
    """Return the add-on preferences, or None when the add-on is not enabled."""
    addon = context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def global_shortcuts_available(context):
    """Return whether the global shortcuts may transform the cursor in this context."""
    preferences = addon_preferences(context)

    return (
        preferences is not None
        and preferences.use_global_shortcuts
        and context.mode in GLOBAL_CURSOR_MODES
        and not has_relevant_selection(context)
    )


def global_gizmos_available(context):
    """Return whether the global gizmos may transform the cursor in this context."""
    preferences = addon_preferences(context)

    return (
        preferences is not None
        and preferences.use_global_gizmos
        and context.mode in GLOBAL_CURSOR_MODES
        and not has_relevant_selection(context)
    )


def viewport_allows_gizmo(context):
    """Return whether the active 3D View shows gizmos and tool gizmos."""
    space = getattr(context, "space_data", None)

    if space is None or space.type != 'VIEW_3D':
        return False

    return (
        getattr(space, "show_gizmo", True)
        and getattr(space, "show_gizmo_tool", True)
    )


def location_gizmo_enabled(context):
    """Return whether the active 3D View shows the Move gizmo."""
    space = getattr(context, "space_data", None)

    if space is None or space.type != 'VIEW_3D':
        return False

    return getattr(space, "show_gizmo_object_translate", True)


def rotation_gizmo_enabled(context):
    """Return whether the active 3D View shows the Rotate gizmo."""
    space = getattr(context, "space_data", None)

    if space is None or space.type != 'VIEW_3D':
        return False

    return getattr(space, "show_gizmo_object_rotate", True)


def modal_operator_running(context, operator_idnames):
    """Return whether one of the given modal operators is active in any window."""
    window_manager = getattr(context, "window_manager", None)

    if window_manager is None:
        return False

    return any(
        getattr(operator, "bl_idname", "") in operator_idnames
        for window in window_manager.windows
        for operator in getattr(window, "modal_operators", ())
    )


def translate_modal_running(context):
    """Return whether a native or custom translation modal is active."""
    return modal_operator_running(
        context,
        _TRANSLATE_MODAL_IDNAMES,
    )


def native_rotate_modal_running(context):
    """Return whether Blender's native rotate or trackball modal is active."""
    return modal_operator_running(
        context,
        _NATIVE_ROTATE_IDNAMES,
    )


# ── Selection detection ──────────────────────────────────────────────────────


def _any_flag_set(collection, property_name):
    """Return whether any item in a collection has a boolean property set."""
    count = len(collection)

    if count == 0:
        return False

    values = np.empty(count, dtype=bool)
    collection.foreach_get(property_name, values)
    return bool(values.any())


def _geometry_has_selection(attributes):
    """Return whether Curves, Point Cloud or Grease Pencil geometry has selected elements."""
    position = attributes.get("position")

    if position is None or len(position.data) == 0:
        return False

    selection = attributes.get(".selection")

    # Without a .selection attribute, Blender treats every element as selected.
    if selection is None:
        return True

    # TODO: Revisit this if Blender introduces other selection attribute types.
    # Currently, .selection attributes are expected to be BOOLEAN or FLOAT.
    dtype = bool if selection.data_type == 'BOOLEAN' else np.float32
    values = np.empty(len(selection.data), dtype=dtype)
    selection.data.foreach_get("value", values)
    return bool(values.any())


def _grease_pencil_layer_editable(layer):
    """Return whether a Grease Pencil layer and its parent groups are all visible and unlocked."""
    item = layer

    while item is not None:
        if item.hide or item.lock:
            return False

        item = item.parent_group

    return True


def _grease_pencil_has_selection(obj, context):
    """Return whether editable Grease Pencil drawings contain selected elements."""
    multi_frame = context.scene.tool_settings.use_grease_pencil_multi_frame_editing

    for layer in obj.data.layers:
        if not _grease_pencil_layer_editable(layer):
            continue

        frames = [layer.current_frame()]

        if multi_frame:
            frames.extend(frame for frame in layer.frames if frame.select)

        for frame in frames:
            if frame is not None and frame.drawing is not None:
                if _geometry_has_selection(frame.drawing.attributes):
                    return True

    return False


def _edit_object_has_selection(obj, context):
    """Return whether an object in Edit Mode has selected elements."""
    data = obj.data

    if obj.type == 'MESH':
        return data.total_vert_sel > 0

    if obj.type in {'CURVE', 'SURFACE'}:
        return any(
            _any_flag_set(spline.bezier_points, "select_control_point")
            or _any_flag_set(spline.bezier_points, "select_left_handle")
            or _any_flag_set(spline.bezier_points, "select_right_handle")
            or _any_flag_set(spline.points, "select")
            for spline in data.splines
        )

    if obj.type == 'LATTICE':
        return _any_flag_set(data.points, "select")

    # Native transform also moves hidden metaball elements while they are selected.
    if obj.type == 'META':
        return _any_flag_set(data.elements, "select")

    if obj.type in {'CURVES', 'POINTCLOUD'}:
        return _geometry_has_selection(data.attributes)

    if obj.type == 'GREASEPENCIL':
        return _grease_pencil_has_selection(obj, context)

    # Unknown object types keep Blender's native shortcuts in control.
    return True


def has_relevant_selection(context):
    """Check whether the current selection should prevent global cursor transforms."""
    mode = context.mode

    if mode == 'OBJECT':
        return bool(context.selected_objects)

    if mode == 'POSE':
        return bool(context.selected_pose_bones)

    # Matches native transform: visible, unlocked bones with the body or a joint selected.
    if mode == 'EDIT_ARMATURE':
        return any(
            (bone.select or bone.select_head or bone.select_tail) and not bone.lock
            for bone in (context.visible_bones or ())
        )

    if mode in GLOBAL_CURSOR_MODES:
        return any(
            _edit_object_has_selection(obj, context)
            for obj in context.objects_in_mode_unique_data
        )

    # Unsupported modes count as having a relevant selection, so Blender's
    # native shortcuts remain in control.
    return True


# ── Orientation helpers ──────────────────────────────────────────────────────


def get_orient_type(context):
    """Return the scene's active transform orientation type."""
    slots = context.scene.transform_orientation_slots
    return slots[0].type if slots else 'GLOBAL'


def get_cursor_rot_matrix(context):
    """Return the 3D Cursor rotation as a 4×4 matrix."""
    matrix = context.scene.cursor.matrix.copy()
    matrix.translation = (0.0, 0.0, 0.0)
    return matrix


def get_view_rot_matrix(context):
    """Return the viewport rotation as a 4×4 matrix."""
    region_data = context.region_data

    if region_data is None:
        return Matrix.Identity(4)

    return region_data.view_rotation.to_matrix().to_4x4()


def build_orient_matrix(context):
    """Return the transform basis, falling back to cursor orientation."""
    orient_type = get_orient_type(context)

    if orient_type == 'GLOBAL':
        return Matrix.Identity(4)

    if orient_type == 'VIEW':
        return get_view_rot_matrix(context)

    return get_cursor_rot_matrix(context)


def build_alternate_orient_matrix(context):
    """Return the second-press axis-constraint orientation."""
    if get_orient_type(context) == 'GLOBAL':
        return get_cursor_rot_matrix(context)

    return Matrix.Identity(4)


def alternate_orient_label(context):
    """Return the label for the second-press axis orientation."""
    if get_orient_type(context) == 'GLOBAL':
        return "Local"

    return "Global"


# ── Cursor rotation helpers ──────────────────────────────────────────────────


def get_cursor_quaternion(cursor):
    """Return the cursor rotation as a quaternion."""
    rotation_mode = cursor.rotation_mode

    if rotation_mode == 'QUATERNION':
        return cursor.rotation_quaternion.copy()

    if rotation_mode == 'AXIS_ANGLE':
        angle = cursor.rotation_axis_angle[0]
        axis = Vector(cursor.rotation_axis_angle[1:4]).normalized()
        return Quaternion(axis, angle)

    return cursor.rotation_euler.to_quaternion()


def cache_cursor_rotation_state(cursor):
    """Cache the cursor rotation state for a modal operation."""
    rotation_mode = cursor.rotation_mode

    if rotation_mode == 'QUATERNION':
        start_rotation = cursor.rotation_quaternion.copy()
    elif rotation_mode == 'AXIS_ANGLE':
        start_rotation = tuple(cursor.rotation_axis_angle)
    else:
        start_rotation = cursor.rotation_euler.copy()

    return {
        "rot_mode": rotation_mode,
        "start_rot": start_rotation,
        "start_quat": get_cursor_quaternion(cursor),
        "start_euler_compat": cursor.rotation_euler.copy(),
    }


def set_cursor_from_quaternion(cursor, quaternion, euler_compat):
    """Apply a quaternion while preserving the cursor's rotation mode."""
    rotation_mode = cursor.rotation_mode

    if rotation_mode == 'QUATERNION':
        cursor.rotation_quaternion = quaternion
        return

    if rotation_mode == 'AXIS_ANGLE':
        axis, angle = quaternion.to_axis_angle()
        cursor.rotation_axis_angle = (angle, axis.x, axis.y, axis.z)
        return

    cursor.rotation_euler = quaternion.to_euler(rotation_mode, euler_compat)


def restore_cursor_rotation(cursor, rotation_mode, start_rotation):
    """Restore a previously cached cursor rotation."""
    if rotation_mode == 'QUATERNION':
        cursor.rotation_quaternion = start_rotation
    elif rotation_mode == 'AXIS_ANGLE':
        cursor.rotation_axis_angle = start_rotation
    else:
        cursor.rotation_euler = start_rotation


def reset_cursor_rotation(cursor):
    """Reset the 3D Cursor rotation while preserving its rotation mode."""
    rotation_mode = cursor.rotation_mode

    if rotation_mode == 'QUATERNION':
        cursor.rotation_quaternion = Quaternion((1.0, 0.0, 0.0, 0.0))
    elif rotation_mode == 'AXIS_ANGLE':
        cursor.rotation_axis_angle = (0.0, 0.0, 0.0, 1.0)
    else:
        cursor.rotation_euler = (0.0, 0.0, 0.0)


# ── Modal operation helpers ──────────────────────────────────────────────────


def tag_viewport_redraw(context):
    """Redraw the active viewport region and area when available."""
    if context.region is not None:
        context.region.tag_redraw()

    if context.area is not None:
        context.area.tag_redraw()


def tag_all_viewports_redraw(context):
    """Redraw every 3D View so other viewports hide or restore their cursor gizmos."""
    for window in context.window_manager.windows:
        screen = window.screen

        if screen is None:
            continue

        for area in screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def set_transform_region(context):
    """Show transform feedback only in the active region and redraw every 3D View."""
    global _TRANSFORM_REGION_POINTER

    region = context.region
    _TRANSFORM_REGION_POINTER = region.as_pointer() if region is not None else None

    tag_all_viewports_redraw(context)


def cleanup_rotation_modal(context):
    """Clear shared rotation state and restore the viewport UI."""
    global _ROTATE_PREVIOUS_AXIS
    _ROTATE_PREVIOUS_AXIS = None

    window_manager = context.window_manager
    window_manager.cursortransform_active_rotate_axis = ""

    if context.area is not None:
        context.area.header_text_set(None)

    if context.window is not None:
        context.window.cursor_modal_restore()

    if context.workspace is not None:
        context.workspace.status_text_set(None)

    tag_viewport_redraw(context)
    tag_all_viewports_redraw(context)


def parse_numeric_input(numeric_input):
    """Convert modal numeric input to a float."""
    if numeric_input in ('', '-'):
        return 0.0

    if '/' in numeric_input:
        numerator, denominator = numeric_input.split('/', 1)

        try:
            if denominator == '':
                value = float(numerator)
                return 1.0 / value if abs(value) > 1e-12 else 0.0

            numerator = float(numerator) if numerator not in ('', '-') else 1.0
            denominator = float(denominator)

            return numerator / denominator if abs(denominator) > 1e-12 else 0.0
        except ValueError:
            return 0.0

    try:
        return float(numeric_input)
    except ValueError:
        return 0.0


def switch_rotation_to_native_translate(context, axis=None):
    """Finish cursor rotation and start native cursor translation."""
    cleanup_rotation_modal(context)

    if axis in {"X", "Y", "Z"}:
        bpy.ops.cursortransform.translate('INVOKE_DEFAULT', axis=axis, release_confirm=False)
        return

    bpy.ops.cursortransform.translate_free('INVOKE_DEFAULT', release_confirm=False)


# ── Status bar helpers ───────────────────────────────────────────────────────


def _draw_status_rotate_common(header, context, rotation_label, show_constraint_tools=True):
    """Draw the shared rotation shortcuts in the status bar."""
    row = header.layout.row(align=True)

    # Confirm
    row.label(text="", icon='MOUSE_LMB')
    row.label(text="Confirm")

    row.separator()

    # Cancel
    row.label(text="", icon='MOUSE_RMB')
    row.label(text="/")
    row.label(text="", icon='EVENT_ESC')
    row.label(text="   Cancel")

    row.separator()

    if show_constraint_tools:
        window_manager = context.window_manager
        has_constraint = window_manager.cursortransform_active_rotate_axis in {"X", "Y", "Z"}

        # Axis constraints
        row.label(text="", icon='EVENT_X')
        row.label(text="", icon='EVENT_Y')
        row.label(text="", icon='EVENT_Z')
        row.label(text="Axis")

        row.separator()

        # Clear constraints
        if has_constraint:
            row.label(text="", icon='EVENT_C')
            row.label(text="Clear Constraints")

            row.separator()

        # Automatic constraint
        row.label(text="", icon='MOUSE_MMB')
        row.label(text="Automatic Constraint")

        row.separator()

    # Snap
    row.label(text="", icon='EVENT_CTRL')
    row.label(text="   Snap Invert")

    row.separator()

    # Move
    row.label(text="", icon='EVENT_G')
    row.label(text="Move")

    row.separator()

    # Rotation mode
    row.label(text="", icon='EVENT_R')
    row.label(text=rotation_label)

    row.separator()

    # Precision mode
    row.label(text="", icon='KEY_SHIFT')
    row.label(text="Precision Mode")


def draw_status_rotate_axis(header, context):
    _draw_status_rotate_common(header, context, "Trackball", show_constraint_tools=True)


def draw_status_rotate_free(header, context):
    _draw_status_rotate_common(header, context, "Rotate", show_constraint_tools=False)


def draw_status_translate(header, context):
    """Draw the translation shortcuts in the status bar."""
    row = header.layout.row(align=True)

    window_manager = context.window_manager
    has_constraint = (
        window_manager.cursortransform_active_translate_axis != ""
    )

    # Confirm
    row.label(text="", icon='MOUSE_LMB')
    row.label(text="Confirm")

    row.separator()

    # Cancel
    row.label(text="", icon='MOUSE_RMB')
    row.label(text="/")
    row.label(text="", icon='EVENT_ESC')
    row.label(text="   Cancel")

    row.separator()

    # Axis constraints
    row.label(text="", icon='EVENT_X')
    row.label(text="", icon='EVENT_Y')
    row.label(text="", icon='EVENT_Z')
    row.label(text="Axis")

    row.separator()

    # Plane constraints
    row.label(text="", icon='KEY_SHIFT')
    row.label(text="", icon='EVENT_X')
    row.label(text="", icon='EVENT_Y')
    row.label(text="", icon='EVENT_Z')
    row.label(text="Plane")

    row.separator()

    # Clear constraints
    if has_constraint:
        row.label(text="", icon='EVENT_C')
        row.label(text="Clear Constraints")

        row.separator()

    # Snap invert
    row.label(text="", icon='EVENT_CTRL')
    row.label(text="   Snap Invert")

    row.separator()

    # Snap toggle
    row.label(text="", icon='KEY_SHIFT')
    row.label(text="", icon='EVENT_TAB')
    row.label(text="Snap Toggle")

    row.separator()

    # Rotate
    row.label(text="", icon='EVENT_R')
    row.label(text="Rotate")

    row.separator()

    # Automatic constraint
    row.label(text="", icon='MOUSE_MMB')
    row.label(text="Automatic Constraint")

    row.separator()

    # Precision mode
    row.label(text="", icon='KEY_SHIFT')
    row.label(text="Precision Mode")


# ── Gizmo appearance helpers ─────────────────────────────────────────────────


def get_theme_gizmo_colors(context):
    """Return the theme colors used by the transform gizmos."""
    theme = context.preferences.themes[0].user_interface

    return {
        "X": tuple(theme.axis_x)[:3],
        "Y": tuple(theme.axis_y)[:3],
        "Z": tuple(theme.axis_z)[:3],
        "VIEW": tuple(theme.gizmo_view_align)[:3],
    }


def smoothstep(edge_start, edge_end, value):
    """Return a smooth interpolation between two edge values."""
    if edge_start == edge_end:
        return 0.0

    factor = max(0.0, min(1.0, (value - edge_start) / (edge_end - edge_start)))
    return factor * factor * (3.0 - 2.0 * factor)


def axis_view_alpha(context, axis_vector, min_alpha=0.0, fade_start=0.88, fade_end=0.98):
    """Fade an axis as it becomes aligned with the view direction."""
    region_data = context.region_data

    if region_data is None:
        return 1.0

    view_direction = (region_data.view_rotation @ Vector((0.0, 0.0, -1.0))).normalized()
    axis_vector = axis_vector.normalized()
    alignment = abs(axis_vector.dot(view_direction))

    fade = smoothstep(fade_start, fade_end, alignment)
    return (1.0 - fade) + (min_alpha * fade)


def plane_view_alpha(context, plane_normal, min_alpha=0.0, fade_start=0.16, fade_end=0.26):
    """Fade a plane handle as it becomes edge-on to the view."""
    region_data = context.region_data

    if region_data is None:
        return 1.0

    view_direction = (region_data.view_rotation @ Vector((0.0, 0.0, -1.0))).normalized()
    plane_normal = plane_normal.normalized()
    alignment = abs(plane_normal.dot(view_direction))

    fade = smoothstep(fade_start, fade_end, alignment)
    return min_alpha + ((1.0 - min_alpha) * fade)


# ── 2D overlay geometry and drawing ──────────────────────────────────────────


def _build_sector_fan_vertices(start_angle, end_angle, steps):
    """Build triangle vertices for a filled circular sector."""
    vertices = []
    center = (0.0, 0.0, 0.0)
    previous_point = None

    for index in range(steps + 1):
        factor = index / steps
        angle = start_angle + (end_angle - start_angle) * factor
        point = (math.cos(angle), math.sin(angle), 0.0)

        if previous_point is not None:
            vertices.extend((center, previous_point, point))

        previous_point = point

    return vertices


def _build_circle_fan_vertices(radius, segments):
    """Build triangle vertices for a filled circle."""
    vertices = []
    center = (0.0, 0.0, 0.0)

    for index in range(segments):
        start_angle = (index / segments) * math.tau
        end_angle = ((index + 1) / segments) * math.tau

        start_point = (
            math.cos(start_angle) * radius,
            math.sin(start_angle) * radius,
            0.0,
        )
        end_point = (
            math.cos(end_angle) * radius,
            math.sin(end_angle) * radius,
            0.0,
        )

        vertices.extend((center, start_point, end_point))

    return vertices


def _draw_radius_line(angle, color, line_width):
    """Draw a Blender-style rotation radius in pixel width."""
    vertices = [
        (0.0, 0.0, 0.0),
        (math.cos(angle), math.sin(angle), 0.0),
    ]

    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'LINES', {"pos": vertices})

    shader.bind()
    shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
    shader.uniform_float("lineWidth", line_width * bpy.context.preferences.system.pixel_size)
    shader.uniform_float("color", color)

    batch.draw(shader)


def _draw_dashed_line_2d(start, end, color, dash_length, gap_length, line_width):
    """Draw an antialiased dashed line in screen space."""
    if start is None or end is None:
        return

    line_vector = end - start
    line_length = line_vector.length

    if line_length <= 1e-6:
        return

    pixel_size = bpy.context.preferences.system.pixel_size
    dash_pixels = dash_length * pixel_size
    gap_pixels = gap_length * pixel_size
    width_pixels = line_width * pixel_size

    step = dash_pixels + gap_pixels

    if step <= 1e-6:
        return

    direction = line_vector.normalized()
    segments = []
    position = 0.0

    # Build the pattern backward so any partial dash ends near the pivot.
    while position < line_length:
        segment_end = end - direction * position
        segment_start = end - direction * min(
            position + dash_pixels,
            line_length,
        )

        segments.extend((segment_start, segment_end))
        position += step

    if not segments:
        return

    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    batch = batch_for_shader(
        shader,
        'LINES',
        {"pos": segments},
    )

    previous_blend = gpu.state.blend_get()

    try:
        gpu.state.blend_set('ALPHA')

        shader.bind()
        shader.uniform_float(
            "viewportSize",
            gpu.state.viewport_get()[2:],
        )
        shader.uniform_float("lineWidth", width_pixels)
        shader.uniform_float("color", color)
        batch.draw(shader)
    finally:
        gpu.state.blend_set(previous_blend)


# ── 2D ring and rotation math ────────────────────────────────────────────────


def _solve_2d_basis(vector, basis_x, basis_y):
    """Return 2D basis coefficients, or None for a degenerate basis."""
    determinant = (
        basis_x.x * basis_y.y
        - basis_x.y * basis_y.x
    )

    if abs(determinant) < 1e-8:
        return None

    coefficient_x = (
        vector.x * basis_y.y
        - vector.y * basis_y.x
    ) / determinant

    coefficient_y = (
        basis_x.x * vector.y
        - basis_x.y * vector.x
    ) / determinant

    return coefficient_x, coefficient_y


def _screen_angle_delta(center, previous_mouse, current_mouse):
    """Return Blender-style signed mouse-angle change around a screen-space center."""
    previous_direction = previous_mouse - center
    current_direction = current_mouse - center

    if previous_direction.length <= 1e-8 or current_direction.length <= 1e-8:
        return 0.0

    previous_direction.normalize()
    current_direction.normalize()

    dot = previous_direction.dot(current_direction)

    if dot >= 0.0:
        angle_delta = 2.0 * math.asin(
            min(1.0, (previous_direction - current_direction).length / 2.0)
        )
    else:
        angle_delta = math.pi - 2.0 * math.asin(
            min(1.0, (previous_direction + current_direction).length / 2.0)
        )

    if previous_direction.cross(current_direction) > 0.0:
        angle_delta = -angle_delta

    return angle_delta


def _ellipse_angle_from_mouse(center, mouse, basis_x, basis_y):
    """Return the mouse angle within a projected ellipse basis."""
    if center is None or mouse is None or basis_x is None or basis_y is None:
        return None

    coefficients = _solve_2d_basis(mouse - center, basis_x, basis_y)

    if coefficients is None:
        return None

    coefficient_x, coefficient_y = coefficients

    if abs(coefficient_x) < 1e-8 and abs(coefficient_y) < 1e-8:
        return None

    return math.atan2(coefficient_y, coefficient_x)


# ── Screen-space projection helpers ──────────────────────────────────────────


def _build_screen_space_ring_basis(context, center_2d, center_3d, ring_matrix, pixel_radius):
    """Build a fixed-size screen-space basis for a projected rotation ring."""
    if center_2d is None:
        return None, None

    sample_distance = ROTATE_RING_BASIS_SAMPLE

    point_x_2d = view3d_utils.location_3d_to_region_2d(
        context.region, context.region_data,
        center_3d + ring_matrix.col[0].to_3d() * sample_distance
    )
    point_y_2d = view3d_utils.location_3d_to_region_2d(
        context.region, context.region_data,
        center_3d + ring_matrix.col[1].to_3d() * sample_distance
    )

    if point_x_2d is None or point_y_2d is None:
        return None, None

    vector_x = point_x_2d - center_2d
    vector_y = point_y_2d - center_2d
    length_x = vector_x.length
    length_y = vector_y.length

    if length_x <= 1e-6 or length_y <= 1e-6:
        return None, None

    # Preserve the projected ellipse shape while keeping a fixed screen size.
    maximum_length = max(length_x, length_y)
    basis_x_2d = vector_x.normalized() * pixel_radius * (length_x / maximum_length)
    basis_y_2d = vector_y.normalized() * pixel_radius * (length_y / maximum_length)

    return basis_x_2d, basis_y_2d


def _project_axis_dir_2d(context, center_3d, axis_vector):
    """Project a 3D axis into a normalized screen-space direction."""
    center_2d = view3d_utils.location_3d_to_region_2d(context.region, context.region_data, center_3d)
    tip_2d = view3d_utils.location_3d_to_region_2d(
        context.region, context.region_data,
        center_3d + axis_vector.normalized() * MMB_AXIS_SAMPLE
    )

    if center_2d is None or tip_2d is None:
        return None

    direction_2d = tip_2d - center_2d

    if direction_2d.length <= 1e-6:
        return None

    return direction_2d.normalized()


def _view_vector_at_location(context, location):
    """Return Blender's view_vector_calc equivalent."""
    rv3d = context.region_data
    view_inv = rv3d.view_matrix.inverted()
    vector = view_inv.translation - location if rv3d.is_perspective else view_inv.col[2].to_3d()
    return vector.normalized()


def _axis_points_to_screen(context, location, axis):
    """Return whether the rotation axis points toward the viewer."""
    return axis.dot(_view_vector_at_location(context, location)) > 0.0


def _closest_axis_to_mouse(mouse_2d, center_2d, axis_directions_2d):
    """Return the projected axis most aligned with the mouse direction."""
    if mouse_2d is None or center_2d is None or not axis_directions_2d:
        return None

    mouse_direction = mouse_2d - center_2d

    if mouse_direction.length <= 1e-6:
        return None

    mouse_direction.normalize()

    closest_axis = None
    best_alignment = -1.0

    for axis in ("X", "Y", "Z"):
        direction = axis_directions_2d.get(axis)

        if direction is None:
            continue

        alignment = abs(mouse_direction.dot(direction))

        if alignment > best_alignment:
            best_alignment = alignment
            closest_axis = axis

    return closest_axis


# ── Constraint line drawing ──────────────────────────────────────────────────


def constraint_axis_color(context, axis, candidate=False):
    """Calculate an axis color using Blender's native make_axis_color() logic."""
    theme = context.preferences.themes[0]
    axis_color = getattr(theme.user_interface, "axis_" + axis.lower())

    if candidate:
        base = [round(channel * 255) for channel in theme.view_3d.grid[:3]]
    else:
        base = CONSTRAINT_LINE_ACTIVE_BASE

    # Theme colors are stored as 8-bit values, so rounding recovers them exactly.
    channels = (
        math.floor(0.5 * base_channel + 0.5 * round(axis_channel * 255)) - 10
        for base_channel, axis_channel in zip(base, axis_color[:3])
    )

    return tuple(max(0, min(255, channel)) / 255.0 for channel in channels) + (1.0,)


def _draw_constraint_lines(region_pointer, center, orient, active_axes, show_candidates):
    """Draw 3D constraint lines using Blender's native transform rendering approach."""
    context = bpy.context
    region = context.region
    space = context.space_data

    # Follow Blender 5.2's behavior in both Blender 4.5 and 5.2:
    # draw only in the initiating 3D View when overlays are enabled.
    if region is None or region.as_pointer() != region_pointer:
        return

    if space is None or space.type != 'VIEW_3D' or not space.overlay.show_overlays:
        return

    # Middle-mouse candidates are drawn first so the constrained axis stays on top.
    lines = []

    if show_candidates:
        lines.extend((axis, True) for axis in ("X", "Y", "Z"))

    lines.extend((axis, False) for axis in active_axes)

    if not lines:
        return

    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')

    previous_blend = gpu.state.blend_get()
    previous_depth_test = gpu.state.depth_test_get()
    previous_depth_mask = gpu.state.depth_mask_get()

    try:
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(False)

        shader.bind()
        shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
        shader.uniform_float("lineWidth", CONSTRAINT_LINE_WIDTH * context.preferences.system.pixel_size)

        for axis, candidate in lines:
            offset = orient.col[AXIS_INDEX[axis]].to_3d().normalized() * space.clip_end
            batch = batch_for_shader(shader, 'LINES', {"pos": [center + offset, center - offset]})

            shader.uniform_float("color", constraint_axis_color(context, axis, candidate))
            batch.draw(shader)
    finally:
        gpu.state.depth_mask_set(previous_depth_mask)
        gpu.state.depth_test_set(previous_depth_test)
        gpu.state.blend_set(previous_blend)


def _draw_translate_constraint_lines(operator, region_pointer):
    """Draw the constraint lines of the custom translation modal."""
    if operator._mmb_held:
        active_axes = (operator._axis,) if operator._axis in {"X", "Y", "Z"} else ()
    elif operator._axis in {"X", "Y", "Z"}:
        active_axes = (operator._axis,)
    elif operator._plane_exclude_axis in {"X", "Y", "Z"}:
        active_axes = tuple(
            axis for axis in ("X", "Y", "Z") if axis != operator._plane_exclude_axis
        )
    else:
        active_axes = ()

    _draw_constraint_lines(
        region_pointer, operator._start_loc, operator._get_active_orient(),
        active_axes, operator._mmb_held
    )


def _draw_rotate_constraint_lines(operator, region_pointer):
    """Draw the constraint lines of the custom rotation modal."""
    active_axes = (operator.axis,) if operator.axis in {"X", "Y", "Z"} else ()

    _draw_constraint_lines(
        region_pointer, operator._start_loc, operator._get_active_orient(),
        active_axes, operator._mmb_held
    )


# ── Rotation guide drawing ───────────────────────────────────────────────────


def _rotate_guide_draw_op(operator, region_pointer):
    """Draw the screen-space guide for the active rotation modal."""
    region = bpy.context.region

    # Draw only in the 3D View running the rotation.
    if region is None or region.as_pointer() != region_pointer:
        return

    center = operator._guide_center_2d
    mouse = operator._guide_mouse_2d

    if center is None or mouse is None:
        return

    shadow_start = center + ROTATE_GUIDE_SHADOW_OFFSET
    shadow_end = mouse + ROTATE_GUIDE_SHADOW_OFFSET

    _draw_dashed_line_2d(
        shadow_start,
        shadow_end,
        ROTATE_GUIDE_SHADOW_COLOR,
        ROTATE_GUIDE_DASH_LENGTH,
        ROTATE_GUIDE_GAP_LENGTH,
        ROTATE_GUIDE_SHADOW_LINE_WIDTH,
    )

    _draw_dashed_line_2d(
        center,
        mouse,
        ROTATE_GUIDE_COLOR,
        ROTATE_GUIDE_DASH_LENGTH,
        ROTATE_GUIDE_GAP_LENGTH,
        ROTATE_GUIDE_LINE_WIDTH,
    )

    _draw_rotation_cursor(operator)


def _draw_rotation_cursor(operator):
    """Draw Blender-style angle helper arrows at the mouse position."""
    context = bpy.context
    mouse = operator._guide_mouse_2d
    center = operator._guide_center_2d

    if mouse is None or center is None:
        return

    direction = mouse - center

    if direction.length <= 1e-6:
        return

    pixel_size = context.preferences.system.pixel_size
    ui_scale = context.preferences.system.ui_scale

    arrow_width = TRACKBALL_CURSOR_LINE_WIDTH * pixel_size
    offset = int(5.0 * ui_scale)
    length = int((6.0 * ui_scale) + (4.0 * pixel_size))
    size = int((3.0 * ui_scale) + (2.0 * pixel_size))
    adjust = math.sqrt(2.0) * arrow_width / 4.0

    angle = math.atan2(direction.y, direction.x)
    cosine = math.cos(angle)
    sine = math.sin(angle)

    # Blender offsets the arrow pair one pixel toward the transform center line.
    origin = mouse + Vector((cosine, sine))

    def transform_vertex(vertex):
        x, y = vertex
        return (
            origin.x + x * cosine - y * sine,
            origin.y + x * sine + y * cosine,
        )

    def arrow_vertices(direction):
        local_offset = offset
        local_length = length
        local_size = size
        local_adjust = adjust

        if direction == "DOWN":
            local_offset = -local_offset
            local_length = -local_length
            local_size = -local_size
            local_adjust = -local_adjust

        vertices = [
            (0.0, local_offset),
            (0.0, local_offset + local_length),

            (local_adjust, local_offset + local_length + local_adjust),
            (-local_size, local_offset + local_length - local_size),

            (0.0, local_offset + local_length),
            (local_size, local_offset + local_length - local_size),
        ]

        return [transform_vertex(vertex) for vertex in vertices]

    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')

    previous_blend = gpu.state.blend_get()

    try:
        gpu.state.blend_set('ALPHA')

        shader.bind()
        shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])

        vertices = arrow_vertices("DOWN") + arrow_vertices("UP")

        batch = batch_for_shader(shader, 'LINES', {"pos": vertices})

        # Blender draws a wider dark background pass first.
        shader.uniform_float("lineWidth", arrow_width * 2.0)
        shader.uniform_float("color", (0.0, 0.0, 0.0, 0.8))
        batch.draw(shader)

        # Then the white foreground arrows.
        shader.uniform_float("lineWidth", arrow_width)
        shader.uniform_float("color", (1.0, 1.0, 1.0, 1.0))
        batch.draw(shader)
    finally:
        gpu.state.blend_set(previous_blend)


def _draw_trackball_cursor(operator, region_pointer):
    """Draw Blender-style trackball helper arrows at the mouse position."""
    context = bpy.context
    region = context.region

    # Draw only in the 3D View running the rotation.
    if region is None or region.as_pointer() != region_pointer:
        return

    mouse = operator._cursor_mouse_2d

    if mouse is None:
        return

    pixel_size = context.preferences.system.pixel_size
    ui_scale = context.preferences.system.ui_scale

    arrow_width = TRACKBALL_CURSOR_LINE_WIDTH * pixel_size
    offset = int(5.0 * ui_scale)
    length = int((6.0 * ui_scale) + (4.0 * pixel_size))
    size = int((3.0 * ui_scale) + (2.0 * pixel_size))
    adjust = math.sqrt(2.0) * arrow_width / 4.0

    def arrow_vertices(direction):
        local_offset = offset
        local_length = length
        local_size = size
        local_adjust = adjust

        if direction in {"LEFT", "DOWN"}:
            local_offset = -local_offset
            local_length = -local_length
            local_size = -local_size
            local_adjust = -local_adjust

        if direction in {"LEFT", "RIGHT"}:
            return [
                (mouse.x + local_offset, mouse.y),
                (mouse.x + local_offset + local_length, mouse.y),

                (
                    mouse.x + local_offset + local_length + local_adjust,
                    mouse.y + local_adjust,
                ),
                (
                    mouse.x + local_offset + local_length - local_size,
                    mouse.y - local_size,
                ),

                (mouse.x + local_offset + local_length, mouse.y),
                (
                    mouse.x + local_offset + local_length - local_size,
                    mouse.y + local_size,
                ),
            ]

        return [
            (mouse.x, mouse.y + local_offset),
            (mouse.x, mouse.y + local_offset + local_length),

            (
                mouse.x + local_adjust,
                mouse.y + local_offset + local_length + local_adjust,
            ),
            (
                mouse.x - local_size,
                mouse.y + local_offset + local_length - local_size,
            ),

            (mouse.x, mouse.y + local_offset + local_length),
            (
                mouse.x + local_size,
                mouse.y + local_offset + local_length - local_size,
            ),
        ]

    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')

    previous_blend = gpu.state.blend_get()

    try:
        gpu.state.blend_set('ALPHA')

        shader.bind()
        shader.uniform_float(
            "viewportSize",
            gpu.state.viewport_get()[2:],
        )

        # Match Blender's wider background pass, offset by one pixel.
        background_offset = Vector((pixel_size, -pixel_size))
        background_vertices = []

        for direction in ("RIGHT", "LEFT", "UP", "DOWN"):
            background_vertices.extend(
                Vector(vertex) + background_offset
                for vertex in arrow_vertices(direction)
            )

        background_batch = batch_for_shader(shader, 'LINES', {"pos": background_vertices})

        shader.uniform_float("lineWidth", arrow_width * 2.0)
        shader.uniform_float("color", (0.0, 0.0, 0.0, 0.8))
        background_batch.draw(shader)

        shader.uniform_float("lineWidth", arrow_width)

        horizontal_vertices = arrow_vertices("RIGHT") + arrow_vertices("LEFT")
        horizontal_batch = batch_for_shader(shader, 'LINES', {"pos": horizontal_vertices})

        shader.uniform_float("color", constraint_axis_color(context, "X", candidate=True))
        horizontal_batch.draw(shader)

        vertical_vertices = arrow_vertices("UP") + arrow_vertices("DOWN")
        vertical_batch = batch_for_shader(shader, 'LINES', {"pos": vertical_vertices})

        shader.uniform_float("color", constraint_axis_color(context, "Y", candidate=True))
        vertical_batch.draw(shader)
    finally:
        gpu.state.blend_set(previous_blend)


# ─────────────────────────────────────────────────────────────────────────────
# Numeric Input State
# ─────────────────────────────────────────────────────────────────────────────


class NumericInputState:
    """Manage numeric input, cursor positions, and editing state."""

    def __init__(self, component_count=1):
        self.inputs = [""] * component_count
        self.cursors = [0] * component_count
        self.edited = [False] * component_count
        self.active_component = 0
        self.is_active = False
        self.last_action = None

    @property
    def component_count(self):
        return len(self.inputs)

    @property
    def active_input(self):
        return self.inputs[self.active_component]

    @property
    def active(self):
        return self.is_active

    def value(self, component=None):
        """Return a component's parsed numeric value."""
        if component is None:
            component = self.active_component

        return parse_numeric_input(self.inputs[component])

    def next_component(self):
        self.active_component = (self.active_component + 1) % self.component_count

    def move_cursor_left(self):
        component = self.active_component
        self.cursors[component] = max(0, self.cursors[component] - 1)

    def move_cursor_right(self):
        component = self.active_component
        self.cursors[component] = min(len(self.inputs[component]), self.cursors[component] + 1)

    def move_cursor_home(self):
        self.cursors[self.active_component] = 0

    def move_cursor_end(self):
        component = self.active_component
        self.cursors[component] = len(self.inputs[component])

    def insert(self, text):
        component = self.active_component
        cursor = self.cursors[component]
        value = self.inputs[component]

        self.inputs[component] = value[:cursor] + text + value[cursor:]
        self.cursors[component] += len(text)

    def backspace(self):
        component = self.active_component
        cursor = self.cursors[component]

        if cursor == 0:
            return False

        value = self.inputs[component]

        self.inputs[component] = value[:cursor - 1] + value[cursor:]
        self.cursors[component] -= 1

        return True

    def delete(self):
        component = self.active_component
        cursor = self.cursors[component]
        value = self.inputs[component]

        if cursor >= len(value):
            return False

        self.inputs[component] = value[:cursor] + value[cursor + 1:]
        return True

    def copy(self):
        """Copy the active numeric input to Blender's clipboard."""
        bpy.context.window_manager.clipboard = self.active_input

    def paste(self):
        """Paste a valid numeric value at the input cursor."""
        text = bpy.context.window_manager.clipboard.strip()

        if not text:
            return False

        component = self.active_component
        cursor = self.cursors[component]
        value = self.inputs[component]

        candidate = value[:cursor] + text + value[cursor:]

        try:
            if '/' in candidate:
                numerator, denominator = candidate.split('/', 1)

                if numerator not in ('', '-'):
                    float(numerator)

                if denominator:
                    float(denominator)
            else:
                float(candidate)
        except ValueError:
            return False

        self.inputs[component] = candidate
        self.cursors[component] = cursor + len(text)
        self.edited[component] = True
        self.is_active = True
        return True

    def text_with_cursor(self, component=None):
        """Return numeric input with the edit cursor inserted."""
        if component is None:
            component = self.active_component

        value = self.inputs[component]
        cursor = self.cursors[component]

        return value[:cursor] + "|" + value[cursor:]

    def display_text(self, component=None, value_formatter=None):
        """Return Blender-style text for a numeric input component."""
        if component is None:
            component = self.active_component

        is_active_component = component == self.active_component
        was_edited = self.edited[component]
        value = self.inputs[component]

        if not was_edited:
            if self.is_active and is_active_component:
                return "|NONE"

            return "NONE"

        if is_active_component:
            text = f"[{self.text_with_cursor(component)}]"

            if value_formatter is not None:
                text += f" = {value_formatter(self.value(component))}"

            return text

        if value in {"", "-"}:
            return "0"

        if value_formatter is not None:
            return value_formatter(self.value(component))

        return value

    def handle_key(self, event):
        """Handle a keypress for modal numeric input."""
        key = event.type
        component = self.active_component
        self.last_action = None

        if event.ctrl and key == 'C' and self.is_active:
            self.copy()
            return False, True

        if event.ctrl and key == 'V':
            if self.paste():
                self.last_action = "EDIT"

            return False, True

        if key in _NUMERIC_DIGIT_MAP:
            self.is_active = True
            self.edited[component] = True
            self.insert(_NUMERIC_DIGIT_MAP[key])
            return False, True

        if key in {'PERIOD', 'NUMPAD_PERIOD'}:
            self.is_active = True
            self.edited[component] = True

            if '.' not in self.active_input:
                self.insert('.')

            return False, True

        if key in {'MINUS', 'NUMPAD_MINUS'}:
            self.is_active = True
            self.edited[component] = True

            value = self.inputs[component]
            cursor = self.cursors[component]

            if value.startswith('-'):
                self.inputs[component] = value[1:]
                self.cursors[component] = max(0, cursor - 1)
            else:
                self.inputs[component] = '-' + value
                self.cursors[component] = cursor + 1

            return False, True

        if key in {'SLASH', 'NUMPAD_SLASH'} and self.is_active:
            if '/' not in self.active_input:
                self.insert('/')

            return False, True

        if key == 'BACK_SPACE' and self.is_active:
            if self.active_input:
                self.backspace()
            elif self.edited[component]:
                self.edited[component] = False
                self.last_action = "RESET"
            else:
                self.is_active = False
                self.last_action = "CANCEL"

            return False, True

        if key == 'DEL' and self.is_active:
            self.delete()
            return False, True

        if key == 'LEFT_ARROW' and self.is_active:
            self.move_cursor_left()
            return False, True

        if key == 'RIGHT_ARROW' and self.is_active:
            self.move_cursor_right()
            return False, True

        if key == 'HOME' and self.is_active:
            self.move_cursor_home()
            return False, True

        if key == 'END' and self.is_active:
            self.move_cursor_end()
            return False, True

        if key in {'RET', 'NUMPAD_ENTER'} and self.is_active:
            return True, True

        return False, False


# ─────────────────────────────────────────────────────────────────────────────
# Rotation Operators
# ─────────────────────────────────────────────────────────────────────────────


class CURSORTRANSFORM_OT_rotate_modal(bpy.types.Operator):
    """Rotate the 3D Cursor around a frozen axis by dragging."""

    bl_idname = "cursortransform.rotate_modal"
    bl_label = "Cursor Rotate"
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    axis: bpy.props.StringProperty(default="Z")

    @classmethod
    def poll(cls, context):
        return cursor_transform_context_valid(context)

    def invoke(self, context, event):
        cursor = context.scene.cursor

        self._start_loc = cursor.matrix.translation.copy()

        rotation_state = cache_cursor_rotation_state(cursor)
        self._rot_mode = rotation_state["rot_mode"]
        self._start_rot = rotation_state["start_rot"]
        self._start_quat = rotation_state["start_quat"]
        self._start_euler_compat = rotation_state["start_euler_compat"]

        # Freeze the transform bases for the duration of the modal operation.
        self._start_orient = build_orient_matrix(context).copy()
        self._start_orient_alternate = (
            build_alternate_orient_matrix(context).copy()
        )
        self._using_alternate_orient = False
        self._start_view = get_view_rot_matrix(context).copy()

        _ROTATE_DRAW_STATE.active_orient = self._start_orient.copy()
        _ROTATE_DRAW_STATE.active_view = self._start_view.copy()

        self._guide_center_2d = view3d_utils.location_3d_to_region_2d(
            context.region, context.region_data, self._start_loc
        )
        self._guide_mouse_2d = Vector((event.mouse_region_x, event.mouse_region_y))
        self._guide_start_mouse_2d = self._guide_mouse_2d.copy()

        gizmo_size = max(context.preferences.view.gizmo_size, 1)

        if self.axis == "VIEW":
            ring_matrix = self._start_view.copy()
            pixel_radius = gizmo_size * ROTATE_VIEW_RING_PIXEL_RADIUS
        else:
            ring_matrix = self._get_active_orient() @ AXIS_ROT[self.axis]
            pixel_radius = gizmo_size * ROTATE_RING_PIXEL_RADIUS

        self._guide_basis_x_2d, self._guide_basis_y_2d = _build_screen_space_ring_basis(
            context, self._guide_center_2d, self._start_loc, ring_matrix, pixel_radius
        )

        self._guide_start_angle = _ellipse_angle_from_mouse(
            self._guide_center_2d, self._guide_start_mouse_2d,
            self._guide_basis_x_2d, self._guide_basis_y_2d
        ) or 0.0

        self._guide_total_angle = 0.0
        self._guide_mouse_offset = Vector((0.0, 0.0))
        self._guide_previous_mouse_2d = self._guide_start_mouse_2d.copy()

        _ROTATE_DRAW_STATE.start_angle = self._guide_start_angle
        _ROTATE_DRAW_STATE.total_angle = 0.0

        set_transform_region(context)

        self._guide_handler = bpy.types.SpaceView3D.draw_handler_add(
            _rotate_guide_draw_op, (self, context.region.as_pointer()), 'WINDOW', 'POST_PIXEL'
        )
        self._constraint_line_handler = bpy.types.SpaceView3D.draw_handler_add(
            _draw_rotate_constraint_lines,
            (self, context.region.as_pointer()),
            'WINDOW',
            'POST_VIEW',
        )

        context.workspace.status_text_set(draw_status_rotate_axis)
        context.window.cursor_modal_set('NONE')

        window_manager = context.window_manager
        window_manager.cursortransform_active_rotate_axis = self.axis

        self._numeric = NumericInputState(component_count=1)
        self._mmb_held = False
        self._mmb_axis_dirs_2d = None

        self._update_header_text(context, 0.0)

        window_manager.modal_handler_add(self)
        tag_viewport_redraw(context)

        return {'RUNNING_MODAL'}

    def _remove_guide_handler(self):
        """Remove the guide and constraint-line handlers and clear their cached state."""
        if getattr(self, "_guide_handler", None) is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._guide_handler, 'WINDOW')
            self._guide_handler = None

        if getattr(self, "_constraint_line_handler", None) is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._constraint_line_handler, 'WINDOW')
            self._constraint_line_handler = None

        _ROTATE_DRAW_STATE.reset()

        self._guide_center_2d = None
        self._guide_mouse_2d = None
        self._guide_start_mouse_2d = None
        self._guide_basis_x_2d = None
        self._guide_basis_y_2d = None
        self._guide_start_angle = 0.0
        self._guide_total_angle = 0.0
        self._guide_previous_mouse_2d = None

    def _get_active_orient(self):
        if self._using_alternate_orient:
            return self._start_orient_alternate

        return self._start_orient

    def _get_frozen_axis_vector(self):
        """Return the Blender-style frozen world-space rotation axis."""
        if self.axis == "VIEW":
            return -(self._start_view @ Vector((0.0, 0.0, 1.0))).normalized()

        axis_index = AXIS_INDEX[self.axis]
        return self._get_active_orient().col[axis_index].to_3d().normalized()

    def _get_applied_mouse_angle(self, context, angle, snap=False, precision=False):
        """Apply Blender's mouse-driven rotation direction and snapping."""
        if _axis_points_to_screen(context, self._start_loc, self._get_frozen_axis_vector()):
            angle = -angle

        if not snap:
            return angle

        snap_step = ROTATE_SNAP_PRECISION_STEP if precision else ROTATE_SNAP_STEP
        return round(angle / snap_step) * snap_step

    def _format_angle(self, value):
        return f"{value:.2f}"

    def _update_header_text(self, context, angle):
        if self._numeric.active:
            angle_text = self._numeric.display_text(0, self._format_angle)
        else:
            angle_text = self._format_angle(math.degrees(angle))

        if self.axis == "VIEW":
            context.area.header_text_set(f"Rotation: {angle_text}")
            return

        if self._using_alternate_orient:
            orientation_label = alternate_orient_label(context).lower()
        else:
            orientation_label = get_orient_type(context).lower()

        context.area.header_text_set(f"Rotation: {angle_text} along {orientation_label} {self.axis}")

    def _switch_axis_constraint(self, context, event, new_axis, use_alternate_orient=False):
        """Switch the rotation constraint while preserving Blender-style transform input."""
        if new_axis not in {"X", "Y", "Z", "VIEW"}:
            return

        if self.axis == new_axis and self._using_alternate_orient == use_alternate_orient:
            return

        self.axis = new_axis
        self._using_alternate_orient = use_alternate_orient

        _ROTATE_DRAW_STATE.active_orient = self._get_active_orient().copy()

        gizmo_size = max(context.preferences.view.gizmo_size, 1)

        if self.axis == "VIEW":
            ring_matrix = self._start_view.copy()
            pixel_radius = gizmo_size * ROTATE_VIEW_RING_PIXEL_RADIUS
        else:
            ring_matrix = self._get_active_orient() @ AXIS_ROT[self.axis]
            pixel_radius = gizmo_size * ROTATE_RING_PIXEL_RADIUS

        self._guide_basis_x_2d, self._guide_basis_y_2d = _build_screen_space_ring_basis(
            context, self._guide_center_2d, self._start_loc, ring_matrix, pixel_radius
        )

        self._guide_start_angle = _ellipse_angle_from_mouse(
            self._guide_center_2d, self._guide_start_mouse_2d,
            self._guide_basis_x_2d, self._guide_basis_y_2d
        ) or 0.0

        if self._numeric.active:
            angle = math.radians(self._numeric.value())
        else:
            angle = self._get_applied_mouse_angle(
                context, self._guide_total_angle, event.ctrl, event.shift
            )

        _ROTATE_DRAW_STATE.start_angle = self._guide_start_angle
        _ROTATE_DRAW_STATE.total_angle = angle

        context.window_manager.cursortransform_active_rotate_axis = self.axis

        self._apply_rotation(context, angle)
        self._update_header_text(context, angle)

        tag_viewport_redraw(context)

    def _advance_axis_cycle(self, context, event, axis):
        """Advance the active axis through primary, alternate, and View modes."""
        if self.axis == axis and not self._using_alternate_orient:
            self._switch_axis_constraint(context, event, axis, use_alternate_orient=True)
        elif self.axis == axis and self._using_alternate_orient:
            self._switch_axis_constraint(context, event, "VIEW")
        else:
            self._switch_axis_constraint(context, event, axis)

    def _clear_constraints(self, context, event):
        """Clear an axis constraint and return to View rotation."""
        if self.axis not in {"X", "Y", "Z"}:
            return

        self._switch_axis_constraint(context, event, "VIEW", use_alternate_orient=False)

    def _swap_to_trackball(self, context):
        """Switch from constrained rotation to trackball rotation."""
        global _ROTATE_PREVIOUS_AXIS
        global _ROTATE_TRACKBALL_HANDOFF

        previous_axis = self.axis

        _ROTATE_TRACKBALL_HANDOFF = {
            "rot_mode": self._rot_mode,
            "start_rot": self._start_rot.copy() if hasattr(self._start_rot, "copy") else self._start_rot,
            "start_quat": self._start_quat.copy(),
            "start_euler_compat": self._start_euler_compat.copy(),
            "start_mouse_2d": self._guide_start_mouse_2d.copy(),
        }

        restore_cursor_rotation(context.scene.cursor, self._rot_mode, self._start_rot)

        self._remove_guide_handler()
        cleanup_rotation_modal(context)

        _ROTATE_PREVIOUS_AXIS = previous_axis

        started = False

        try:
            result = bpy.ops.cursortransform.rotate_free_modal('INVOKE_DEFAULT')
            started = 'RUNNING_MODAL' in result
        finally:
            # Clear the temporary handoff data so future trackball operations cannot reuse it.
            _ROTATE_TRACKBALL_HANDOFF = None

            if not started:
                _ROTATE_PREVIOUS_AXIS = None

    def _enter_mmb_pickup(self, context, event):
        """Begin automatic axis selection with the middle mouse button."""
        self._mmb_held = True
        self._mmb_axis_dirs_2d = {}

        for axis in ("X", "Y", "Z"):
            axis_index = AXIS_INDEX[axis]
            world_axis = self._get_active_orient().col[axis_index].to_3d().normalized()

            self._mmb_axis_dirs_2d[axis] = _project_axis_dir_2d(context, self._start_loc, world_axis)

        self._maybe_switch_axis_by_proximity(context, event)

        tag_viewport_redraw(context)

    def _maybe_switch_axis_by_proximity(self, context, event):
        """Switch to the projected axis most aligned with the mouse."""
        mouse_2d = Vector((event.mouse_region_x, event.mouse_region_y))

        new_axis = _closest_axis_to_mouse(
            mouse_2d, self._guide_center_2d, self._mmb_axis_dirs_2d
        )

        if new_axis is not None and new_axis != self.axis:
            self._switch_axis_constraint(
                context, event, new_axis,
                use_alternate_orient=self._using_alternate_orient
            )
            return True

        return False

    def _exit_mmb_pickup(self, context):
        self._mmb_held = False
        self._mmb_axis_dirs_2d = None

        tag_viewport_redraw(context)

    def _apply_rotation(self, context, angle):
        """Apply rotation around the frozen axis."""
        cursor = context.scene.cursor
        axis_vector = self._get_frozen_axis_vector()

        delta_quaternion = Quaternion(axis_vector, angle)
        new_quaternion = delta_quaternion @ self._start_quat

        set_cursor_from_quaternion(cursor, new_quaternion, self._start_euler_compat)

    def _apply_arrow_input(self, context, event):
        """Move the effective rotation input by one screen pixel."""
        directions = {
            'LEFT_ARROW': (-1.0, 0.0),
            'RIGHT_ARROW': (1.0, 0.0),
            'UP_ARROW': (0.0, 1.0),
            'DOWN_ARROW': (0.0, -1.0),
        }

        self._guide_mouse_offset += Vector(directions[event.type])
        current_mouse = self._guide_previous_mouse_2d + Vector(directions[event.type])
        self._apply_mouse_input(context, event, current_mouse)

    def _apply_mouse_input(self, context, event, current_mouse):
        """Apply Blender-style angular mouse input."""
        angle_delta = _screen_angle_delta(
            self._guide_center_2d, self._guide_previous_mouse_2d, current_mouse
        )

        if event.shift:
            angle_delta *= 1.0 / 30.0

        self._guide_total_angle += angle_delta
        self._guide_previous_mouse_2d = current_mouse.copy()

        self._apply_mouse_angle(context, event)

    def _apply_mouse_angle(self, context, event):
        """Apply the accumulated mouse rotation with the current snapping modifiers."""
        angle = self._get_applied_mouse_angle(
            context, self._guide_total_angle, event.ctrl, event.shift
        )
        _ROTATE_DRAW_STATE.total_angle = angle

        self._update_header_text(context, angle)
        self._apply_rotation(context, angle)
        tag_viewport_redraw(context)

    def modal(self, context, event):
        _ROTATE_DRAW_STATE.snap_active = event.ctrl
        _ROTATE_DRAW_STATE.snap_step = ROTATE_SNAP_PRECISION_STEP if event.ctrl and event.shift else ROTATE_SNAP_STEP

        if event.type in _ROTATE_SNAP_MODIFIER_KEYS and event.value in {'PRESS', 'RELEASE'}:
            if not event.is_repeat:
                if self._numeric.active:
                    tag_viewport_redraw(context)
                else:
                    self._apply_mouse_angle(context, event)

            return {'RUNNING_MODAL'}

        if event.value == 'PRESS':
            key = event.type

            confirm, consume = self._numeric.handle_key(event)

            if confirm:
                self._remove_guide_handler()
                cleanup_rotation_modal(context)
                return {'FINISHED'}

            if consume:
                if self._numeric.last_action in {"RESET", "CANCEL"}:
                    angle = self._get_applied_mouse_angle(
                        context, self._guide_total_angle, event.ctrl, event.shift
                    )
                elif self._numeric.active:
                    angle = math.radians(self._numeric.value())
                else:
                    return {'RUNNING_MODAL'}

                _ROTATE_DRAW_STATE.total_angle = angle
                self._update_header_text(context, angle)
                self._apply_rotation(context, angle)
                tag_viewport_redraw(context)
                return {'RUNNING_MODAL'}

            if key == 'G' and not event.is_repeat:
                self._remove_guide_handler()
                switch_rotation_to_native_translate(
                    context, self.axis if self.axis in {"X", "Y", "Z"} else None
                )
                return {'FINISHED'}

            if key in {"X", "Y", "Z"} and not event.is_repeat:
                self._advance_axis_cycle(context, event, key)
                return {'RUNNING_MODAL'}

            if key == 'C' and not event.is_repeat:
                self._clear_constraints(context, event)
                return {'RUNNING_MODAL'}

            if key == 'R' and not event.is_repeat:
                self._swap_to_trackball(context)
                return {'FINISHED'}

            if key in {'LEFT_ARROW', 'RIGHT_ARROW', 'UP_ARROW', 'DOWN_ARROW'}:
                self._apply_arrow_input(context, event)
                return {'RUNNING_MODAL'}

        if event.type == 'MIDDLEMOUSE':
            if event.value == 'PRESS':
                self._enter_mmb_pickup(context, event)
                return {'RUNNING_MODAL'}

            if event.value == 'RELEASE' and self._mmb_held:
                self._exit_mmb_pickup(context)
                return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            physical_mouse = Vector((event.mouse_region_x, event.mouse_region_y))
            current_mouse = physical_mouse + self._guide_mouse_offset
            self._guide_mouse_2d = physical_mouse

            if self._numeric.active:
                if self._mmb_held:
                    self._maybe_switch_axis_by_proximity(context, event)

                tag_viewport_redraw(context)
                return {'RUNNING_MODAL'}

            if self._mmb_held:
                self._maybe_switch_axis_by_proximity(context, event)

            self._apply_mouse_input(context, event, current_mouse)
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            self._remove_guide_handler()
            cleanup_rotation_modal(context)
            return {'FINISHED'}

        if event.type in {'RIGHTMOUSE', 'ESC'}:
            self.cancel(context)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def cancel(self, context):
        """Restore the cursor rotation and clean up when the rotation is cancelled."""
        restore_cursor_rotation(context.scene.cursor, self._rot_mode, self._start_rot)
        self._remove_guide_handler()
        cleanup_rotation_modal(context)


class CURSORTRANSFORM_OT_rotate_free_modal(bpy.types.Operator):
    """Rotate the 3D Cursor using trackball rotation."""

    bl_idname = "cursortransform.rotate_free_modal"
    bl_label = "Cursor Rotate Free"
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    @classmethod
    def poll(cls, context):
        return cursor_transform_context_valid(context)

    def invoke(self, context, event):
        cursor = context.scene.cursor
        window_manager = context.window_manager

        global _ROTATE_TRACKBALL_HANDOFF

        handoff = _ROTATE_TRACKBALL_HANDOFF
        _ROTATE_TRACKBALL_HANDOFF = None

        if handoff is not None:
            self._rot_mode = handoff["rot_mode"]
            self._start_rot = handoff["start_rot"]
            self._start_quat = handoff["start_quat"]
            self._start_euler_compat = handoff["start_euler_compat"]
            self._start_mouse_2d = handoff["start_mouse_2d"]
        else:
            rotation_state = cache_cursor_rotation_state(cursor)
            self._rot_mode = rotation_state["rot_mode"]
            self._start_rot = rotation_state["start_rot"]
            self._start_quat = rotation_state["start_quat"]
            self._start_euler_compat = rotation_state["start_euler_compat"]

            self._start_mouse_2d = Vector((
                event.mouse_region_x,
                event.mouse_region_y,
            ))

        self._start_loc = cursor.matrix.translation.copy()
        self._start_view = get_view_rot_matrix(context).copy()
        self._previous_mouse_2d = self._start_mouse_2d.copy()
        self._mouse_accum = Vector((0.0, 0.0))

        # Freeze the view basis for the duration of the modal operation.
        _ROTATE_DRAW_STATE.active_view = self._start_view.copy()

        window_manager.cursortransform_active_rotate_axis = "FREE"

        self._cursor_mouse_2d = Vector((
            event.mouse_region_x,
            event.mouse_region_y,
        ))

        set_transform_region(context)

        self._cursor_handler = bpy.types.SpaceView3D.draw_handler_add(
            _draw_trackball_cursor, (self, context.region.as_pointer()), 'WINDOW', 'POST_PIXEL'
        )

        context.window.cursor_modal_set('NONE')
        context.workspace.status_text_set(draw_status_rotate_free)
        window_manager.modal_handler_add(self)

        self._numeric = NumericInputState(component_count=2)

        return {'RUNNING_MODAL'}

    def _remove_cursor_handler(self):
        if getattr(self, "_cursor_handler", None) is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._cursor_handler, 'WINDOW')
            self._cursor_handler = None

        self._cursor_mouse_2d = None

    def _swap_to_view_rotation(self, context):
        """Return from trackball rotation to the previous rotation mode."""
        global _ROTATE_PREVIOUS_AXIS

        previous_axis = _ROTATE_PREVIOUS_AXIS

        self._remove_cursor_handler()
        cleanup_rotation_modal(context)
        _ROTATE_DRAW_STATE.active_view = None
        _ROTATE_PREVIOUS_AXIS = None

        if previous_axis in {"X", "Y", "Z"}:
            bpy.ops.cursortransform.rotate_modal('INVOKE_DEFAULT', axis=previous_axis)
            return

        bpy.ops.cursortransform.rotate_view('INVOKE_DEFAULT')

    def _format_angle(self, value):
        return f"{value:.2f}"

    def _update_header_text(self, context, phi):
        if self._numeric.active:
            first_text = self._numeric.display_text(0, self._format_angle)
            second_text = self._numeric.display_text(1, self._format_angle)
        else:
            first_text = self._format_angle(math.degrees(phi.x))
            second_text = self._format_angle(math.degrees(phi.y))

        context.area.header_text_set(
            f"Trackball: {first_text}   {second_text}"
        )

    def _apply_trackball_rotation(self, context, phi):
        perspective_inverse = context.region_data.perspective_matrix.inverted()

        axis_x = perspective_inverse.col[0].to_3d().normalized()
        axis_y = perspective_inverse.col[1].to_3d().normalized()
        axis = axis_x * phi.x + axis_y * phi.y
        angle = axis.length

        if angle <= 1e-8:
            new_quaternion = self._start_quat.copy()
        else:
            axis.normalize()
            delta_quaternion = Quaternion(axis, angle)
            new_quaternion = delta_quaternion @ self._start_quat

        set_cursor_from_quaternion(
            context.scene.cursor, new_quaternion, self._start_euler_compat
        )

        self._update_header_text(context, phi)

    def _apply_arrow_input(self, context, event):
        """Apply one screen-pixel step through the trackball input."""
        directions = {
            'LEFT_ARROW': (-1.0, 0.0),
            'RIGHT_ARROW': (1.0, 0.0),
            'UP_ARROW': (0.0, 1.0),
            'DOWN_ARROW': (0.0, -1.0),
        }

        self._apply_trackball_input(context, event, Vector(directions[event.type]))

    def _apply_trackball_input(self, context, event, mouse_delta):
        """Accumulate trackball input and apply the resulting rotation, snapped with Ctrl."""
        if event.shift:
            mouse_delta = mouse_delta * (1.0 / 30.0)

        self._mouse_accum += mouse_delta

        phi = Vector((
            -self._mouse_accum.y * 0.01,
            self._mouse_accum.x * 0.01,
        ))

        if event.ctrl:
            snap_step = ROTATE_SNAP_PRECISION_STEP if event.shift else ROTATE_SNAP_STEP
            phi.x = round(phi.x / snap_step) * snap_step
            phi.y = round(phi.y / snap_step) * snap_step

        self._apply_trackball_rotation(context, phi)
        tag_viewport_redraw(context)

    def modal(self, context, event):
        if event.type in _ROTATE_SNAP_MODIFIER_KEYS and event.value in {'PRESS', 'RELEASE'}:
            if not event.is_repeat:
                if self._numeric.active:
                    tag_viewport_redraw(context)
                else:
                    self._apply_trackball_input(context, event, Vector((0.0, 0.0)))

            return {'RUNNING_MODAL'}

        if event.value == 'PRESS':
            key = event.type

            if key == 'TAB' and not event.shift:
                self._numeric.is_active = True
                self._numeric.next_component()
                self._update_header_text(context, Vector((0.0, 0.0)))
                tag_viewport_redraw(context)
                return {'RUNNING_MODAL'}

            confirm, consume = self._numeric.handle_key(event)

            if confirm:
                self._remove_cursor_handler()
                cleanup_rotation_modal(context)
                _ROTATE_DRAW_STATE.active_view = None
                return {'FINISHED'}

            if consume:
                if self._numeric.last_action in {"RESET", "CANCEL"}:
                    self._apply_trackball_input(context, event, Vector((0.0, 0.0)))
                    return {'RUNNING_MODAL'}

                if self._numeric.active:
                    phi = Vector((
                        math.radians(self._numeric.value(0)),
                        math.radians(self._numeric.value(1)),
                    ))
                else:
                    return {'RUNNING_MODAL'}

                self._apply_trackball_rotation(context, phi)
                tag_viewport_redraw(context)
                return {'RUNNING_MODAL'}

            if key == 'G' and not event.is_repeat:
                self._remove_cursor_handler()
                _ROTATE_DRAW_STATE.active_view = None
                switch_rotation_to_native_translate(context)
                return {'FINISHED'}

            if key == 'R' and not event.is_repeat:
                self._swap_to_view_rotation(context)
                return {'FINISHED'}

            if key in {'LEFT_ARROW', 'RIGHT_ARROW', 'UP_ARROW', 'DOWN_ARROW'}:
                self._apply_arrow_input(context, event)
                return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            current_mouse = Vector((event.mouse_region_x, event.mouse_region_y))
            self._cursor_mouse_2d = current_mouse.copy()

            if self._numeric.active:
                tag_viewport_redraw(context)
                return {'RUNNING_MODAL'}
            mouse_delta = current_mouse - self._previous_mouse_2d
            self._previous_mouse_2d = current_mouse

            self._apply_trackball_input(context, event, mouse_delta)
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            self._remove_cursor_handler()
            cleanup_rotation_modal(context)
            _ROTATE_DRAW_STATE.active_view = None
            return {'FINISHED'}

        if event.type in {'RIGHTMOUSE', 'ESC'}:
            self.cancel(context)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def cancel(self, context):
        """Restore the cursor rotation and clean up when the trackball rotation is cancelled."""
        restore_cursor_rotation(context.scene.cursor, self._rot_mode, self._start_rot)
        self._remove_cursor_handler()
        cleanup_rotation_modal(context)
        _ROTATE_DRAW_STATE.active_view = None


# ─────────────────────────────────────────────────────────────────────────────
# Translation and Wrapper Operators
# ─────────────────────────────────────────────────────────────────────────────


class CURSORTRANSFORM_OT_clear_transform(bpy.types.Operator):
    """Clear the 3D Cursor location or rotation."""

    bl_idname = "cursortransform.clear_transform"
    bl_label = "Clear 3D Cursor Transform"
    bl_options = {'REGISTER', 'UNDO'}

    mode: bpy.props.EnumProperty(
        items=(
            ('LOCATION', "Location", "Clear the 3D Cursor location"),
            ('ROTATION', "Rotation", "Clear the 3D Cursor rotation"),
        ),
        default='LOCATION',
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        """Run with the Cursor tool active or when the global shortcuts are available."""
        return cursor_controls_available(context)

    def execute(self, context):
        cursor = context.scene.cursor

        if self.mode == 'LOCATION':
            cursor.location = (0.0, 0.0, 0.0)
        elif self.mode == 'ROTATION':
            reset_cursor_rotation(cursor)

        tag_viewport_redraw(context)
        return {'FINISHED'}


class CURSORTRANSFORM_OT_translate_modal(bpy.types.Operator):
    """Move the 3D Cursor using a custom keyboard translation modal."""

    bl_idname = "cursortransform.translate_modal"
    bl_label = "Cursor Translate Modal"
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    axis: bpy.props.StringProperty(default="")
    plane: bpy.props.StringProperty(default="")

    @classmethod
    def poll(cls, context):
        return cursor_transform_context_valid(context)

    def invoke(self, context, event):
        cursor = context.scene.cursor

        self._initial_loc = cursor.location.copy()
        self._start_loc = self._initial_loc.copy()
        self._start_mouse = None
        self._mouse_offset = Vector((0.0, 0.0))
        self._waiting_for_first_mousemove = True

        self._axis = ""
        self._plane_exclude_axis = ""
        self._cycle_state = 0
        self._using_alternate_orient = False

        self._mmb_held = False
        self._mmb_axis_dirs_2d = None

        self._precision_active = False
        self._precision_start_mouse = None
        self._precision_start_loc = None

        self._numeric = NumericInputState(component_count=3)

        self._start_orient = build_orient_matrix(context).copy()
        self._start_orient_alternate = build_alternate_orient_matrix(context).copy()

        window_manager = context.window_manager

        global _TRANSLATE_GHOST_START_LOC
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSLATE_ACTIVE_ORIENT

        _TRANSLATE_GHOST_START_LOC = self._initial_loc.copy()
        _TRANSLATE_GHOST_START_ORIENT = None
        _TRANSLATE_ACTIVE_ORIENT = None

        if self.axis in {"X", "Y", "Z"} or self.plane in {"XY", "XZ", "YZ"}:
            # Gizmo drags already have a constraint selected, so use the
            # click position as the mouse baseline immediately.
            self._start_mouse = Vector((event.mouse_region_x, event.mouse_region_y))
            self._waiting_for_first_mousemove = False

            self._cycle_state = 1

            if self.axis in {"X", "Y", "Z"}:
                self._axis = self.axis
                self._plane_exclude_axis = ""
                window_manager.cursortransform_active_translate_axis = self._axis
            else:
                self._axis = ""
                self._plane_exclude_axis = PLANE_NORMAL_AXIS[self.plane]
                window_manager.cursortransform_active_translate_axis = self.plane

            _TRANSLATE_GHOST_START_ORIENT = self._get_active_orient().copy()
            _TRANSLATE_ACTIVE_ORIENT = self._get_active_orient().copy()
        else:
            window_manager.cursortransform_active_translate_axis = ""

        set_transform_region(context)

        self._constraint_line_handler = bpy.types.SpaceView3D.draw_handler_add(
            _draw_translate_constraint_lines,
            (self, context.region.as_pointer()),
            'WINDOW',
            'POST_VIEW',
        )

        context.window.cursor_modal_set('SCROLL_XY')
        context.workspace.status_text_set(draw_status_translate)
        window_manager.modal_handler_add(self)

        self._update_header_text(context)

        return {'RUNNING_MODAL'}

    def _remove_constraint_line_handler(self):
        if getattr(self, "_constraint_line_handler", None) is None:
            return

        bpy.types.SpaceView3D.draw_handler_remove(self._constraint_line_handler, 'WINDOW')
        self._constraint_line_handler = None

    def _get_active_orient(self):
        if self._using_alternate_orient:
            return self._start_orient_alternate

        return self._start_orient

    def _get_axis_vector(self):
        """Return the active translation axis in world space."""
        if self._axis not in {"X", "Y", "Z"}:
            return None

        axis_index = AXIS_INDEX[self._axis]

        return self._get_active_orient().col[axis_index].to_3d().normalized()

    def _numeric_component_count(self):
        if self._axis in {"X", "Y", "Z"}:
            return 1

        if self._plane_exclude_axis in {"X", "Y", "Z"}:
            return 2

        return 3

    def _advance_numeric_component(self):
        component_count = self._numeric_component_count()

        self._numeric.active_component = (self._numeric.active_component + 1) % component_count

    def _format_distance(self, value):
        return f"{value:.4f} m"

    def _format_numeric_distance(self, value):
        """Format a numeric input value like Blender's transform header."""
        return bpy.utils.units.to_string(
            'METRIC', 'LENGTH', value, precision=4, split_unit=True
        )

    def _get_orient_label(self, context):
        if self._using_alternate_orient:
            return alternate_orient_label(context).lower()

        return get_orient_type(context).lower()

    def _update_header_text(self, context):
        delta = context.scene.cursor.location - self._start_loc

        if self._plane_exclude_axis in {"X", "Y", "Z"}:
            orient_label = self._get_orient_label(context)
            orientation = self._get_active_orient()

            plane_axes = [
                axis for axis in ("X", "Y", "Z")
                if axis != self._plane_exclude_axis
            ]

            first_axis = plane_axes[0]
            second_axis = plane_axes[1]

            first_vector = orientation.col[AXIS_INDEX[first_axis]].to_3d().normalized()
            second_vector = orientation.col[AXIS_INDEX[second_axis]].to_3d().normalized()

            first_amount = delta.dot(first_vector)
            second_amount = delta.dot(second_vector)
            total_distance = delta.length

            if self._numeric.active:
                first_text = self._numeric.display_text(0, self._format_numeric_distance)
                second_text = self._numeric.display_text(1, self._format_numeric_distance)
            else:
                first_text = self._format_distance(first_amount)
                second_text = self._format_distance(second_amount)

            context.area.header_text_set(
                f"D: {first_text}   "
                f"D: {second_text} "
                f"({self._format_distance(total_distance)}) "
                f"locking {orient_label} "
                f"{self._plane_exclude_axis}"
            )
            return

        if self._axis in {"X", "Y", "Z"}:
            axis_vector = self._get_axis_vector()
            amount = delta.dot(axis_vector)
            orient_label = self._get_orient_label(context)

            if self._numeric.active:
                amount_text = self._numeric.display_text(0, self._format_numeric_distance)
            else:
                amount_text = self._format_distance(amount)

            context.area.header_text_set(
                f"D: {amount_text} "
                f"({self._format_distance(abs(amount))}) "
                f"along {orient_label} {self._axis}"
            )
            return

        if self._numeric.active:
            x_text = self._numeric.display_text(0, self._format_numeric_distance)
            y_text = self._numeric.display_text(1, self._format_numeric_distance)
            z_text = self._numeric.display_text(2, self._format_numeric_distance)

            context.area.header_text_set(
                f"Dx: {x_text}   "
                f"Dy: {y_text}   "
                f"Dz: {z_text} "
                f"({self._format_distance(delta.length)})"
            )
            return

        context.area.header_text_set(
            f"Dx: {self._format_distance(delta.x)}   "
            f"Dy: {self._format_distance(delta.y)}   "
            f"Dz: {self._format_distance(delta.z)} "
            f"({self._format_distance(delta.length)})"
        )

    def _update_status_bar(self, context):
        if context.workspace is not None:
            context.workspace.status_text_set(draw_status_translate)

    def _ensure_start_mouse(self, event):
        """
        Establish a mouse baseline when a constraint is selected before
        the first mouse-move event.
        """
        if self._start_mouse is not None:
            return

        self._start_mouse = Vector((event.mouse_region_x, event.mouse_region_y))
        self._waiting_for_first_mousemove = False

    def _set_axis_cycle(self, context, event, axis):
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSLATE_ACTIVE_ORIENT

        self._ensure_start_mouse(event)

        if self._axis != axis:
            self._axis = axis
            self._cycle_state = 1
            self._using_alternate_orient = False
        elif self._cycle_state == 1:
            self._cycle_state = 2
            self._using_alternate_orient = True
        else:
            self._axis = ""
            self._cycle_state = 0
            self._using_alternate_orient = False

        context.window_manager.cursortransform_active_translate_axis = (
            self._axis
        )

        if self._axis in {"X", "Y", "Z"}:
            _TRANSLATE_GHOST_START_ORIENT = self._get_active_orient().copy()
            _TRANSLATE_ACTIVE_ORIENT = self._get_active_orient().copy()
        else:
            _TRANSLATE_GHOST_START_ORIENT = None
            _TRANSLATE_ACTIVE_ORIENT = None

        if self._numeric.active:
            self._numeric.active_component = 0
            self._apply_numeric_translation(context)
        else:
            context.scene.cursor.location = self._mouse_to_location(context, event)
            self._update_header_text(context)
            tag_viewport_redraw(context)

        self._update_status_bar(context)

    def _set_plane_cycle(self, context, event, excluded_axis):
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSLATE_ACTIVE_ORIENT

        self._ensure_start_mouse(event)

        if self._plane_exclude_axis != excluded_axis:
            self._axis = ""
            self._plane_exclude_axis = excluded_axis
            self._cycle_state = 1
            self._using_alternate_orient = False
        elif self._cycle_state == 1:
            self._axis = ""
            self._cycle_state = 2
            self._using_alternate_orient = True
        else:
            self._axis = ""
            self._plane_exclude_axis = ""
            self._cycle_state = 0
            self._using_alternate_orient = False

        if self._plane_exclude_axis in {"X", "Y", "Z"}:
            plane = "".join(
                axis for axis in ("X", "Y", "Z")
                if axis != self._plane_exclude_axis
            )

            context.window_manager.cursortransform_active_translate_axis = plane

            _TRANSLATE_GHOST_START_ORIENT = self._get_active_orient().copy()
            _TRANSLATE_ACTIVE_ORIENT = self._get_active_orient().copy()
        else:
            context.window_manager.cursortransform_active_translate_axis = ""
            _TRANSLATE_GHOST_START_ORIENT = None
            _TRANSLATE_ACTIVE_ORIENT = None

        if self._numeric.active:
            self._numeric.active_component = min(self._numeric.active_component, 1)
            self._apply_numeric_translation(context)
        else:
            context.scene.cursor.location = self._mouse_to_location(context, event)
            self._update_header_text(context)
            tag_viewport_redraw(context)

        self._update_status_bar(context)

    def _clear_constraints(self, context, event):
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSLATE_ACTIVE_ORIENT

        self._ensure_start_mouse(event)

        self._axis = ""
        self._plane_exclude_axis = ""
        self._cycle_state = 0
        self._using_alternate_orient = False

        context.window_manager.cursortransform_active_translate_axis = ""
        _TRANSLATE_GHOST_START_ORIENT = None
        _TRANSLATE_ACTIVE_ORIENT = None

        if self._numeric.active:
            self._numeric.active_component = min(self._numeric.active_component, 2)
            self._apply_numeric_translation(context)
        else:
            context.scene.cursor.location = self._mouse_to_location(context, event)
            self._update_header_text(context)
            tag_viewport_redraw(context)

        self._update_status_bar(context)

    def _switch_to_rotate(self, context):
        """Finish translation and start cursor rotation."""
        axis = self._axis if self._axis in {"X", "Y", "Z"} else None

        self._finish(context)

        if axis is not None:
            bpy.ops.cursortransform.rotate_modal('INVOKE_DEFAULT', axis=axis)
            return

        bpy.ops.cursortransform.rotate_view('INVOKE_DEFAULT')

    def _handoff_to_native_translate(self, context):
        """Continue translation using Blender's native transform operator."""
        axis = self._axis if self._axis in {"X", "Y", "Z"} else None

        plane = None

        if self._plane_exclude_axis in {"X", "Y", "Z"}:
            plane = "".join(
                axis_name for axis_name in ("X", "Y", "Z")
                if axis_name != self._plane_exclude_axis
            )

        self._finish(context)

        if axis is not None:
            bpy.ops.cursortransform.translate(
                'INVOKE_DEFAULT', axis=axis, release_confirm=False,
                use_alternate_orient=self._using_alternate_orient
            )
            return

        if plane is not None:
            bpy.ops.cursortransform.translate_plane(
                'INVOKE_DEFAULT', plane=plane, release_confirm=False,
                use_alternate_orient=self._using_alternate_orient
            )
            return

        bpy.ops.cursortransform.translate_free('INVOKE_DEFAULT', release_confirm=False)

    def _enter_mmb_pickup(self, context):
        """Begin automatic axis selection with the middle mouse button."""
        self._mmb_held = True
        self._mmb_axis_dirs_2d = {}

        for axis in ("X", "Y", "Z"):
            axis_index = AXIS_INDEX[axis]
            axis_vector = self._get_active_orient().col[axis_index].to_3d().normalized()

            self._mmb_axis_dirs_2d[axis] = _project_axis_dir_2d(
                context, self._start_loc, axis_vector
            )

        tag_viewport_redraw(context)

    def _exit_mmb_pickup(self, context):
        self._mmb_held = False
        self._mmb_axis_dirs_2d = None
        tag_viewport_redraw(context)

    def _set_axis_from_mmb(self, context, event, axis):
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSLATE_ACTIVE_ORIENT

        self._axis = axis
        self._plane_exclude_axis = ""
        self._cycle_state = 1
        self._using_alternate_orient = False

        context.window_manager.cursortransform_active_translate_axis = axis
        _TRANSLATE_GHOST_START_ORIENT = self._get_active_orient().copy()
        _TRANSLATE_ACTIVE_ORIENT = self._get_active_orient().copy()

        if self._numeric.active:
            self._numeric.active_component = 0
            self._apply_numeric_translation(context)
        else:
            context.scene.cursor.location = self._mouse_to_location(context, event)
            self._update_header_text(context)
            tag_viewport_redraw(context)

        self._update_status_bar(context)

    def _maybe_switch_axis_by_proximity(self, context, event):
        mouse_2d = Vector((event.mouse_region_x, event.mouse_region_y))

        center_2d = view3d_utils.location_3d_to_region_2d(
            context.region, context.region_data, self._start_loc
        )

        new_axis = _closest_axis_to_mouse(
            mouse_2d, center_2d, self._mmb_axis_dirs_2d
        )

        if new_axis is not None and new_axis != self._axis:
            self._set_axis_from_mmb(context, event, new_axis)

    def _mouse_to_free_location(self, context, event):
        region = context.region
        region_data = context.region_data
        base_location = self._input_start_loc()

        start_2d = view3d_utils.location_3d_to_region_2d(
            region, region_data, base_location
        )

        if start_2d is None:
            return base_location.copy()

        target_2d = start_2d + self._mouse_delta_2d(event)

        ray_origin = view3d_utils.region_2d_to_origin_3d(
            region, region_data, target_2d
        )
        ray_direction = view3d_utils.region_2d_to_vector_3d(
            region, region_data, target_2d
        )

        view_normal = region_data.view_rotation @ Vector((0.0, 0.0, -1.0))
        denominator = ray_direction.dot(view_normal)

        if abs(denominator) < 1e-8:
            return base_location.copy()

        distance = (base_location - ray_origin).dot(view_normal) / denominator

        return ray_origin + ray_direction * distance

    def _apply_numeric_translation(self, context):
        orientation = self._get_active_orient()

        if self._plane_exclude_axis in {"X", "Y", "Z"}:
            plane_axes = [
                axis for axis in ("X", "Y", "Z")
                if axis != self._plane_exclude_axis
            ]

            first_vector = orientation.col[AXIS_INDEX[plane_axes[0]]].to_3d().normalized()
            second_vector = orientation.col[AXIS_INDEX[plane_axes[1]]].to_3d().normalized()

            context.scene.cursor.location = (
                self._start_loc
                + first_vector * self._numeric.value(0)
                + second_vector * self._numeric.value(1)
            )

        elif self._axis in {"X", "Y", "Z"}:
            axis_vector = self._get_axis_vector()
            context.scene.cursor.location = self._start_loc + axis_vector * self._numeric.value(0)

        else:
            context.scene.cursor.location = (
                self._start_loc
                + orientation.col[0].to_3d().normalized()
                * self._numeric.value(0)
                + orientation.col[1].to_3d().normalized()
                * self._numeric.value(1)
                + orientation.col[2].to_3d().normalized()
                * self._numeric.value(2)
            )

        self._update_header_text(context)
        tag_viewport_redraw(context)

    def _apply_arrow_input(self, context, event):
        """Move the effective translation input by one screen pixel."""
        directions = {
            'LEFT_ARROW': (-1.0, 0.0),
            'RIGHT_ARROW': (1.0, 0.0),
            'UP_ARROW': (0.0, 1.0),
            'DOWN_ARROW': (0.0, -1.0),
        }

        self._ensure_start_mouse(event)
        self._update_precision_state(context, event)
        self._mouse_offset += Vector(directions[event.type])

        context.scene.cursor.location = self._mouse_to_location(context, event)
        self._update_header_text(context)
        tag_viewport_redraw(context)

    def _mouse_delta_2d(self, event):
        current_mouse = Vector((event.mouse_region_x, event.mouse_region_y)) + self._mouse_offset
        mouse_delta = current_mouse - self._input_start_mouse()

        if self._precision_active:
            mouse_delta *= 0.1

        return mouse_delta

    def _project_world_vector_to_2d(self, context, world_vector):
        base_location = self._input_start_loc()

        start_2d = view3d_utils.location_3d_to_region_2d(
            context.region, context.region_data, base_location
        )
        end_2d = view3d_utils.location_3d_to_region_2d(
            context.region, context.region_data, base_location + world_vector
        )

        if start_2d is None or end_2d is None:
            return None

        projected_vector = end_2d - start_2d

        if projected_vector.length <= 1e-6:
            return None

        return projected_vector

    def _update_precision_state(self, context, event):
        current_mouse = Vector((event.mouse_region_x, event.mouse_region_y)) + self._mouse_offset

        if event.shift and not self._precision_active:
            self._precision_active = True
            self._precision_start_mouse = current_mouse
            self._precision_start_loc = context.scene.cursor.location.copy()
            return

        if not event.shift and self._precision_active:
            self._precision_active = False

            # Continue normal movement from the current precise position.
            self._start_mouse = current_mouse
            self._start_loc = context.scene.cursor.location.copy()

            self._precision_start_mouse = None
            self._precision_start_loc = None

    def _input_start_mouse(self):
        if self._precision_active and self._precision_start_mouse is not None:
            return self._precision_start_mouse

        return self._start_mouse

    def _input_start_loc(self):
        if self._precision_active and self._precision_start_loc is not None:
            return self._precision_start_loc

        return self._start_loc

    def _mouse_to_axis_location(self, context, event):
        axis_vector = self._get_axis_vector()

        if axis_vector is None:
            return self._mouse_to_free_location(context, event)

        projected_axis = self._project_world_vector_to_2d(context, axis_vector)

        if projected_axis is None:
            return self._input_start_loc().copy()

        axis_direction_2d = projected_axis.normalized()
        mouse_delta = self._mouse_delta_2d(event)

        amount = mouse_delta.dot(axis_direction_2d) / projected_axis.length

        return self._input_start_loc() + axis_vector * amount

    def _mouse_to_plane_location(self, context, event):
        if self._plane_exclude_axis not in {"X", "Y", "Z"}:
            return self._mouse_to_free_location(context, event)

        plane_axes = [
            axis for axis in ("X", "Y", "Z")
            if axis != self._plane_exclude_axis
        ]

        orientation = self._get_active_orient()

        first_vector = orientation.col[AXIS_INDEX[plane_axes[0]]].to_3d().normalized()
        second_vector = orientation.col[AXIS_INDEX[plane_axes[1]]].to_3d().normalized()

        first_basis_2d = self._project_world_vector_to_2d(context, first_vector)
        second_basis_2d = self._project_world_vector_to_2d(context, second_vector)

        if first_basis_2d is None or second_basis_2d is None:
            return self._input_start_loc().copy()

        coefficients = _solve_2d_basis(
            self._mouse_delta_2d(event), first_basis_2d, second_basis_2d
        )

        if coefficients is None:
            return self._input_start_loc().copy()

        first_amount, second_amount = coefficients

        return (
            self._input_start_loc()
            + first_vector * first_amount
            + second_vector * second_amount
        )

    def _mouse_to_location(self, context, event):
        if self._plane_exclude_axis in {"X", "Y", "Z"}:
            return self._mouse_to_plane_location(context, event)

        if self._axis in {"X", "Y", "Z"}:
            return self._mouse_to_axis_location(context, event)

        return self._mouse_to_free_location(context, event)

    def _finish(self, context):
        """Clear translation modal state and restore the viewport UI."""
        global _TRANSLATE_GHOST_START_LOC
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSLATE_ACTIVE_ORIENT

        self._remove_constraint_line_handler()

        _TRANSLATE_GHOST_START_LOC = None
        _TRANSLATE_GHOST_START_ORIENT = None
        _TRANSLATE_ACTIVE_ORIENT = None

        if context.window is not None:
            context.window.cursor_modal_restore()

        context.window_manager.cursortransform_active_translate_axis = ""

        if context.area is not None:
            context.area.header_text_set(None)

        if context.workspace is not None:
            context.workspace.status_text_set(None)

        tag_viewport_redraw(context)
        tag_all_viewports_redraw(context)

    def modal(self, context, event):
        if event.value == 'PRESS':
            if event.type == 'TAB' and not event.shift:
                if self._numeric_component_count() > 1:
                    self._numeric.is_active = True
                    self._advance_numeric_component()
                    self._update_header_text(context)
                    tag_viewport_redraw(context)

                return {'RUNNING_MODAL'}

            confirm, consume = self._numeric.handle_key(event)

            if confirm:
                self._finish(context)
                return {'FINISHED'}

            if consume:
                if self._numeric.last_action in {"RESET", "CANCEL"}:
                    context.scene.cursor.location = (
                        self._start_loc.copy()
                        if self._start_mouse is None
                        else self._mouse_to_location(context, event)
                    )
                    self._update_header_text(context)
                    tag_viewport_redraw(context)
                else:
                    self._apply_numeric_translation(context)

                return {'RUNNING_MODAL'}

            if event.type in {'LEFT_ARROW', 'RIGHT_ARROW', 'UP_ARROW', 'DOWN_ARROW'} and not self._numeric.active:
                self._apply_arrow_input(context, event)
                return {'RUNNING_MODAL'}

            if event.type == 'C' and not event.is_repeat:
                self._clear_constraints(context, event)
                return {'RUNNING_MODAL'}

            if event.type == 'R' and not event.is_repeat:
                self._switch_to_rotate(context)
                return {'FINISHED'}

            if event.type in {'LEFT_CTRL', 'RIGHT_CTRL'}:
                self._handoff_to_native_translate(context)
                return {'FINISHED'}

            if event.type == 'TAB' and event.shift:
                tool_settings = context.scene.tool_settings
                tool_settings.use_snap = not tool_settings.use_snap

                if tool_settings.use_snap:
                    self._handoff_to_native_translate(context)
                    return {'FINISHED'}

                return {'RUNNING_MODAL'}

            if event.type in {'X', 'Y', 'Z'} and not event.is_repeat:
                if event.shift:
                    self._set_plane_cycle(context, event, event.type)
                else:
                    self._plane_exclude_axis = ""
                    self._set_axis_cycle(context, event, event.type)

                return {'RUNNING_MODAL'}

        if event.type == 'MIDDLEMOUSE':
            if event.value == 'PRESS':
                self._enter_mmb_pickup(context)
                return {'RUNNING_MODAL'}

            if event.value == 'RELEASE' and self._mmb_held:
                self._exit_mmb_pickup(context)
                return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            if self._numeric.active:
                if self._mmb_held:
                    self._maybe_switch_axis_by_proximity(context, event)

                return {'RUNNING_MODAL'}

            if context.scene.tool_settings.use_snap:
                self._handoff_to_native_translate(context)
                return {'FINISHED'}

            if self._waiting_for_first_mousemove:
                self._waiting_for_first_mousemove = False
                self._start_mouse = Vector((event.mouse_region_x, event.mouse_region_y))
                return {'RUNNING_MODAL'}

            self._update_precision_state(context, event)

            if self._mmb_held:
                self._maybe_switch_axis_by_proximity(context, event)

            context.scene.cursor.location = self._mouse_to_location(context, event)
            self._update_header_text(context)
            tag_viewport_redraw(context)
            return {'RUNNING_MODAL'}

        if event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER'}:
            self._finish(context)
            return {'FINISHED'}

        if event.type in {'RIGHTMOUSE', 'ESC'}:
            self.cancel(context)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def cancel(self, context):
        """Restore the cursor location and clean up when the translation is cancelled."""
        context.scene.cursor.location = self._initial_loc
        self._finish(context)


class CURSORTRANSFORM_OT_translate(bpy.types.Operator):
    """Move the 3D Cursor along a constrained axis."""

    bl_idname = "cursortransform.translate"
    bl_label = "Cursor Translate"
    bl_options = {'INTERNAL'}

    axis: bpy.props.StringProperty(default="Z")
    release_confirm: bpy.props.BoolProperty(default=True)
    use_alternate_orient: bpy.props.BoolProperty(default=False)

    @classmethod
    def poll(cls, context):
        """Run with the Cursor tool active or when the global shortcuts are available."""
        return cursor_controls_available(context)

    def invoke(self, context, _event):
        global _TRANSLATE_GHOST_START_LOC
        global _TRANSLATE_GHOST_START_ORIENT

        if self.use_alternate_orient:
            orientation_matrix = build_alternate_orient_matrix(context)
            orientation_type = alternate_orient_label(context).upper()
        else:
            orientation_matrix = build_orient_matrix(context)
            orientation_type = get_orient_type(context)

        context.window_manager.cursortransform_active_translate_axis = (
            self.axis
        )

        _TRANSLATE_GHOST_START_LOC = context.scene.cursor.location.copy()
        _TRANSLATE_GHOST_START_ORIENT = orientation_matrix.copy()

        set_transform_region(context)

        bpy.ops.transform.translate(
            'INVOKE_DEFAULT',
            cursor_transform=True,
            constraint_axis=AXIS_CONSTRAINT[self.axis],
            orient_type=orientation_type,
            orient_matrix=orientation_matrix.to_3x3(),
            orient_matrix_type=orientation_type,
            release_confirm=self.release_confirm,
        )

        return {'FINISHED'}


class CURSORTRANSFORM_OT_translate_gizmo_start(bpy.types.Operator):
    """Start the custom translation modal from a gizmo click."""

    bl_idname = "cursortransform.translate_gizmo_start"
    bl_label = "Cursor Translate (Gizmo Start)"
    bl_options = {'INTERNAL'}

    axis: bpy.props.StringProperty(default="")
    plane: bpy.props.StringProperty(default="")

    @classmethod
    def poll(cls, context):
        """Run with the Cursor tool active or when the global gizmos are available."""
        return active_tool_is_cursor(context) or global_gizmos_available(context)

    def invoke(self, context, _event):
        bpy.ops.cursortransform.translate_modal('INVOKE_DEFAULT', axis=self.axis, plane=self.plane)
        return {'FINISHED'}


class CURSORTRANSFORM_OT_translate_free(bpy.types.Operator):
    """Move the 3D Cursor freely in the view plane."""

    bl_idname = "cursortransform.translate_free"
    bl_label = "Cursor Translate Free"
    bl_options = {'INTERNAL'}

    release_confirm: bpy.props.BoolProperty(default=True)

    @classmethod
    def poll(cls, context):
        """Run with the Cursor tool active or when the global shortcuts are available."""
        return cursor_controls_available(context)

    def invoke(self, context, _event):
        global _TRANSLATE_GHOST_START_LOC
        global _TRANSLATE_GHOST_START_ORIENT

        context.window_manager.cursortransform_active_translate_axis = ""

        _TRANSLATE_GHOST_START_LOC = context.scene.cursor.location.copy()
        _TRANSLATE_GHOST_START_ORIENT = None

        set_transform_region(context)

        bpy.ops.transform.translate(
            'INVOKE_DEFAULT', cursor_transform=True, release_confirm=self.release_confirm
        )

        return {'FINISHED'}


class CURSORTRANSFORM_OT_translate_plane(bpy.types.Operator):
    """Move the 3D Cursor along a constrained plane."""

    bl_idname = "cursortransform.translate_plane"
    bl_label = "Cursor Translate Plane"
    bl_options = {'INTERNAL'}

    plane: bpy.props.StringProperty(default="XY")
    release_confirm: bpy.props.BoolProperty(default=True)
    use_alternate_orient: bpy.props.BoolProperty(default=False)

    @classmethod
    def poll(cls, context):
        """Run with the Cursor tool active or when the global shortcuts are available."""
        return cursor_controls_available(context)

    def invoke(self, context, _event):
        global _TRANSLATE_GHOST_START_LOC
        global _TRANSLATE_GHOST_START_ORIENT

        if self.use_alternate_orient:
            orientation_matrix = build_alternate_orient_matrix(context)
            orientation_type = alternate_orient_label(context).upper()
        else:
            orientation_matrix = build_orient_matrix(context)
            orientation_type = get_orient_type(context)

        context.window_manager.cursortransform_active_translate_axis = self.plane

        _TRANSLATE_GHOST_START_LOC = context.scene.cursor.location.copy()
        _TRANSLATE_GHOST_START_ORIENT = orientation_matrix.copy()

        set_transform_region(context)

        bpy.ops.transform.translate(
            'INVOKE_DEFAULT',
            cursor_transform=True,
            constraint_axis=PLANE_CONSTRAINT[self.plane],
            orient_type=orientation_type,
            orient_matrix=orientation_matrix.to_3x3(),
            orient_matrix_type=orientation_type,
            release_confirm=self.release_confirm,
        )

        return {'FINISHED'}


class CURSORTRANSFORM_OT_rotate_x(bpy.types.Operator):
    """Start 3D Cursor rotation around the X axis."""

    bl_idname = "cursortransform.rotate_x"
    bl_label = "Cursor Rotate X"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return active_tool_is_cursor(context) or global_gizmos_available(context)

    def invoke(self, context, _event):
        return bpy.ops.cursortransform.rotate_modal('INVOKE_DEFAULT', axis="X")


class CURSORTRANSFORM_OT_rotate_y(bpy.types.Operator):
    """Start 3D Cursor rotation around the Y axis."""

    bl_idname = "cursortransform.rotate_y"
    bl_label = "Cursor Rotate Y"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return active_tool_is_cursor(context) or global_gizmos_available(context)

    def invoke(self, context, _event):
        return bpy.ops.cursortransform.rotate_modal('INVOKE_DEFAULT', axis="Y")


class CURSORTRANSFORM_OT_rotate_z(bpy.types.Operator):
    """Start 3D Cursor rotation around the Z axis."""

    bl_idname = "cursortransform.rotate_z"
    bl_label = "Cursor Rotate Z"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return active_tool_is_cursor(context) or global_gizmos_available(context)

    def invoke(self, context, _event):
        return bpy.ops.cursortransform.rotate_modal('INVOKE_DEFAULT', axis="Z")


class CURSORTRANSFORM_OT_rotate_view(bpy.types.Operator):
    """Start view-aligned 3D Cursor rotation."""

    bl_idname = "cursortransform.rotate_view"
    bl_label = "Cursor Rotate View"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        """Run with the Cursor tool active or when the global shortcuts are available."""
        return cursor_controls_available(context)

    def invoke(self, context, _event):
        return bpy.ops.cursortransform.rotate_modal('INVOKE_DEFAULT', axis="VIEW")


class CURSORTRANSFORM_OT_global_shortcut(bpy.types.Operator):
    """Transform the 3D Cursor with the Cursor tool's shortcuts when nothing is selected."""

    bl_idname = "cursortransform.global_shortcut"
    bl_label = "Global 3D Cursor Shortcut"
    # No UNDO or REGISTER: the delegated operator pushes its own undo step and redo panel.
    bl_options = {'INTERNAL'}

    action: bpy.props.EnumProperty(
        items=(
            ('TRANSLATE', "Translate", "Move the 3D Cursor"),
            ('ROTATE', "Rotate", "Rotate the 3D Cursor"),
            ('CLEAR_LOCATION', "Clear Location", "Reset the 3D Cursor location"),
            ('CLEAR_ROTATION', "Clear Rotation", "Reset the 3D Cursor rotation"),
        ),
        default='TRANSLATE',
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    @classmethod
    def poll(cls, context):
        """Run only when the global shortcuts are available in a 3D View."""
        return (
            context.area is not None
            and context.area.type == 'VIEW_3D'
            and context.region is not None
            and context.region.type == 'WINDOW'
            and context.region_data is not None
            and global_shortcuts_available(context)
        )

    def invoke(self, _context, _event):
        """Start the same operator the Cursor tool's shortcut would start."""
        if self.action == 'TRANSLATE':
            result = bpy.ops.cursortransform.translate_modal(
                'INVOKE_DEFAULT',
            )
        elif self.action == 'ROTATE':
            result = bpy.ops.cursortransform.rotate_view('INVOKE_DEFAULT')
        elif self.action == 'CLEAR_LOCATION':
            result = bpy.ops.cursortransform.clear_transform('INVOKE_DEFAULT', mode='LOCATION')
        else:
            result = bpy.ops.cursortransform.clear_transform('INVOKE_DEFAULT', mode='ROTATION')

        return {'FINISHED'} if result & {'FINISHED', 'RUNNING_MODAL'} else {'CANCELLED'}


# ─────────────────────────────────────────────────────────────────────────────
# Gizmo Classes and Group
# ─────────────────────────────────────────────────────────────────────────────


class CURSORTRANSFORM_GT_filled_dot(bpy.types.Gizmo):
    """Filled center marker used by active and ghost gizmos."""

    bl_idname = "CURSORTRANSFORM_GT_filled_dot"

    def setup(self):
        if hasattr(self, "_shape"):
            return

        self._shape = self.new_custom_shape(
            'TRIS', _build_circle_fan_vertices(radius=0.06, segments=24)
        )

    def draw(self, _context):
        self.draw_custom_shape(self._shape)

    def draw_select(self, _context, select_id):
        self.draw_custom_shape(self._shape, select_id=select_id)


class CURSORTRANSFORM_GT_plane_square(bpy.types.Gizmo):
    """Square handle used for planar translation and ghost previews."""

    bl_idname = "CURSORTRANSFORM_GT_plane_square"

    def setup(self):
        if hasattr(self, "_fill_shape"):
            return

        half_size = 0.5

        fill_vertices = [
            (-half_size, -half_size, 0.0),
            (half_size, -half_size, 0.0),
            (half_size, half_size, 0.0),
            (-half_size, -half_size, 0.0),
            (half_size, half_size, 0.0),
            (-half_size, half_size, 0.0),
        ]

        outline_vertices = [
            (-half_size, -half_size, 0.0),
            (half_size, -half_size, 0.0),
            (half_size, -half_size, 0.0),
            (half_size, half_size, 0.0),
            (half_size, half_size, 0.0),
            (-half_size, half_size, 0.0),
            (-half_size, half_size, 0.0),
            (-half_size, -half_size, 0.0),
        ]

        self._fill_shape = self.new_custom_shape('TRIS', fill_vertices)
        self._outline_shape = self.new_custom_shape('LINES', outline_vertices)

    def draw(self, _context):
        fill_color = getattr(self, "fill_color", (1.0, 1.0, 1.0))
        outline_color = getattr(self, "outline_color", fill_color)

        fill_alpha = float(getattr(self, "fill_alpha", 0.18))
        outline_alpha = float(getattr(self, "outline_alpha", 1.0))
        fill_highlight_alpha = float(getattr(self, "fill_alpha_highlight", fill_alpha))
        outline_highlight_alpha = float(getattr(self, "outline_alpha_highlight", outline_alpha))

        original_color = self.color
        original_alpha = self.alpha

        try:
            self.color = fill_color
            self.alpha = fill_highlight_alpha if self.is_highlight else fill_alpha
            self.draw_custom_shape(self._fill_shape)

            self.color = outline_color
            self.alpha = outline_highlight_alpha if self.is_highlight else outline_alpha

            previous_blend = gpu.state.blend_get()
            previous_line_width = gpu.state.line_width_get()

            try:
                gpu.state.blend_set('ALPHA')
                gpu.state.line_width_set(PLANE_LINE_WIDTH)

                self.draw_custom_shape(self._outline_shape)
            finally:
                gpu.state.line_width_set(previous_line_width)
                gpu.state.blend_set(previous_blend)
        finally:
            self.color = original_color
            self.alpha = original_alpha

    def draw_select(self, _context, select_id):
        self.draw_custom_shape(self._fill_shape, select_id=select_id)


class CURSORTRANSFORM_GT_rotate_free_disc(bpy.types.Gizmo):
    """Free-rotation disc used to start trackball cursor rotation."""

    bl_idname = "CURSORTRANSFORM_GT_rotate_free_disc"

    def setup(self):
        if hasattr(self, "_shape"):
            return

        self._shape = self.new_custom_shape(
            'TRIS', _build_circle_fan_vertices(radius=1.0, segments=48)
        )

    def draw(self, _context):
        self.draw_custom_shape(self._shape)

    def draw_select(self, _context, select_id):
        self.draw_custom_shape(self._shape, select_id=select_id)

    def test_select(self, context, location):
        """Return a hit inside the rotation disc, excluding the center dead zone."""
        center_2d = view3d_utils.location_3d_to_region_2d(
            context.region, context.region_data, self.matrix_basis.translation
        )

        if center_2d is None:
            return -1

        mouse = Vector(location)
        distance = (mouse - center_2d).length

        gizmo_size = max(context.preferences.view.gizmo_size, 1)

        outer_radius = (
            gizmo_size
            * ROTATE_VIEW_RING_PIXEL_RADIUS
            * FREE_ROTATE_DISC_SCALE_FACTOR
        )
        deadzone_radius = gizmo_size * FREE_ROTATE_DISC_CENTER_DEADZONE_FACTOR

        if distance <= deadzone_radius:
            return -1

        if distance <= outer_radius:
            return 0

        return -1


class CURSORTRANSFORM_GT_rotate_sector(bpy.types.Gizmo):
    """Rotation sector overlay for constrained cursor rotation."""

    bl_idname = "CURSORTRANSFORM_GT_rotate_sector"

    def draw(self, _context):
        start_angle = getattr(self, "start_angle", 0.0)
        total_angle = getattr(self, "total_angle", 0.0)

        start_width = float(getattr(self, "start_width", 1.0))
        end_width = float(getattr(self, "end_width", 1.0))

        rotation_count = int(abs(total_angle) // math.tau)
        remaining_angle = math.fmod(total_angle, math.tau)

        background_angle = (
            math.tau - remaining_angle
            if remaining_angle >= 0.0
            else -(math.tau + remaining_angle)
        )

        radius_color = getattr(self, "radius_color", (1.0, 1.0, 1.0))
        fill_alpha = float(getattr(self, "fill_alpha", 0.25))

        original_color = self.color
        original_alpha = self.alpha

        try:
            self.color = ROTATE_SECTOR_FILL_COLOR[:3]

            if rotation_count:
                background_start = start_angle + remaining_angle
                background_end = background_start + background_angle
                background_shape = self.new_custom_shape(
                    'TRIS',
                    _build_sector_fan_vertices(background_start, background_end, ROTATE_SECTOR_STEPS)
                )
                self.alpha = fill_alpha * rotation_count
                self.draw_custom_shape(background_shape)

            if abs(remaining_angle) > 1e-6:
                steps = max(12, int(ROTATE_SECTOR_STEPS * abs(remaining_angle) / math.tau))
                remainder_shape = self.new_custom_shape(
                    'TRIS',
                    _build_sector_fan_vertices(start_angle, start_angle + remaining_angle, steps)
                )
                self.alpha = fill_alpha * (rotation_count + 1)
                self.draw_custom_shape(remainder_shape)

            previous_blend = gpu.state.blend_get()

            try:
                gpu.state.blend_set('ALPHA')

                with gpu.matrix.push_pop():
                    gpu.matrix.multiply_matrix(self.matrix_world)

                    _draw_radius_line(start_angle, (*radius_color[:3], 1.0), start_width)
                    _draw_radius_line(start_angle + total_angle, (*radius_color[:3], 1.0), end_width)
            finally:
                gpu.state.blend_set(previous_blend)
        finally:
            self.color = original_color
            self.alpha = original_alpha

    def draw_select(self, _context, select_id):
        pass


class CURSORTRANSFORM_GT_rotate_ticks(bpy.types.Gizmo):
    """Snap-angle tick marks for cursor rotation."""

    bl_idname = "CURSORTRANSFORM_GT_rotate_ticks"

    def draw(self, context):
        start_angle = float(getattr(self, "start_angle", 0.0))
        snap_step = float(getattr(self, "snap_step", ROTATE_SNAP_STEP))
        tick_offset = float(getattr(self, "tick_offset", ROTATE_TICK_OFFSET_LOCAL))
        tick_length = float(getattr(self, "tick_length", ROTATE_TICK_LENGTH_LOCAL))
        tick_width = float(getattr(self, "tick_width", ROTATE_TICK_WIDTH_PX))
        tick_color = getattr(self, "tick_color", ROTATE_TICK_COLOR)

        scaled_tick_width = tick_width * context.preferences.system.pixel_size

        vertices = []
        angle = start_angle
        end_angle = start_angle + math.tau

        while angle < end_angle - 1e-6:
            cosine = math.cos(angle)
            sine = math.sin(angle)

            base_radius = 1.0 + tick_offset
            tip_radius = base_radius + tick_length

            base = (
                cosine * base_radius,
                sine * base_radius,
                0.0,
            )
            tip = (
                cosine * tip_radius,
                sine * tip_radius,
                0.0,
            )

            vertices.extend((base, tip))
            angle += snap_step

        if not vertices:
            return

        shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        batch = batch_for_shader(shader, 'LINES', {"pos": vertices})

        previous_blend = gpu.state.blend_get()
        previous_depth_test = gpu.state.depth_test_get()
        previous_depth_mask = gpu.state.depth_mask_get()

        try:
            gpu.state.blend_set('ALPHA')
            gpu.state.depth_test_set('NONE')
            gpu.state.depth_mask_set(False)

            with gpu.matrix.push_pop():
                gpu.matrix.multiply_matrix(self.matrix_world)

                shader.bind()
                shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
                shader.uniform_float("lineWidth", scaled_tick_width)
                shader.uniform_float("color", tick_color)

                batch.draw(shader)
        finally:
            gpu.state.depth_mask_set(previous_depth_mask)
            gpu.state.depth_test_set(previous_depth_test)
            gpu.state.blend_set(previous_blend)

    def draw_select(self, _context, _select_id):
        pass


class CursorTransformGizmoGroupMixin:
    """Shared gizmo setup and drawing for the 3D Cursor transform gizmo groups."""

    def setup(self, _context):
        def _new_plane_square(selectable):
            gizmo = self.gizmos.new("CURSORTRANSFORM_GT_plane_square")
            gizmo.use_tooltip = False
            gizmo.use_draw_offset_scale = True
            gizmo.hide_select = not selectable
            return gizmo

        def _new_filled_dot(selectable):
            gizmo = self.gizmos.new("CURSORTRANSFORM_GT_filled_dot")
            gizmo.use_tooltip = False
            gizmo.hide_select = not selectable
            return gizmo

        def _new_rotate_ring(operator_idname):
            gizmo = self.gizmos.new("GIZMO_GT_dial_3d")
            gizmo.use_tooltip = False
            gizmo.line_width = 3
            gizmo.alpha = AXIS_IDLE_ALPHA
            gizmo.alpha_highlight = AXIS_ACTIVE_ALPHA
            gizmo.draw_options = {'CLIP'}
            gizmo.target_set_operator(operator_idname)
            return gizmo

        self.move_arrows = {}

        for axis in ("X", "Y", "Z"):
            gizmo = self.gizmos.new("GIZMO_GT_arrow_3d")
            gizmo.use_tooltip = False
            gizmo.line_width = 2
            gizmo.alpha = AXIS_IDLE_ALPHA
            gizmo.alpha_highlight = AXIS_ACTIVE_ALPHA
            gizmo.length = 1.25
            gizmo.scale_basis = 0.34
            gizmo.use_draw_offset_scale = True

            # Match Blender's native transform-gizmo arrow placement.
            gizmo.matrix_offset = Matrix.Translation(
                (0.0, 0.0, 0.62)
            )

            operator_properties = gizmo.target_set_operator("cursortransform.translate_gizmo_start")
            operator_properties.axis = axis
            operator_properties.plane = ""

            self.move_arrows[axis] = gizmo

        self.move_planes = {}

        for plane in ("XY", "XZ", "YZ"):
            gizmo = _new_plane_square(selectable=True)

            operator_properties = gizmo.target_set_operator("cursortransform.translate_gizmo_start")
            operator_properties.axis = ""
            operator_properties.plane = plane

            self.move_planes[plane] = gizmo

        self.ghost_move_planes = {}

        # Non-interactive copies show the starting plane during translation.
        for plane in ("XY", "XZ", "YZ"):
            self.ghost_move_planes[plane] = _new_plane_square(selectable=False)

        self.ghost_move_arrow = self.gizmos.new("GIZMO_GT_arrow_3d")
        self.ghost_move_arrow.use_tooltip = False
        self.ghost_move_arrow.hide_select = True
        self.ghost_move_arrow.line_width = 2
        self.ghost_move_arrow.use_draw_offset_scale = True

        self.ghost_center_dot = _new_filled_dot(selectable=False)

        self.ghost_move_center = self.gizmos.new("GIZMO_GT_move_3d")
        self.ghost_move_center.use_tooltip = False
        self.ghost_move_center.hide_select = True
        self.ghost_move_center.line_width = 2
        self.ghost_move_center.draw_options = {
            'FILL_SELECT',
            'ALIGN_VIEW',
        }

        self.axis_center_dots = {}

        for axis in ("X", "Y", "Z"):
            self.axis_center_dots[axis] = _new_filled_dot(selectable=False)

        # The free-rotation disc must be created before the move center so
        # the move center takes precedence in their overlapping hit area.
        self.rotate_free_disc = self.gizmos.new("CURSORTRANSFORM_GT_rotate_free_disc")
        self.rotate_free_disc.use_tooltip = False
        self.rotate_free_disc.target_set_operator("cursortransform.rotate_free_modal")

        self.move_center = self.gizmos.new("GIZMO_GT_move_3d")
        self.move_center.use_tooltip = False
        self.move_center.line_width = 2
        self.move_center.draw_options = {
            'FILL_SELECT',
            'ALIGN_VIEW',
        }

        operator_properties = self.move_center.target_set_operator(
            "cursortransform.translate_free"
        )
        operator_properties.release_confirm = True

        # Blender draws gizmos in reverse registration order. Preserve this
        # order so ticks appear above rings and sectors.
        self.rotate_ticks = self.gizmos.new("CURSORTRANSFORM_GT_rotate_ticks")
        self.rotate_ticks.use_tooltip = False
        self.rotate_ticks.hide_select = True

        rotate_operators = {
            "X": "cursortransform.rotate_x",
            "Y": "cursortransform.rotate_y",
            "Z": "cursortransform.rotate_z",
        }

        self.rotate_rings = {}

        for axis in ("X", "Y", "Z"):
            self.rotate_rings[axis] = _new_rotate_ring(rotate_operators[axis])

        self.view_ring = self.gizmos.new("GIZMO_GT_dial_3d")
        self.view_ring.use_tooltip = False
        self.view_ring.line_width = 2
        self.view_ring.alpha = AXIS_IDLE_ALPHA
        self.view_ring.alpha_highlight = AXIS_ACTIVE_ALPHA
        self.view_ring.target_set_operator("cursortransform.rotate_view")

        # Register the sector after the rings so it is drawn beneath them.
        self.rotate_sector = self.gizmos.new("CURSORTRANSFORM_GT_rotate_sector")
        self.rotate_sector.use_tooltip = False
        self.rotate_sector.hide_select = True

    def _apply_filled_dot(
        self,
        gizmo,
        matrix_basis,
        scale_basis,
        color,
        alpha,
    ):
        gizmo.matrix_basis = matrix_basis
        gizmo.scale_basis = scale_basis
        gizmo.color = color
        gizmo.color_highlight = color
        gizmo.alpha = alpha
        gizmo.alpha_highlight = alpha

    def _apply_move_center(
        self,
        gizmo,
        matrix_basis,
        scale_basis,
        color,
        alpha,
        alpha_highlight,
    ):
        gizmo.matrix_basis = matrix_basis
        gizmo.scale_basis = scale_basis
        gizmo.color = color
        gizmo.color_highlight = color
        gizmo.alpha = alpha
        gizmo.alpha_highlight = alpha_highlight

    def _apply_plane_square(
        self,
        gizmo,
        matrix_basis,
        matrix_offset,
        scale_basis,
        fill_color,
        outline_color,
        fill_alpha,
        outline_alpha,
        fill_alpha_highlight,
        outline_alpha_highlight,
    ):
        gizmo.matrix_basis = matrix_basis
        gizmo.matrix_offset = matrix_offset
        gizmo.scale_basis = scale_basis
        gizmo.fill_color = fill_color
        gizmo.outline_color = outline_color
        gizmo.color = fill_color
        gizmo.color_highlight = fill_color
        gizmo.fill_alpha = fill_alpha
        gizmo.outline_alpha = outline_alpha
        gizmo.fill_alpha_highlight = fill_alpha_highlight
        gizmo.outline_alpha_highlight = outline_alpha_highlight
        gizmo.alpha = fill_alpha
        gizmo.alpha_highlight = fill_alpha_highlight

    def _apply_arrow(
        self,
        gizmo,
        matrix_basis,
        scale_basis,
        length,
        matrix_offset,
        color,
        alpha,
        alpha_highlight,
    ):
        gizmo.matrix_basis = matrix_basis
        gizmo.scale_basis = scale_basis
        gizmo.length = length
        gizmo.matrix_offset = matrix_offset
        gizmo.color = color
        gizmo.color_highlight = color
        gizmo.alpha = alpha
        gizmo.alpha_highlight = alpha_highlight

    def _apply_rotate_disc(
        self,
        gizmo,
        matrix_basis,
        scale_basis,
        color,
        alpha,
        alpha_highlight,
    ):
        gizmo.matrix_basis = matrix_basis
        gizmo.scale_basis = scale_basis
        gizmo.color = color
        gizmo.color_highlight = color
        gizmo.alpha = alpha
        gizmo.alpha_highlight = alpha_highlight

    def _apply_rotate_ring(
        self,
        gizmo,
        matrix_basis,
        scale_basis,
        color,
        alpha,
        alpha_highlight,
        draw_options,
    ):
        gizmo.matrix_basis = matrix_basis
        gizmo.scale_basis = scale_basis
        gizmo.color = color
        gizmo.color_highlight = color
        gizmo.alpha = alpha
        gizmo.alpha_highlight = alpha_highlight
        gizmo.draw_options = draw_options

    def draw_prepare(self, context):
        global _TRANSLATE_GHOST_START_LOC
        global _TRANSLATE_GHOST_START_ORIENT
        global _TRANSFORM_REGION_POINTER

        cursor_location = context.scene.cursor.location

        orientation = build_orient_matrix(context)
        view_matrix = get_view_rot_matrix(context)
        location_matrix = Matrix.Translation(cursor_location)

        gizmo_colors = get_theme_gizmo_colors(context)
        axis_colors = {
            "X": gizmo_colors["X"],
            "Y": gizmo_colors["Y"],
            "Z": gizmo_colors["Z"],
        }
        center_color = gizmo_colors["VIEW"]

        show_location = location_gizmo_enabled(context)
        show_rotation = rotation_gizmo_enabled(context)

        window_manager = context.window_manager
        translate_running = translate_modal_running(context)

        translate_basis = orientation

        if translate_running and _TRANSLATE_ACTIVE_ORIENT is not None:
            translate_basis = _TRANSLATE_ACTIVE_ORIENT

        active_translate_axis = window_manager.cursortransform_active_translate_axis
        active_rotate_axis = window_manager.cursortransform_active_rotate_axis

        rotate_running = active_rotate_axis in {"X", "Y", "Z", "VIEW", "FREE"}
        free_rotate_running = active_rotate_axis == "FREE"

        # Hide custom gizmos while Blender handles rotation after an R-swap.
        native_cursor_rotate_running = native_rotate_modal_running(context) and cursor_controls_available(context)

        if native_cursor_rotate_running:
            for gizmo in self.gizmos:
                gizmo.hide = True
            return

        if not translate_running and active_translate_axis:
            window_manager.cursortransform_active_translate_axis = ""
            active_translate_axis = ""

        if not rotate_running and active_rotate_axis:
            window_manager.cursortransform_active_rotate_axis = ""
            active_rotate_axis = ""

        if not translate_running:
            _TRANSLATE_GHOST_START_LOC = None
            _TRANSLATE_GHOST_START_ORIENT = None

        transform_running = translate_running or rotate_running

        # Hide gizmos in all other viewports during a transformation.
        if transform_running:
            region = context.region

            if region is None or region.as_pointer() != _TRANSFORM_REGION_POINTER:
                for gizmo in self.gizmos:
                    gizmo.hide = True
                return
        else:
            _TRANSFORM_REGION_POINTER = None

        rotate_basis = orientation
        rotate_view_basis = view_matrix

        if rotate_running:
            if _ROTATE_DRAW_STATE.active_orient is not None:
                rotate_basis = _ROTATE_DRAW_STATE.active_orient
            if _ROTATE_DRAW_STATE.active_view is not None:
                rotate_view_basis = _ROTATE_DRAW_STATE.active_view

        hide_rotation_while_moving = show_location and show_rotation and translate_running
        active_axis_move = translate_running and active_translate_axis in {"X", "Y", "Z"}
        active_plane_move = translate_running and active_translate_axis in {"XY", "XZ", "YZ"}

        # Translation arrows
        for axis, gizmo in self.move_arrows.items():
            gizmo.hide = not show_location or rotate_running

            if gizmo.hide:
                continue

            is_active_axis = translate_running and active_translate_axis == axis

            if not show_rotation:
                arrow_length = 1.16
                arrow_offset = Matrix.Translation((0.0, 0.0, 0.19))
            elif translate_running:
                arrow_length = 1.29 if is_active_axis else 1.16
                arrow_offset = Matrix.Translation((0.0, 0.0, 0.06 if is_active_axis else 0.19))
            else:
                # Show only arrowheads while location and rotation are idle.
                arrow_length = 0.0
                arrow_offset = Matrix.Translation((0.0, 0.0, 1.35))

            arrow_orientation = translate_basis if is_active_axis else orientation
            axis_vector = arrow_orientation.col[AXIS_INDEX[axis]].to_3d()

            if is_active_axis:
                axis_alpha = AXIS_ACTIVE_ALPHA
            else:
                axis_alpha = AXIS_IDLE_ALPHA * axis_view_alpha(context, axis_vector)

            self._apply_arrow(
                gizmo, location_matrix @ arrow_orientation @ AXIS_ROT[axis],
                1.05, arrow_length, arrow_offset,
                axis_colors[axis], axis_alpha, AXIS_ACTIVE_ALPHA
            )

        # Translation plane handles
        show_move_planes = show_location and not show_rotation

        for plane, gizmo in self.move_planes.items():
            is_active_plane = active_plane_move and active_translate_axis == plane
            plane_orientation = translate_basis if is_active_plane else orientation

            gizmo.hide = not show_move_planes or rotate_running or (translate_running and not is_active_plane)

            if gizmo.hide:
                continue

            normal_axis = PLANE_NORMAL_AXIS[plane]
            plane_color = axis_colors[normal_axis]
            plane_normal = plane_orientation.col[AXIS_INDEX[normal_axis]].to_3d()
            plane_fade = plane_view_alpha(context, plane_normal)

            fill_alpha = PLANE_FILL_ALPHA * plane_fade
            outline_alpha = PLANE_OUTLINE_ALPHA * plane_fade
            hover_fill_alpha = PLANE_FILL_HOVER_ALPHA * plane_fade
            hover_outline_alpha = PLANE_OUTLINE_HOVER_ALPHA * plane_fade

            self._apply_plane_square(
                gizmo, location_matrix @ plane_orientation,
                Matrix.Translation(PLANE_OFFSET[plane]) @ PLANE_ROT[plane],
                PLANE_SCALE_BASIS, plane_color, plane_color,
                hover_fill_alpha if is_active_plane else fill_alpha,
                hover_outline_alpha if is_active_plane else outline_alpha,
                hover_fill_alpha, hover_outline_alpha
            )

        # Free-move center handle
        self.move_center.hide = not show_location or active_axis_move or active_plane_move or rotate_running

        if not self.move_center.hide:
            self._apply_move_center(
                self.move_center, location_matrix @ view_matrix,
                0.20, center_color, AXIS_IDLE_ALPHA, AXIS_ACTIVE_ALPHA
            )

        # Active translation center markers
        for axis, gizmo in self.axis_center_dots.items():
            is_active_axis = show_location and translate_running and active_translate_axis == axis
            is_active_plane = (
                show_location and active_plane_move
                and PLANE_NORMAL_AXIS.get(active_translate_axis) == axis
            )

            gizmo.hide = not (is_active_axis or is_active_plane)

            if gizmo.hide:
                continue

            self._apply_filled_dot(
                gizmo, location_matrix @ view_matrix,
                1.35, axis_colors[axis], AXIS_ACTIVE_ALPHA
            )

        # Translation ghosts
        ghost_transform_available = _TRANSLATE_GHOST_START_LOC is not None and _TRANSLATE_GHOST_START_ORIENT is not None
        show_ghost_axis = active_axis_move and ghost_transform_available
        show_ghost_plane = active_plane_move and ghost_transform_available

        self.ghost_move_arrow.hide = not show_ghost_axis
        self.ghost_center_dot.hide = not (show_ghost_axis or show_ghost_plane)

        for plane, gizmo in self.ghost_move_planes.items():
            gizmo.hide = not (show_ghost_plane and active_translate_axis == plane)

        ghost_color = (0.50, 0.50, 0.50)

        if show_ghost_plane:
            ghost_location_matrix = Matrix.Translation(_TRANSLATE_GHOST_START_LOC)
            ghost_orientation = _TRANSLATE_GHOST_START_ORIENT
            ghost_plane = active_translate_axis
            ghost_gizmo = self.ghost_move_planes[ghost_plane]

            self._apply_filled_dot(
                self.ghost_center_dot, ghost_location_matrix @ view_matrix,
                1.35, ghost_color, GHOST_AXIS_ALPHA
            )

            self._apply_plane_square(
                ghost_gizmo, ghost_location_matrix @ ghost_orientation,
                Matrix.Translation(PLANE_OFFSET[ghost_plane]) @ PLANE_ROT[ghost_plane],
                PLANE_SCALE_BASIS, ghost_color, ghost_color,
                GHOST_PLANE_FILL_ALPHA, GHOST_PLANE_OUTLINE_ALPHA,
                GHOST_PLANE_FILL_ALPHA, GHOST_PLANE_OUTLINE_ALPHA
            )

        if show_ghost_axis:
            ghost_location_matrix = Matrix.Translation(_TRANSLATE_GHOST_START_LOC)
            ghost_orientation = _TRANSLATE_GHOST_START_ORIENT

            self._apply_arrow(
                self.ghost_move_arrow,
                ghost_location_matrix @ ghost_orientation @ AXIS_ROT[active_translate_axis],
                1.05, 1.29, Matrix.Translation((0.0, 0.0, 0.06)),
                ghost_color, GHOST_AXIS_ALPHA, GHOST_AXIS_ALPHA
            )

            self._apply_filled_dot(
                self.ghost_center_dot, ghost_location_matrix @ view_matrix,
                1.35, ghost_color, GHOST_AXIS_ALPHA
            )

        show_ghost_move_center = (
            translate_running and active_translate_axis == ""
            and _TRANSLATE_GHOST_START_LOC is not None
        )
        self.ghost_move_center.hide = not show_ghost_move_center

        if show_ghost_move_center:
            ghost_location_matrix = Matrix.Translation(_TRANSLATE_GHOST_START_LOC)

            self._apply_move_center(
                self.ghost_move_center, ghost_location_matrix @ view_matrix, 0.20,
                ghost_color, GHOST_AXIS_ALPHA, GHOST_AXIS_ALPHA
            )

        # Free-rotation hover disc
        show_rotate_free_disc = show_rotation and not hide_rotation_while_moving and not rotate_running
        self.rotate_free_disc.hide = not show_rotate_free_disc

        if show_rotate_free_disc:
            disc_scale = FREE_ROTATE_DISC_SCALE_FACTOR

            self._apply_rotate_disc(
                self.rotate_free_disc, location_matrix @ rotate_view_basis, disc_scale,
                center_color, 0.0,
                AXIS_IDLE_ALPHA * FREE_ROTATE_DISC_ALPHA_FACTOR
            )

        # Active rotation sector
        show_rotate_sector = rotate_running and not free_rotate_running
        self.rotate_sector.hide = not show_rotate_sector

        if show_rotate_sector:
            if active_rotate_axis == "VIEW":
                sector_basis = location_matrix @ rotate_view_basis
                sector_scale = 1.20 * ROTATE_VIEW_SECTOR_SCALE_FACTOR
                sector_color = center_color
            else:
                sector_basis = location_matrix @ rotate_basis @ AXIS_ROT[active_rotate_axis]
                sector_scale = 1.02 * ROTATE_SECTOR_SCALE_FACTOR
                sector_color = axis_colors[active_rotate_axis]

            start_width = ROTATE_SECTOR_START_RADIUS_WIDTH
            end_width = ROTATE_SECTOR_END_RADIUS_WIDTH

            self.rotate_sector.matrix_basis = sector_basis
            self.rotate_sector.scale_basis = sector_scale
            self.rotate_sector.start_angle = _ROTATE_DRAW_STATE.start_angle
            self.rotate_sector.total_angle = (
                -_ROTATE_DRAW_STATE.total_angle
                if active_rotate_axis == "VIEW"
                else _ROTATE_DRAW_STATE.total_angle
            )
            self.rotate_sector.radius_color = sector_color
            self.rotate_sector.fill_alpha = ROTATE_SECTOR_FILL_COLOR[3]
            self.rotate_sector.start_width = start_width
            self.rotate_sector.end_width = end_width

        # Rotation snap ticks
        show_rotate_ticks = show_rotate_sector and _ROTATE_DRAW_STATE.snap_active
        self.rotate_ticks.hide = not show_rotate_ticks

        if show_rotate_ticks:
            if active_rotate_axis == "VIEW":
                ticks_basis = location_matrix @ rotate_view_basis
                ticks_scale = 1.20
                tick_offset = ROTATE_VIEW_TICK_OFFSET_LOCAL
                tick_length = ROTATE_VIEW_TICK_LENGTH_LOCAL
                tick_width = ROTATE_VIEW_TICK_WIDTH_PX
            else:
                ticks_basis = location_matrix @ rotate_basis @ AXIS_ROT[active_rotate_axis]
                ticks_scale = 1.0
                tick_offset = ROTATE_TICK_OFFSET_LOCAL
                tick_length = ROTATE_TICK_LENGTH_LOCAL
                tick_width = ROTATE_TICK_WIDTH_PX

            self.rotate_ticks.matrix_basis = ticks_basis
            self.rotate_ticks.scale_basis = ticks_scale
            self.rotate_ticks.start_angle = _ROTATE_DRAW_STATE.start_angle
            self.rotate_ticks.snap_step = _ROTATE_DRAW_STATE.snap_step
            self.rotate_ticks.tick_offset = tick_offset
            self.rotate_ticks.tick_length = tick_length
            self.rotate_ticks.tick_width = tick_width
            self.rotate_ticks.tick_color = ROTATE_TICK_COLOR

        # Axis rotation rings
        for axis, gizmo in self.rotate_rings.items():
            is_active_axis = rotate_running and active_rotate_axis == axis
            draw_options = set() if is_active_axis else {'CLIP'}

            gizmo.hide = (
                (not show_rotation and not is_active_axis)
                or hide_rotation_while_moving
                or (rotate_running and not is_active_axis)
            )

            if gizmo.hide:
                continue

            ring_basis = rotate_basis if is_active_axis else orientation

            self._apply_rotate_ring(
                gizmo, location_matrix @ ring_basis @ AXIS_ROT[axis],
                1.0, axis_colors[axis],
                AXIS_ACTIVE_ALPHA if is_active_axis else AXIS_IDLE_ALPHA,
                AXIS_ACTIVE_ALPHA, draw_options
            )

        # View rotation ring
        self.view_ring.hide = (
            (not show_rotation and active_rotate_axis != "VIEW")
            or hide_rotation_while_moving
            or (rotate_running and active_rotate_axis != "VIEW")
        )

        if not self.view_ring.hide:
            self._apply_rotate_ring(
                self.view_ring, location_matrix @ rotate_view_basis,
                1.20, center_color,
                AXIS_ACTIVE_ALPHA if active_rotate_axis == "VIEW" else AXIS_IDLE_ALPHA,
                AXIS_ACTIVE_ALPHA, self.view_ring.draw_options
            )


class CURSORTRANSFORM_GGT_main(CursorTransformGizmoGroupMixin, bpy.types.GizmoGroup):
    """Main gizmo group that draws the 3D Cursor translation and rotation controls."""

    bl_idname = "CURSORTRANSFORM_GGT_main"
    bl_label = "3D Cursor Transform Gizmo"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'PERSISTENT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        """Show the group while the active 3D View supports cursor gizmos."""
        if context.area is None or context.area.type != 'VIEW_3D':
            return False

        if context.space_data is None or context.space_data.type != 'VIEW_3D':
            return False

        if not active_tool_is_cursor(context):
            return False

        return (
            viewport_allows_gizmo(context)
            and (location_gizmo_enabled(context) or rotation_gizmo_enabled(context))
        )


class CURSORTRANSFORM_GGT_global(CursorTransformGizmoGroupMixin, bpy.types.GizmoGroup):
    """The same cursor gizmos outside the Cursor tool, shown when nothing is selected."""

    bl_idname = "CURSORTRANSFORM_GGT_global"
    bl_label = "Global 3D Cursor Transform Gizmo"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'PERSISTENT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        """Show the group outside the Cursor tool while the global gizmos are available."""
        if context.area is None or context.area.type != 'VIEW_3D':
            return False

        if context.space_data is None or context.space_data.type != 'VIEW_3D':
            return False

        if active_tool_is_cursor(context):
            return False

        # The selection check runs last because it is the most expensive.
        return (
            viewport_allows_gizmo(context)
            and (location_gizmo_enabled(context) or rotation_gizmo_enabled(context))
            and global_gizmos_available(context)
        )

    @classmethod
    def setup_keymap(cls, keyconfig):
        """Activate on drag like Blender's transform gizmos, so a click still reaches selection."""
        return keyconfig.keymaps.new(
            name="Generic Gizmo Maybe Drag",
            space_type='EMPTY',
            region_type='WINDOW',
        )


# ─────────────────────────────────────────────────────────────────────────────
# Add-on Preferences
# ─────────────────────────────────────────────────────────────────────────────

# Blender discards AddonPreferences when an extension is disabled.
# Store settings in JSON to preserve them across disable/re-enable.
#
# Invalid files are removed rather than backed up.
# Unreadable files are preserved; failed saves use a pending recovery file.
# Hashes and timestamps prevent stale pending settings from taking priority.
PREFERENCES_FILENAME = "preferences.json"
PENDING_FILENAME = "preferences.pending.json"
PREFERENCES_SCHEMA_VERSION = 1
PREFERENCES_KEYS = (
    "use_global_shortcuts",
    "use_global_gizmos",
    "global_controls_initialized",
    "selection_to_cursor_align_rotation",
)
PENDING_BASE_KEY = "pending_base"
SAVED_AT_KEY = "saved_at"
UNREADABLE = "unreadable"

_preferences_restoring = False
_preferences_update_depth = 0
_preferences_saved = None

# Last known file hashes; None if absent, UNREADABLE if inaccessible.
_known_main = None
_known_pending = None

# Preferences save status: None, "pending" or "failed".
_save_status = None


def preferences_directory(create=False):
    """Return the extension's user settings directory, optionally creating it."""
    try:
        return bpy.utils.extension_path_user(__package__, create=create)
    except ValueError:
        return ""


def _preferences_paths():
    """Return the main and pending paths, or (None, None) if unavailable."""
    directory = preferences_directory()

    if not directory:
        return None, None

    return os.path.join(directory, PREFERENCES_FILENAME), os.path.join(directory, PENDING_FILENAME)


def _preferences_values(preferences):
    """Return the current Blender preferences as a dictionary."""
    return {key: bool(getattr(preferences, key)) for key in PREFERENCES_KEYS}


def _preferences_configured(preferences):
    """Check whether any persistent preference has been configured."""
    return preferences.global_controls_initialized or preferences.selection_to_cursor_align_rotation


def _read_preferences_file(path):
    """Return (status, data, hash), with status: missing, valid, invalid, or unreadable."""
    try:
        with open(path, "rb") as file:
            raw = file.read()
    except FileNotFoundError:
        return "missing", None, None
    except OSError as error:
        print(f"3D Cursor Transform: cannot read {path}, leaving it unchanged: {error}")
        return "unreadable", None, UNREADABLE

    file_hash = hashlib.sha256(raw).hexdigest()

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = None

    if (
        isinstance(data, dict)
        and data.get("schema_version") == PREFERENCES_SCHEMA_VERSION
        and all(isinstance(data.get(key), bool) for key in PREFERENCES_KEYS)
        and isinstance(data.get(PENDING_BASE_KEY), (str, type(None)))
        and type(data.get(SAVED_AT_KEY)) is int
    ):
        return "valid", data, file_hash

    return "invalid", None, file_hash


def _remove_preferences_file(path):
    """Remove a settings file, returning whether it is absent or successfully removed."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        print(f"3D Cursor Transform: cannot remove {path}: {error}")
        return False

    return True


def _write_preferences_file(path, data):
    """Write JSON atomically and return its hash; preserve the existing file on failure."""
    text = (json.dumps(data, indent=4) + "\n").encode("utf-8")
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)

    file_descriptor, temporary_path = tempfile.mkstemp(prefix=".preferences.", suffix=".tmp", dir=directory)

    try:
        with os.fdopen(file_descriptor, "wb") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass

    return hashlib.sha256(text).hexdigest()


def _store_preferences(values):
    """Save settings to the main file, or to the pending file on failure."""
    global _known_main
    global _known_pending
    global _preferences_saved
    global _save_status

    main_path, pending_path = _preferences_paths()

    if main_path is None:
        return

    if _known_main != UNREADABLE:
        try:
            with open(main_path, "rb"):
                pass
        except FileNotFoundError:
            pass
        except OSError as error:
            print(f"3D Cursor Transform: cannot read {main_path}, leaving it unchanged: {error}")
            _known_main = UNREADABLE

    main_error = "it could not be read" if _known_main == UNREADABLE else None

    saved_at = time.time_ns()

    if main_error is None:
        data = {"schema_version": PREFERENCES_SCHEMA_VERSION, **values, SAVED_AT_KEY: saved_at}

        try:
            _known_main = _write_preferences_file(main_path, data)
        except OSError as error:
            main_error = error

    if main_error is None:
        _preferences_saved = dict(values)
        _save_status = None

        # The pending file is now outdated, so removal failure is harmless.
        if _known_pending not in (None, UNREADABLE) and _remove_preferences_file(pending_path):
            _known_pending = None

        return

    if _known_pending == UNREADABLE:
        _save_status = "failed"
        print(
            f"3D Cursor Transform: cannot save {main_path} ({main_error}) and {PENDING_FILENAME} cannot be read. "
            "The settings are not saved: they stay in Blender's preferences for this session, "
            "and saving is retried with the next change and on disable."
        )
        return

    data = {
        "schema_version": PREFERENCES_SCHEMA_VERSION,
        **values,
        PENDING_BASE_KEY: _known_main,
        SAVED_AT_KEY: saved_at,
    }

    try:
        _known_pending = _write_preferences_file(pending_path, data)
    except OSError as error:
        _save_status = "failed"
        print(
            f"3D Cursor Transform: cannot save {main_path} ({main_error}) or {PENDING_FILENAME} ({error}). "
            "The settings are not saved: they stay in Blender's preferences for this session, "
            "and saving is retried with the next change and on disable."
        )
        return

    _preferences_saved = dict(values)
    _save_status = "pending"

    if _known_main == UNREADABLE:
        when = "the next time the extension is enabled and the file can be read"
    else:
        when = "with the next change, on disable, or the next time the extension is enabled"

    print(
        f"3D Cursor Transform: cannot save {main_path} ({main_error}). The settings are kept in "
        f"{PENDING_FILENAME} and moved to {PREFERENCES_FILENAME} {when}."
    )


def _save_preferences(preferences, retry_pending=False):
    """Save changed settings, optionally retrying pending recovery."""
    if not (_preferences_configured(preferences) or _preferences_saved):
        return

    values = _preferences_values(preferences)

    if (
        values != _preferences_saved
        or (retry_pending and _save_status == "pending" and _known_main != UNREADABLE)
    ):
        _store_preferences(values)


def _sync_preferences():
    """Synchronize saved settings, prioritizing Blender's configured preferences."""
    global _known_main
    global _known_pending
    global _preferences_restoring
    global _preferences_saved
    global _save_status

    _known_main = _known_pending = _preferences_saved = _save_status = None
    addon = bpy.context.preferences.addons.get(__package__)
    main_path, pending_path = _preferences_paths()

    if addon is None or main_path is None:
        return

    preferences = addon.preferences
    main_status, main_data, main_hash = _read_preferences_file(main_path)
    pending_status, pending_data, pending_hash = _read_preferences_file(pending_path)

    _known_main = main_hash
    _known_pending = pending_hash

    if main_status == "invalid" and _remove_preferences_file(main_path):
        _known_main = None

    if pending_status == "invalid" and _remove_preferences_file(pending_path):
        _known_pending = None

    # Prefer pending settings when the original file is missing or invalid,
    # or when they contain newer changes that can safely be recovered.
    pending_current = pending_status == "valid" and (
        main_status != "valid"
        or pending_data[PENDING_BASE_KEY] == main_hash
        or (
            pending_data[PENDING_BASE_KEY] == UNREADABLE
            and pending_data[SAVED_AT_KEY] > main_data[SAVED_AT_KEY]
        )
    )

    if pending_status == "valid" and not pending_current and _remove_preferences_file(pending_path):
        _known_pending = None

    source = pending_data if pending_current else main_data
    _preferences_saved = None if source is None else {key: source[key] for key in PREFERENCES_KEYS}

    if pending_current:
        _save_status = "pending"

    if _preferences_configured(preferences):
        values = _preferences_values(preferences)

        if values != _preferences_saved or (pending_current and _known_main != UNREADABLE):
            _store_preferences(values)
        return

    if _preferences_saved is None:
        return

    _preferences_restoring = True

    try:
        for key in PREFERENCES_KEYS:
            setattr(preferences, key, _preferences_saved[key])
    finally:
        _preferences_restoring = False

    if pending_current and _known_main != UNREADABLE:
        _store_preferences(_preferences_saved)


def _global_controls_update(preferences, _context):
    """Enable both controls on first activation; allow independent toggling afterwards."""
    global _preferences_update_depth

    if _preferences_restoring:
        return

    # Nested updates triggered below only change values; the outermost call saves once.
    _preferences_update_depth += 1

    try:
        if preferences.global_controls_initialized:
            return

        if not (preferences.use_global_shortcuts or preferences.use_global_gizmos):
            return

        # Set the flag first so the nested updates triggered below return early.
        preferences.global_controls_initialized = True
        preferences.use_global_shortcuts = True
        preferences.use_global_gizmos = True
    finally:
        _preferences_update_depth -= 1

        if _preferences_update_depth == 0:
            _save_preferences(preferences)


def _global_gizmos_update(preferences, context):
    """Apply the first-activation rule and redraw the 3D Views so the gizmos appear or hide."""
    _global_controls_update(preferences, context)
    tag_all_viewports_redraw(context)


# Use Blender's remembered operator properties to preserve native Shift+S behavior.
SELECTION_TO_CURSOR_OPERATOR = "view3d.snap_selected_to_cursor"


def _set_selection_to_cursor_rotation(enabled):
    properties = bpy.types.WindowManager.operator_properties_last(SELECTION_TO_CURSOR_OPERATOR)

    if properties is not None:
        properties.use_rotation = enabled


def _selection_to_cursor_rotation_enabled():
    preferences = addon_preferences(bpy.context)
    return preferences is not None and preferences.selection_to_cursor_align_rotation


def _restore_selection_to_cursor_rotation():
    """Restore the rotation setting after Blender finishes loading a file."""
    if _selection_to_cursor_rotation_enabled():
        _set_selection_to_cursor_rotation(True)


@bpy.app.handlers.persistent
def _selection_to_cursor_load_post(*_args):
    """Defer restoration because Blender clears operator properties after load_post."""
    if not bpy.app.timers.is_registered(_restore_selection_to_cursor_rotation):
        bpy.app.timers.register(_restore_selection_to_cursor_rotation, first_interval=0.0)


def _selection_to_cursor_update(preferences, _context):
    """Apply the rotation preference and save the updated settings."""
    _set_selection_to_cursor_rotation(preferences.selection_to_cursor_align_rotation)

    if not _preferences_restoring:
        _save_preferences(preferences)


class CURSORTRANSFORM_OT_open_preferences_folder(bpy.types.Operator):
    """Open the folder where the global settings are saved."""

    bl_idname = "cursortransform.open_preferences_folder"
    bl_label = "Open Folder"
    bl_options = {'INTERNAL'}

    def execute(self, _context):
        """Create the folder if needed, without creating the settings file, and open it."""
        directory = preferences_directory(create=True)

        if not directory:
            self.report({'ERROR'}, "The settings folder is unavailable")
            return {'CANCELLED'}

        try:
            return bpy.ops.wm.path_open(filepath=directory)
        except RuntimeError as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class CURSORTRANSFORM_AddonPreferences(bpy.types.AddonPreferences):
    """Preferences for using the 3D Cursor controls outside the Cursor tool."""

    bl_idname = __package__

    use_global_shortcuts: bpy.props.BoolProperty(
        name="Enable Shortcuts",
        description=(
            "Use G, R, Alt+G and Alt+R on the 3D Cursor without activating the "
            "3D Cursor tool when nothing else is selected"
        ),
        default=False,
        update=_global_controls_update,
    )

    use_global_gizmos: bpy.props.BoolProperty(
        name="Enable Gizmos",
        description=(
            "Show the 3D Cursor transform gizmos without activating the Cursor tool "
            "when nothing else is selected. Follows Blender's viewport Gizmos settings: "
            "Move and Rotate must be enabled to display their respective gizmos"
        ),
        default=False,
        update=_global_gizmos_update,
    )

    global_controls_initialized: bpy.props.BoolProperty(
        default=False,
        options={'HIDDEN'},
    )

    selection_to_cursor_align_rotation: bpy.props.BoolProperty(
        name="Align Rotation",
        description=(
            "Enable Rotation by default for Selection to Cursor, so selected objects and pose "
            "bones also take the 3D Cursor's rotation. It can still be changed in Adjust Last Operation"
        ),
        default=False,
        update=_selection_to_cursor_update,
    )

    def draw(self, _context):
        layout = self.layout

        if _save_status:
            column = layout.box().column(align=True)
            column.alert = True

            if _save_status == "failed":
                column.label(text="Preferences could not be saved", icon='CANCEL')

                message = (
                    "Your preferences could not be saved to either the original "
                    "preferences file or the temporary recovery file. "
                    "Your changes may be lost when the extension is disabled."
                )

            else:
                column.label(text="Preferences recovery pending", icon='ERROR')

                message = (
                    "Your preferences could not be saved to the preferences file. "
                    f"They have been saved temporarily to {PENDING_FILENAME} instead. "
                    "Automatic recovery will be attempted when possible."
                )

            if hasattr(column, "label_multiline"):
                column.label_multiline(text=message)
            else:
                import textwrap

                for line in textwrap.wrap(message, width=100):
                    column.label(text=line)

        box = layout.box()
        column = box.column(align=True)

        column.label(text="Global 3D Cursor Transform", icon='ORIENTATION_CURSOR')
        column.separator(type='LINE')

        if hasattr(column, "label_multiline"):
            column.label_multiline(
                text="Transform the 3D Cursor without activating the Cursor tool "
                    "when nothing else is selected."
            )
        else:
            column.label(text="Transform the 3D Cursor without activating the Cursor tool")
            column.label(text="when nothing else is selected.")

        column.separator(factor=0.5)

        column.prop(self, "use_global_shortcuts")
        column.prop(self, "use_global_gizmos")

        column.separator(factor=2.5)

        column.label(text="Selection to Cursor", icon='PIVOT_CURSOR')
        column.separator(type='LINE')

        if hasattr(column, "label_multiline"):
            column.label_multiline(
                text="Automatically align the rotation of selected objects with the 3D Cursor "
                    "when using Shift+S → Selection to Cursor."
            )
        else:
            column.label(text="Automatically align the rotation of selected objects")
            column.label(text="with the 3D Cursor when using Shift+S → Selection to Cursor.")

        column.separator(factor=0.5)

        column.prop(self, "selection_to_cursor_align_rotation")

        column.separator(factor=1.5)

        directory = preferences_directory()

        if directory:
            column.separator(factor=1.0)

            split = column.split(factor=0.13, align=True)
            split.label(text="Settings Folder")

            row = split.row(align=True)
            row.label(text=directory)

            row.separator(factor=1.0)

            row.operator(
                "cursortransform.open_preferences_folder",
                text="",
                icon='FILE_FOLDER',
            )


# ─────────────────────────────────────────────────────────────────────────────
# Keymaps and Registration
# ─────────────────────────────────────────────────────────────────────────────


classes = (
    CURSORTRANSFORM_OT_rotate_modal,
    CURSORTRANSFORM_OT_rotate_free_modal,
    CURSORTRANSFORM_OT_clear_transform,
    CURSORTRANSFORM_OT_translate_modal,
    CURSORTRANSFORM_OT_translate,
    CURSORTRANSFORM_OT_translate_gizmo_start,
    CURSORTRANSFORM_OT_translate_free,
    CURSORTRANSFORM_OT_translate_plane,
    CURSORTRANSFORM_OT_rotate_x,
    CURSORTRANSFORM_OT_rotate_y,
    CURSORTRANSFORM_OT_rotate_z,
    CURSORTRANSFORM_OT_rotate_view,
    CURSORTRANSFORM_OT_global_shortcut,
    CURSORTRANSFORM_GT_filled_dot,
    CURSORTRANSFORM_GT_plane_square,
    CURSORTRANSFORM_GT_rotate_free_disc,
    CURSORTRANSFORM_GT_rotate_sector,
    CURSORTRANSFORM_GT_rotate_ticks,
    CURSORTRANSFORM_GGT_main,
    CURSORTRANSFORM_GGT_global,
    CURSORTRANSFORM_OT_open_preferences_folder,
    CURSORTRANSFORM_AddonPreferences,
)


_addon_keymaps = []


def _register_keymaps():
    """Register shortcuts for Blender's active 3D Cursor tool."""
    window_manager = bpy.context.window_manager
    keyconfig = window_manager.keyconfigs.addon

    if keyconfig is None:
        return

    keymap = keyconfig.keymaps.new(
        name="3D View Tool: Cursor",
        space_type='VIEW_3D',
    )

    shortcuts = (
        ('G', False, "cursortransform.translate_modal", None),
        ('R', False, "cursortransform.rotate_view", None),
        ('G', True, "cursortransform.clear_transform", 'LOCATION'),
        ('R', True, "cursortransform.clear_transform", 'ROTATION'),
    )

    for key, alt, operator, mode in shortcuts:
        keymap_item = keymap.keymap_items.new(
            idname=operator,
            type=key,
            value='PRESS',
            alt=alt,
        )

        if mode is not None:
            keymap_item.properties.mode = mode

        _addon_keymaps.append((keymap, keymap_item))


# Register 3D Cursor Transform's shortcuts in each mode instead of "3D View".
# Blender checks mode keymaps first, and native transforms consume G and R
# even when nothing is selected, so a "3D View" item is never reached.
# 3D Cursor Transform's shortcuts take priority within each mode: they
# transform the 3D Cursor when nothing is selected; otherwise, Blender's
# native shortcuts take over.
GLOBAL_SHORTCUT_KEYMAPS = (
    "Object Mode",
    "Pose",
    "Mesh",
    "Curve",
    "Armature",
    "Lattice",
    "Metaball",
    "Curves",
    "Point Cloud",
    "Grease Pencil Edit Mode",
)

GLOBAL_SHORTCUT_ITEMS = (
    ('G', False, 'TRANSLATE'),
    ('R', False, 'ROTATE'),
    ('G', True, 'CLEAR_LOCATION'),
    ('R', True, 'CLEAR_ROTATION'),
)


def _register_global_keymaps():
    """Register the global 3D Cursor shortcuts in the mode keymaps."""
    keyconfig = bpy.context.window_manager.keyconfigs.addon

    if keyconfig is None:
        return

    for keymap_name in GLOBAL_SHORTCUT_KEYMAPS:
        keymap = keyconfig.keymaps.new(
            name=keymap_name,
            space_type='EMPTY',
            region_type='WINDOW',
        )

        for key, alt, action in GLOBAL_SHORTCUT_ITEMS:
            keymap_item = keymap.keymap_items.new(
                idname="cursortransform.global_shortcut",
                type=key,
                value='PRESS',
                alt=alt,
            )
            keymap_item.properties.action = action
            _addon_keymaps.append((keymap, keymap_item))


def _unregister_keymaps():
    """Remove the add-on's registered shortcuts."""
    for keymap, keymap_item in _addon_keymaps:
        try:
            keymap.keymap_items.remove(keymap_item)
        except ReferenceError:
            pass

    _addon_keymaps.clear()


def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.WindowManager.cursortransform_active_translate_axis = (
        bpy.props.StringProperty(
            name="Active Cursor Transform Translate Axis",
            default="",
        )
    )

    bpy.types.WindowManager.cursortransform_active_rotate_axis = (
        bpy.props.StringProperty(
            name="Active Cursor Transform Rotate Axis",
            default="",
        )
    )

    _register_keymaps()
    _register_global_keymaps()

    _sync_preferences()

    if _selection_to_cursor_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_selection_to_cursor_load_post)

    # Blender's native behavior already matches the disabled preference.
    # Only restore the remembered rotation setting when enabled.
    if _selection_to_cursor_rotation_enabled():
        _set_selection_to_cursor_rotation(True)


def unregister():
    addon = bpy.context.preferences.addons.get(__package__)

    if addon is not None:
        _save_preferences(addon.preferences, retry_pending=True)

    if _selection_to_cursor_rotation_enabled():
        _set_selection_to_cursor_rotation(False)

    if _selection_to_cursor_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_selection_to_cursor_load_post)

    if bpy.app.timers.is_registered(_restore_selection_to_cursor_rotation):
        bpy.app.timers.unregister(_restore_selection_to_cursor_rotation)

    _unregister_keymaps()

    if hasattr(
        bpy.types.WindowManager,
        "cursortransform_active_translate_axis",
    ):
        del bpy.types.WindowManager.cursortransform_active_translate_axis

    if hasattr(
        bpy.types.WindowManager,
        "cursortransform_active_rotate_axis",
    ):
        del bpy.types.WindowManager.cursortransform_active_rotate_axis

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
