"""P1: Spatial context neighborhood queries (`STRtree`) and Maximal Empty Rectangle free-space finder."""

from __future__ import annotations

import math
from typing import Any

from shapely.geometry import Point, box
from shapely.ops import unary_union
from shapely.prepared import prep

from pcb_eye.geometry.spatial_ir import BoardModel
from pcb_eye.parser.layers import LayerId, layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm, mm_to_mil


def query_spatial_context(
    model: BoardModel,
    *,
    center_x_mm: float,
    center_y_mm: float,
    radius_mm: float = 5.0,
    layer: str = "both",
) -> dict[str, Any]:
    """Query nearby components, pads, tracks, vias, and silkscreen labels around `(center_x_mm, center_y_mm)`."""
    cx_mil = mm_to_mil(center_x_mm)
    cy_mil = mm_to_mil(center_y_mm)
    r_mil = mm_to_mil(max(radius_mm, 0.2))
    probe = Point(cx_mil, cy_mil).buffer(r_mil, quad_segs=16)

    norm_layer = layer.strip().lower()
    if norm_layer == "top":
        target_copper = {LayerId.TOP, LayerId.MULTI}
        target_silk = {LayerId.TOP_SILK}
        target_comp_layers = {LayerId.TOP}
    elif norm_layer == "bottom":
        target_copper = {LayerId.BOTTOM, LayerId.MULTI}
        target_silk = {LayerId.BOTTOM_SILK}
        target_comp_layers = {LayerId.BOTTOM}
    elif norm_layer == "both":
        target_copper = set(model.copper_layers) | {LayerId.MULTI}
        target_silk = {LayerId.TOP_SILK, LayerId.BOTTOM_SILK}
        target_comp_layers = {LayerId.TOP, LayerId.BOTTOM}
    else:
        raise ValueError(f"Invalid layer '{layer}'. Expected 'top', 'bottom', or 'both'.")

    center_pt = Point(cx_mil, cy_mil)

    nearby_comps = []
    for comp in model.components_index.query_geom(probe):
        if comp.layer_id not in target_comp_layers or comp.bbox is None:
            continue
        dist_mm = round(mil_to_mm(comp.bbox.distance(center_pt)), 3)
        b = comp.bbox.bounds
        nearby_comps.append(
            {
                "refdes": comp.refdes,
                "device_name": comp.device_name,
                "layer": layer_name(comp.layer_id),
                "center_mm": {"x": round(mil_to_mm(comp.x_mil), 3), "y": round(mil_to_mm(comp.y_mil), 3)},
                "bbox_mm": [
                    round(mil_to_mm(b[0]), 3),
                    round(mil_to_mm(b[1]), 3),
                    round(mil_to_mm(b[2]), 3),
                    round(mil_to_mm(b[3]), 3),
                ],
                "distance_mm": dist_mm,
            }
        )
    nearby_comps.sort(key=lambda item: item["distance_mm"])

    nets_seen: dict[str, dict[str, Any]] = {}
    for lid in target_copper:
        t_idx = model.tracks_by_layer.get(lid)
        if t_idx is not None:
            for trk in t_idx.query_geom(probe):
                if not trk.net_name:
                    continue
                entry = nets_seen.setdefault(
                    trk.net_name, {"net_name": trk.net_name, "layers": set(), "track_count": 0, "pad_count": 0}
                )
                entry["layers"].add(layer_name(lid))
                entry["track_count"] += 1
        p_idx = model.pads_by_layer.get(lid)
        if p_idx is not None:
            for pad in p_idx.query_geom(probe):
                if not pad.net_name:
                    continue
                entry = nets_seen.setdefault(
                    pad.net_name, {"net_name": pad.net_name, "layers": set(), "track_count": 0, "pad_count": 0}
                )
                entry["layers"].add(layer_name(lid))
                entry["pad_count"] += 1

    nearby_nets = [
        {**v, "layers": sorted(v["layers"])}
        for v in sorted(nets_seen.values(), key=lambda x: -(x["track_count"] + x["pad_count"]))
    ]

    nearby_vias = [
        {
            "via_id": v.record_id,
            "net_name": v.net_name,
            "center_mm": {"x": round(mil_to_mm(v.center_mil[0]), 3), "y": round(mil_to_mm(v.center_mil[1]), 3)},
            "hole_mm": round(mil_to_mm(v.hole_diameter_mil), 3),
        }
        for v in model.vias_index.query_geom(probe)
    ]

    nearby_silks = [
        {
            "record_id": st.record_id,
            "text": st.text,
            "layer": layer_name(st.layer_id),
            "center_mm": {
                "x": round(mil_to_mm(st.geom.centroid.x), 3),
                "y": round(mil_to_mm(st.geom.centroid.y), 3),
            },
        }
        for st in model.silk_texts_index.query_geom(probe)
        if st.layer_id in target_silk
    ]

    # Estimate occupied area ratio inside probe from components + pads
    occ_geoms = [
        c.bbox for c in model.components_index.query_geom(probe) if c.layer_id in target_comp_layers and c.bbox is not None
    ]
    probe_clipped = probe.intersection(model.board_outline) if model.board_outline is not None else probe
    probe_area = max(probe_clipped.area, 1.0)
    occ_area = unary_union(occ_geoms).intersection(probe_clipped).area if occ_geoms else 0.0
    free_ratio = round(max(0.0, 1.0 - occ_area / probe_area), 3)

    return {
        "query": {
            "center_mm": {"x": round(center_x_mm, 3), "y": round(center_y_mm, 3)},
            "radius_mm": radius_mm,
            "layer": norm_layer,
        },
        "free_area_ratio": free_ratio,
        "component_count": len(nearby_comps),
        "net_count": len(nearby_nets),
        "via_count": len(nearby_vias),
        "silkscreen_count": len(nearby_silks),
        "components": nearby_comps[:30],
        "nets": nearby_nets[:30],
        "vias": nearby_vias[:30],
        "silkscreen_texts": nearby_silks[:30],
    }


