"""P0-3: High-speed signal reference-plane split (return path discontinuity) analyzer."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable

from shapely.geometry import GeometryCollection, LineString, MultiLineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, unary_union

from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.analyzers.summary import ordered_copper_stackup
from pcb_eye.geometry.spatial_ir import BoardModel, PadGeom
from pcb_eye.parser.layers import layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm, mm_to_mil

DEFAULT_HIGH_SPEED_PATTERNS: tuple[str, ...] = (
    r"(?:^|[^A-Z0-9])(USB|DP|DM|D_P|D_N|D\+|D-|TXP|TXN|RXP|RXN)(?:$|[^A-Z0-9])",
    r"(?:CLK|SCLK|SCK|MCLK|BCLK|XTAL|OSC|HSE|LSE|SWCLK|SWDIO)",
    r"(?:SPI|QSPI|SDIO|ETH|MDI|RMII|RGMII|HDMI|TMDS|PCIE|DDR|DQS|LVDS|MIPI|CANH|CANL|RS485|I2S)",
)

_STRONG_POWER_OR_GND_EXCLUDE = re.compile(
    r"(?:^|[^A-Z0-9])(?:A?D?P?S?GND\d*|VSS\d*|VCC\w*|VDD\w*|VBUS\w*|VBAT\w*|VIN\w*|PWR\w*)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_VOLTAGE_RAIL_EXCLUDE = re.compile(
    r"(?:^|[^A-Z0-9])(?:\+?\d+(?:\.\d+)?V\d*|3V3|5V|1V8|12V|24V)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_EXPLICIT_SIGNAL_TOKEN = re.compile(
    r"(?:^|[^A-Z0-9])(?:CLK|SCLK|SCK|MCLK|BCLK|XTAL|OSC|SWCLK|SWDIO|DP|DM|D_P|D_N|TXP|TXN|RXP|RXN|MOSI|MISO|CS|SPI|QSPI|SDIO|I2S|HDMI|MIPI|LVDS|DDR|DQS|CANH|CANL)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)


def _compile_patterns(net_patterns: list[str] | None) -> list[re.Pattern[str]]:
    raw = net_patterns if net_patterns else list(DEFAULT_HIGH_SPEED_PATTERNS)
    return [re.compile(pat, re.IGNORECASE) for pat in raw]


def _matches_high_speed(
    net_name: str, regexes: list[re.Pattern[str]], *, custom_patterns: bool = False
) -> bool:
    if not net_name:
        return False
    if custom_patterns:
        return any(rx.search(net_name) for rx in regexes)
    if _STRONG_POWER_OR_GND_EXCLUDE.search(net_name):
        return False
    if _VOLTAGE_RAIL_EXCLUDE.search(net_name) and not _EXPLICIT_SIGNAL_TOKEN.search(net_name):
        return False
    return any(rx.search(net_name) for rx in regexes)


def _iter_linestrings(geom: BaseGeometry | None) -> Iterable[LineString]:
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, LineString):
        yield geom
    elif isinstance(geom, (MultiLineString, GeometryCollection)):
        for sub in geom.geoms:
            yield from _iter_linestrings(sub)


def _adjacent_reference_layer(
    sig_layer: int,
    stackup: list[int],
    pour_union_by_layer: dict[int, BaseGeometry],
) -> int | None:
    if sig_layer not in stackup or len(stackup) < 2:
        return None
    idx = stackup.index(sig_layer)
    neighbors: list[int] = []
    if idx > 0:
        neighbors.append(stackup[idx - 1])
    if idx + 1 < len(stackup):
        neighbors.append(stackup[idx + 1])
    if not neighbors:
        return None
    # Prefer the adjacent layer with larger copper pour area (reference plane)
    neighbors.sort(
        key=lambda lid: pour_union_by_layer[lid].area if lid in pour_union_by_layer else 0.0,
        reverse=True,
    )
    return neighbors[0]


def check_return_path(
    model: BoardModel,
    *,
    net_patterns: list[str] | None = None,
    min_split_mm: float = 0.8,
    stitch_radius_mm: float = 2.5,
) -> AnalyzerResult:
    """Detect high-speed/clock/differential traces crossing reference plane voids/splits and un-stitched layer transitions."""
    stackup = ordered_copper_stackup(model.copper_layers)
    regexes = _compile_patterns(net_patterns)

    # Build unified reference copper geometry and per-net pour geometries per layer
    pour_union_by_layer: dict[int, BaseGeometry] = {}
    pour_nets_by_layer: dict[int, dict[str, BaseGeometry]] = {}
    for lid in stackup:
        layer_pours = [
            p for p in model.pours if p.layer_id == lid and p.copper_geom is not None and not p.copper_geom.is_empty
        ]
        if not layer_pours:
            continue
        pour_union_by_layer[lid] = unary_union([p.copper_geom for p in layer_pours if p.copper_geom is not None])
        by_net: dict[str, list[BaseGeometry]] = {}
        for p in layer_pours:
            if p.copper_geom is not None:
                by_net.setdefault(p.net_name or "(unnamed)", []).append(p.copper_geom)
        pour_nets_by_layer[lid] = {net: unary_union(gs) for net, gs in by_net.items()}

    # Group high-speed tracks by (layer_id, net_name)
    custom_pats = bool(net_patterns)
    tracks_by_layer_net: dict[tuple[int, str], list[LineString]] = {}
    matched_nets: set[str] = set()
    for trk in model.tracks:
        if _matches_high_speed(trk.net_name, regexes, custom_patterns=custom_pats):
            matched_nets.add(trk.net_name)
            tracks_by_layer_net.setdefault((trk.layer_id, trk.net_name), []).append(trk.centerline)

    raw_findings: list[tuple[int, int, float, Finding]] = []
    sev_rank = {"error": 0, "warning": 1, "info": 2}
    checked_segments = 0

    for (sig_layer, net_name), lines in sorted(tracks_by_layer_net.items()):
        ref_layer = _adjacent_reference_layer(sig_layer, stackup, pour_union_by_layer)
        if ref_layer is None:
            continue
        ref_copper = pour_union_by_layer.get(ref_layer)
        sig_lname = layer_name(sig_layer)
        ref_lname = layer_name(ref_layer)
        ref_nets = sorted(pour_nets_by_layer.get(ref_layer, {}).keys())

        merged = linemerge(lines) if len(lines) > 1 else lines[0]
        merged_lines = list(_iter_linestrings(merged))
        checked_segments += len(merged_lines)

        # Case A: Entire adjacent reference layer has zero copper pour!
        if ref_copper is None or ref_copper.is_empty:
            total_len_mm = sum(ln.length * MIL_TO_MM for ln in merged_lines)
            if total_len_mm < min_split_mm:
                continue
            union_geom = unary_union(merged_lines)
            c = union_geom.centroid
            finding = Finding(
                finding_id="",
                category="return_path",
                severity="error",
                code="MISSING_REFERENCE_PLANE",
                layer=sig_lname,
                summary=(
                    f"High-speed net '{net_name}' on {sig_lname} ({total_len_mm:.2f} mm) "
                    f"has no copper pour on adjacent reference layer {ref_lname}."
                ),
                location_mm={"x": round(mil_to_mm(c.x), 3), "y": round(mil_to_mm(c.y), 3)},
                roi_mm=make_roi_mm_from_bounds_mil(union_geom.bounds, pad_mm=4.0, min_span_mm=10.0),
                entities={
                    "net_name": net_name,
                    "signal_layer": sig_lname,
                    "reference_layer": ref_lname,
                    "reference_nets": [],
                },
                metrics={
                    "split_length_mm": round(total_len_mm, 3),
                    "total_net_layer_length_mm": round(total_len_mm, 3),
                    "uncovered_ratio": 1.0,
                    "fix_hint": f"Add a solid GND reference copper pour on {ref_lname} beneath '{net_name}'.",
                },
            )
            raw_findings.append((sev_rank["error"], 0, -total_len_mm, finding))
            continue

        # Case B: Exact projection onto reference plane copper -> extract uncovered split spans
        for ln in merged_lines:
            total_len_mm = ln.length * MIL_TO_MM
            uncovered = ln.difference(ref_copper)
            for gap in _iter_linestrings(uncovered):
                gap_len_mm = gap.length * MIL_TO_MM
                if gap_len_mm < min_split_mm:
                    continue

                # Determine whether endpoints of the gap touch different reference nets (plane split)
                # or sit over an open copper void.
                start_pt = gap.interpolate(0.0).buffer(8.0)
                end_pt = gap.interpolate(gap.length).buffer(8.0)
                start_nets = {
                    rn for rn, rg in pour_nets_by_layer.get(ref_layer, {}).items() if rg.intersects(start_pt)
                }
                end_nets = {
                    rn for rn, rg in pour_nets_by_layer.get(ref_layer, {}).items() if rg.intersects(end_pt)
                }
                crosses_distinct_planes = bool(start_nets and end_nets and start_nets.isdisjoint(end_nets))

                code = "RETURN_PATH_PLANE_SPLIT" if crosses_distinct_planes else "RETURN_PATH_VOID"
                sev = "error" if (crosses_distinct_planes or gap_len_mm >= 2.5) else "warning"
                mid = gap.interpolate(0.5, normalized=True)
                coords_mm = [[round(mil_to_mm(x), 3), round(mil_to_mm(y), 3)] for x, y in gap.coords]

                if crosses_distinct_planes:
                    desc = (
                        f"High-speed net '{net_name}' ({sig_lname}) crosses reference plane boundary "
                        f"{sorted(start_nets)} -> {sorted(end_nets)} on {ref_lname} over {gap_len_mm:.2f} mm."
                    )
                    hint = (
                        f"Reroute '{net_name}' to avoid crossing {min(start_nets)}/{min(end_nets)} split on {ref_lname}, "
                        f"or place a 100nF stitching capacitor across the split."
                    )
                else:
                    desc = (
                        f"High-speed net '{net_name}' ({sig_lname}) crosses a {gap_len_mm:.2f} mm "
                        f"reference copper void on {ref_lname}."
                    )
                    hint = (
                        f"Close the {ref_lname} copper void beneath '{net_name}' (adjust anti-pad/via spacing) "
                        f"or nudge '{net_name}' onto solid reference copper."
                    )

                finding = Finding(
                    finding_id="",
                    category="return_path",
                    severity=sev,
                    code=code,
                    layer=sig_lname,
                    summary=desc,
                    location_mm={"x": round(mil_to_mm(mid.x), 3), "y": round(mil_to_mm(mid.y), 3)},
                    roi_mm=make_roi_mm_from_bounds_mil(gap.bounds, pad_mm=4.5, min_span_mm=10.0),
                    entities={
                        "net_name": net_name,
                        "signal_layer": sig_lname,
                        "reference_layer": ref_lname,
                        "reference_nets": ref_nets,
                        "start_ref_nets": sorted(start_nets),
                        "end_ref_nets": sorted(end_nets),
                    },
                    metrics={
                        "split_length_mm": round(gap_len_mm, 3),
                        "parent_trace_length_mm": round(total_len_mm, 3),
                        "split_coords_mm": coords_mm,
                        "fix_hint": hint,
                    },
                )
                raw_findings.append((sev_rank[sev], 0, -gap_len_mm, finding))

    # Case C: High-speed signal layer-transition vias -> check reference plane change & stitching vias/caps
    cap_re = re.compile(r"^C\d+$", re.IGNORECASE)
    pads_by_comp: dict[str, list[PadGeom]] = {}
    for pad in model.pads:
        if pad.component_id:
            pads_by_comp.setdefault(pad.component_id, []).append(pad)

    # Index 2-pad capacitors by unordered pair of nets `{net_a, net_b}` -> list of `(refdes, center_mil)`
    bridging_caps: dict[frozenset[str], list[tuple[str, tuple[float, float]]]] = {}
    for comp in model.components:
        if not cap_re.match(comp.refdes):
            continue
        cpads = pads_by_comp.get(comp.record_id, [])
        if len(cpads) == 2 and cpads[0].net_name and cpads[1].net_name and cpads[0].net_name != cpads[1].net_name:
            pair_key = frozenset({cpads[0].net_name, cpads[1].net_name})
            cx = (cpads[0].center_mil[0] + cpads[1].center_mil[0]) * 0.5
            cy = (cpads[0].center_mil[1] + cpads[1].center_mil[1]) * 0.5
            bridging_caps.setdefault(pair_key, []).append((comp.refdes, (cx, cy)))

    vias_by_net: dict[str, list[tuple[float, float]]] = {}
    for v in model.vias:
        if v.net_name:
            vias_by_net.setdefault(v.net_name, []).append(v.center_mil)

    checked_transitions = 0
    seen_transition_keys: set[tuple[str, int, int]] = set()

    for via in model.vias:
        if not _matches_high_speed(via.net_name, regexes, custom_patterns=custom_pats):
            continue
        via_probe = via.geom.buffer(6.0)
        connected_layers: list[int] = []
        for lid in stackup:
            t_idx = model.tracks_by_layer.get(lid)
            if t_idx is None:
                continue
            if any(t.net_name == via.net_name for t in t_idx.query_geom(via_probe)):
                connected_layers.append(lid)
        if len(connected_layers) < 2:
            continue

        # Check adjacent layer transitions in stackup order
        for idx_l in range(len(connected_layers) - 1):
            la, lb = connected_layers[idx_l], connected_layers[idx_l + 1]
            tkey = (via.record_id, la, lb)
            if tkey in seen_transition_keys:
                continue
            seen_transition_keys.add(tkey)
            checked_transitions += 1

            ref_a = _adjacent_reference_layer(la, stackup, pour_union_by_layer)
            ref_b = _adjacent_reference_layer(lb, stackup, pour_union_by_layer)
            if ref_a is None or ref_b is None or ref_a == ref_b:
                continue

            # Sample reference plane nets in a 1.5mm collar around the via (clears anti-pad hole)
            ref_probe = Point(via.center_mil).buffer(mm_to_mil(1.5))
            nets_a = {
                rn for rn, rg in pour_nets_by_layer.get(ref_a, {}).items() if rg.intersects(ref_probe)
            }
            nets_b = {
                rn for rn, rg in pour_nets_by_layer.get(ref_b, {}).items() if rg.intersects(ref_probe)
            }
            if not nets_a or not nets_b:
                continue

            vx_mm = round(mil_to_mm(via.center_mil[0]), 3)
            vy_mm = round(mil_to_mm(via.center_mil[1]), 3)
            roi = make_roi_mm_from_bounds_mil(via.geom.bounds, pad_mm=4.5, min_span_mm=10.0)
            shared_ref_nets = nets_a & nets_b

            if shared_ref_nets:
                # Same reference net on two distinct physical layers -> need a nearby return stitching via
                nearest_dist_mm: float | None = None
                for rn in shared_ref_nets:
                    for ox, oy in vias_by_net.get(rn, []):
                        d_mm = math.hypot(ox - via.center_mil[0], oy - via.center_mil[1]) * MIL_TO_MM
                        if nearest_dist_mm is None or d_mm < nearest_dist_mm:
                            nearest_dist_mm = d_mm
                if nearest_dist_mm is not None and nearest_dist_mm <= stitch_radius_mm:
                    continue

                ref_net_label = min(shared_ref_nets)
                dist_txt = f"{nearest_dist_mm:.2f} mm" if nearest_dist_mm is not None else "none on board"
                hint = (
                    f"Place a '{ref_net_label}' return stitching via within {stitch_radius_mm:.1f} mm of "
                    f"signal via ({vx_mm}, {vy_mm}) mm to couple {layer_name(ref_a)} and {layer_name(ref_b)}."
                )
                finding = Finding(
                    finding_id="",
                    category="return_path",
                    severity="warning",
                    code="RETURN_PATH_MISSING_STITCH_VIA",
                    layer=f"{layer_name(la)}->{layer_name(lb)}",
                    summary=(
                        f"High-speed net '{via.net_name}' transitions {layer_name(la)}->{layer_name(lb)} "
                        f"switching {ref_net_label} reference planes ({layer_name(ref_a)}->{layer_name(ref_b)}) "
                        f"with no stitching via within {stitch_radius_mm:.1f} mm (nearest: {dist_txt})."
                    ),
                    location_mm={"x": vx_mm, "y": vy_mm},
                    roi_mm=roi,
                    entities={
                        "net_name": via.net_name,
                        "via_id": via.record_id,
                        "signal_layer": layer_name(la),
                        "target_signal_layer": layer_name(lb),
                        "reference_layer": layer_name(ref_a),
                        "target_reference_layer": layer_name(ref_b),
                        "reference_net": ref_net_label,
                    },
                    metrics={
                        "nearest_stitch_via_mm": round(nearest_dist_mm, 3) if nearest_dist_mm is not None else None,
                        "stitch_radius_limit_mm": stitch_radius_mm,
                        "fix_hint": hint,
                    },
                )
                raw_findings.append((sev_rank["warning"], 1, -(nearest_dist_mm or 99.0), finding))
            else:
                # Distinct reference nets (e.g. Inner1 GND -> Inner2 5V) -> need a nearby bridging decoupling cap
                na, nb = min(nets_a), min(nets_b)
                nearest_cap_mm: float | None = None
                nearest_cap_ref: str | None = None
                for net_x in nets_a:
                    for net_y in nets_b:
                        for cref, (cx, cy) in bridging_caps.get(frozenset({net_x, net_y}), []):
                            d_mm = math.hypot(cx - via.center_mil[0], cy - via.center_mil[1]) * MIL_TO_MM
                            if nearest_cap_mm is None or d_mm < nearest_cap_mm:
                                nearest_cap_mm = d_mm
                                nearest_cap_ref = cref
                if nearest_cap_mm is not None and nearest_cap_mm <= stitch_radius_mm:
                    continue

                sev = "error" if (nearest_cap_mm is None or nearest_cap_mm > 6.0) else "warning"
                cap_txt = (
                    f"{nearest_cap_ref} at {nearest_cap_mm:.2f} mm"
                    if nearest_cap_mm is not None and nearest_cap_ref
                    else "none found"
                )
                hint = (
                    f"Add a 100nF stitching capacitor bridging '{na}' and '{nb}' within {stitch_radius_mm:.1f} mm "
                    f"of via ({vx_mm}, {vy_mm}) mm, or route '{via.net_name}' on layers sharing the same GND plane."
                )
                finding = Finding(
                    finding_id="",
                    category="return_path",
                    severity=sev,
                    code="RETURN_PATH_REF_PLANE_CHANGE",
                    layer=f"{layer_name(la)}->{layer_name(lb)}",
                    summary=(
                        f"High-speed net '{via.net_name}' transitions {layer_name(la)}->{layer_name(lb)}, "
                        f"switching reference plane {layer_name(ref_a)}({na}) -> {layer_name(ref_b)}({nb}) "
                        f"without a nearby bridging cap within {stitch_radius_mm:.1f} mm (nearest: {cap_txt})."
                    ),
                    location_mm={"x": vx_mm, "y": vy_mm},
                    roi_mm=roi,
                    entities={
                        "net_name": via.net_name,
                        "via_id": via.record_id,
                        "signal_layer": layer_name(la),
                        "target_signal_layer": layer_name(lb),
                        "reference_layer": layer_name(ref_a),
                        "target_reference_layer": layer_name(ref_b),
                        "start_ref_nets": sorted(nets_a),
                        "end_ref_nets": sorted(nets_b),
                        "nearest_bridging_cap": nearest_cap_ref,
                    },
                    metrics={
                        "nearest_bridging_cap_mm": round(nearest_cap_mm, 3) if nearest_cap_mm is not None else None,
                        "stitch_radius_limit_mm": stitch_radius_mm,
                        "fix_hint": hint,
                    },
                )
                raw_findings.append((sev_rank[sev], 1, -(nearest_cap_mm or 99.0), finding))

    raw_findings.sort(key=lambda item: (item[0], item[1], item[2], item[3].entities.get("net_name", "")))
    findings: list[Finding] = []
    for idx, (_, _, _, f) in enumerate(raw_findings, start=1):
        f.finding_id = f"RET-{idx:03d}"
        findings.append(f)

    by_code = dict(Counter(f.code for f in findings))
    summary = {
        "stackup": [layer_name(lid) for lid in stackup],
        "matched_high_speed_nets": sorted(matched_nets),
        "checked_merged_traces": checked_segments,
        "checked_layer_transitions": checked_transitions,
        "min_split_mm": min_split_mm,
        "stitch_radius_mm": stitch_radius_mm,
        "total_discontinuities": len(findings),
        "by_code": by_code,
    }
    return AnalyzerResult(
        analyzer="check_return_path",
        board_path=model.source_path,
        summary=summary,
        findings=findings,
    )
