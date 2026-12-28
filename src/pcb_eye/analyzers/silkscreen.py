"""P0-2: Deterministic silkscreen collision audit (pad / via / text overlap / board edge)."""

from __future__ import annotations

from collections import Counter

from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.geometry.spatial_ir import BoardModel, SilkTextGeom
from pcb_eye.parser.layers import LayerId, layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm, mm_to_mil

_MIL2_TO_MM2 = MIL_TO_MM**2
_MIN_PAD_OVERLAP_MM2 = 0.005
_MIN_VIA_OVERLAP_MM2 = 0.005
_MIN_TEXT_OVERLAP_MM2 = 0.01
_MIN_TEXT_OVERLAP_RATIO = 0.05
_BOARD_EDGE_MARGIN_MM = 0.15


def _target_silk_layers(layer: str) -> set[int]:
    norm = layer.strip().lower()
    if norm == "top":
        return {LayerId.TOP_SILK}
    if norm == "bottom":
        return {LayerId.BOTTOM_SILK}
    if norm == "both":
        return {LayerId.TOP_SILK, LayerId.BOTTOM_SILK}
    raise ValueError(f"Invalid layer filter '{layer}'. Expected 'top', 'bottom', or 'both'.")


def _copper_layers_for_silk(silk_layer_id: int) -> tuple[int, int]:
    """Return `(same_side_copper_layer, multi_layer)` that can collide with a silkscreen layer."""
    if silk_layer_id == LayerId.BOTTOM_SILK:
        return (LayerId.BOTTOM, LayerId.MULTI)
    return (LayerId.TOP, LayerId.MULTI)


