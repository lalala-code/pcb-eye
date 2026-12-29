"""Decode EasyEDA Pro PCB paths (`TPcbSinglePolygon` / `TPcbComplexPolygon` / `ARC`) to Shapely."""

from __future__ import annotations

import math
from typing import Any

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

_MIN_SEG_MIL = 0.05
_MIN_ARC_DEG = 0.01


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def tessellate_arc(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    angle_deg: float,
    *,
    arc_type: str = "DOT",
    max_seg_deg: float = 5.0,
) -> list[tuple[float, float]]:
    """Sample an EasyEDA Pro arc from `(x1, y1)` to `(x2, y2)` with CCW-positive `angle_deg`."""
    if not all(_is_number(v) for v in (x1, y1, x2, y2, angle_deg)):
        return []
    abs_ang = abs(angle_deg)
    if abs_ang < _MIN_ARC_DEG or abs(abs_ang - 360.0) < _MIN_ARC_DEG:
        return []

    dx = x2 - x1
    dy = y2 - y1
    chord = math.hypot(dx, dy)
    if chord < _MIN_SEG_MIL:
        return []

    theta = math.radians(angle_deg)
    half_theta = theta / 2.0
    sin_half = math.sin(abs(half_theta))
    if sin_half < 1e-9:
        return []

    radius = chord / (2.0 * sin_half)
    if not math.isfinite(radius) or radius <= 0 or radius > 1e6:
        return []

    # Midpoint + signed offset along left normal (-dy/c, dx/c).
    # Exact for all theta in (-360, 360) \ {0}: tan(theta/2) flips sign for major arcs.
    _ = arc_type  # DOT & CENT in EasyEDA Pro both supply endpoints + sweep angle in path/ARC
    mx = (x1 + x2) * 0.5
    my = (y1 + y2) * 0.5
    if abs(abs_ang - 180.0) < 1e-6:
        h = 0.0
    else:
        h = chord / (2.0 * math.tan(half_theta))

    nx = -dy / chord
    ny = dx / chord
    cx = mx + h * nx
    cy = my + h * ny

    start_rad = math.atan2(y1 - cy, x1 - cx)
    steps = max(4, math.ceil(abs_ang / max_seg_deg))
    points: list[tuple[float, float]] = [(x1, y1)]
    for i in range(1, steps):
        a = start_rad + theta * (i / steps)
        points.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    points.append((x2, y2))
    return points


def _tessellate_cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 16,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (
            mt**3 * p0[0]
            + 3 * mt**2 * t * p1[0]
            + 3 * mt * t**2 * p2[0]
            + t**3 * p3[0]
        )
        y = (
            mt**3 * p0[1]
            + 3 * mt**2 * t * p1[1]
            + 3 * mt * t**2 * p2[1]
            + t**3 * p3[1]
        )
        pts.append((x, y))
    return pts


def _rounded_rect_polygon(
    x: float,
    y: float,
    width: float,
    height: float,
    rot_deg: float = 0.0,
    corner_radius: float = 0.0,
) -> Polygon | None:
    """Build EasyEDA Pro `["R", x, y, w, h, rot, r]` polygon (Y-up; `(x, y)` is top-left)."""
    if width <= 0 or height <= 0:
        return None
    x0, x1 = x, x + width
    y0, y1 = y - height, y
    r = max(0.0, min(corner_radius, width * 0.5, height * 0.5))

    if r < 1e-4:
        poly = Polygon([(x0, y1), (x1, y1), (x1, y0), (x0, y0)])
    else:
        inner = Polygon(
            [(x0 + r, y0 + r), (x1 - r, y0 + r), (x1 - r, y1 - r), (x0 + r, y1 - r)]
        )
        poly = inner.buffer(r, quad_segs=12, join_style="round")

    if abs(rot_deg) > 1e-6:
        poly = affinity.rotate(poly, rot_deg, origin=(x0 + width * 0.5, y0 + height * 0.5))
    return poly if not poly.is_empty else None


def _ensure_valid_polygon(coords: list[tuple[float, float]]) -> BaseGeometry | None:
    if len(coords) < 3:
        return None
    if coords[0] != coords[-1]:
        coords = [*coords, coords[0]]
    if len(coords) < 4:
        return None
    poly = Polygon(coords)
    if poly.is_empty:
        return None
    if not poly.is_valid:
        fixed = make_valid(poly)
        if fixed.is_empty:
            return None
        return fixed
    return poly


