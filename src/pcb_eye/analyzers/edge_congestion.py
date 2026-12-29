"""P1: Board-edge / V-Cut fragile component clearance and routing congestion analyzer."""

from __future__ import annotations

import math
import re
from collections import Counter

from shapely.geometry import box

from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.geometry.spatial_ir import BoardModel
from pcb_eye.parser.layers import layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm, mm_to_mil

_FRAGILE_MLCC_RE = re.compile(r"^C\d+$", re.IGNORECASE)
_INTENTIONAL_EDGE_PART_RE = re.compile(
    r"^(?:J|P|CN|CON|USB|SW|BTN|KEY|ANT|TP|H|MH|FID)\d*",
    re.IGNORECASE,
)


def analyze_board_edge_and_congestion(
    model: BoardModel,
    *,
    edge_clearance_mm: float = 1.0,
    cell_mm: float = 2.5,
    top_hotspots: int = 5,
) -> AnalyzerResult:
    """Detect fragile components too close to board/V-Cut edges and locate routing congestion hotspots."""
    findings: list[Finding] = []
    edge_findings: list[tuple[int, float, Finding]] = []
    sev_rank = {"error": 0, "warning": 1, "info": 2}

    # 1. Board-edge clearance check
    outline = model.board_outline
    if outline is not None and not outline.is_empty:
        outline_boundary = outline.boundary
        threshold_mil = mm_to_mil(max(edge_clearance_mm, 0.1))

        for comp in model.components:
            if comp.bbox is None or comp.bbox.is_empty:
                continue
            # Distance from component bbox to the cut outline boundary
            dist_mil = comp.bbox.distance(outline_boundary)
            outside = not outline.contains(comp.bbox)
            if not outside and dist_mil >= threshold_mil:
                continue

            dist_mm = 0.0 if outside else round(mil_to_mm(dist_mil), 3)
            is_connector = bool(_INTENTIONAL_EDGE_PART_RE.match(comp.refdes))
            is_mlcc = bool(_FRAGILE_MLCC_RE.match(comp.refdes))

            if is_connector:
                # Edge connectors, buttons, mounting holes intentionally sit at board edge
                continue

            if is_mlcc:
                sev = "error" if dist_mm < edge_clearance_mm * 0.6 else "warning"
                code = "FRAGILE_MLCC_NEAR_BOARD_EDGE"
                reason = "fragile MLCC capacitor risks cracking during V-Cut / depaneling"
            else:
                sev = "warning" if dist_mm < edge_clearance_mm * 0.5 else "info"
                code = "COMPONENT_NEAR_BOARD_EDGE"
                reason = "component sits within V-Cut / milling keepout zone"

            c = comp.bbox.centroid
            f = Finding(
                finding_id="",
                category="edge_congestion",
                severity=sev,
                code=code,
                layer=layer_name(comp.layer_id),
                summary=(
                    f"{comp.refdes or comp.record_id[:8]} is {dist_mm:.2f} mm from board edge "
                    f"(< {edge_clearance_mm:.1f} mm limit): {reason}."
                ),
                location_mm={"x": round(mil_to_mm(c.x), 3), "y": round(mil_to_mm(c.y), 3)},
                roi_mm=make_roi_mm_from_bounds_mil(comp.bbox.bounds, pad_mm=4.0, min_span_mm=10.0),
                entities={
                    "component_id": comp.record_id,
                    "refdes": comp.refdes,
                    "device_name": comp.device_name,
                    "is_fragile_mlcc": is_mlcc,
                },
                metrics={
                    "distance_to_edge_mm": dist_mm,
                    "edge_clearance_limit_mm": edge_clearance_mm,
                    "overhangs_outline": outside,
                },
            )
            edge_findings.append((sev_rank[sev], dist_mm, f))

    edge_findings.sort(key=lambda item: (item[0], item[1], item[2].summary))
    for idx, (_, _, f) in enumerate(edge_findings, start=1):
        f.finding_id = f"EDGE-{idx:03d}"
        findings.append(f)

    # 2. Grid-based routing & via congestion hotspot detection (world-aligned grid origin)
    raw_bx0, raw_by0, bx1, by1 = model.bounds_mil
    cell_mil = mm_to_mil(max(cell_mm, 0.5))
    bx0 = math.floor(raw_bx0 / cell_mil) * cell_mil
    by0 = math.floor(raw_by0 / cell_mil) * cell_mil
    cols = max(1, math.ceil((bx1 - bx0) / cell_mil))
    rows = max(1, math.ceil((by1 - by0) / cell_mil))
    scores: list[list[float]] = [[0.0 for _ in range(cols)] for _ in range(rows)]
    track_counts: list[list[int]] = [[0 for _ in range(cols)] for _ in range(rows)]
    via_counts: list[list[int]] = [[0 for _ in range(cols)] for _ in range(rows)]

    for trk in model.tracks:
        minx, miny, maxx, maxy = trk.geom.bounds
        c0 = max(0, int((minx - bx0) // cell_mil))
        c1 = min(cols - 1, int((maxx - bx0) // cell_mil))
        r0 = max(0, int((miny - by0) // cell_mil))
        r1 = min(rows - 1, int((maxy - by0) // cell_mil))
        span = max((c1 - c0 + 1) * (r1 - r0 + 1), 1)
        weight = max(trk.centerline.length * MIL_TO_MM / span, 0.2)
        for rr in range(r0, r1 + 1):
            for cc in range(c0, c1 + 1):
                scores[rr][cc] += weight
                track_counts[rr][cc] += 1

    for via in model.vias:
        cc = int((via.center_mil[0] - bx0) // cell_mil)
        rr = int((via.center_mil[1] - by0) // cell_mil)
        if 0 <= rr < rows and 0 <= cc < cols:
            scores[rr][cc] += 1.5
            via_counts[rr][cc] += 1

    for pad in model.pads:
        cc = int((pad.center_mil[0] - bx0) // cell_mil)
        rr = int((pad.center_mil[1] - by0) // cell_mil)
        if 0 <= rr < rows and 0 <= cc < cols:
            scores[rr][cc] += 0.6

    ranked: list[tuple[float, int, int]] = [
        (scores[r][c], r, c) for r in range(rows) for c in range(cols) if scores[r][c] > 0
    ]
    ranked.sort(key=lambda item: item[0], reverse=True)
    max_score = ranked[0][0] if ranked else 0.0

    hotspots: list[dict[str, object]] = []
    chosen: list[tuple[float, int, int]] = []
    for val, r, c in ranked:
        if len(chosen) >= top_hotspots:
            break
        if any(abs(r - pr) <= 1 and abs(c - pc) <= 1 for _, pr, pc in chosen):
            continue
        chosen.append((val, r, c))

    for idx, (val, r, c) in enumerate(chosen, start=1):
        wx0 = bx0 + c * cell_mil
        wy0 = by0 + r * cell_mil
        wx1 = min(wx0 + cell_mil, bx1)
        wy1 = min(wy0 + cell_mil, by1)
        cell_box = box(wx0, wy0, wx1, wy1)
        nearby_comps = sorted(
            {comp.refdes for comp in model.components_index.query_geom(cell_box.buffer(40.0)) if comp.refdes}
        )[:8]
        cx_mm = round(mil_to_mm((wx0 + wx1) * 0.5), 3)
        cy_mm = round(mil_to_mm((wy0 + wy1) * 0.5), 3)
        ratio = round(val / max(max_score, 1e-6), 3)
        sev = "warning" if val >= 15.0 else "info"

        hotspots.append(
            {
                "hotspot_id": f"CONG-{idx:03d}",
                "center_mm": {"x": cx_mm, "y": cy_mm},
                "cell_bounds_mm": [
                    round(mil_to_mm(wx0), 3),
                    round(mil_to_mm(wy0), 3),
                    round(mil_to_mm(wx1), 3),
                    round(mil_to_mm(wy1), 3),
                ],
                "density_score": round(val, 2),
                "normalized_score": ratio,
                "track_segments": track_counts[r][c],
                "vias": via_counts[r][c],
                "nearby_components": nearby_comps,
            }
        )
        findings.append(
            Finding(
                finding_id=f"CONG-{idx:03d}",
                category="edge_congestion",
                severity=sev,
                code="ROUTING_CONGESTION_HOTSPOT",
                layer="Multi",
                summary=(
                    f"Routing congestion hotspot #{idx} at ({cx_mm:.1f}, {cy_mm:.1f}) mm: "
                    f"score={val:.1f} ({track_counts[r][c]} tracks, {via_counts[r][c]} vias, "
                    f"near {', '.join(nearby_comps[:4]) or 'dense routing'})."
                ),
                location_mm={"x": cx_mm, "y": cy_mm},
                roi_mm=make_roi_mm_from_bounds_mil((wx0, wy0, wx1, wy1), pad_mm=4.5, min_span_mm=10.0),
                entities={"nearby_components": nearby_comps},
                metrics={
                    "density_score": round(val, 2),
                    "normalized_score": ratio,
                    "track_segments": track_counts[r][c],
                    "vias": via_counts[r][c],
                },
            )
        )

    by_code = dict(Counter(f.code for f in findings))
    summary = {
        "edge_clearance_mm": edge_clearance_mm,
        "edge_violation_count": len(edge_findings),
        "grid_cell_mm": cell_mm,
        "grid_shape": [rows, cols],
        "max_density_score": round(max_score, 2),
        "hotspot_count": len(hotspots),
        "by_code": by_code,
    }
    return AnalyzerResult(
        analyzer="analyze_board_edge_and_congestion",
        board_path=model.source_path,
        summary=summary,
        findings=findings,
        extra={"hotspots": hotspots},
    )
