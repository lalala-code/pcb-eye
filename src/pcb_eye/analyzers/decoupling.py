"""P0-4: True copper-topology decoupling capacitor loop analyzer (NetworkX shortest paths)."""

from __future__ import annotations

import heapq
import math
import re
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
from shapely.errors import GEOSException
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPoint,
    MultiPolygon,
    Point,
    Polygon,
    box,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import clip_by_rect, nearest_points
from shapely.prepared import PreparedGeometry, prep
from shapely.strtree import STRtree

from pcb_eye.analyzers._copper_graph import wire_planar_track_junctions
from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.geometry.spatial_ir import BoardModel, ComponentGeom, PadGeom, TrackGeom
from pcb_eye.parser.layers import LayerId, layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm, mm_to_mil

_GND_NET_RE = re.compile(
    r"^(?:(?:A|D|P|S|C|E)?GND(?:_[A-Z0-9]+|\d*)|VSS(?:_[A-Z0-9]+|\d*))$",
    re.IGNORECASE,
)
_PWR_NET_RE = re.compile(
    r"^\+?(?:"
    r"\d+(?:\.\d+)?V\d*(?:[A-Z]|_[A-Z0-9]+)*"
    r"|V\d+(?:\.\d+)?(?:V\d*|[A-Z]?)(?:_[A-Z0-9]+)*"
    r"|P\d+V\d+(?:_[A-Z0-9]+)*"
    r"|(?:A|D)?VCC[A-Z0-9_]*"
    r"|(?:A|D)?VDD[A-Z0-9_]*"
    r"|VBUS[A-Z0-9_]*"
    r"|VBAT[A-Z0-9_]*"
    r"|VIN[A-Z0-9_]*"
    r"|VPP[A-Z0-9_]*"
    r"|VTT[A-Z0-9_]*"
    r"|PWR[A-Z0-9_]*"
    r")$",
    re.IGNORECASE,
)
_PWR_EXCLUDE_RE = re.compile(
    r"(?:^|_)(?:SENSE|FB|EN|ENABLE|PG|PGOOD|GOOD|SW|COMP|REF|VREF|RST|RESET|CLK|DET|ALERT|FAULT|MON|ISEN|CS|GATE|DRV|BST|BOOT)(?:$|_)",
    re.IGNORECASE,
)
_IC_REFDES_RE = re.compile(r"^(?:U|IC|PU)\d+$", re.IGNORECASE)
_CAP_REFDES_RE = re.compile(r"^(?:C|PC|EC|BC)\d+$", re.IGNORECASE)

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
    if _PWR_NET_RE.match(cleaned) and not _PWR_EXCLUDE_RE.search(cleaned):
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
    island_polys: dict[str, tuple[Polygon, PreparedGeometry]]
    island_inset_cache: dict[str, tuple[list[tuple[float, float]], STRtree | None]] = field(
        default_factory=dict
    )
    geodesic_cache: dict[tuple[str, str, str], tuple[list[tuple[float, float]], float] | None] = field(
        default_factory=dict
    )


def _snap_into_polygon(
    poly: Polygon,
    prep_poly: PreparedGeometry,
    pt: tuple[float, float],
) -> tuple[float, float]:
    """Return `pt` if covered by `poly`, otherwise the closest point on `poly`."""
    p = Point(pt)
    if prep_poly.covers(p):
        return pt
    _, on_poly = nearest_points(p, poly)
    return (float(on_poly.x), float(on_poly.y))


def _polygon_component_containing(
    geom: BaseGeometry, p1: Point, p2: Point
) -> Polygon | None:
    """Extract the single Polygon component of `geom` that covers both `p1` and `p2`."""
    x1, y1 = p1.x, p1.y
    x2, y2 = p2.x, p2.y
    for poly in _iter_polygons(geom):
        bx0, by0, bx1, by1 = poly.bounds
        if x1 < bx0 - 0.5 or x1 > bx1 + 0.5 or y1 < by0 - 0.5 or y1 > by1 + 0.5:
            continue
        if x2 < bx0 - 0.5 or x2 > bx1 + 0.5 or y2 < by0 - 0.5 or y2 > by1 + 0.5:
            continue
        if poly.distance(p1) <= 0.5 and poly.distance(p2) <= 0.5:
            return poly
    return None


def _poly_vertex_count(poly: Polygon) -> int:
    return len(poly.exterior.coords) + sum(len(h.coords) for h in poly.interiors)