def decode_single_path(
    tokens: list[Any],
    *,
    closed: bool = False,
    scale: float = 1.0,
) -> BaseGeometry | None:
    """Decode a single `TPcbSinglePolygon` token list into a Shapely `Polygon` or `LineString`."""
    if not isinstance(tokens, list) or len(tokens) < 2:
        return None

    head = tokens[0]
    if head == "R" and len(tokens) >= 5:
        if not all(_is_number(v) for v in tokens[1:5]):
            return None
        x = float(tokens[1]) * scale
        y = float(tokens[2]) * scale
        w = float(tokens[3]) * scale
        h = float(tokens[4]) * scale
        rot = float(tokens[5]) if len(tokens) > 5 and _is_number(tokens[5]) else 0.0
        radius = float(tokens[6]) * scale if len(tokens) > 6 and _is_number(tokens[6]) else 0.0
        poly = _rounded_rect_polygon(x, y, w, h, rot_deg=rot, corner_radius=radius)
        if poly is None:
            return None
        return poly if closed else LineString(poly.exterior.coords)

    if head == "CIRCLE" and len(tokens) >= 4:
        if not all(_is_number(v) for v in tokens[1:4]):
            return None
        cx = float(tokens[1]) * scale
        cy = float(tokens[2]) * scale
        r = float(tokens[3]) * scale
        if r <= 0:
            return None
        circle = Point(cx, cy).buffer(r, quad_segs=16)
        return circle if closed else LineString(circle.exterior.coords)

    if not (_is_number(tokens[0]) and _is_number(tokens[1])):
        return None

    pts: list[tuple[float, float]] = [(float(tokens[0]) * scale, float(tokens[1]) * scale)]
    idx = 2
    n = len(tokens)
    while idx < n:
        cmd = tokens[idx]
        if cmd == "L":
            idx += 1
            while idx + 1 < n and _is_number(tokens[idx]) and _is_number(tokens[idx + 1]):
                pts.append((float(tokens[idx]) * scale, float(tokens[idx + 1]) * scale))
                idx += 2
        elif cmd in {"ARC", "CARC"}:
            if idx + 3 < n and all(_is_number(tokens[idx + k]) for k in (1, 2, 3)):
                angle = float(tokens[idx + 1])
                ex = float(tokens[idx + 2]) * scale
                ey = float(tokens[idx + 3]) * scale
                sx, sy = pts[-1]
                arc_pts = tessellate_arc(
                    sx, sy, ex, ey, angle, arc_type="CENT" if cmd == "CARC" else "DOT"
                )
                if len(arc_pts) >= 2:
                    pts.extend(arc_pts[1:])
                else:
                    pts.append((ex, ey))
                idx += 4
            else:
                idx += 1
        elif cmd == "C":
            idx += 1
            while idx + 5 < n and all(_is_number(tokens[idx + k]) for k in range(6)):
                p0 = pts[-1]
                p1 = (float(tokens[idx]) * scale, float(tokens[idx + 1]) * scale)
                p2 = (float(tokens[idx + 2]) * scale, float(tokens[idx + 3]) * scale)
                p3 = (float(tokens[idx + 4]) * scale, float(tokens[idx + 5]) * scale)
                pts.extend(_tessellate_cubic_bezier(p0, p1, p2, p3))
                idx += 6
        elif _is_number(cmd) and idx + 1 < n and _is_number(tokens[idx + 1]):
            pts.append((float(cmd) * scale, float(tokens[idx + 1]) * scale))
            idx += 2
        else:
            idx += 1

    if len(pts) < 2:
        return None
    if closed:
        return _ensure_valid_polygon(pts)
    return LineString(pts)


def decode_complex_polygon(
    paths: Any,
    *,
    mode: str = "outer_holes",
    scale: float = 1.0,
) -> BaseGeometry | None:
    """Decode `TPcbComplexPolygon` (`list[single_path]`) or a bare single path into Shapely.

    Modes:
    - `outer_holes`: first subpath is outer copper/board boundary; subsequent subpaths are holes
      (subtracted robustly via `.difference()` so boundary-touching cutouts never corrupt topology).
    - `first_only`: EasyEDA Pro load semantics for `BOARD`/`POUR`/`REGION` where only subpath 0 is active.
    - `union`: all subpaths are independent polygons combined via `unary_union`.
    """
    if not isinstance(paths, list) or not paths:
        return None

    # Distinguish a single bare path (`["R", ...]` or `[x, y, "L", ...]`) from a nested list of subpaths.
    if not isinstance(paths[0], list):
        return decode_single_path(paths, closed=True, scale=scale)

    decoded: list[BaseGeometry] = []
    for sub in paths:
        geom = decode_single_path(sub, closed=True, scale=scale)
        if geom is not None and not geom.is_empty and geom.area > 0:
            decoded.append(geom)

    if not decoded:
        return None
    if mode == "first_only" or len(decoded) == 1:
        return decoded[0]
    if mode == "union":
        merged = unary_union(decoded)
        return merged if not merged.is_empty else None

    # `outer_holes`: fast-path direct Polygon(exterior, holes) (O(N) even with thousands of via
    # anti-pad holes on multi-layer motherboards); fall back to GEOS `.difference()` only if invalid.
    outer = decoded[0]
    hole_geoms = decoded[1:]
    if isinstance(outer, Polygon) and all(isinstance(h, Polygon) for h in hole_geoms):
        direct = Polygon(outer.exterior.coords, [h.exterior.coords for h in hole_geoms])
        if not direct.is_empty and direct.is_valid:
            return direct

    holes = unary_union(hole_geoms)
    result = outer.difference(holes)
    if result.is_empty:
        return outer
    return result if result.is_valid else make_valid(result)