def _maximal_empty_rectangles(free_grid: list[list[bool]]) -> list[tuple[int, int, int, int]]:
    """Find maximal axis-aligned empty rectangles `(r0, c0, r1_excl, c1_excl)` via histogram sweep."""
    rows = len(free_grid)
    cols = len(free_grid[0]) if rows else 0
    heights = [0] * cols
    candidates: list[tuple[int, int, int, int]] = []

    for r in range(rows):
        for c in range(cols):
            heights[c] = heights[c] + 1 if free_grid[r][c] else 0

        stack: list[tuple[int, int]] = []  # (start_col, height)
        for c in range(cols + 1):
            cur_h = heights[c] if c < cols else 0
            start_c = c
            while stack and stack[-1][1] > cur_h:
                prev_c, prev_h = stack.pop()
                if prev_h > 0:
                    candidates.append((r - prev_h + 1, prev_c, r + 1, c))
                start_c = prev_c
            if not stack or stack[-1][1] < cur_h:
                stack.append((start_c, cur_h))

    return candidates


def find_free_space(
    model: BoardModel,
    *,
    width_mm: float,
    height_mm: float,
    layer: str = "top",
    search_center_mm: tuple[float, float] | None = None,
    search_radius_mm: float | None = None,
    clearance_mm: float = 0.4,
    grid_step_mm: float = 0.5,
    max_results: int = 5,
) -> dict[str, Any]:
    """Find collision-free placement boxes capable of fitting `(width_mm, height_mm)` via Maximal Empty Rectangles."""
    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("Target width_mm and height_mm must be positive.")

    norm_layer = layer.strip().lower()
    if norm_layer not in {"top", "bottom"}:
        raise ValueError("layer must be 'top' or 'bottom'.")
    target_lid = LayerId.TOP if norm_layer == "top" else LayerId.BOTTOM

    bx0, by0, bx1, by1 = model.bounds_mil
    if search_center_mm is not None and search_radius_mm is not None:
        r_mil = mm_to_mil(search_radius_mm)
        sx, sy = mm_to_mil(search_center_mm[0]), mm_to_mil(search_center_mm[1])
        bx0 = max(bx0, sx - r_mil)
        by0 = max(by0, sy - r_mil)
        bx1 = min(bx1, sx + r_mil)
        by1 = min(by1, sy + r_mil)
        if bx1 <= bx0 or by1 <= by0:
            return {
                "layer": norm_layer,
                "requested_size_mm": {"width": width_mm, "height": height_mm},
                "clearance_mm": clearance_mm,
                "grid_step_mm": round(grid_step_mm, 3),
                "found_count": 0,
                "candidates": [],
            }

    # Adapt grid resolution so large boards stay fast (<= 220x220 cells)
    span_x_mm = max(mil_to_mm(bx1 - bx0), 1.0)
    span_y_mm = max(mil_to_mm(by1 - by0), 1.0)
    step_mm = max(grid_step_mm, span_x_mm / 200.0, span_y_mm / 200.0)
    step_mil = mm_to_mil(step_mm)

    cols = max(1, int((bx1 - bx0) // step_mil))
    rows = max(1, int((by1 - by0) // step_mil))

    safe_board = None
    if model.board_outline is not None and not model.board_outline.is_empty:
        shrunk = model.board_outline.buffer(-mm_to_mil(clearance_mm))
        safe_board = shrunk if not shrunk.is_empty else model.board_outline

    # Collect obstacle geometries on the target side
    clear_mil = mm_to_mil(clearance_mm)
    obstacles = []
    for comp in model.components:
        if comp.layer_id == target_lid and comp.bbox is not None and not comp.bbox.is_empty:
            obstacles.append(comp.bbox.buffer(clear_mil))
    for pad in model.pads:
        if pad.layer_id in (target_lid, LayerId.MULTI):
            obstacles.append(pad.geom.buffer(clear_mil))
    for reg in model.regions:
        if reg.layer_id in (target_lid, LayerId.MULTI) and "COMPONENT" in reg.prohibit_types:
            obstacles.append(reg.geom)

    obs_union = unary_union(obstacles) if obstacles else None
    safe_board_prep = prep(safe_board) if safe_board is not None else None
    obs_prep = prep(obs_union) if obs_union is not None else None

    free_grid: list[list[bool]] = [[False for _ in range(cols)] for _ in range(rows)]
    for r in range(rows):
        y0_cell = by0 + r * step_mil
        y1_cell = y0_cell + step_mil
        for c in range(cols):
            x0_cell = bx0 + c * step_mil
            cell = box(x0_cell, y0_cell, x0_cell + step_mil, y1_cell)
            if safe_board_prep is not None and not safe_board_prep.contains(cell):
                continue
            if obs_prep is not None and obs_prep.intersects(cell):
                continue
            free_grid[r][c] = True

    mer_rects = _maximal_empty_rectangles(free_grid)

    # Filter MERs that can hold (width_mm, height_mm) in either 0° or 90° orientation
    valid_spots: list[tuple[float, dict[str, Any], Any]] = []
    for r0, c0, r1, c1 in mer_rects:
        avail_w_mm = (c1 - c0) * step_mm
        avail_h_mm = (r1 - r0) * step_mm
        fits_0 = avail_w_mm >= width_mm and avail_h_mm >= height_mm
        fits_90 = avail_w_mm >= height_mm and avail_h_mm >= width_mm
        if not (fits_0 or fits_90):
            continue

        wx0 = bx0 + c0 * step_mil
        wy0 = by0 + r0 * step_mil
        wx1 = bx0 + c1 * step_mil
        wy1 = by0 + r1 * step_mil
        rect_geom = box(wx0, wy0, wx1, wy1)
        cx_mm = mil_to_mm((wx0 + wx1) * 0.5)
        cy_mm = mil_to_mm((wy0 + wy1) * 0.5)
        area_mm2 = avail_w_mm * avail_h_mm

        if search_center_mm is not None:
            dist_mm = math.hypot(cx_mm - search_center_mm[0], cy_mm - search_center_mm[1])
            sort_key = dist_mm
        else:
            dist_mm = None
            sort_key = -area_mm2

        valid_spots.append(
            (
                sort_key,
                {
                    "center_mm": {"x": round(cx_mm, 3), "y": round(cy_mm, 3)},
                    "free_box_mm": [
                        round(mil_to_mm(wx0), 3),
                        round(mil_to_mm(wy0), 3),
                        round(mil_to_mm(wx1), 3),
                        round(mil_to_mm(wy1), 3),
                    ],
                    "available_size_mm": {"width": round(avail_w_mm, 2), "height": round(avail_h_mm, 2)},
                    "area_mm2": round(area_mm2, 2),
                    "recommended_rotation_deg": 0 if fits_0 else 90,
                    "distance_to_search_center_mm": round(dist_mm, 3) if dist_mm is not None else None,
                },
                rect_geom,
            )
        )

    valid_spots.sort(key=lambda item: item[0])

    # Deduplicate heavily overlapping MER candidates
    chosen_spots: list[dict[str, Any]] = []
    chosen_geoms: list[Any] = []
    for _, spot, rgeom in valid_spots:
        if len(chosen_spots) >= max_results:
            break
        if any(
            rgeom.intersection(prev).area / max(min(rgeom.area, prev.area), 1e-6) > 0.35
            for prev in chosen_geoms
        ):
            continue
        chosen_spots.append(spot)
        chosen_geoms.append(rgeom)

    _ = MIL_TO_MM
    return {
        "layer": norm_layer,
        "requested_size_mm": {"width": width_mm, "height": height_mm},
        "clearance_mm": clearance_mm,
        "grid_step_mm": round(step_mm, 3),
        "found_count": len(chosen_spots),
        "candidates": chosen_spots,
    }
