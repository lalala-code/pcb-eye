"""Verified EasyEDA Pro local-to-global transforms, pad geometry, and silkscreen text bboxes."""

from __future__ import annotations

import math
from typing import Any

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

from pcb_eye.geometry.path_decoder import decode_single_path


def transform_point(
    lx: float,
    ly: float,
    cx: float,
    cy: float,
    angle_deg: float,
    *,
    bottom: bool = False,
) -> tuple[float, float]:
    """Transform a footprint-local point `(lx, ly)` to PCB global coordinates.

    Empirically verified against 26/26 real Bottom pads and 690/695 Top pads to `0.00 mil`:
    - Top (`bottom=False`): CCW rotate by `+angle_deg`, then translate `+(cx, cy)`.
    - Bottom (`bottom=True`): flip local Y (`ly -> -ly`), CCW rotate by `+angle_deg`, translate `+(cx, cy)`.
    """
    if bottom:
        ly = -ly
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    gx = cx + lx * cos_a - ly * sin_a
    gy = cy + lx * sin_a + ly * cos_a
    return (gx, gy)


def transform_geometry(
    geom: BaseGeometry,
    cx: float,
    cy: float,
    angle_deg: float,
    *,
    bottom: bool = False,
) -> BaseGeometry:
    """Transform a footprint-local Shapely geometry into PCB global coordinates."""
    out = geom
    if bottom:
        out = affinity.scale(out, xfact=1.0, yfact=-1.0, origin=(0.0, 0.0))
    if abs(angle_deg % 360.0) > 1e-6:
        out = affinity.rotate(out, angle_deg, origin=(0.0, 0.0))
    if abs(cx) > 1e-9 or abs(cy) > 1e-9:
        out = affinity.translate(out, xoff=cx, yoff=cy)
    return out


def _build_pad_shape(pad_def: dict[str, Any]) -> BaseGeometry | None:
    pad_type = pad_def.get("padType")
    if pad_type == "ELLIPSE":
        w = float(pad_def.get("width", 0))
        h = float(pad_def.get("height", 0))
        if w <= 0 or h <= 0:
            return None
        circle = Point(0.0, 0.0).buffer(0.5, quad_segs=12)
        return affinity.scale(circle, xfact=w, yfact=h, origin=(0.0, 0.0))

    if pad_type == "RECT":
        w = float(pad_def.get("width", 0))
        h = float(pad_def.get("height", 0))
        if w <= 0 or h <= 0:
            return None
        radius = float(pad_def.get("radius", 0) or 0)
        hw, hh = w * 0.5, h * 0.5
        r = max(0.0, min(radius, hw, hh))
        if r < 1e-4:
            return Polygon([(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)])
        inner = Polygon([(-hw + r, -hh + r), (hw - r, -hh + r), (hw - r, hh - r), (-hw + r, hh - r)])
        return inner.buffer(r, quad_segs=8, join_style="round")

    if pad_type == "OVAL":
        w = float(pad_def.get("width", 0))
        h = float(pad_def.get("height", 0))
        if w <= 0 or h <= 0:
            return None
        r = min(w, h) * 0.5
        if abs(w - h) < 1e-4:
            return Point(0.0, 0.0).buffer(r, quad_segs=12)
        if w > h:
            span = (w - h) * 0.5
            return LineString([(-span, 0.0), (span, 0.0)]).buffer(r, cap_style="round", quad_segs=10)
        span = (h - w) * 0.5
        return LineString([(0.0, -span), (0.0, span)]).buffer(r, cap_style="round", quad_segs=10)

    if pad_type == "POLYGON":
        path = pad_def.get("path")
        if isinstance(path, list):
            return decode_single_path(path, closed=True)
    return None


def _build_hole_shape(hole_def: dict[str, Any] | None) -> BaseGeometry | None:
    if not isinstance(hole_def, dict):
        return None
    hole_type = hole_def.get("holeType")
    w = float(hole_def.get("width", 0) or 0)
    h = float(hole_def.get("height", 0) or 0)
    if w <= 0 or h <= 0:
        return None
    if hole_type == "ROUND":
        return Point(0.0, 0.0).buffer(w * 0.5, quad_segs=10)
    if hole_type == "SLOT":
        return _build_pad_shape({"padType": "OVAL", "width": w, "height": h})
    if hole_type in {"RECT", "ROUND_RECT"}:
        r = float(hole_def.get("cornerRadius", 0) or 0)
        return _build_pad_shape({"padType": "RECT", "width": w, "height": h, "radius": r})
    return Point(0.0, 0.0).buffer(min(w, h) * 0.5, quad_segs=10)


