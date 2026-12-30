"""P0-3: High-speed signal reference-plane split (return path discontinuity) analyzer."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

import networkx as nx
from shapely.errors import GEOSException
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPolygon,
    Point,
    Polygon,
    box,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import clip_by_rect, linemerge, unary_union
from shapely.prepared import prep
from shapely.strtree import STRtree

from pcb_eye.analyzers._copper_graph import wire_planar_track_junctions
from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.analyzers.summary import ordered_copper_stackup
from pcb_eye.geometry.spatial_ir import BoardModel, PadGeom, TrackGeom, ViaGeom
from pcb_eye.parser.layers import LayerId, layer_name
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


def _iter_polygons(geom: BaseGeometry | None) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        out: list[Polygon] = []
        for sub in geom.geoms:
            out.extend(_iter_polygons(sub))
        return out
    return []


_CONNECT_TOL_MIL = 2.0


def _build_net_plane_graph(
    model: BoardModel,
    net_name: str,
    pour_islands_by_layer: dict[int, dict[str, list[tuple[str, Polygon]]]],
) -> nx.Graph:
    """Build a physical copper connectivity graph for one reference net with per-island `ISLAND:<lid>:<idx>` anchors.

    Disconnected copper islands on the same layer and same net receive distinct graph nodes so an
    isolated island cannot silently satisfy reference-plane continuity.
    """
    g = nx.Graph()
    coords: dict[str, tuple[float, float]] = {}
    all_copper = model.copper_layers or [LayerId.TOP, LayerId.BOTTOM]
    layer_nodes: dict[int, list[tuple[str, BaseGeometry, tuple[float, float]]]] = {}
    layer_tracks: dict[int, list[tuple[TrackGeom, str, str]]] = {}

    def register(nid: str, lids: list[int], geom: BaseGeometry, xy: tuple[float, float]) -> None:
        g.add_node(nid)
        coords[nid] = xy
        for lid in lids:
            layer_nodes.setdefault(lid, []).append((nid, geom, xy))

    for pad in model.pads:
        if pad.net_name != net_name:
            continue
        lids = all_copper if pad.layer_id == LayerId.MULTI else [pad.layer_id]
        register(f"PAD:{pad.record_id}", lids, pad.geom, pad.center_mil)

    for via in model.vias:
        if via.net_name != net_name:
            continue
        register(f"VIA:{via.record_id}", all_copper, via.geom, via.center_mil)

    for trk in model.tracks:
        if trk.net_name != net_name:
            continue
        c0 = trk.centerline.coords[0]
        c1 = trk.centerline.coords[-1]
        n0 = f"TRK:{trk.record_id}:0"
        n1 = f"TRK:{trk.record_id}:1"
        r_buf = max(trk.width_mil * 0.5, _CONNECT_TOL_MIL)
        register(n0, [trk.layer_id], Point(c0[0], c0[1]).buffer(r_buf, quad_segs=4), (c0[0], c0[1]))
        register(n1, [trk.layer_id], Point(c1[0], c1[1]).buffer(r_buf, quad_segs=4), (c1[0], c1[1]))
        g.add_edge(n0, n1, weight=trk.centerline.length * MIL_TO_MM)
        layer_tracks.setdefault(trk.layer_id, []).append((trk, n0, n1))

    for lid, items in layer_nodes.items():
        islands_on_layer = pour_islands_by_layer.get(lid, {}).get(net_name, [])
        tree = wire_planar_track_junctions(
            g,
            coords,
            lid,
            items,
            layer_tracks.get(lid, []),
            [poly for _, poly in islands_on_layer],
            connect_tol_mil=_CONNECT_TOL_MIL,
        )
        for i, (nid_a, geom_a, xy_a) in enumerate(items):
            probe = geom_a.buffer(_CONNECT_TOL_MIL)
            for j in tree.query(probe, predicate="intersects"):
                j_int = int(j)
                if j_int <= i:
                    continue
                nid_b, _, xy_b = items[j_int]
                d_mm = math.hypot(xy_a[0] - xy_b[0], xy_a[1] - xy_b[1]) * MIL_TO_MM
                if not g.has_edge(nid_a, nid_b) or d_mm < g[nid_a][nid_b]["weight"]:
                    g.add_edge(nid_a, nid_b, weight=d_mm)

        for island_id, poly in islands_on_layer:
            g.add_node(island_id)
            for k in tree.query(poly, predicate="dwithin", distance=_CONNECT_TOL_MIL):
                nid = items[int(k)][0]
                g.add_edge(nid, island_id, weight=0.0)

    return g


def _build_island_stub_map(
    net_graph: nx.Graph,
    target_island_ids: frozenset[str],
    *,
    cutoff_mm: float | None = None,
) -> dict[str, float]:
    """Compute exact shortest copper stub (mm) from every reachable node to `target_island_ids` in one pass.

    Because `net_graph` is undirected, a single reverse multi-source Dijkstra from `target_island_ids`
    answers O(1) stub queries for thousands of stitching vias and bridging cap pads.
    """
    valid_targets = [tid for tid in target_island_ids if tid in net_graph]
    if not valid_targets:
        return {}
    try:
        lengths = nx.multi_source_dijkstra_path_length(
            net_graph, valid_targets, cutoff=cutoff_mm, weight="weight"
        )
    except nx.NetworkXError:
        return {}
    return {str(k): float(v) for k, v in lengths.items()}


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

    # Build unified reference copper geometry, per-net pour unions, and per-island STRtrees per layer
    pour_union_by_layer: dict[int, BaseGeometry] = {}
    prep_pour_union_by_layer: dict[int, Any] = {}
    pour_nets_by_layer: dict[int, dict[str, BaseGeometry]] = {}
    pour_islands_by_layer: dict[int, dict[str, list[tuple[str, Polygon]]]] = {}
    island_index_by_layer: dict[int, tuple[list[tuple[str, str, Polygon]], STRtree]] = {}
    for lid in stackup:
        layer_pours = [
            p for p in model.pours if p.layer_id == lid and p.copper_geom is not None and not p.copper_geom.is_empty
        ]
        if not layer_pours:
            continue
        union_geom = unary_union([p.copper_geom for p in layer_pours if p.copper_geom is not None])
        pour_union_by_layer[lid] = union_geom
        prep_pour_union_by_layer[lid] = prep(union_geom)
        by_net: dict[str, list[BaseGeometry]] = {}
        for p in layer_pours:
            if p.copper_geom is not None:
                by_net.setdefault(p.net_name or "(unnamed)", []).append(p.copper_geom)
        pour_nets_by_layer[lid] = {net: unary_union(gs) for net, gs in by_net.items()}
        pour_islands_by_layer[lid] = {
            net: [(f"ISLAND:{lid}:{net}:{idx}", poly) for idx, poly in enumerate(_iter_polygons(geom))]
            for net, geom in pour_nets_by_layer[lid].items()
        }
        flat_islands: list[tuple[str, str, Polygon]] = [
            (net, isl_id, poly)
            for net, items in pour_islands_by_layer[lid].items()
            for isl_id, poly in items
        ]
        if flat_islands:
            island_index_by_layer[lid] = (flat_islands, STRtree([p for _, _, p in flat_islands]))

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

    # Case B: Exact projection onto reference plane copper -> extract uncovered split spans.
    # For dense multi-layer motherboards (hundreds/thousands of via anti-pad holes), lazily
    # partition `ref_copper` into 25 mm (`1000 mil`) spatial tiles via `clip_by_rect` once per
    # layer so GEOS never re-indexes a 200k-vertex ground plane on every high-speed trace.
    tiled_ref_cache: dict[int, tuple[float, float, float, dict[tuple[int, int], BaseGeometry]] | None] = {}

    def _get_tiled_ref(lid: int, ref_geom: BaseGeometry) -> tuple[float, float, float, dict[tuple[int, int], BaseGeometry]] | None:
        if lid in tiled_ref_cache:
            return tiled_ref_cache[lid]
        polys = _iter_polygons(ref_geom)
        hole_cnt = sum(len(p.interiors) for p in polys)
        if hole_cnt < 80 and len(polys) < 20:
            tiled_ref_cache[lid] = None
            return None
        minx, miny, maxx, maxy = ref_geom.bounds
        cell_mil = 1000.0
        nx_c = max(1, int((maxx - minx) // cell_mil) + 1)
        ny_c = max(1, int((maxy - miny) // cell_mil) + 1)
        tiles: dict[tuple[int, int], BaseGeometry] = {}
        for ix in range(nx_c):
            x0 = minx + ix * cell_mil
            x1 = x0 + cell_mil
            for iy in range(ny_c):
                y0 = miny + iy * cell_mil
                y1 = y0 + cell_mil
                try:
                    sub = clip_by_rect(ref_geom, x0 - 2.0, y0 - 2.0, x1 + 2.0, y1 + 2.0)
                except (GEOSException, ValueError):
                    sub = ref_geom.intersection(box(x0 - 2.0, y0 - 2.0, x1 + 2.0, y1 + 2.0))
                if sub is not None and not sub.is_empty:
                    tiles[(ix, iy)] = sub
        tiled_ref_cache[lid] = (minx, miny, cell_mil, tiles)
        return tiled_ref_cache[lid]

    for (sig_layer, net_name), lines in sorted(tracks_by_layer_net.items()):
        ref_layer = _adjacent_reference_layer(sig_layer, stackup, pour_union_by_layer)
        if ref_layer is None:
            continue
        ref_copper = pour_union_by_layer.get(ref_layer)
        sig_lname = layer_name(sig_layer)
        ref_lname = layer_name(ref_layer)
        ref_nets = sorted(pour_nets_by_layer.get(ref_layer, {}).keys())

        # Case A: Entire adjacent reference layer has zero copper pour!
        if ref_copper is None or ref_copper.is_empty:
            merged = linemerge(lines) if len(lines) > 1 else lines[0]
            merged_lines = list(_iter_linestrings(merged))
            checked_segments += len(merged_lines)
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

        # Fast-path per-segment `prep().covers()` filter: skips 100% solid-referenced segments in O(log N)
        prep_ref = prep_pour_union_by_layer.get(ref_layer)
        uncovered_segs = [s for s in lines if prep_ref is None or not prep_ref.covers(s)]
        if not uncovered_segs:
            checked_segments += 1
            continue

        merged = linemerge(uncovered_segs) if len(uncovered_segs) > 1 else uncovered_segs[0]
        merged_lines = list(_iter_linestrings(merged))
        checked_segments += len(merged_lines)
        tiled = _get_tiled_ref(ref_layer, ref_copper)

        for ln in merged_lines:
            total_len_mm = ln.length * MIL_TO_MM
            if tiled is None:
                uncovered = ln.difference(ref_copper)
            else:
                minx_t, miny_t, cm_t, tiles_t = tiled
                bx0, by0, bx1, by1 = ln.bounds
                ix0, ix1 = int((bx0 - minx_t) // cm_t), int((bx1 - minx_t) // cm_t)
                iy0, iy1 = int((by0 - miny_t) // cm_t), int((by1 - miny_t) // cm_t)
                local_tiles = [
                    tiles_t[(ix, iy)]
                    for ix in range(ix0, ix1 + 1)
                    for iy in range(iy0, iy1 + 1)
                    if (ix, iy) in tiles_t
                ]
                if not local_tiles:
                    uncovered = ln
                elif len(local_tiles) == 1:
                    uncovered = ln.difference(local_tiles[0])
                else:
                    uncovered = ln.difference(unary_union(local_tiles))
            for gap in _iter_linestrings(uncovered):
                gap_len_mm = gap.length * MIL_TO_MM
                if gap_len_mm < min_split_mm:
                    continue

                # Determine whether endpoints of the gap touch different reference nets (plane split)
                # or sit over an open copper void (O(log N) via per-layer island STRtree!).
                start_pt = gap.interpolate(0.0).buffer(8.0)
                end_pt = gap.interpolate(gap.length).buffer(8.0)
                indexed_ref = island_index_by_layer.get(ref_layer)
                if indexed_ref is not None:
                    flat_isl, isl_tree = indexed_ref
                    start_nets = {flat_isl[int(k)][0] for k in isl_tree.query(start_pt, predicate="intersects")}
                    end_nets = {flat_isl[int(k)][0] for k in isl_tree.query(end_pt, predicate="intersects")}
                else:
                    start_nets = set()
                    end_nets = set()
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
    cap_re = re.compile(r"^(?:C|PC|EC|BC)\d+$", re.IGNORECASE)
    pads_by_comp: dict[str, list[PadGeom]] = {}
    for pad in model.pads:
        if pad.component_id:
            pads_by_comp.setdefault(pad.component_id, []).append(pad)

    # Index 2-pad capacitors by unordered pair of nets `{net_a, net_b}` -> `(refdes, center_mil, pad_by_net)`
    bridging_caps: dict[frozenset[str], list[tuple[str, tuple[float, float], dict[str, PadGeom]]]] = {}
    for comp in model.components:
        if not cap_re.match(comp.refdes):
            continue
        cpads = pads_by_comp.get(comp.record_id, [])
        if len(cpads) == 2 and cpads[0].net_name and cpads[1].net_name and cpads[0].net_name != cpads[1].net_name:
            pair_key = frozenset({cpads[0].net_name, cpads[1].net_name})
            cx = (cpads[0].center_mil[0] + cpads[1].center_mil[0]) * 0.5
            cy = (cpads[0].center_mil[1] + cpads[1].center_mil[1]) * 0.5
            pad_map = {cpads[0].net_name: cpads[0], cpads[1].net_name: cpads[1]}
            bridging_caps.setdefault(pair_key, []).append((comp.refdes, (cx, cy), pad_map))

    vias_by_net: dict[str, list[ViaGeom]] = {}
    for v in model.vias:
        if v.net_name:
            vias_by_net.setdefault(v.net_name, []).append(v)
    via_tree_by_net: dict[str, STRtree] = {
        rn: STRtree([Point(v.center_mil) for v in vlist])
        for rn, vlist in vias_by_net.items()
        if vlist
    }

    # Lazy physical copper connectivity graphs & cached reverse multi-source stub maps per (net, islands)
    plane_graph_cache: dict[str, nx.Graph] = {}
    island_stub_cache: dict[tuple[str, frozenset[str]], dict[str, float]] = {}
    max_cap_stub_mm = max(stitch_radius_mm * 3.0, 8.0)

    def _get_plane_graph(rn: str) -> nx.Graph:
        if rn not in plane_graph_cache:
            plane_graph_cache[rn] = _build_net_plane_graph(model, rn, pour_islands_by_layer)
        return plane_graph_cache[rn]

    def _get_stub_map(rn: str, target_islands: set[str]) -> dict[str, float]:
        if not target_islands:
            return {}
        key = (rn, frozenset(target_islands))
        if key not in island_stub_cache:
            island_stub_cache[key] = _build_island_stub_map(
                _get_plane_graph(rn), key[1], cutoff_mm=max_cap_stub_mm
            )
        return island_stub_cache[key]

    def _sample_active_reference_islands(
        ref_lid: int,
        sig_tracks: list[TrackGeom],
        via_center_mil: tuple[float, float],
    ) -> dict[str, set[str]]:
        """Lock onto the specific connected copper island(s) carrying the signal trace's return current."""
        indexed = island_index_by_layer.get(ref_lid)
        if indexed is None:
            return {}
        flat_islands, isl_tree = indexed
        via_collar = Point(via_center_mil).buffer(mm_to_mil(1.5))
        # Prefer islands directly beneath the actual connected signal trace segment near the via
        # (prevents an adjacent isolated island across a narrow slot from being misidentified as reference).
        if sig_tracks:
            local_sig = unary_union([t.centerline for t in sig_tracks]).intersection(via_collar)
            if not local_sig.is_empty:
                sig_probe = local_sig.buffer(4.0)
                by_trace: dict[str, set[str]] = {}
                for hit_idx in isl_tree.query(sig_probe, predicate="intersects"):
                    rn, isl_id, _ = flat_islands[int(hit_idx)]
                    by_trace.setdefault(rn, set()).add(isl_id)
                if by_trace:
                    return by_trace
        # Fallback to 1.5 mm collar around the via when local trace is over an anti-pad void
        by_collar: dict[str, set[str]] = {}
        for hit_idx in isl_tree.query(via_collar, predicate="intersects"):
            rn, isl_id, _ = flat_islands[int(hit_idx)]
            by_collar.setdefault(rn, set()).add(isl_id)
        return by_collar

    checked_transitions = 0
    seen_transition_keys: set[tuple[str, int, int]] = set()

    for via in model.vias:
        if not _matches_high_speed(via.net_name, regexes, custom_patterns=custom_pats):
            continue
        via_probe = via.geom.buffer(6.0)
        connected_layers: list[int] = []
        tracks_on_layer: dict[int, list[TrackGeom]] = {}
        for lid in stackup:
            t_idx = model.tracks_by_layer.get(lid)
            if t_idx is None:
                continue
            hits = [t for t in t_idx.query_geom(via_probe) if t.net_name == via.net_name]
            if hits:
                connected_layers.append(lid)
                tracks_on_layer[lid] = hits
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

            # Identify exact connected reference copper island(s) under the signal on ref_a and ref_b
            active_islands_a = _sample_active_reference_islands(ref_a, tracks_on_layer.get(la, []), via.center_mil)
            active_islands_b = _sample_active_reference_islands(ref_b, tracks_on_layer.get(lb, []), via.center_mil)
            nets_a = set(active_islands_a.keys())
            nets_b = set(active_islands_b.keys())
            if not nets_a or not nets_b:
                continue

            vx_mm = round(mil_to_mm(via.center_mil[0]), 3)
            vy_mm = round(mil_to_mm(via.center_mil[1]), 3)
            roi = make_roi_mm_from_bounds_mil(via.geom.bounds, pad_mm=4.5, min_span_mm=10.0)
            shared_ref_nets = nets_a & nets_b

            if shared_ref_nets:
                # Same reference net on two distinct physical layers -> need a nearby return stitching via
                # connected to the SIGNAL'S ACTUAL REFERENCE ISLANDS on BOTH ref_a and ref_b!
                nearest_dist_mm: float | None = None
                stitch_radius_mil = mm_to_mil(stitch_radius_mm)
                via_pt = Point(via.center_mil)
                for rn in shared_ref_nets:
                    isl_a = active_islands_a.get(rn, set())
                    isl_b = active_islands_b.get(rn, set())
                    vlist = vias_by_net.get(rn, [])
                    vtree = via_tree_by_net.get(rn)
                    if not isl_a or not isl_b or not vlist or vtree is None:
                        continue
                    stubs_a = _get_stub_map(rn, isl_a)
                    stubs_b = _get_stub_map(rn, isl_b)

                    # Fast local check within stitch_radius_mm via STRtree first
                    local_idxs = vtree.query(via_pt.buffer(stitch_radius_mil + 1.0), predicate="intersects")
                    for idx_v in local_idxs:
                        sv = vlist[int(idx_v)]
                        sv_node = f"VIA:{sv.record_id}"
                        st_a = stubs_a.get(sv_node)
                        st_b = stubs_b.get(sv_node)
                        if st_a is None or st_b is None or (st_a + st_b) > max_cap_stub_mm:
                            continue
                        d_mm = math.hypot(sv.center_mil[0] - via.center_mil[0], sv.center_mil[1] - via.center_mil[1]) * MIL_TO_MM
                        if nearest_dist_mm is None or d_mm < nearest_dist_mm:
                            nearest_dist_mm = d_mm

                    if nearest_dist_mm is not None and nearest_dist_mm <= stitch_radius_mm:
                        break

                    # Only if no local connected stitching via exists, scan remaining connected vias for reporting distance
                    for sv in vlist:
                        sv_node = f"VIA:{sv.record_id}"
                        st_a = stubs_a.get(sv_node)
                        st_b = stubs_b.get(sv_node)
                        if st_a is None or st_b is None or (st_a + st_b) > max_cap_stub_mm:
                            continue
                        d_mm = math.hypot(sv.center_mil[0] - via.center_mil[0], sv.center_mil[1] - via.center_mil[1]) * MIL_TO_MM
                        if nearest_dist_mm is None or d_mm < nearest_dist_mm:
                            nearest_dist_mm = d_mm
                if nearest_dist_mm is not None and nearest_dist_mm <= stitch_radius_mm:
                    continue

                ref_net_label = min(shared_ref_nets)
                dist_txt = f"{nearest_dist_mm:.2f} mm" if nearest_dist_mm is not None else "none connected to both reference islands"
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
                        f"with no connected stitching via within {stitch_radius_mm:.1f} mm (nearest: {dist_txt})."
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
                # whose two pads connect to the SIGNAL'S ACTUAL REFERENCE ISLANDS on BOTH ref_a and ref_b!
                na, nb = min(nets_a), min(nets_b)
                nearest_cap_mm: float | None = None
                nearest_cap_ref: str | None = None
                unconnected_nearby_caps: list[str] = []
                for net_x in nets_a:
                    for net_y in nets_b:
                        isl_a = active_islands_a.get(net_x, set())
                        isl_b = active_islands_b.get(net_y, set())
                        if not isl_a or not isl_b:
                            continue
                        stubs_a = _get_stub_map(net_x, isl_a)
                        stubs_b = _get_stub_map(net_y, isl_b)
                        for cref, (cx, cy), pad_map in bridging_caps.get(frozenset({net_x, net_y}), []):
                            d_mm = math.hypot(cx - via.center_mil[0], cy - via.center_mil[1]) * MIL_TO_MM
                            stub_a = stubs_a.get(f"PAD:{pad_map[net_x].record_id}")
                            stub_b = stubs_b.get(f"PAD:{pad_map[net_y].record_id}")
                            if stub_a is None or stub_b is None or (stub_a + stub_b) > max_cap_stub_mm:
                                if d_mm <= stitch_radius_mm and cref not in unconnected_nearby_caps:
                                    unconnected_nearby_caps.append(cref)
                                continue
                            if nearest_cap_mm is None or d_mm < nearest_cap_mm:
                                nearest_cap_mm = d_mm
                                nearest_cap_ref = cref
                if nearest_cap_mm is not None and nearest_cap_mm <= stitch_radius_mm:
                    continue

                sev = "error" if (nearest_cap_mm is None or nearest_cap_mm > 6.0) else "warning"
                cap_txt = (
                    f"{nearest_cap_ref} at {nearest_cap_mm:.2f} mm"
                    if nearest_cap_mm is not None and nearest_cap_ref
                    else "none electrically connected"
                )
                if unconnected_nearby_caps:
                    hint = (
                        f"Nearby cap(s) {', '.join(sorted(unconnected_nearby_caps))} lack copper/via connections to "
                        f"{layer_name(ref_a)}({na})/{layer_name(ref_b)}({nb}); route short vias to both planes or add a connected 100nF stitching cap."
                    )
                else:
                    hint = (
                        f"Add a 100nF stitching capacitor with short vias to '{na}' ({layer_name(ref_a)}) and '{nb}' ({layer_name(ref_b)}) "
                        f"within {stitch_radius_mm:.1f} mm of via ({vx_mm}, {vy_mm}) mm."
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
                        f"without a nearby connected bridging cap within {stitch_radius_mm:.1f} mm (nearest: {cap_txt})."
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
                        "unconnected_nearby_caps": sorted(unconnected_nearby_caps),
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
