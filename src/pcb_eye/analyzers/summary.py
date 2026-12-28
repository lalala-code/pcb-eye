"""P0-1: Board-level spatial summary and JLCPCB manufacturing boundary check."""

from __future__ import annotations

from collections import Counter
from typing import Any

from shapely.ops import unary_union

from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.geometry.spatial_ir import BoardModel
from pcb_eye.parser.layers import LayerId, layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm


def ordered_copper_stackup(copper_layers: list[int]) -> list[int]:
    """Return copper layers in physical top-to-bottom stackup order: Top, Inner1..N, Bottom."""
    inners = sorted(lid for lid in copper_layers if 15 <= lid <= 46)
    ordered: list[int] = []
    if LayerId.TOP in copper_layers:
        ordered.append(LayerId.TOP)
    ordered.extend(inners)
    if LayerId.BOTTOM in copper_layers:
        ordered.append(LayerId.BOTTOM)
    return ordered


def inspect_board_summary(model: BoardModel) -> AnalyzerResult:
    """Compute low-token global board summary, copper coverage, and JLCPCB DFM cost risks."""
    stackup = ordered_copper_stackup(model.copper_layers)
    layer_count = len(stackup)
    w_mm = round(model.width_mm, 3)
    h_mm = round(model.height_mm, 3)
    area_cm2 = model.area_cm2
    board_area_mil2 = (
        model.board_outline.area
        if model.board_outline is not None and not model.board_outline.is_empty
        else max((model.bounds_mil[2] - model.bounds_mil[0]) * (model.bounds_mil[3] - model.bounds_mil[1]), 1.0)
    )

    # Per-layer copper pour coverage
    pour_coverage: dict[str, float] = {}
    for lid in stackup:
        layer_pours = [
            p.copper_geom
            for p in model.pours
            if p.layer_id == lid and p.copper_geom is not None and not p.copper_geom.is_empty
        ]
        if layer_pours:
            merged = unary_union(layer_pours)
            ratio = min(merged.area / max(board_area_mil2, 1.0), 1.0)
        else:
            ratio = 0.0
        pour_coverage[layer_name(lid)] = round(ratio * 100.0, 2)

    # Track & via manufacturing stats
    track_widths_mil = [t.width_mil for t in model.tracks if t.width_mil > 0]
    min_track_mil = round(min(track_widths_mil), 3) if track_widths_mil else None
    total_track_mm = round(sum(t.centerline.length * MIL_TO_MM for t in model.tracks), 2)

    via_holes_mil = [v.hole_diameter_mil for v in model.vias if v.hole_diameter_mil > 0]
    via_dias_mil = [v.via_diameter_mil for v in model.vias if v.via_diameter_mil > 0]
    min_via_hole_mm = round(mil_to_mm(min(via_holes_mil)), 3) if via_holes_mil else None
    min_via_dia_mm = round(mil_to_mm(min(via_dias_mil)), 3) if via_dias_mil else None
    via_types = dict(Counter(v.via_type for v in model.vias))

    named_nets = sorted(
        {p.net_name for p in model.pads if p.net_name}
        | {t.net_name for t in model.tracks if t.net_name}
        | {v.net_name for v in model.vias if v.net_name}
    )

    comp_top = sum(1 for c in model.components if c.layer_id == LayerId.TOP)
    comp_bottom = sum(1 for c in model.components if c.layer_id == LayerId.BOTTOM)
    comp_density = round(len(model.components) / max(area_cm2, 0.01), 2)
    via_density = round(len(model.vias) / max(area_cm2, 0.01), 2)

    findings: list[Finding] = []
    board_cx = round(mil_to_mm((model.bounds_mil[0] + model.bounds_mil[2]) * 0.5), 3)
    board_cy = round(mil_to_mm((model.bounds_mil[1] + model.bounds_mil[3]) * 0.5), 3)
    board_roi = make_roi_mm_from_bounds_mil(model.bounds_mil, pad_mm=2.0)

    def add_finding(
        severity: str,
        code: str,
        layer: str,
        summary_text: str,
        location_mm: dict[str, float],
        roi_mm: list[float],
        entities: dict[str, Any],
        metrics: dict[str, Any],
    ) -> None:
        fid = f"SUM-{len(findings) + 1:03d}"
        findings.append(
            Finding(
                finding_id=fid,
                category="board_summary",
                severity=severity,
                code=code,
                layer=layer,
                summary=summary_text,
                location_mm=location_mm,
                roi_mm=roi_mm,
                entities=entities,
                metrics=metrics,
            )
        )

    # 1. JLCPCB 100x100 mm free/promo prototyping boundary
    if w_mm > 100.0 or h_mm > 100.0:
        add_finding(
            "warning",
            "JLC_EXCEEDS_10X10CM",
            "Outline",
            f"Board size {w_mm:.2f} x {h_mm:.2f} mm exceeds JLCPCB 100 x 100 mm promo boundary.",
            {"x": board_cx, "y": board_cy},
            board_roi,
            {"title": model.title},
            {"width_mm": w_mm, "height_mm": h_mm, "limit_mm": 100.0},
        )
    elif w_mm >= 98.0 or h_mm >= 98.0:
        add_finding(
            "info",
            "JLC_NEAR_10X10CM",
            "Outline",
            f"Board size {w_mm:.2f} x {h_mm:.2f} mm is within 2 mm of the 100 x 100 mm boundary.",
            {"x": board_cx, "y": board_cy},
            board_roi,
            {"title": model.title},
            {"width_mm": w_mm, "height_mm": h_mm, "limit_mm": 100.0},
        )

    # 2. JLCPCB via hole cost / capability thresholds
    jlc_free_via_hole_mm = 0.30 if layer_count <= 2 else 0.20
    if min_via_hole_mm is not None and min_via_hole_mm < jlc_free_via_hole_mm - 0.005:
        small_vias = [v for v in model.vias if mil_to_mm(v.hole_diameter_mil) < jlc_free_via_hole_mm - 0.005]
        v0 = small_vias[0]
        add_finding(
            "warning",
            "JLC_SMALL_VIA_COST_RISK",
            "Multi",
            (
                f"{len(small_vias)} via(s) have hole diameter down to {min_via_hole_mm:.3f} mm "
                f"(below {jlc_free_via_hole_mm:.2f} mm standard {layer_count}L JLCPCB threshold)."
            ),
            {"x": round(mil_to_mm(v0.center_mil[0]), 3), "y": round(mil_to_mm(v0.center_mil[1]), 3)},
            make_roi_mm_from_bounds_mil(v0.geom.bounds, pad_mm=4.0),
            {"sample_via_id": v0.record_id, "sample_net": v0.net_name},
            {
                "small_via_count": len(small_vias),
                "min_via_hole_mm": min_via_hole_mm,
                "threshold_mm": jlc_free_via_hole_mm,
            },
        )

    if via_types.get("BLIND", 0) > 0:
        add_finding(
            "warning",
            "JLC_BLIND_BURIED_VIA",
            "Multi",
            f"Board contains {via_types['BLIND']} blind/buried via(s), which significantly raises fabrication cost.",
            {"x": board_cx, "y": board_cy},
            board_roi,
            {},
            {"blind_via_count": via_types["BLIND"]},
        )

    # 3. Minimum trace width check (5 mil on 2L, 3.5 mil on 4L+)
    min_trace_limit_mil = 5.0 if layer_count <= 2 else 3.5
    if min_track_mil is not None and min_track_mil < min_trace_limit_mil - 0.05:
        narrow = [t for t in model.tracks if t.width_mil < min_trace_limit_mil - 0.05]
        t0 = narrow[0]
        c0 = t0.centerline.centroid
        add_finding(
            "warning",
            "JLC_NARROW_TRACE",
            layer_name(t0.layer_id),
            (
                f"{len(narrow)} trace segment(s) are narrower than {min_trace_limit_mil} mil "
                f"(min={min_track_mil:.2f} mil / {mil_to_mm(min_track_mil):.3f} mm)."
            ),
            {"x": round(mil_to_mm(c0.x), 3), "y": round(mil_to_mm(c0.y), 3)},
            make_roi_mm_from_bounds_mil(t0.geom.bounds, pad_mm=4.0),
            {"sample_track_id": t0.record_id, "sample_net": t0.net_name},
            {
                "narrow_track_count": len(narrow),
                "min_track_mil": min_track_mil,
                "threshold_mil": min_trace_limit_mil,
            },
        )

    # 4. Unpoured named copper pours
    unpoured = [p for p in model.pours if p.net_name and p.copper_geom is None]
    if unpoured:
        p0 = unpoured[0]
        b0 = p0.outline_geom.bounds if p0.outline_geom is not None else model.bounds_mil
        add_finding(
            "info",
            "UNPOURED_COPPER_REGION",
            layer_name(p0.layer_id),
            f"{len(unpoured)} named POUR region(s) have no cached POURED copper fill.",
            {
                "x": round(mil_to_mm((b0[0] + b0[2]) * 0.5), 3),
                "y": round(mil_to_mm((b0[1] + b0[3]) * 0.5), 3),
            },
            make_roi_mm_from_bounds_mil(b0, pad_mm=3.0),
            {"pour_ids": [p.record_id for p in unpoured]},
            {"unpoured_count": len(unpoured)},
        )

    summary_data: dict[str, Any] = {
        "title": model.title,
        "dimensions_mm": {"width": w_mm, "height": h_mm, "area_cm2": area_cm2},
        "within_jlc_10x10cm": w_mm <= 100.0 and h_mm <= 100.0,
        "copper_layer_count": layer_count,
        "stackup": [f"{lid}:{layer_name(lid)}" for lid in stackup],
        "pour_coverage_pct": pour_coverage,
        "counts": {
            "components_total": len(model.components),
            "components_top": comp_top,
            "components_bottom": comp_bottom,
            "pads": len(model.pads),
            "tracks": len(model.tracks),
            "vias": len(model.vias),
            "via_types": via_types,
            "named_nets": len(named_nets),
            "pours_total": len(model.pours),
            "pours_filled": sum(1 for p in model.pours if p.copper_geom is not None),
            "silk_texts": len(model.silk_texts),
        },
        "density": {
            "components_per_cm2": comp_density,
            "vias_per_cm2": via_density,
            "total_track_length_mm": total_track_mm,
        },
        "manufacturing": {
            "min_track_width_mil": min_track_mil,
            "min_track_width_mm": round(mil_to_mm(min_track_mil), 3) if min_track_mil else None,
            "min_via_hole_mm": min_via_hole_mm,
            "min_via_diameter_mm": min_via_dia_mm,
        },
        "geometry_build_ms": round(model.build_ms, 2),
    }

    return AnalyzerResult(
        analyzer="inspect_board_summary",
        board_path=model.source_path,
        summary=summary_data,
        findings=findings,
    )