def _extract_poly_inset_vertices(
    base_poly: Polygon,
    prep_cover: PreparedGeometry,
    inset_mil: float,
    focus_corridor: BaseGeometry | None = None,
) -> list[tuple[float, float]]:
    """Extract deduplicated interior waypoint vertices by slightly eroding `base_poly`."""
    if _poly_vertex_count(base_poly) > 3000:
        simp_base = base_poly.simplify(2.5, preserve_topology=True)
        if simp_base.is_empty:
            simp_base = base_poly
        eroded = simp_base.buffer(-inset_mil, quad_segs=2)
    else:
        eroded = base_poly.buffer(-inset_mil, quad_segs=3)
    pts_out: list[tuple[float, float]] = []
    seen_cells: set[tuple[int, int]] = set()
    prep_focus = prep(focus_corridor) if focus_corridor is not None else None

    def _collect_ring(coords: Any) -> None:
        for xy in coords:
            x, y = float(xy[0]), float(xy[1])
            key = (round(x / 3.0), round(y / 3.0))
            if key in seen_cells:
                continue
            pt = Point(x, y)
            if prep_focus is not None and not prep_focus.covers(pt):
                continue
            if prep_cover.covers(pt):
                seen_cells.add(key)
                pts_out.append((x, y))

    for sub in _iter_polygons(eroded):
        simp = sub.simplify(3.0, preserve_topology=False)
        for sp in _iter_polygons(simp):
            _collect_ring(sp.exterior.coords)
            for hole in sp.interiors:
                _collect_ring(hole.coords)
    return pts_out