def audit_silkscreen(
    model: BoardModel,
    *,
    layer: str = "both",
    edge_margin_mm: float = _BOARD_EDGE_MARGIN_MM,
) -> AnalyzerResult:
    """Detect silkscreen collisions with solder mask pads, vias, other silkscreen text, and board edge."""
    target_layers = _target_silk_layers(layer)
    texts = [t for t in model.silk_texts if t.layer_id in target_layers]

    raw_findings: list[tuple[int, float, Finding]] = []
    # Severity rank for deterministic sorting (error first, then largest overlap)
    sev_rank = {"error": 0, "warning": 1, "info": 2}

    # Pre-shrink board outline slightly for safe silkscreen-to-edge clearance check
    safe_board = None
    if model.board_outline is not None and not model.board_outline.is_empty:
        margin_mil = mm_to_mil(max(edge_margin_mm, 0.0))
        shrunk = model.board_outline.buffer(-margin_mil) if margin_mil > 0 else model.board_outline
        safe_board = shrunk if not shrunk.is_empty else model.board_outline

    # 1. Pad solder mask opening collisions & Via hole collisions & Board edge violations
    for st in texts:
        sl_name = layer_name(st.layer_id)
        copper_lids = _copper_layers_for_silk(st.layer_id)

        # 1a. Pad collisions (same-side SMD pads + Multi THT pads)
        # Buffer query slightly so solder-mask expansion beyond copper edge is always caught.
        pad_probe = st.geom.buffer(8.0)
        overlapping_pads = []
        total_pad_overlap_mm2 = 0.0
        for clid in copper_lids:
            idx = model.pads_by_layer.get(clid)
            if idx is None:
                continue
            for pad in idx.query_geom(pad_probe, predicate="intersects"):
                inter = st.geom.intersection(pad.solder_mask_geom)
                area_mm2 = inter.area * _MIL2_TO_MM2
                if area_mm2 >= _MIN_PAD_OVERLAP_MM2:
                    total_pad_overlap_mm2 += area_mm2
                    overlapping_pads.append((area_mm2, pad))

        if overlapping_pads:
            overlapping_pads.sort(key=lambda item: item[0], reverse=True)
            worst_area, worst_pad = overlapping_pads[0]
            pad_label = (
                f"{worst_pad.refdes}.{worst_pad.pad_num}"
                if worst_pad.refdes
                else f"pad#{worst_pad.pad_num or worst_pad.record_id[:8]}"
            )
            c = st.geom.centroid
            finding = Finding(
                finding_id="",
                category="silkscreen",
                severity="error",
                code="SILK_OVER_PAD",
                layer=sl_name,
                summary=(
                    f"Silkscreen '{st.text}' overlaps {len(overlapping_pads)} solder mask pad(s) "
                    f"(worst: {pad_label}, total overlap {total_pad_overlap_mm2:.3f} mm^2)."
                ),
                location_mm={"x": round(mil_to_mm(c.x), 3), "y": round(mil_to_mm(c.y), 3)},
                roi_mm=make_roi_mm_from_bounds_mil(st.geom.bounds, pad_mm=3.5, min_span_mm=8.0),
                entities={
                    "text_record_id": st.record_id,
                    "source_type": st.source_type,
                    "text": st.text,
                    "refdes": st.refdes,
                    "parent_id": st.parent_id,
                    "overlapping_pads": [
                        {
                            "pad_id": p.record_id,
                            "refdes": p.refdes,
                            "pad_num": p.pad_num,
                            "net_name": p.net_name,
                            "overlap_mm2": round(a, 4),
                        }
                        for a, p in overlapping_pads[:8]
                    ],
                },
                metrics={
                    "overlap_area_mm2": round(total_pad_overlap_mm2, 4),
                    "worst_pad_overlap_mm2": round(worst_area, 4),
                    "overlapping_pad_count": len(overlapping_pads),
                    "text_area_mm2": round(st.geom.area * _MIL2_TO_MM2, 4),
                },
            )
            raw_findings.append((sev_rank["error"], -total_pad_overlap_mm2, finding))

        # 1b. Via drill hole collisions (ink clipped by drill holes)
        hit_vias = []
        total_via_overlap_mm2 = 0.0
        for via in model.vias_index.query_geom(st.geom, predicate="intersects"):
            inter = st.geom.intersection(via.hole_geom)
            area_mm2 = inter.area * _MIL2_TO_MM2
            if area_mm2 >= _MIN_VIA_OVERLAP_MM2:
                total_via_overlap_mm2 += area_mm2
                hit_vias.append((area_mm2, via))

        if hit_vias:
            c = st.geom.centroid
            finding = Finding(
                finding_id="",
                category="silkscreen",
                severity="warning",
                code="SILK_OVER_VIA",
                layer=sl_name,
                summary=(
                    f"Silkscreen '{st.text}' crosses {len(hit_vias)} via hole(s) "
                    f"(overlap {total_via_overlap_mm2:.3f} mm^2)."
                ),
                location_mm={"x": round(mil_to_mm(c.x), 3), "y": round(mil_to_mm(c.y), 3)},
                roi_mm=make_roi_mm_from_bounds_mil(st.geom.bounds, pad_mm=3.5, min_span_mm=8.0),
                entities={
                    "text_record_id": st.record_id,
                    "source_type": st.source_type,
                    "text": st.text,
                    "refdes": st.refdes,
                    "via_ids": [v.record_id for _, v in hit_vias[:8]],
                },
                metrics={
                    "overlap_area_mm2": round(total_via_overlap_mm2, 4),
                    "via_count": len(hit_vias),
                },
            )
            raw_findings.append((sev_rank["warning"], -total_via_overlap_mm2, finding))

        # 1c. Board outline / cut-edge violation
        if safe_board is not None and not safe_board.contains(st.geom):
            outside = st.geom.difference(safe_board)
            out_area_mm2 = outside.area * _MIL2_TO_MM2
            if out_area_mm2 >= _MIN_PAD_OVERLAP_MM2:
                extends_outside_board = (
                    model.board_outline is not None
                    and not model.board_outline.contains(st.geom)
                    and st.geom.difference(model.board_outline).area * _MIL2_TO_MM2 >= _MIN_PAD_OVERLAP_MM2
                )
                sev = "error" if extends_outside_board else "warning"
                c = st.geom.centroid
                finding = Finding(
                    finding_id="",
                    category="silkscreen",
                    severity=sev,
                    code="SILK_OVER_BOARD_EDGE",
                    layer=sl_name,
                    summary=(
                        f"Silkscreen '{st.text}' {'extends past' if extends_outside_board else 'is within ' + f'{edge_margin_mm}mm of'} "
                        f"board outline ({out_area_mm2:.3f} mm^2 clipped)."
                    ),
                    location_mm={"x": round(mil_to_mm(c.x), 3), "y": round(mil_to_mm(c.y), 3)},
                    roi_mm=make_roi_mm_from_bounds_mil(st.geom.bounds, pad_mm=4.0, min_span_mm=10.0),
                    entities={
                        "text_record_id": st.record_id,
                        "source_type": st.source_type,
                        "text": st.text,
                        "refdes": st.refdes,
                    },
                    metrics={
                        "clipped_area_mm2": round(out_area_mm2, 4),
                        "extends_outside_outline": extends_outside_board,
                        "edge_margin_mm": edge_margin_mm,
                    },
                )
                raw_findings.append((sev_rank[sev], -out_area_mm2, finding))

    # 2. Text-to-text overlap on the same silkscreen layer
    seen_pairs: set[tuple[str, str]] = set()
    by_id: dict[str, SilkTextGeom] = {t.record_id: t for t in texts}
    for st in texts:
        for other in model.silk_texts_index.query_geom(st.geom, predicate="intersects"):
            if other.record_id == st.record_id or other.layer_id != st.layer_id:
                continue
            if other.record_id not in by_id:
                continue
            pair = (min(st.record_id, other.record_id), max(st.record_id, other.record_id))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            inter = st.geom.intersection(other.geom)
            area_mm2 = inter.area * _MIL2_TO_MM2
            min_box_mm2 = min(st.geom.area, other.geom.area) * _MIL2_TO_MM2
            ratio = area_mm2 / max(min_box_mm2, 1e-6)
            if area_mm2 < _MIN_TEXT_OVERLAP_MM2 or ratio < _MIN_TEXT_OVERLAP_RATIO:
                continue

            sev = "error" if ratio >= 0.25 else "warning"
            union_bounds = (
                min(st.geom.bounds[0], other.geom.bounds[0]),
                min(st.geom.bounds[1], other.geom.bounds[1]),
                max(st.geom.bounds[2], other.geom.bounds[2]),
                max(st.geom.bounds[3], other.geom.bounds[3]),
            )
            ic = inter.centroid
            finding = Finding(
                finding_id="",
                category="silkscreen",
                severity=sev,
                code="SILK_OVER_TEXT",
                layer=layer_name(st.layer_id),
                summary=(
                    f"Silkscreen '{st.text}' overlaps '{other.text}' "
                    f"({area_mm2:.3f} mm^2, {ratio * 100:.0f}% of smaller label)."
                ),
                location_mm={"x": round(mil_to_mm(ic.x), 3), "y": round(mil_to_mm(ic.y), 3)},
                roi_mm=make_roi_mm_from_bounds_mil(union_bounds, pad_mm=3.5, min_span_mm=8.0),
                entities={
                    "text_a": {
                        "record_id": st.record_id,
                        "source_type": st.source_type,
                        "text": st.text,
                        "refdes": st.refdes,
                    },
                    "text_b": {
                        "record_id": other.record_id,
                        "source_type": other.source_type,
                        "text": other.text,
                        "refdes": other.refdes,
                    },
                },
                metrics={
                    "overlap_area_mm2": round(area_mm2, 4),
                    "overlap_ratio": round(ratio, 4),
                },
            )
            raw_findings.append((sev_rank[sev], -area_mm2, finding))

    # Sort deterministically and assign SILK-001..N IDs
    raw_findings.sort(
        key=lambda item: (item[0], item[1], item[2].layer, item[2].code, item[2].summary)
    )
    findings: list[Finding] = []
    for idx, (_, _, f) in enumerate(raw_findings, start=1):
        f.finding_id = f"SILK-{idx:03d}"
        findings.append(f)

    by_code = dict(Counter(f.code for f in findings))
    summary = {
        "layer_filter": layer,
        "audited_silk_text_count": len(texts),
        "total_conflicts": len(findings),
        "by_code": by_code,
    }
    return AnalyzerResult(
        analyzer="audit_silkscreen",
        board_path=model.source_path,
        summary=summary,
        findings=findings,
    )
