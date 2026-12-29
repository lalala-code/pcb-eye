"""P0-4: True copper-topology decoupling capacitor loop analyzer (NetworkX shortest paths)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

import networkx as nx
from shapely.geometry import GeometryCollection, MultiPoint, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.geometry.spatial_ir import BoardModel, ComponentGeom, PadGeom
from pcb_eye.parser.layers import LayerId, layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm

_GND_NET_RE = re.compile(r"^(?:A|D|P|S|C|E)?GND\d*$|^VSS\d*$", re.IGNORECASE)
_PWR_NET_RE = re.compile(
    r"^(?:\+?\d+(?:\.\d+)?V\d*|V\d+V\d*|3V3|5V|1V8|2V5|12V|24V|VCC\w*|VDD\w*|AVCC\w*|DVCC\w*|AVDD\w*|DVDD\w*|VBUS\w*|VBAT\w*|VIN\w*|PWR\w*)$",
    re.IGNORECASE,
)
_IC_REFDES_RE = re.compile(r"^(?:U|IC)\d+$", re.IGNORECASE)
_CAP_REFDES_RE = re.compile(r"^C\d+$", re.IGNORECASE)

_CONNECT_TOL_MIL = 2.0
_VIA_LENGTH_PENALTY_MM = 0.8  # ~half board thickness + transition inductance equivalent


def is_ground_net(net_name: str) -> bool:
    return bool(net_name and _GND_NET_RE.match(net_name.strip()))


def is_power_net(
    net_name: str, extra_patterns: list[re.Pattern[str]] | None = None
) -> bool:
    cleaned = net_name.strip()
    if not cleaned or is_ground_net(cleaned):
        return False
    if _PWR_NET_RE.match(cleaned):
        return True
    if extra_patterns:
        return any(rx.search(cleaned) for rx in extra_patterns)
    return False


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


@dataclass(slots=True)
class _DecouplingCap:
    comp: ComponentGeom
    power_pad: PadGeom
    gnd_pad: PadGeom
    power_net: str
    gnd_net: str


@dataclass(slots=True)
class _NetGraph:
    net_name: str
    graph: nx.Graph
    coords_mil: dict[str, tuple[float, float]]
    pour_islands_by_node: dict[str, set[str]]


def _build_net_graph(model: BoardModel, net_name: str) -> _NetGraph:
    """Build a physical copper connectivity graph for a single net (tracks + pads + vias + pours)."""
    g = nx.Graph()
    coords: dict[str, tuple[float, float]] = {}
    pour_islands_by_node: dict[str, set[str]] = {}

    # Collect per-layer terminal geometries for fast STRtree intersection matching
    layer_nodes: dict[int, list[tuple[str, BaseGeometry, tuple[float, float]]]] = {}

    def register(node_id: str, layer_ids: list[int], geom: BaseGeometry, xy: tuple[float, float]) -> None:
        g.add_node(node_id)
        coords[node_id] = xy
        for lid in layer_ids:
            layer_nodes.setdefault(lid, []).append((node_id, geom, xy))

    all_copper = model.copper_layers or [LayerId.TOP, LayerId.BOTTOM]

    # 1. Pads belonging to this net
    for pad in model.pads:
        if pad.net_name != net_name:
            continue
        lids = all_copper if pad.layer_id == LayerId.MULTI else [pad.layer_id]
        register(f"PAD:{pad.record_id}", lids, pad.geom, pad.center_mil)

    # 2. Vias belonging to this net (span all copper layers)
    for via in model.vias:
        if via.net_name != net_name:
            continue
        register(f"VIA:{via.record_id}", all_copper, via.geom, via.center_mil)

    # 3. Tracks belonging to this net (edges along centerline + endpoint registration)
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
        length_mm = trk.centerline.length * MIL_TO_MM
        g.add_edge(n0, n1, weight=length_mm, length_mm=length_mm, via_hop=0)

    # 4. Connect spatially intersecting same-layer primitives via STRtree
    for lid, items in layer_nodes.items():
        if len(items) < 2:
            continue
        geoms = [it[1] for it in items]
        tree = STRtree(geoms)
        for i, (nid_a, geom_a, xy_a) in enumerate(items):
            probe = geom_a.buffer(_CONNECT_TOL_MIL)
            for j in tree.query(probe, predicate="intersects"):
                j_int = int(j)
                if j_int <= i:
                    continue
                nid_b, _, xy_b = items[j_int]
                if g.has_edge(nid_a, nid_b):
                    continue
                dist_mm = math.hypot(xy_a[0] - xy_b[0], xy_a[1] - xy_b[1]) * MIL_TO_MM
                via_hop = 1 if (nid_a.startswith("VIA:") or nid_b.startswith("VIA:")) else 0
                weight = dist_mm + (via_hop * _VIA_LENGTH_PENALTY_MM * 0.5)
                g.add_edge(nid_a, nid_b, weight=weight, length_mm=dist_mm, via_hop=via_hop)

        # 5. Connect terminals touching the same copper pour island on this layer
        layer_pours = [
            p
            for p in model.pours
            if p.layer_id == lid
            and p.net_name == net_name
            and p.copper_geom is not None
            and not p.copper_geom.is_empty
        ]
        if not layer_pours:
            continue

        island_idx = 0
        for pour in layer_pours:
            for poly in _iter_polygons(pour.copper_geom):
                island_id = f"POUR:{lid}:{pour.record_id}:{island_idx}"
                island_idx += 1
                hits = [int(k) for k in tree.query(poly.buffer(_CONNECT_TOL_MIL), predicate="intersects")]
                if len(hits) < 2:
                    continue

                for k in hits:
                    pour_islands_by_node.setdefault(items[k][0], set()).add(island_id)

                # Connect each terminal on this copper island to its k=6 nearest same-island neighbors
                # (keeps graph sparse O(N log N) while preserving near-exact plane distances).
                hit_points = [Point(items[k][2][0], items[k][2][1]) for k in hits]
                island_tree = STRtree(hit_points)
                k_neighbors = min(len(hits), 7)
                for local_i, global_i in enumerate(hits):
                    nid_a, _, xy_a = items[global_i]
                    if len(hits) <= 16:
                        nbr_indices = range(local_i + 1, len(hits))
                    else:
                        # Query bounding neighborhood via STRtree nearest fallback
                        nearest_idx = island_tree.query_nearest(hit_points[local_i], max_distance=None)
                        # Sort candidates by distance and keep k_neighbors
                        dists = sorted(
                            (
                                math.hypot(xy_a[0] - items[hits[m]][2][0], xy_a[1] - items[hits[m]][2][1]),
                                m,
                            )
                            for m in range(len(hits))
                            if m != local_i
                        )
                        nbr_indices = [m for _, m in dists[:k_neighbors]]
                        _ = nearest_idx
                    for local_j in nbr_indices:
                        nid_b, _, xy_b = items[hits[local_j]]
                        if nid_a == nid_b:
                            continue
                        dist_mm = math.hypot(xy_a[0] - xy_b[0], xy_a[1] - xy_b[1]) * MIL_TO_MM
                        if not g.has_edge(nid_a, nid_b) or dist_mm < g[nid_a][nid_b]["weight"]:
                            g.add_edge(nid_a, nid_b, weight=dist_mm, length_mm=dist_mm, via_hop=0)

    return _NetGraph(
        net_name=net_name,
        graph=g,
        coords_mil=coords,
        pour_islands_by_node=pour_islands_by_node,
    )


def _shortest_path_metrics(
    net_graph: _NetGraph,
    src_node: str,
    dst_nodes: list[str],
) -> tuple[str | None, float | None, int, list[list[float]]]:
    """Compute shortest routed distance (mm), via count, and polyline coords to nearest target."""
    if src_node not in net_graph.graph or not dst_nodes:
        return (None, None, 0, [])

    # Fast exact shortcut: if src and a dst share a continuous copper pour island on the same net
    src_islands = net_graph.pour_islands_by_node.get(src_node, set())
    best_target: str | None = None
    best_weight = float("inf")
    best_path: list[str] = []

    try:
        lengths, paths = nx.single_source_dijkstra(net_graph.graph, src_node, weight="weight")
    except nx.NetworkXError:
        return (None, None, 0, [])

    for dst in dst_nodes:
        if dst in lengths and lengths[dst] < best_weight:
            best_weight = float(lengths[dst])
            best_target = dst
            best_path = paths[dst]

    # Check direct same-island Euclidean path (in case k-NN mesh slightly zig-zagged across solid pour)
    if src_islands:
        sx, sy = net_graph.coords_mil[src_node]
        for dst in dst_nodes:
            if src_islands & net_graph.pour_islands_by_node.get(dst, set()):
                dx, dy = net_graph.coords_mil[dst]
                direct_mm = math.hypot(sx - dx, sy - dy) * MIL_TO_MM
                if direct_mm < best_weight:
                    best_weight = direct_mm
                    best_target = dst
                    best_path = [src_node, dst]

    if best_target is None:
        return (None, None, 0, [])

    # Reconstruct physical copper length (mm) and unique via hops along path
    phys_len_mm = 0.0
    vias_crossed: set[str] = set()
    coords_mm: list[list[float]] = []
    for idx, node in enumerate(best_path):
        xy = net_graph.coords_mil[node]
        coords_mm.append([round(mil_to_mm(xy[0]), 3), round(mil_to_mm(xy[1]), 3)])
        if node.startswith("VIA:"):
            vias_crossed.add(node)
        if idx > 0:
            prev = best_path[idx - 1]
            if net_graph.graph.has_edge(prev, node):
                phys_len_mm += float(net_graph.graph[prev][node].get("length_mm", 0.0))
            else:
                px, py = net_graph.coords_mil[prev]
                phys_len_mm += math.hypot(xy[0] - px, xy[1] - py) * MIL_TO_MM

    return (best_target, round(phys_len_mm, 3), len(vias_crossed), coords_mm)


def _estimate_loop_area_mm2(
    pwr_coords_mm: list[list[float]], gnd_coords_mm: list[list[float]]
) -> float:
    """Estimate enclosed geometric area (mm^2) of the VCC + GND decoupling current loop."""
    pts: list[tuple[float, float]] = [(p[0], p[1]) for p in pwr_coords_mm]
    pts.extend((p[0], p[1]) for p in gnd_coords_mm)
    # Deduplicate consecutive identical points
    dedup: list[tuple[float, float]] = []
    for pt in pts:
        if not dedup or math.hypot(pt[0] - dedup[-1][0], pt[1] - dedup[-1][1]) > 1e-4:
            dedup.append(pt)
    if len(dedup) < 3:
        return 0.0
    try:
        poly = Polygon(dedup).buffer(0)
        area = float(poly.area)
        if area > 1e-4:
            return round(area, 3)
    except ValueError:
        pass
    hull = MultiPoint(dedup).convex_hull
    return round(float(hull.area), 3) if hull.geom_type == "Polygon" else 0.0


def _estimate_loop_inductance_nh(
    total_loop_mm: float, total_vias: int, loop_area_mm2: float
) -> float:
    """Engineering estimate of parasitic loop inductance (nH): trace (~0.75 nH/mm) + vias (~0.65 nH/via) + area."""
    return round(0.75 * total_loop_mm + 0.65 * total_vias + 0.08 * math.sqrt(max(loop_area_mm2, 0.0)), 2)


def check_decoupling_loops(
    model: BoardModel,
    *,
    max_loop_mm: float = 8.0,
    power_net_patterns: list[str] | None = None,
) -> AnalyzerResult:
    """Measure true routed VCC+GND loop lengths between IC power pins and decoupling capacitors."""
    extra_pwr_rx = [re.compile(pat, re.IGNORECASE) for pat in (power_net_patterns or [])]
    pads_by_id: dict[str, PadGeom] = {p.record_id: p for p in model.pads}
    pads_by_comp: dict[str, list[PadGeom]] = {}
    for p in model.pads:
        if p.component_id:
            pads_by_comp.setdefault(p.component_id, []).append(p)

    # 1. Discover decoupling capacitors (2-pad C* components bridging a power rail and ground)
    caps_by_rail: dict[str, list[_DecouplingCap]] = {}
    all_caps: list[_DecouplingCap] = []
    for comp in model.components:
        if not _CAP_REFDES_RE.match(comp.refdes):
            continue
        cpads = pads_by_comp.get(comp.record_id, [])
        if len(cpads) != 2:
            continue
        p0, p1 = cpads[0], cpads[1]
        if is_power_net(p0.net_name, extra_pwr_rx) and is_ground_net(p1.net_name):
            cap = _DecouplingCap(comp, p0, p1, p0.net_name, p1.net_name)
        elif is_power_net(p1.net_name, extra_pwr_rx) and is_ground_net(p0.net_name):
            cap = _DecouplingCap(comp, p1, p0, p1.net_name, p0.net_name)
        else:
            continue
        caps_by_rail.setdefault(cap.power_net, []).append(cap)
        all_caps.append(cap)

    # 2. Discover IC power pins (U*/IC* components with >= 3 pads)
    ic_targets: list[tuple[ComponentGeom, PadGeom, list[PadGeom]]] = []
    needed_nets: set[str] = set()
    for comp in model.components:
        if not _IC_REFDES_RE.match(comp.refdes):
            continue
        cpads = pads_by_comp.get(comp.record_id, [])
        if len(cpads) < 3:
            continue
        gnd_pads = [p for p in cpads if is_ground_net(p.net_name)]
        pwr_pads = [p for p in cpads if is_power_net(p.net_name, extra_pwr_rx)]
        for pp in pwr_pads:
            ic_targets.append((comp, pp, gnd_pads))
            needed_nets.add(pp.net_name)
            for gp in gnd_pads:
                needed_nets.add(gp.net_name)

    for cap in all_caps:
        needed_nets.add(cap.power_net)
        needed_nets.add(cap.gnd_net)

    # 3. Build electrical graphs only for involved power/GND nets
    graphs: dict[str, _NetGraph] = {net: _build_net_graph(model, net) for net in sorted(needed_nets)}

    raw_findings: list[tuple[int, float, Finding]] = []
    sev_rank = {"error": 0, "warning": 1, "info": 2}
    measurements: list[dict[str, Any]] = []

    for ic, pwr_pad, ic_gnd_pads in ic_targets:
        rail = pwr_pad.net_name
        rail_caps = caps_by_rail.get(rail, [])
        pin_label = f"{ic.refdes}.{pwr_pad.pad_num}"

        if not rail_caps:
            finding = Finding(
                finding_id="",
                category="decoupling",
                severity="warning",
                code="DECOUPLING_NO_CAP_ON_RAIL",
                layer=layer_name(pwr_pad.layer_id),
                summary=f"IC power pin {pin_label} ({rail}) has no decoupling capacitor detected on rail '{rail}'.",
                location_mm={
                    "x": round(mil_to_mm(pwr_pad.center_mil[0]), 3),
                    "y": round(mil_to_mm(pwr_pad.center_mil[1]), 3),
                },
                roi_mm=make_roi_mm_from_bounds_mil(pwr_pad.geom.bounds, pad_mm=5.0, min_span_mm=12.0),
                entities={"ic_refdes": ic.refdes, "ic_pad_num": pwr_pad.pad_num, "power_net": rail},
                metrics={"max_loop_mm": max_loop_mm},
            )
            raw_findings.append((sev_rank["warning"], -999.0, finding))
            continue

        cap_by_node = {f"PAD:{c.power_pad.record_id}": c for c in rail_caps}
        pwr_graph = graphs[rail]
        dst_node, pwr_len_mm, pwr_vias, pwr_coords = _shortest_path_metrics(
            pwr_graph,
            f"PAD:{pwr_pad.record_id}",
            list(cap_by_node.keys()),
        )

        if dst_node is None or pwr_len_mm is None:
            finding = Finding(
                finding_id="",
                category="decoupling",
                severity="error",
                code="DECOUPLING_UNROUTED_POWER",
                layer=layer_name(pwr_pad.layer_id),
                summary=f"IC power pin {pin_label} ({rail}) has no routed copper path to any decoupling capacitor on '{rail}'.",
                location_mm={
                    "x": round(mil_to_mm(pwr_pad.center_mil[0]), 3),
                    "y": round(mil_to_mm(pwr_pad.center_mil[1]), 3),
                },
                roi_mm=make_roi_mm_from_bounds_mil(pwr_pad.geom.bounds, pad_mm=5.0, min_span_mm=12.0),
                entities={"ic_refdes": ic.refdes, "ic_pad_num": pwr_pad.pad_num, "power_net": rail},
                metrics={"max_loop_mm": max_loop_mm},
            )
            raw_findings.append((sev_rank["error"], -1000.0, finding))
            continue

        nearest_cap = cap_by_node[dst_node]
        euclid_mm = round(
            math.hypot(
                pwr_pad.center_mil[0] - nearest_cap.power_pad.center_mil[0],
                pwr_pad.center_mil[1] - nearest_cap.power_pad.center_mil[1],
            )
            * MIL_TO_MM,
            3,
        )

        # Measure GND return path from capacitor GND pad to IC's nearest GND pad
        gnd_len_mm = 0.0
        gnd_vias = 0
        gnd_coords: list[list[float]] = []
        gnd_target_pad_num: str | None = None
        same_gnd_ic_pads = [p for p in ic_gnd_pads if p.net_name == nearest_cap.gnd_net]
        if same_gnd_ic_pads and nearest_cap.gnd_net in graphs:
            gnd_dst, g_len, g_vias, g_pts = _shortest_path_metrics(
                graphs[nearest_cap.gnd_net],
                f"PAD:{nearest_cap.gnd_pad.record_id}",
                [f"PAD:{p.record_id}" for p in same_gnd_ic_pads],
            )
            if gnd_dst is not None and g_len is not None:
                gnd_len_mm = g_len
                gnd_vias = g_vias
                gnd_coords = g_pts
                gpad = pads_by_id.get(gnd_dst.removeprefix("PAD:"))
                gnd_target_pad_num = gpad.pad_num if gpad else None
            else:
                # Fallback Euclidean estimate when GND pad isn't routed yet
                gnd_len_mm = euclid_mm

        total_loop_mm = round(pwr_len_mm + gnd_len_mm, 3)
        total_vias = pwr_vias + gnd_vias
        detour_ratio = round(pwr_len_mm / max(euclid_mm, 0.25), 2)
        loop_area_mm2 = _estimate_loop_area_mm2(pwr_coords, gnd_coords)
        est_inductance_nh = _estimate_loop_inductance_nh(total_loop_mm, total_vias, loop_area_mm2)

        entry = {
            "ic_refdes": ic.refdes,
            "ic_pad_num": pwr_pad.pad_num,
            "power_net": rail,
            "nearest_cap": nearest_cap.comp.refdes,
            "euclidean_mm": euclid_mm,
            "power_path_mm": pwr_len_mm,
            "gnd_path_mm": gnd_len_mm,
            "total_loop_mm": total_loop_mm,
            "loop_area_mm2": loop_area_mm2,
            "estimated_inductance_nh": est_inductance_nh,
            "via_count": total_vias,
            "detour_ratio": detour_ratio,
            "cap_center_mm": {
                "x": round(mil_to_mm(nearest_cap.power_pad.center_mil[0]), 3),
                "y": round(mil_to_mm(nearest_cap.power_pad.center_mil[1]), 3),
            },
            "cap_bounds_mil": list(nearest_cap.comp.bbox.bounds) if nearest_cap.comp.bbox is not None else list(nearest_cap.power_pad.geom.bounds),
        }
        measurements.append(entry)

        if total_loop_mm > max_loop_mm:
            is_fake_close = euclid_mm <= max_loop_mm * 0.5 and detour_ratio >= 1.8
            code = "DECOUPLING_FAKE_CLOSE_LOOP" if is_fake_close else "DECOUPLING_LONG_LOOP"
            sev = "error" if total_loop_mm > max_loop_mm * 1.5 else "warning"
            bounds = (
                min(pwr_pad.geom.bounds[0], nearest_cap.power_pad.geom.bounds[0]),
                min(pwr_pad.geom.bounds[1], nearest_cap.power_pad.geom.bounds[1]),
                max(pwr_pad.geom.bounds[2], nearest_cap.power_pad.geom.bounds[2]),
                max(pwr_pad.geom.bounds[3], nearest_cap.power_pad.geom.bounds[3]),
            )
            cx = (pwr_pad.center_mil[0] + nearest_cap.power_pad.center_mil[0]) * 0.5
            cy = (pwr_pad.center_mil[1] + nearest_cap.power_pad.center_mil[1]) * 0.5

            summary_txt = (
                f"IC {pin_label} ({rail}) -> {nearest_cap.comp.refdes}: true routed loop is "
                f"{total_loop_mm:.2f} mm (~{est_inductance_nh:.1f} nH, area={loop_area_mm2:.2f} mm^2; "
                f"pwr={pwr_len_mm:.2f} mm + gnd={gnd_len_mm:.2f} mm, vias={total_vias}, "
                f"straight-line={euclid_mm:.2f} mm, limit={max_loop_mm:.1f} mm)."
            )
            fix_hint = (
                f"Reroute direct short '{rail}' trace from {pin_label} directly to {nearest_cap.comp.refdes}.{nearest_cap.power_pad.pad_num} "
                f"and drop a local GND via adjacent to {nearest_cap.comp.refdes}.{nearest_cap.gnd_pad.pad_num}."
                if is_fake_close
                else f"Move {nearest_cap.comp.refdes} (or add a dedicated 100nF MLCC) within 2mm of {pin_label} with a direct GND via."
            )
            finding = Finding(
                finding_id="",
                category="decoupling",
                severity=sev,
                code=code,
                layer=layer_name(pwr_pad.layer_id),
                summary=summary_txt,
                location_mm={"x": round(mil_to_mm(cx), 3), "y": round(mil_to_mm(cy), 3)},
                roi_mm=make_roi_mm_from_bounds_mil(bounds, pad_mm=4.0, min_span_mm=10.0),
                entities={
                    "ic_refdes": ic.refdes,
                    "ic_device": ic.device_name,
                    "ic_pad_num": pwr_pad.pad_num,
                    "ic_gnd_pad_num": gnd_target_pad_num,
                    "power_net": rail,
                    "gnd_net": nearest_cap.gnd_net,
                    "cap_refdes": nearest_cap.comp.refdes,
                    "cap_power_pad_num": nearest_cap.power_pad.pad_num,
                    "cap_gnd_pad_num": nearest_cap.gnd_pad.pad_num,
                },
                metrics={
                    "total_loop_mm": total_loop_mm,
                    "power_path_mm": pwr_len_mm,
                    "gnd_path_mm": gnd_len_mm,
                    "loop_area_mm2": loop_area_mm2,
                    "estimated_inductance_nh": est_inductance_nh,
                    "euclidean_mm": euclid_mm,
                    "detour_ratio": detour_ratio,
                    "power_vias": pwr_vias,
                    "gnd_vias": gnd_vias,
                    "total_vias": total_vias,
                    "max_loop_mm": max_loop_mm,
                    "power_path_coords_mm": pwr_coords,
                    "gnd_path_coords_mm": gnd_coords,
                    "fix_hint": fix_hint,
                },
            )
            raw_findings.append((sev_rank[sev], -total_loop_mm, finding))

    # 4. Shared decoupling capacitor detection (multiple distinct ICs sharing a single bypass cap)
    cap_usage: dict[str, list[dict[str, Any]]] = {}
    for m in measurements:
        cap_usage.setdefault(m["nearest_cap"], []).append(m)

    shared_cap_count = 0
    for cap_ref, users in sorted(cap_usage.items()):
        distinct_ics = sorted({u["ic_refdes"] for u in users})
        shared_pins = sorted({f"{u['ic_refdes']}.{u['ic_pad_num']}" for u in users})
        for u in users:
            u["shared_with_pins"] = [p for p in shared_pins if p != f"{u['ic_refdes']}.{u['ic_pad_num']}"]
        if len(distinct_ics) >= 2:
            shared_cap_count += 1
            sample = users[0]
            b_mil = sample["cap_bounds_mil"]
            finding = Finding(
                finding_id="",
                category="decoupling",
                severity="warning",
                code="DECOUPLING_SHARED_CAP",
                layer="Top",
                summary=(
                    f"Decoupling capacitor {cap_ref} ({sample['power_net']}) is shared across "
                    f"{len(distinct_ics)} distinct ICs ({', '.join(shared_pins)}), risking coupled switching noise."
                ),
                location_mm=sample["cap_center_mm"],
                roi_mm=make_roi_mm_from_bounds_mil((b_mil[0], b_mil[1], b_mil[2], b_mil[3]), pad_mm=5.0, min_span_mm=12.0),
                entities={
                    "cap_refdes": cap_ref,
                    "power_net": sample["power_net"],
                    "shared_ics": distinct_ics,
                    "shared_pins": shared_pins,
                },
                metrics={
                    "shared_ic_count": len(distinct_ics),
                    "shared_pin_count": len(shared_pins),
                    "fix_hint": f"Add dedicated local 100nF decoupling capacitors near each IC ({', '.join(distinct_ics)}) instead of sharing {cap_ref}.",
                },
            )
            raw_findings.append((sev_rank["warning"], -float(len(distinct_ics)), finding))

    raw_findings.sort(key=lambda item: (item[0], item[1], item[2].summary))
    findings: list[Finding] = []
    for idx, (_, _, f) in enumerate(raw_findings, start=1):
        f.finding_id = f"DEC-{idx:03d}"
        findings.append(f)

    measurements.sort(key=lambda m: m["total_loop_mm"], reverse=True)
    # Strip internal geometry helper keys before exporting JSON
    clean_measurements = [
        {k: v for k, v in m.items() if k not in {"cap_center_mm", "cap_bounds_mil"}}
        for m in measurements
    ]
    summary = {
        "max_loop_mm": max_loop_mm,
        "decoupling_cap_count": len(all_caps),
        "power_rails_with_caps": sorted(caps_by_rail.keys()),
        "audited_ic_power_pins": len(ic_targets),
        "shared_cap_count": shared_cap_count,
        "violation_count": len(findings),
        "worst_loop_mm": clean_measurements[0]["total_loop_mm"] if clean_measurements else None,
        "worst_inductance_nh": max((m["estimated_inductance_nh"] for m in clean_measurements), default=None),
    }
    return AnalyzerResult(
        analyzer="check_decoupling_loops",
        board_path=model.source_path,
        summary=summary,
        findings=findings,
        extra={"all_measurements": clean_measurements},
    )
