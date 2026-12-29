"""Shared planar copper trace junction solver (L / T / X junctions & mid-track pour crossings)."""

from __future__ import annotations

import math
from typing import Any

import networkx as nx
from shapely.geometry import GeometryCollection, LineString, MultiPoint, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import substring
from shapely.strtree import STRtree

from pcb_eye.geometry.spatial_ir import TrackGeom
from pcb_eye.parser.models import MIL_TO_MM


def _extract_points(geom: BaseGeometry | None) -> list[Point]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Point):
        return [geom]
    if isinstance(geom, MultiPoint):
        return list(geom.geoms)
    if isinstance(geom, GeometryCollection):
        out: list[Point] = []
        for sub in geom.geoms:
            out.extend(_extract_points(sub))
        return out
    return []


def wire_planar_track_junctions(
    g: nx.Graph,
    coords: dict[str, tuple[float, float]],
    lid: int,
    items: list[tuple[str, BaseGeometry, tuple[float, float]]],
    layer_tracks: list[tuple[TrackGeom, str, str]],
    layer_pour_polys: list[Polygon] | None = None,
    *,
    connect_tol_mil: float = 2.0,
    via_penalty_mm: float = 0.0,
) -> STRtree:
    """Connect T-junctions, mid-trace pads/vias, X-crossings, and mid-track pour crossings on layer `lid`.

    Updates `g`, `coords`, and `items` in place and returns a fresh `STRtree` over `items`.
    """
    if not layer_tracks:
        return STRtree([it[1] for it in items]) if items else STRtree([])

    junc_idx = 0

    # 1. X-junctions: crossing same-net track centerlines on the same copper layer
    if len(layer_tracks) >= 2:
        trk_tree = STRtree([t.geom for t, _, _ in layer_tracks])
        seen_cross_cells: set[tuple[int, int]] = set()
        for i, (trk_i, n0_i, n1_i) in enumerate(layer_tracks):
            probe = trk_i.geom.buffer(connect_tol_mil)
            c0_i, c1_i = coords[n0_i], coords[n1_i]
            for j in trk_tree.query(probe, predicate="intersects"):
                j_int = int(j)
                if j_int <= i:
                    continue
                trk_j, n0_j, n1_j = layer_tracks[j_int]
                inter = trk_i.centerline.intersection(trk_j.centerline)
                c0_j, c1_j = coords[n0_j], coords[n1_j]
                for pt in _extract_points(inter):
                    px, py = float(pt.x), float(pt.y)
                    # Skip pure endpoint-to-endpoint touches (already connected by terminal STRtree)
                    near_end_i = (
                        math.hypot(px - c0_i[0], py - c0_i[1]) <= connect_tol_mil
                        or math.hypot(px - c1_i[0], py - c1_i[1]) <= connect_tol_mil
                    )
                    near_end_j = (
                        math.hypot(px - c0_j[0], py - c0_j[1]) <= connect_tol_mil
                        or math.hypot(px - c1_j[0], py - c1_j[1]) <= connect_tol_mil
                    )
                    if near_end_i and near_end_j:
                        continue
                    cell = (round(px), round(py))
                    if cell in seen_cross_cells:
                        continue
                    seen_cross_cells.add(cell)
                    j_nid = f"JUNC:{lid}:{junc_idx}"
                    junc_idx += 1
                    g.add_node(j_nid)
                    coords[j_nid] = (px, py)
                    items.append((j_nid, Point(px, py).buffer(connect_tol_mil, quad_segs=4), (px, py)))

    # 2. Mid-track copper pour crossings (track runs across a pour while neither endpoint touches it)
    if layer_pour_polys:
        trk_tree_p = STRtree([t.geom for t, _, _ in layer_tracks])
        for poly in layer_pour_polys:
            for t_idx in trk_tree_p.query(poly, predicate="dwithin", distance=connect_tol_mil):
                trk, n0, n1 = layer_tracks[int(t_idx)]
                if (
                    poly.distance(Point(coords[n0])) <= connect_tol_mil
                    or poly.distance(Point(coords[n1])) <= connect_tol_mil
                ):
                    continue
                hit = trk.centerline.intersection(poly)
                if hit.is_empty:
                    hit = trk.geom.buffer(connect_tol_mil).intersection(poly)
                if hit.is_empty:
                    continue
                rep = hit.representative_point()
                rx, ry = float(rep.x), float(rep.y)
                p_nid = f"POURTAP:{lid}:{junc_idx}"
                junc_idx += 1
                g.add_node(p_nid)
                coords[p_nid] = (rx, ry)
                items.append((p_nid, Point(rx, ry).buffer(connect_tol_mil, quad_segs=4), (rx, ry)))

    # 3. T-junctions & mid-trace pad/via/crossing taps along every track centerline
    tree = STRtree([it[1] for it in items])
    new_tap_items: list[tuple[str, BaseGeometry, tuple[float, float]]] = []

    for trk, n0, n1 in layer_tracks:
        cl = trk.centerline
        cl_len = float(cl.length)
        if cl_len <= 1e-6:
            continue
        hit_indices = tree.query(trk.geom.buffer(connect_tol_mil), predicate="intersects")
        taps: list[tuple[float, str, tuple[float, float], float]] = [
            (0.0, n0, coords[n0], 0.0),
            (cl_len, n1, coords[n1], 0.0),
        ]
        seen_nids: set[str] = {n0, n1}
        for h_idx in hit_indices:
            nid, _, xy = items[int(h_idx)]
            if nid in seen_nids:
                continue
            seen_nids.add(nid)
            s = float(cl.project(Point(xy)))
            proj = cl.interpolate(s)
            px, py = float(proj.x), float(proj.y)
            perp_mm = math.hypot(xy[0] - px, xy[1] - py) * MIL_TO_MM
            taps.append((s, nid, (px, py), perp_mm))

        if len(taps) <= 2:
            continue

        taps.sort(key=lambda item: item[0])
        if g.has_edge(n0, n1):
            g.remove_edge(n0, n1)

        chain_nodes: list[tuple[float, str]] = []
        for k, (s, nid, proj_xy, perp_mm) in enumerate(taps):
            if perp_mm > 0.02:
                tap_nid = f"TAP:{trk.record_id}:{k}"
                g.add_node(tap_nid)
                coords[tap_nid] = proj_xy
                new_tap_items.append(
                    (tap_nid, Point(proj_xy[0], proj_xy[1]).buffer(connect_tol_mil, quad_segs=4), proj_xy)
                )
                via_hop = 1 if nid.startswith("VIA:") else 0
                w = perp_mm + via_hop * via_penalty_mm * 0.5
                g.add_edge(
                    nid,
                    tap_nid,
                    weight=w,
                    length_mm=perp_mm,
                    via_hop=via_hop,
                    verified_copper=True,
                    path_mil=[coords[nid], proj_xy],
                )
                chain_nodes.append((s, tap_nid))
            else:
                chain_nodes.append((s, nid))

        for k in range(len(chain_nodes) - 1):
            s_a, node_a = chain_nodes[k]
            s_b, node_b = chain_nodes[k + 1]
            if node_a == node_b:
                continue
            seg_len_mm = max(s_b - s_a, 0.0) * MIL_TO_MM
            seg_pts: list[tuple[float, float]]
            if s_b > s_a + 1e-4:
                sub: Any = substring(cl, s_a, s_b)
                if isinstance(sub, LineString) and len(sub.coords) >= 2:
                    seg_pts = [(float(x), float(y)) for x, y in sub.coords]
                else:
                    seg_pts = [coords[node_a], coords[node_b]]
            else:
                seg_pts = [coords[node_a], coords[node_b]]

            if not g.has_edge(node_a, node_b) or seg_len_mm < g[node_a][node_b]["weight"]:
                g.add_edge(
                    node_a,
                    node_b,
                    weight=seg_len_mm,
                    length_mm=seg_len_mm,
                    via_hop=0,
                    verified_copper=True,
                    path_mil=seg_pts,
                )

    if new_tap_items:
        items.extend(new_tap_items)
    return STRtree([it[1] for it in items])
