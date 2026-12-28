"""P0-3: High-speed signal reference-plane split (return path discontinuity) analyzer."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from shapely.geometry import GeometryCollection, LineString, MultiLineString
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, unary_union

from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.analyzers.summary import ordered_copper_stackup
from pcb_eye.geometry.spatial_ir import BoardModel
from pcb_eye.parser.layers import layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm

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
) -> AnalyzerResult:
    """Detect high-speed/clock/differential traces crossing reference plane voids or splits."""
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

    raw_findings: list[tuple[int, float, Finding]] = []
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
                },
            )
            raw_findings.append((sev_rank["error"], -total_len_mm, finding))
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
                else:
                    desc = (
                        f"High-speed net '{net_name}' ({sig_lname}) crosses a {gap_len_mm:.2f} mm "
                        f"reference copper void on {ref_lname}."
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
                    },
                )
                raw_findings.append((sev_rank[sev], -gap_len_mm, finding))

    raw_findings.sort(key=lambda item: (item[0], item[1], item[2].entities.get("net_name", "")))
    findings: list[Finding] = []
    for idx, (_, _, f) in enumerate(raw_findings, start=1):
        f.finding_id = f"RET-{idx:03d}"
        findings.append(f)

    by_code = dict(Counter(f.code for f in findings))
    summary = {
        "stackup": [layer_name(lid) for lid in stackup],
        "matched_high_speed_nets": sorted(matched_nets),
        "checked_merged_traces": checked_segments,
        "min_split_mm": min_split_mm,
        "total_discontinuities": len(findings),
        "by_code": by_code,
    }
    return AnalyzerResult(
        analyzer="check_return_path",
        board_path=model.source_path,
        summary=summary,
        findings=findings,
    )