def _geodesic_path_in_polygon(
    poly: Polygon,
    prep_poly: PreparedGeometry,
    start_mil: tuple[float, float],
    end_mil: tuple[float, float],
    *,
    full_inset_index: tuple[list[tuple[float, float]], STRtree | None] | None = None,
) -> tuple[list[tuple[float, float]], float] | None:
    """Compute an obstacle-avoiding shortest polyline strictly inside copper `poly` (with holes).

    Every returned segment between interior waypoints is verified with `prep(poly).covers(seg)`
    so zero millimeters cut across anti-pad voids or copper slots.
    """
    s_in = _snap_into_polygon(poly, prep_poly, start_mil)
    e_in = _snap_into_polygon(poly, prep_poly, end_mil)

    # 1. Fast path: unobstructed straight line strictly inside copper
    if prep_poly.covers(LineString([s_in, e_in])):
        pts: list[tuple[float, float]] = [start_mil]
        if math.hypot(s_in[0] - start_mil[0], s_in[1] - start_mil[1]) > 0.25:
            pts.append(s_in)
        if math.hypot(e_in[0] - s_in[0], e_in[1] - s_in[1]) > 0.25:
            pts.append(e_in)
        if math.hypot(end_mil[0] - e_in[0], end_mil[1] - e_in[1]) > 0.25:
            pts.append(end_mil)
        total_mm = sum(
            math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) * MIL_TO_MM
            for i in range(len(pts) - 1)
        )
        return (pts, total_mm)

    # 2. Crop to an adaptive corridor around (s_in, e_in) containing both endpoints in one component
    dist_mil = max(math.hypot(e_in[0] - s_in[0], e_in[1] - s_in[1]), 20.0)
    p_s = Point(s_in)
    p_e = Point(e_in)
    local_poly: Polygon | None = None
    for mult in (0.6, 1.5, 3.0):
        pad = max(dist_mil * mult, 120.0)
        x0 = min(s_in[0], e_in[0]) - pad
        y0 = min(s_in[1], e_in[1]) - pad
        x1 = max(s_in[0], e_in[0]) + pad
        y1 = max(s_in[1], e_in[1]) + pad
        try:
            cropped = clip_by_rect(poly, x0, y0, x1, y1)
        except (GEOSException, ValueError):
            cropped = poly.intersection(box(x0, y0, x1, y1))
        comp = _polygon_component_containing(cropped, p_s, p_e)
        if comp is not None:
            local_poly = comp
            break
    fell_back_to_full = local_poly is None
    if local_poly is None:
        local_poly = poly

    # Avoid catastrophic Minkowski buffer(0.05) on multi-thousand-vertex Swiss-cheese pours!
    if fell_back_to_full and _poly_vertex_count(local_poly) > 3000:
        prep_local = prep_poly
    elif _poly_vertex_count(local_poly) <= 3000:
        prep_local = prep(local_poly.buffer(0.05, quad_segs=2))
    else:
        prep_local = prep(local_poly)

    def _solve_visibility(waypoints: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
        vg = nx.Graph()
        n = len(waypoints)
        for i in range(n):
            xi, yi = waypoints[i]
            for j in range(i + 1, n):
                xj, yj = waypoints[j]
                if prep_local.covers(LineString([(xi, yi), (xj, yj)])):
                    vg.add_edge(i, j, weight=math.hypot(xj - xi, yj - yi))
        if 0 not in vg or 1 not in vg:
            return None
        try:
            idx_path = nx.shortest_path(vg, 0, 1, weight="weight")
        except nx.NetworkXNoPath:
            return None
        return [waypoints[k] for k in idx_path]

    # Pass A: focused obstacle vertices near the obstructed chord (50 on normal pours, 32 on giant Swiss-cheese pours)
    chord_line = LineString([s_in, e_in])
    chord_buf = chord_line.buffer(max(dist_mil * 0.45, 90.0))
    if fell_back_to_full and full_inset_index is not None:
        all_pts, pt_tree = full_inset_index
        if pt_tree is not None:
            cand_a = [all_pts[int(i)] for i in pt_tree.query(chord_buf, predicate="intersects")]
        else:
            cand_a = []
    else:
        cand_a = _extract_poly_inset_vertices(local_poly, prep_local, 1.5, chord_buf)
    cap_a = 32 if fell_back_to_full else 50
    if len(cand_a) > cap_a:
        cand_a.sort(key=lambda xy: Point(xy).distance(chord_line))
        cand_a = cand_a[:cap_a]
    inner_path = _solve_visibility([s_in, e_in, *cand_a])

    # Pass B: full local polygon vertices with tighter inset (skip second expensive Minkowski erosion
    # on >60-hole Swiss-cheese pours and jump straight to the O(N) Pass C interior grid!)
    if inner_path is None and len(local_poly.interiors) <= 60:
        cand_b = _extract_poly_inset_vertices(local_poly, prep_local, 0.5, None)
        if len(cand_b) > 80:
            cand_b.sort(key=lambda xy: Point(xy).distance(chord_line))
            cand_b = cand_b[:80]
        inner_path = _solve_visibility([s_in, e_in, *cand_b])

    # Pass C: O(N) 8-connected interior grid fallback for ultra-narrow winding copper necks
    if inner_path is None:
        minx, miny, maxx, maxy = local_poly.bounds
        if fell_back_to_full:
            gpad = max(dist_mil * 1.2, 250.0)
            minx = max(minx, min(s_in[0], e_in[0]) - gpad)
            miny = max(miny, min(s_in[1], e_in[1]) - gpad)
            maxx = min(maxx, max(s_in[0], e_in[0]) + gpad)
            maxy = min(maxy, max(s_in[1], e_in[1]) + gpad)
        step = max(max(maxx - minx, maxy - miny) / 18.0, 4.0)
        grid_nodes: list[tuple[float, float]] = [s_in, e_in]
        cell_to_idx: dict[tuple[int, int], int] = {}
        nx_g = max(1, int((maxx - minx) / step) + 1)
        ny_g = max(1, int((maxy - miny) / step) + 1)
        for ix in range(nx_g):
            gx = minx + (ix + 0.5) * step
            for iy in range(ny_g):
                gy = miny + (iy + 0.5) * step
                if prep_local.covers(Point(gx, gy)):
                    cell_to_idx[(ix, iy)] = len(grid_nodes)
                    grid_nodes.append((gx, gy))
        gg = nx.Graph()
        # Connect adjacent 8-neighborhood cells in O(N) instead of O(N^2)
        for (ix, iy), idx_u in cell_to_idx.items():
            xu, yu = grid_nodes[idx_u]
            for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
                idx_v = cell_to_idx.get((ix + dx, iy + dy))
                if idx_v is not None:
                    xv, yv = grid_nodes[idx_v]
                    if prep_local.covers(LineString([(xu, yu), (xv, yv)])):
                        gg.add_edge(idx_u, idx_v, weight=math.hypot(xv - xu, yv - yu))
        # Connect start (0) and end (1) to nearby visible grid nodes (expanding local radius)
        for end_idx in (0, 1):
            ex, ey = grid_nodes[end_idx]
            ranked_cells = sorted(
                (math.hypot(grid_nodes[idx_g][0] - ex, grid_nodes[idx_g][1] - ey), idx_g)
                for idx_g in range(2, len(grid_nodes))
            )
            linked = 0
            for d, idx_g in ranked_cells[:24]:
                if prep_local.covers(LineString([(ex, ey), grid_nodes[idx_g]])):
                    gg.add_edge(end_idx, idx_g, weight=d)
                    linked += 1
                    if linked >= 6:
                        break
        if 0 in gg and 1 in gg:
            try:
                idx_path = nx.shortest_path(gg, 0, 1, weight="weight")
                # Shortcut redundant collinear/visible hops along the grid path
                pruned = [grid_nodes[idx_path[0]]]
                cur = 0
                while cur < len(idx_path) - 1:
                    nxt = len(idx_path) - 1
                    while nxt > cur + 1:
                        if prep_local.covers(LineString([grid_nodes[idx_path[cur]], grid_nodes[idx_path[nxt]]])):
                            break
                        nxt -= 1
                    pruned.append(grid_nodes[idx_path[nxt]])
                    cur = nxt
                inner_path = pruned
            except nx.NetworkXNoPath:
                inner_path = None

    if not inner_path:
        return None

    # Assemble complete polyline including exact original terminal centers
    full_pts: list[tuple[float, float]] = [start_mil]
    for pt in inner_path:
        if math.hypot(pt[0] - full_pts[-1][0], pt[1] - full_pts[-1][1]) > 0.25:
            full_pts.append(pt)
    if math.hypot(end_mil[0] - full_pts[-1][0], end_mil[1] - full_pts[-1][1]) > 0.25:
        full_pts.append(end_mil)

    total_mm = sum(
        math.hypot(full_pts[i + 1][0] - full_pts[i][0], full_pts[i + 1][1] - full_pts[i][1]) * MIL_TO_MM
        for i in range(len(full_pts) - 1)
    )
    return (full_pts, total_mm)


def _build_net_graph(model: BoardModel, net_name: str) -> _NetGraph:
    """Build a physical copper connectivity graph for a single net (tracks + pads + vias + pours)."""
    g = nx.Graph()
    coords: dict[str, tuple[float, float]] = {}
    pour_islands_by_node: dict[str, set[str]] = {}
    island_polys: dict[str, tuple[Polygon, PreparedGeometry]] = {}

    # Collect per-layer terminal geometries & tracks for fast STRtree intersection matching
    layer_nodes: dict[int, list[tuple[str, BaseGeometry, tuple[float, float]]]] = {}
    layer_tracks: dict[int, list[tuple[TrackGeom, str, str]]] = {}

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
        g.add_edge(
            n0,
            n1,
            weight=length_mm,
            length_mm=length_mm,
            via_hop=0,
            verified_copper=True,
            path_mil=[(float(x), float(y)) for x, y in trk.centerline.coords],
        )
        layer_tracks.setdefault(trk.layer_id, []).append((trk, n0, n1))

    # 4. Connect spatially intersecting same-layer primitives + T/X-junctions via STRtree
    for lid, items in layer_nodes.items():
        if len(items) < 2:
            continue
        layer_pours = [
            p
            for p in model.pours
            if p.layer_id == lid
            and p.net_name == net_name
            and p.copper_geom is not None
            and not p.copper_geom.is_empty
        ]
        layer_pour_polys = [poly for p in layer_pours for poly in _iter_polygons(p.copper_geom)]

        tree = wire_planar_track_junctions(
            g,
            coords,
            lid,
            items,
            layer_tracks.get(lid, []),
            layer_pour_polys,
            connect_tol_mil=_CONNECT_TOL_MIL,
            via_penalty_mm=_VIA_LENGTH_PENALTY_MM,
        )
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
        if not layer_pours:
            continue

        island_idx = 0
        for pour in layer_pours:
            for poly in _iter_polygons(pour.copper_geom):
                island_id = f"POUR:{lid}:{pour.record_id}:{island_idx}"
                island_idx += 1
                hits = [int(k) for k in tree.query(poly, predicate="dwithin", distance=_CONNECT_TOL_MIL)]
                if len(hits) < 2:
                    continue

                prep_poly = prep(poly)
                island_polys[island_id] = (poly, prep_poly)

                for k in hits:
                    pour_islands_by_node.setdefault(items[k][0], set()).add(island_id)

                # Connect each terminal on this copper island to its k=7 nearest same-island neighbors
                # via Shapely STRtree (O(N log N) even on 15,000+ terminal motherboard ground planes!).
                # Edges fully covered by `poly` are immediately verified; obstructed chords are marked
                # provisional and lazily resolved via obstacle-avoiding geodesic routing if chosen!
                k_neighbors = min(len(hits) - 1, 7)
                snapped_pts = [_snap_into_polygon(poly, prep_poly, items[k][2]) for k in hits]
                hit_points = [Point(items[k][2]) for k in hits]
                hit_tree = STRtree(hit_points) if len(hits) > 16 else None
                minx_p, miny_p, maxx_p, maxy_p = poly.bounds
                max_span = max(maxx_p - minx_p, maxy_p - miny_p, 100.0)

                def _add_pour_edge(
                    idx_a: int,
                    idx_b: int,
                    *,
                    _items: list[tuple[str, BaseGeometry, tuple[float, float]]] = items,
                    _hits: list[int] = hits,
                    _snapped: list[tuple[float, float]] = snapped_pts,
                    _prep_poly: PreparedGeometry = prep_poly,
                    _island_id: str = island_id,
                ) -> None:
                    nid_a, _, xy_a = _items[_hits[idx_a]]
                    nid_b, _, xy_b = _items[_hits[idx_b]]
                    if nid_a == nid_b:
                        return
                    dist_mm = math.hypot(xy_a[0] - xy_b[0], xy_a[1] - xy_b[1]) * MIL_TO_MM
                    if g.has_edge(nid_a, nid_b) and dist_mm >= g[nid_a][nid_b]["weight"]:
                        return
                    s_in = _snapped[idx_a]
                    e_in = _snapped[idx_b]
                    unobstructed = _prep_poly.covers(LineString([s_in, e_in]))
                    if unobstructed:
                        g.add_edge(
                            nid_a,
                            nid_b,
                            weight=dist_mm,
                            length_mm=dist_mm,
                            via_hop=0,
                            verified_copper=True,
                            pour_island=_island_id,
                            path_mil=[xy_a, xy_b],
                        )
                    else:
                        # Provisional lower-bound edge; resolved strictly inside `poly` if touched by Dijkstra
                        g.add_edge(
                            nid_a,
                            nid_b,
                            weight=dist_mm,
                            length_mm=dist_mm,
                            via_hop=0,
                            verified_copper=False,
                            pour_island=_island_id,
                        )

                for local_i, global_i in enumerate(hits):
                    _, _, xy_a = items[global_i]
                    if len(hits) <= 16:
                        nbr_indices = list(range(local_i + 1, len(hits)))
                    else:
                        assert hit_tree is not None
                        ax, ay = xy_a
                        cand_m: list[int] = []
                        rad = 120.0
                        while True:
                            raw_q = hit_tree.query(box(ax - rad, ay - rad, ax + rad, ay + rad))
                            cand_m = [int(m) for m in raw_q if int(m) != local_i]
                            if len(cand_m) >= k_neighbors or rad >= max_span:
                                break
                            rad *= 3.0
                        if len(cand_m) > k_neighbors:
                            cand_m.sort(
                                key=lambda m: math.hypot(ax - items[hits[m]][2][0], ay - items[hits[m]][2][1])
                            )
                            nbr_indices = cand_m[:k_neighbors]
                        else:
                            nbr_indices = cand_m

                    for local_j in nbr_indices:
                        _add_pour_edge(local_i, local_j)

                # Guarantee single connected component across all terminals on this connected copper island:
                # k-NN can split separated terminal clusters (each > k nodes) on opposite wings of one pour.
                if len(hits) > 16:
                    nid_to_local = {items[hits[m]][0]: m for m in range(len(hits))}
                    raw_comps = [
                        [nid_to_local[n] for n in comp if n in nid_to_local]
                        for comp in nx.connected_components(g.subgraph(nid_to_local.keys()))
                    ]
                    if len(raw_comps) > 1:
                        raw_comps.sort(key=len, reverse=True)
                        merged_locals = list(raw_comps[0])
                        remaining = raw_comps[1:]
                        while remaining:
                            merged_tree = STRtree([hit_points[m] for m in merged_locals])
                            best_dist = float("inf")
                            best_pair: tuple[int, int] | None = None
                            best_rem_idx = 0
                            for r_idx, comp_locals in enumerate(remaining):
                                for c_m in comp_locals:
                                    near_pos = int(merged_tree.nearest(hit_points[c_m]))
                                    m_idx = merged_locals[near_pos]
                                    xa, ya = items[hits[m_idx]][2]
                                    xb, yb = items[hits[c_m]][2]
                                    d = math.hypot(xa - xb, ya - yb)
                                    if d < best_dist:
                                        best_dist = d
                                        best_pair = (m_idx, c_m)
                                        best_rem_idx = r_idx
                            if best_pair is None:
                                break
                            _add_pour_edge(best_pair[0], best_pair[1])
                            merged_locals.extend(remaining.pop(best_rem_idx))

    return _NetGraph(
        net_name=net_name,
        graph=g,
        coords_mil=coords,
        pour_islands_by_node=pour_islands_by_node,
        island_polys=island_polys,
    )


def _early_exit_dijkstra(
    g: nx.Graph,
    src_node: str,
    dst_set: set[str],
) -> tuple[str | None, float, list[str]]:
    """Exact Dijkstra that stops immediately when the first target in `dst_set` is settled.

    Mathematically identical to `nx.single_source_dijkstra` + min over `dst_set`, while avoiding
    settling tens of thousands of distant nodes on large PC motherboards.
    """
    if src_node in dst_set:
        return (src_node, 0.0, [src_node])
    dist: dict[str, float] = {src_node: 0.0}
    parent: dict[str, str] = {}
    heap: list[tuple[float, str]] = [(0.0, src_node)]
    adj = g._adj

    while heap:
        d_u, u = heapq.heappop(heap)
        if d_u > dist.get(u, float("inf")):
            continue
        if u in dst_set:
            path: list[str] = [u]
            cur = u
            while cur in parent:
                cur = parent[cur]
                path.append(cur)
            path.reverse()
            return (u, d_u, path)
        for v, edata in adj[u].items():
            nd = d_u + float(edata.get("weight", 1.0))
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                parent[v] = u
                heapq.heappush(heap, (nd, v))

    return (None, float("inf"), [])


def _shortest_path_metrics(
    net_graph: _NetGraph,
    src_node: str,
    dst_nodes: list[str],
) -> tuple[str | None, float | None, int, list[list[float]]]:
    """Compute shortest void-avoiding copper path (mm), via count, and polyline coords to nearest target."""
    if src_node not in net_graph.graph or not dst_nodes:
        return (None, None, 0, [])

    g = net_graph.graph
    dst_set = {d for d in dst_nodes if d in g}
    if not dst_set:
        return (None, None, 0, [])
    best_target: str | None = None
    best_weight = float("inf")
    best_path: list[str] = []
    best_direct_pts: list[tuple[float, float]] | None = None

    def _cached_geodesic(
        isl_id: str, poly_entry: tuple[Polygon, PreparedGeometry], u_id: str, v_id: str
    ) -> tuple[list[tuple[float, float]], float] | None:
        key = (isl_id, u_id, v_id) if u_id <= v_id else (isl_id, v_id, u_id)
        if key not in net_graph.geodesic_cache:
            poly_obj, prep_obj = poly_entry
            full_idx = net_graph.island_inset_cache.get(isl_id)
            if full_idx is None and _poly_vertex_count(poly_obj) > 3000:
                pts_all = _extract_poly_inset_vertices(poly_obj, prep_obj, 1.5, None)
                full_idx = (pts_all, STRtree([Point(xy) for xy in pts_all]) if pts_all else None)
                net_graph.island_inset_cache[isl_id] = full_idx
            net_graph.geodesic_cache[key] = _geodesic_path_in_polygon(
                poly_obj,
                prep_obj,
                net_graph.coords_mil[key[1]],
                net_graph.coords_mil[key[2]],
                full_inset_index=full_idx,
            )
        cached = net_graph.geodesic_cache[key]
        if cached is None:
            return None
        pts, length_mm = cached
        if u_id <= v_id:
            return (pts, length_mm)
        return (list(reversed(pts)), length_mm)

    # Lazy exact refinement: resolve provisional void-crossing pour edges along the chosen shortest
    # path into true obstacle-avoiding polygon geodesics until Dijkstra converges on a live,
    # 100% copper-contained route.
    for _ in range(48):
        best_target, best_weight, best_path = _early_exit_dijkstra(g, src_node, dst_set)

        if best_target is None:
            break

        refined_any = False
        for i in range(len(best_path) - 1):
            u, v = best_path[i], best_path[i + 1]
            if not g.has_edge(u, v):
                refined_any = True
                continue
            edata = g[u][v]
            if edata.get("verified_copper", True):
                continue
            island_id = edata.get("pour_island")
            poly_entry = net_graph.island_polys.get(island_id) if isinstance(island_id, str) else None
            if poly_entry is None:
                edata["verified_copper"] = True
                continue
            res_geo = _cached_geodesic(island_id, poly_entry, u, v)
            if res_geo is None:
                g.remove_edge(u, v)
            else:
                geo_pts, geo_len_mm = res_geo
                edata["weight"] = geo_len_mm
                edata["length_mm"] = geo_len_mm
                edata["path_mil"] = geo_pts
                edata["verified_copper"] = True
            refined_any = True

        if not refined_any:
            break

    # Guard against returning a stale path if an edge was removed on the final refinement pass
    if best_path and any(not g.has_edge(best_path[i], best_path[i + 1]) for i in range(len(best_path) - 1)):
        best_target, best_weight, best_path = _early_exit_dijkstra(g, src_node, dst_set)

    # Also evaluate exact copper-contained geodesic shortcut if src & nearest dst share a pour island
    src_islands = net_graph.pour_islands_by_node.get(src_node, set())
    if src_islands:
        xy_src = net_graph.coords_mil[src_node]
        shared_cands: list[tuple[float, str, set[str]]] = []
        for dst in dst_nodes:
            shared = src_islands & net_graph.pour_islands_by_node.get(dst, set())
            if not shared:
                continue
            xy_dst = net_graph.coords_mil[dst]
            euclid_mm = math.hypot(xy_src[0] - xy_dst[0], xy_src[1] - xy_dst[1]) * MIL_TO_MM
            if euclid_mm < best_weight:
                shared_cands.append((euclid_mm, dst, shared))
        shared_cands.sort(key=lambda item: item[0])
        for euclid_mm, dst, shared in shared_cands[:3]:
            if euclid_mm >= best_weight:
                break
            for isl_id in shared:
                poly_entry = net_graph.island_polys.get(isl_id)
                if poly_entry is None:
                    continue
                res_geo = _cached_geodesic(isl_id, poly_entry, src_node, dst)
                if res_geo is not None and res_geo[1] < best_weight:
                    best_weight = res_geo[1]
                    best_target = dst
                    best_path = [src_node, dst]
                    best_direct_pts = res_geo[0]

    if best_target is None:
        return (None, None, 0, [])

    # Reconstruct physical copper length (mm), unique via hops, and full obstacle-avoiding polyline
    phys_len_mm = 0.0
    vias_crossed: set[str] = set()
    coords_mm: list[list[float]] = []

    def _append_pt(xy: tuple[float, float]) -> None:
        pt_mm = [round(mil_to_mm(xy[0]), 3), round(mil_to_mm(xy[1]), 3)]
        if not coords_mm or coords_mm[-1] != pt_mm:
            coords_mm.append(pt_mm)

    if best_direct_pts is not None:
        phys_len_mm = best_weight
        for pt in best_direct_pts:
            _append_pt(pt)
    else:
        for idx, node in enumerate(best_path):
            if node.startswith("VIA:"):
                vias_crossed.add(node)
            if idx == 0:
                _append_pt(net_graph.coords_mil[node])
                continue
            prev = best_path[idx - 1]
            edata = g[prev][node]
            phys_len_mm += float(edata.get("length_mm", 0.0))
            stored_pts = edata.get("path_mil")
            if isinstance(stored_pts, list) and len(stored_pts) >= 2:
                # Orient stored edge polyline from `prev` -> `node`
                xy_prev = net_graph.coords_mil[prev]
                d_fwd = math.hypot(stored_pts[0][0] - xy_prev[0], stored_pts[0][1] - xy_prev[1])
                d_rev = math.hypot(stored_pts[-1][0] - xy_prev[0], stored_pts[-1][1] - xy_prev[1])
                ordered = stored_pts if d_fwd <= d_rev else list(reversed(stored_pts))
                for pt in ordered[1:]:
                    _append_pt(pt)
            else:
                _append_pt(net_graph.coords_mil[node])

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
        if ic_gnd_pads:
            gnd_dst: str | None = None
            g_len: float | None = None
            g_vias = 0
            g_pts: list[list[float]] = []
            if same_gnd_ic_pads and nearest_cap.gnd_net in graphs:
                gnd_dst, g_len, g_vias, g_pts = _shortest_path_metrics(
                    graphs[nearest_cap.gnd_net],
                    f"PAD:{nearest_cap.gnd_pad.record_id}",
                    [f"PAD:{p.record_id}" for p in same_gnd_ic_pads],
                )
            if gnd_dst is None or g_len is None:
                # Open ground return -> MUST emit DECOUPLING_UNROUTED_GROUND and refuse fake closed-loop metrics!
                xs_u = [
                    pwr_pad.geom.bounds[0],
                    pwr_pad.geom.bounds[2],
                    nearest_cap.power_pad.geom.bounds[0],
                    nearest_cap.power_pad.geom.bounds[2],
                    nearest_cap.gnd_pad.geom.bounds[0],
                    nearest_cap.gnd_pad.geom.bounds[2],
                ]
                ys_u = [
                    pwr_pad.geom.bounds[1],
                    pwr_pad.geom.bounds[3],
                    nearest_cap.power_pad.geom.bounds[1],
                    nearest_cap.power_pad.geom.bounds[3],
                    nearest_cap.gnd_pad.geom.bounds[1],
                    nearest_cap.gnd_pad.geom.bounds[3],
                ]
                for pt_mm in pwr_coords:
                    xs_u.append(mm_to_mil(pt_mm[0]))
                    ys_u.append(mm_to_mil(pt_mm[1]))
                u_bounds = (min(xs_u), min(ys_u), max(xs_u), max(ys_u))
                fix_gnd = (
                    f"Route copper or place a '{nearest_cap.gnd_net}' via connecting "
                    f"{nearest_cap.comp.refdes}.{nearest_cap.gnd_pad.pad_num} directly to "
                    f"{ic.refdes}'s ground return pin(s)."
                )
                finding = Finding(
                    finding_id="",
                    category="decoupling",
                    severity="error",
                    code="DECOUPLING_UNROUTED_GROUND",
                    layer=layer_name(nearest_cap.gnd_pad.layer_id),
                    summary=(
                        f"IC {pin_label} ({rail}) -> {nearest_cap.comp.refdes}: power path is routed "
                        f"({pwr_len_mm:.2f} mm), but capacitor ground pad {nearest_cap.comp.refdes}.{nearest_cap.gnd_pad.pad_num} "
                        f"({nearest_cap.gnd_net}) has NO routed copper return path to {ic.refdes} ground pin(s)."
                    ),
                    location_mm={
                        "x": round(mil_to_mm(nearest_cap.gnd_pad.center_mil[0]), 3),
                        "y": round(mil_to_mm(nearest_cap.gnd_pad.center_mil[1]), 3),
                    },
                    roi_mm=make_roi_mm_from_bounds_mil(u_bounds, pad_mm=2.5, min_span_mm=10.0),
                    entities={
                        "ic_refdes": ic.refdes,
                        "ic_device": ic.device_name,
                        "ic_pad_num": pwr_pad.pad_num,
                        "power_net": rail,
                        "gnd_net": nearest_cap.gnd_net,
                        "cap_refdes": nearest_cap.comp.refdes,
                        "cap_power_pad_num": nearest_cap.power_pad.pad_num,
                        "cap_gnd_pad_num": nearest_cap.gnd_pad.pad_num,
                    },
                    metrics={
                        "power_path_mm": pwr_len_mm,
                        "gnd_path_mm": None,
                        "total_loop_mm": None,
                        "euclidean_mm": euclid_mm,
                        "power_vias": pwr_vias,
                        "max_loop_mm": max_loop_mm,
                        "power_path_coords_mm": pwr_coords,
                        "gnd_path_coords_mm": [],
                        "fix_hint": fix_gnd,
                    },
                )
                raw_findings.append((sev_rank["error"], -1000.0, finding))
                continue

            gnd_len_mm = g_len
            gnd_vias = g_vias
            gnd_coords = g_pts
            gpad = pads_by_id.get(gnd_dst.removeprefix("PAD:"))
            gnd_target_pad_num = gpad.pad_num if gpad else None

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
            xs_mil = [
                pwr_pad.geom.bounds[0],
                pwr_pad.geom.bounds[2],
                nearest_cap.power_pad.geom.bounds[0],
                nearest_cap.power_pad.geom.bounds[2],
                nearest_cap.gnd_pad.geom.bounds[0],
                nearest_cap.gnd_pad.geom.bounds[2],
            ]
            ys_mil = [
                pwr_pad.geom.bounds[1],
                pwr_pad.geom.bounds[3],
                nearest_cap.power_pad.geom.bounds[1],
                nearest_cap.power_pad.geom.bounds[3],
                nearest_cap.gnd_pad.geom.bounds[1],
                nearest_cap.gnd_pad.geom.bounds[3],
            ]
            for pt_mm in (*pwr_coords, *gnd_coords):
                xs_mil.append(mm_to_mil(pt_mm[0]))
                ys_mil.append(mm_to_mil(pt_mm[1]))
            bounds = (min(xs_mil), min(ys_mil), max(xs_mil), max(ys_mil))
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
                roi_mm=make_roi_mm_from_bounds_mil(bounds, pad_mm=2.5, min_span_mm=10.0),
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