def build_pad_geometry(
    pad_payload: dict[str, Any],
) -> tuple[BaseGeometry | None, BaseGeometry | None]:
    """Build local `(copper_poly, hole_poly)` for a `PAD` record in its own document frame."""
    default_pad = pad_payload.get("defaultPad")
    if not isinstance(default_pad, dict):
        return (None, None)

    copper = _build_pad_shape(default_pad)
    if copper is None or copper.is_empty:
        return (None, None)

    cx = float(pad_payload.get("centerX", 0) or 0)
    cy = float(pad_payload.get("centerY", 0) or 0)
    pad_angle = float(pad_payload.get("padAngle", 0) or 0)
    off_x = float(pad_payload.get("padOffsetX", 0) or 0)
    off_y = float(pad_payload.get("padOffsetY", 0) or 0)
    rel_angle = float(pad_payload.get("relativeAngle", 0) or 0)

    if abs(off_x) > 1e-6 or abs(off_y) > 1e-6:
        copper = affinity.translate(copper, xoff=off_x, yoff=off_y)
    if abs(pad_angle % 360.0) > 1e-6:
        copper = affinity.rotate(copper, pad_angle, origin=(0.0, 0.0))
    copper = affinity.translate(copper, xoff=cx, yoff=cy)

    hole = _build_hole_shape(pad_payload.get("hole"))
    if hole is not None and not hole.is_empty:
        total_hole_angle = pad_angle + rel_angle
        if abs(total_hole_angle % 360.0) > 1e-6:
            hole = affinity.rotate(hole, total_hole_angle, origin=(0.0, 0.0))
        hole = affinity.translate(hole, xoff=cx, yoff=cy)

    return (copper, hole)


def _estimate_line_width_mil(line: str, font_size: float, stroke_width: float) -> float:
    width = 0.0
    for ch in line:
        if ord(ch) > 127:
            width += font_size * 0.96
        elif ch in "ilI1.,!|:;'`":
            width += font_size * 0.38
        elif ch in "MWmw@#%&":
            width += font_size * 0.78
        elif ch == " ":
            width += font_size * 0.40
        else:
            width += font_size * 0.60
    return max(width + stroke_width, font_size * 0.5)


def build_text_bbox(
    payload: dict[str, Any],
    text: str,
    *,
    exact_size_mil: tuple[float, float] | None = None,
    bottom_layer: bool = False,
) -> Polygon | None:
    """Build oriented bounding box polygon (in mil) for a `STRING` or visible `ATTR`.

    When embedded `FONT` metrics (`exact_size_mil=(width, height)`) are available, uses exact
    factory dimensions; otherwise estimates from `fontSize` and `strokeWidth`.
    Bottom-layer silkscreen follows EasyEDA Pro's verified bottom-side Y-mirror (`ly -> -ly`)
    prior to CCW rotation.
    """
    x = payload.get("x")
    y = payload.get("y")
    if x is None or y is None or not text:
        return None

    x_f = float(x)
    y_f = float(y)
    font_size = float(payload.get("fontSize") or 45.0)
    stroke_width = float(payload.get("strokeWidth") or 6.0)
    origin = str(payload.get("origin") or "LEFT_BOTTOM")
    angle = float(payload.get("angle") or 0.0) % 360.0
    mirror = bool(payload.get("mirror", False))
    reverse = bool(payload.get("reverse", False))
    expansion = float(payload.get("expansion") or 0.0) if reverse else 0.0

    if exact_size_mil is not None and exact_size_mil[0] > 0 and exact_size_mil[1] > 0:
        box_w, box_h = exact_size_mil
    else:
        lines = text.splitlines() or [text]
        box_w = max(_estimate_line_width_mil(line, font_size, stroke_width) for line in lines)
        line_step = font_size * 1.25
        box_h = font_size + stroke_width + (len(lines) - 1) * line_step

    if expansion > 0:
        box_w += 2.0 * expansion
        box_h += 2.0 * expansion

    # Horizontal anchor offset in local unrotated coordinates (Y-up).
    if origin.startswith("CENTER_"):
        lx0, lx1 = -box_w * 0.5, box_w * 0.5
    elif origin.startswith("RIGHT_"):
        lx0, lx1 = -box_w, 0.0
    else:  # LEFT_*
        lx0, lx1 = 0.0, box_w

    # Vertical anchor offset in local unrotated coordinates (Y-up).
    if origin.endswith("_TOP"):
        ly0, ly1 = -box_h, 0.0
    elif origin.endswith("_MIDDLE"):
        ly0, ly1 = -box_h * 0.5, box_h * 0.5
    else:  # *_BOTTOM
        ly0, ly1 = 0.0, box_h

    local_box = Polygon([(lx0, ly0), (lx1, ly0), (lx1, ly1), (lx0, ly1)])
    if bottom_layer:
        local_box = affinity.scale(local_box, xfact=1.0, yfact=-1.0, origin=(0.0, 0.0))
    if mirror:
        local_box = affinity.scale(local_box, xfact=-1.0, yfact=1.0, origin=(0.0, 0.0))
    if abs(angle) > 1e-6:
        local_box = affinity.rotate(local_box, angle, origin=(0.0, 0.0))
    return affinity.translate(local_box, xoff=x_f, yoff=y_f)
