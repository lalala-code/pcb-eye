"""Unified Spatial IR (`BoardModel`) and `STRtree` spatial index for EasyEDA Pro PCBs."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from shapely import set_precision
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree
from shapely.validation import make_valid

from pcb_eye.geometry.path_decoder import (
    decode_complex_polygon,
    decode_single_path,
    tessellate_arc,
)
from pcb_eye.geometry.transforms import (
    build_pad_geometry,
    build_text_bbox,
    transform_geometry,
)
from pcb_eye.parser.layers import (
    LayerId,
    flip_layer_for_bottom,
    is_copper_layer,
    is_silkscreen_layer,
    layer_name,
)
from pcb_eye.parser.models import (
    MIL_TO_MM,
    BoardDocument,
    DocumentSection,
    mil_to_mm,
    parse_keyed_id,
)

T = TypeVar("T")

_DEFAULT_SOLDER_MASK_EXPANSION_MIL = 2.0  # Typical JLCEDA default ~0.05 mm


@dataclass(slots=True)
class PadGeom:
    record_id: str
    layer_id: int
    net_name: str
    pad_num: str
    component_id: str | None
    refdes: str | None
    geom: BaseGeometry
    hole_geom: BaseGeometry | None
    solder_mask_geom: BaseGeometry
    center_mil: tuple[float, float]
    plated: bool = True


@dataclass(slots=True)
class TrackGeom:
    record_id: str
    layer_id: int
    net_name: str
    width_mil: float
    centerline: LineString
    geom: BaseGeometry
    kind: str = "LINE"  # LINE | ARC | POLY


@dataclass(slots=True)
class ViaGeom:
    record_id: str
    net_name: str
    center_mil: tuple[float, float]
    hole_diameter_mil: float
    via_diameter_mil: float
    via_type: str
    geom: BaseGeometry
    hole_geom: BaseGeometry


@dataclass(slots=True)
class PourGeom:
    record_id: str
    layer_id: int
    net_name: str
    order: int
    name: str
    outline_geom: BaseGeometry | None
    copper_geom: BaseGeometry | None
    has_cached_poured: bool


@dataclass(slots=True)
class SilkTextGeom:
    record_id: str
    source_type: str  # STRING | ATTR
    layer_id: int
    text: str
    x_mil: float
    y_mil: float
    angle_deg: float
    font_size_mil: float
    stroke_width_mil: float
    origin: str
    mirror: bool
    geom: Polygon
    parent_id: str | None = None
    refdes: str | None = None
    attr_key: str | None = None


@dataclass(slots=True)
class SilkGraphicGeom:
    record_id: str
    layer_id: int
    geom: BaseGeometry
    filled: bool = False
    component_id: str | None = None


@dataclass(slots=True)
class RegionGeom:
    record_id: str
    layer_id: int
    region_type: str
    prohibit_types: list[str]
    geom: BaseGeometry


@dataclass(slots=True)
class ComponentGeom:
    record_id: str
    refdes: str
    layer_id: int
    x_mil: float
    y_mil: float
    angle_deg: float
    footprint_uuid: str | None
    device_name: str
    bbox: BaseGeometry | None
    pad_ids: list[str] = field(default_factory=list)


class SpatialIndex(Generic[T]):
    """Lightweight typed wrapper around `shapely.STRtree`."""

    def __init__(self, items: list[T], geoms: list[BaseGeometry]) -> None:
        self._items = items
        self._geoms = geoms
        self._tree = STRtree(geoms) if geoms else None

    def __len__(self) -> int:
        return len(self._items)

    def query_geom(self, geom: BaseGeometry, *, predicate: str = "intersects") -> list[T]:
        if self._tree is None or geom.is_empty:
            return []
        idxs = self._tree.query(geom, predicate=predicate)
        return [self._items[int(i)] for i in idxs]

    def query_bbox(self, xmin: float, ymin: float, xmax: float, ymax: float) -> list[T]:
        return self.query_geom(box(xmin, ymin, xmax, ymax), predicate="intersects")


@dataclass
class BoardModel:
    """Complete geometric and spatial representation of a parsed EasyEDA Pro PCB."""

    source_path: str
    title: str
    copper_layers: list[int]
    board_outline: BaseGeometry | None
    bounds_mil: tuple[float, float, float, float]
    components: list[ComponentGeom]
    pads: list[PadGeom]
    tracks: list[TrackGeom]
    vias: list[ViaGeom]
    pours: list[PourGeom]
    silk_texts: list[SilkTextGeom]
    silk_graphics: list[SilkGraphicGeom]
    regions: list[RegionGeom]
    build_ms: float

    # Lazy / prebuilt spatial indexes
    pads_by_layer: dict[int, SpatialIndex[PadGeom]] = field(default_factory=dict)
    tracks_by_layer: dict[int, SpatialIndex[TrackGeom]] = field(default_factory=dict)
    pours_by_layer: dict[int, SpatialIndex[PourGeom]] = field(default_factory=dict)
    vias_index: SpatialIndex[ViaGeom] = field(default_factory=lambda: SpatialIndex([], []))
    silk_texts_index: SpatialIndex[SilkTextGeom] = field(
        default_factory=lambda: SpatialIndex([], [])
    )
    components_index: SpatialIndex[ComponentGeom] = field(
        default_factory=lambda: SpatialIndex([], [])
    )

    def build_indexes(self) -> None:
        pad_groups: dict[int, list[PadGeom]] = {}
        for pad in self.pads:
            pad_groups.setdefault(pad.layer_id, []).append(pad)
        self.pads_by_layer = {
            lid: SpatialIndex(items, [p.geom for p in items]) for lid, items in pad_groups.items()
        }

        track_groups: dict[int, list[TrackGeom]] = {}
        for trk in self.tracks:
            track_groups.setdefault(trk.layer_id, []).append(trk)
        self.tracks_by_layer = {
            lid: SpatialIndex(items, [t.geom for t in items]) for lid, items in track_groups.items()
        }

        pour_groups: dict[int, list[PourGeom]] = {}
        for pour in self.pours:
            if pour.copper_geom is not None and not pour.copper_geom.is_empty:
                pour_groups.setdefault(pour.layer_id, []).append(pour)
        self.pours_by_layer = {
            lid: SpatialIndex(items, [p.copper_geom for p in items if p.copper_geom is not None])
            for lid, items in pour_groups.items()
        }

        self.vias_index = SpatialIndex(self.vias, [v.geom for v in self.vias])
        self.silk_texts_index = SpatialIndex(self.silk_texts, [s.geom for s in self.silk_texts])
        comps_with_bbox = [c for c in self.components if c.bbox is not None and not c.bbox.is_empty]
        self.components_index = SpatialIndex(
            comps_with_bbox, [c.bbox for c in comps_with_bbox if c.bbox is not None]
        )

    @property
    def width_mm(self) -> float:
        return mil_to_mm(self.bounds_mil[2] - self.bounds_mil[0])

    @property
    def height_mm(self) -> float:
        return mil_to_mm(self.bounds_mil[3] - self.bounds_mil[1])

    @property
    def area_cm2(self) -> float:
        if self.board_outline is not None and not self.board_outline.is_empty:
            area_mm2 = self.board_outline.area * (MIL_TO_MM**2)
        else:
            area_mm2 = self.width_mm * self.height_mm
        return round(area_mm2 / 100.0, 3)

    def summary_mm(self) -> dict[str, Any]:
        w_mm = round(self.width_mm, 3)
        h_mm = round(self.height_mm, 3)
        return {
            "source_path": self.source_path,
            "title": self.title,
            "copper_layer_count": len(self.copper_layers),
            "copper_layers": [f"{lid}:{layer_name(lid)}" for lid in self.copper_layers],
            "bounds_mm": {
                "min_x": round(mil_to_mm(self.bounds_mil[0]), 3),
                "min_y": round(mil_to_mm(self.bounds_mil[1]), 3),
                "max_x": round(mil_to_mm(self.bounds_mil[2]), 3),
                "max_y": round(mil_to_mm(self.bounds_mil[3]), 3),
            },
            "width_mm": w_mm,
            "height_mm": h_mm,
            "area_cm2": self.area_cm2,
            "within_jlc_10x10cm": w_mm <= 100.0 and h_mm <= 100.0,
            "counts": {
                "components": len(self.components),
                "pads": len(self.pads),
                "tracks": len(self.tracks),
                "vias": len(self.vias),
                "pours": len(self.pours),
                "pours_with_copper": sum(1 for p in self.pours if p.copper_geom is not None),
                "silk_texts": len(self.silk_texts),
                "silk_graphics": len(self.silk_graphics),
                "regions": len(self.regions),
            },
            "build_ms": round(self.build_ms, 2),
        }


def _extract_board_outline(sec: DocumentSection) -> BaseGeometry | None:
    board_rec = sec.active_records.get("BOARD")
    if board_rec and board_rec.payload and board_rec.payload.get("path"):
        geom = decode_complex_polygon(board_rec.payload["path"], mode="first_only")
        if geom is not None and not geom.is_empty:
            return geom

    outline_polys: list[BaseGeometry] = []
    outline_lines: list[LineString] = []

    for rec in sec.get_records("POLY"):
        p = rec.payload or {}
        if p.get("layerId") != LayerId.OUTLINE:
            continue
        raw_path = p.get("path")
        if not isinstance(raw_path, list) or not raw_path:
            continue
        subpaths = raw_path if isinstance(raw_path[0], list) else [raw_path]
        for sub in subpaths:
            if not isinstance(sub, list) or not sub:
                continue
            head = sub[0]
            if head in {"R", "CIRCLE"}:
                geom = decode_single_path(sub, closed=True)
                if geom is not None and not geom.is_empty and geom.area > 0:
                    outline_polys.append(geom)
                continue
            ln = decode_single_path(sub, closed=False)
            if isinstance(ln, LineString) and not ln.is_empty:
                c0, c1 = ln.coords[0], ln.coords[-1]
                if len(ln.coords) >= 4 and math.hypot(c0[0] - c1[0], c0[1] - c1[1]) <= 1.0:
                    geom = decode_single_path(sub, closed=True)
                    if geom is not None and not geom.is_empty and geom.area > 0:
                        outline_polys.append(geom)
                else:
                    outline_lines.append(ln)

    for rec in sec.get_records("LINE"):
        p = rec.payload or {}
        if p.get("layerId") != LayerId.OUTLINE:
            continue
        sx, sy, ex, ey = p.get("startX"), p.get("startY"), p.get("endX"), p.get("endY")
        if all(isinstance(v, (int, float)) for v in (sx, sy, ex, ey)):
            outline_lines.append(LineString([(sx, sy), (ex, ey)]))

    for rec in sec.get_records("ARC"):
        p = rec.payload or {}
        if p.get("layerId") != LayerId.OUTLINE:
            continue
        pts = tessellate_arc(
            p.get("startX"),
            p.get("startY"),
            p.get("endX"),
            p.get("endY"),
            p.get("angle"),
            arc_type=str(p.get("arcType", "DOT")),
        )
        if len(pts) >= 2:
            outline_lines.append(LineString(pts))

    if outline_lines:
        stitched = list(polygonize(unary_union(outline_lines)))
        if not stitched:
            for grid_mil in (0.05, 0.5):
                snapped = unary_union([set_precision(ln, grid_mil) for ln in outline_lines])
                stitched = list(polygonize(snapped))
                if stitched:
                    break
        outline_polys.extend(g for g in stitched if not g.is_empty and g.area > 0)

    if outline_polys:
        # Normalize validity, drop near-duplicate overlapping outlines (in Shapely `p.contains(p)` is True!),
        # and apply even-odd nesting parity so mounting holes / milled slots are carved while islands inside
        # cutouts or panelized sibling boards remain intact.
        valid_polys: list[BaseGeometry] = []
        for g in outline_polys:
            vg = g if g.is_valid else make_valid(g)
            if not vg.is_empty and vg.area > 0:
                valid_polys.append(vg)

        ordered = sorted(valid_polys, key=lambda g: g.area, reverse=True)
        deduped: list[BaseGeometry] = []
        for poly in ordered:
            is_dup = False
            for existing in deduped:
                if poly.area >= existing.area * 0.98:
                    try:
                        if existing.intersection(poly).area >= poly.area * 0.98:
                            is_dup = True
                            break
                    except GEOSException:
                        pass
            if not is_dup:
                deduped.append(poly)

        outer_parts: list[BaseGeometry] = []
        cutouts: list[BaseGeometry] = []
        for idx, poly in enumerate(deduped):
            depth = 0
            for prev in deduped[:idx]:
                if poly.area >= prev.area * 0.98:
                    continue
                try:
                    if prev.covers(poly):
                        depth += 1
                except GEOSException:
                    continue
            if depth % 2 == 1:
                cutouts.append(poly)
            else:
                outer_parts.append(poly)

        if outer_parts:
            board_body = unary_union(outer_parts)
            if cutouts:
                try:
                    carved = board_body.difference(unary_union(cutouts))
                    if not carved.is_empty:
                        return carved
                except GEOSException:
                    pass
            return board_body

    if outline_lines:
        return unary_union(outline_lines).convex_hull
    return None


def _extract_copper_layers(sec: DocumentSection) -> list[int]:
    layers: list[int] = []
    for rec in sec.get_records("LAYER"):
        p = rec.payload or {}
        if not p.get("use"):
            continue
        kid = parse_keyed_id(rec.record_id or "")
        lid = kid[1] if kid and len(kid) >= 2 and isinstance(kid[1], int) else p.get("layerId")
        if isinstance(lid, int) and is_copper_layer(lid) and lid != LayerId.MULTI:
            layers.append(lid)
    if not layers:
        layers = [LayerId.TOP, LayerId.BOTTOM]
    return sorted(set(layers))


def _choose_poured_scale(pour_outline: BaseGeometry | None, pour_fill_items: list[dict[str, Any]]) -> float:
    """EasyEDA Pro stores `POURED` in 10-mil units (scale=10); auto-verify against parent POUR."""
    if pour_outline is None or pour_outline.is_empty:
        return 10.0

    sample_path: Any = None
    for item in pour_fill_items:
        if item.get("fill") and item.get("path"):
            sample_path = item["path"]
            break
    if sample_path is None:
        return 10.0

    g10 = decode_complex_polygon(sample_path, mode="first_only", scale=10.0)
    g1 = decode_complex_polygon(sample_path, mode="first_only", scale=1.0)
    if g10 is None or g1 is None:
        return 10.0

    # Compare intersection ratio with parent POUR outline
    ov10 = g10.intersection(pour_outline).area / max(g10.area, 1e-6)
    ov1 = g1.intersection(pour_outline).area / max(g1.area, 1e-6)
    return 1.0 if ov1 > ov10 + 0.2 else 10.0


def _decode_poured_copper(
    pour_outline: BaseGeometry | None,
    pour_fill_items: list[dict[str, Any]],
) -> BaseGeometry | None:
    if not pour_fill_items:
        return None
    scale = _choose_poured_scale(pour_outline, pour_fill_items)
    geoms: list[BaseGeometry] = []
    for item in pour_fill_items:
        path = item.get("path")
        if not path:
            continue
        if item.get("fill"):
            poly = decode_complex_polygon(path, mode="outer_holes", scale=scale)
            if poly is not None and not poly.is_empty:
                geoms.append(poly)
        else:
            sw = float(item.get("strokeWidth") or 0.0) * scale
            if sw <= 0:
                continue
            subpaths = path if isinstance(path[0], list) else [path]
            for sub in subpaths:
                line = decode_single_path(sub, closed=False, scale=scale)
                if line is not None and not line.is_empty:
                    geoms.append(line.buffer(sw * 0.5, cap_style="round", quad_segs=2))
    if not geoms:
        return None
    merged = unary_union(geoms)
    return merged if not merged.is_empty else None


def _parse_device_name(comp_payload: dict[str, Any]) -> str:
    attrs = comp_payload.get("attrs")
    if not isinstance(attrs, dict):
        return ""
    raw = attrs.get("DeviceName")
    if isinstance(raw, str) and raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("name"), str):
                return parsed["name"]
        except json.JSONDecodeError:
            pass
    return str(raw or "")


def _pad_solder_mask(pad_geom: BaseGeometry, pad_payload: dict[str, Any], eff_layer: int) -> BaseGeometry:
    if eff_layer == LayerId.BOTTOM:
        exp = pad_payload.get("bottomSolderExpansion")
    else:
        exp = pad_payload.get("topSolderExpansion")
    margin = float(exp) if isinstance(exp, (int, float)) else _DEFAULT_SOLDER_MASK_EXPANSION_MIL
    if margin <= 0:
        return pad_geom
    return pad_geom.buffer(margin, join_style="round", quad_segs=6)


def _instantiate_footprint_graphics(
    fp_sec: DocumentSection,
    comp_id: str,
    cx: float,
    cy: float,
    angle: float,
    bottom: bool,
    out_graphics: list[SilkGraphicGeom],
) -> list[BaseGeometry]:
    """Instantiate footprint silkscreen / body primitives for rendering & component bbox."""
    all_local_geoms: list[BaseGeometry] = []
    for rec in fp_sec.get_records("POLY"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        eff_lid = flip_layer_for_bottom(lid) if bottom else lid
        if not (is_silkscreen_layer(eff_lid) or lid == LayerId.COMPONENT_SHAPE):
            continue
        width = max(float(p.get("width") or 6.0), 4.0)
        line = decode_single_path(p.get("path"), closed=False)
        if line is None or line.is_empty:
            continue
        g = transform_geometry(line, cx, cy, angle, bottom=bottom)
        all_local_geoms.append(g)
        if is_silkscreen_layer(eff_lid):
            out_graphics.append(
                SilkGraphicGeom(
                    record_id=f"{comp_id}:{rec.record_id}",
                    layer_id=eff_lid,
                    geom=g.buffer(width * 0.5, cap_style="round", quad_segs=4),
                    filled=False,
                    component_id=comp_id,
                )
            )

    for rec in fp_sec.get_records("LINE"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        eff_lid = flip_layer_for_bottom(lid) if bottom else lid
        if not is_silkscreen_layer(eff_lid):
            continue
        sx, sy, ex, ey = p.get("startX"), p.get("startY"), p.get("endX"), p.get("endY")
        width = max(float(p.get("width") or 6.0), 4.0)
        if not all(isinstance(v, (int, float)) for v in (sx, sy, ex, ey)):
            continue
        if math.hypot(ex - sx, ey - sy) < 0.1:
            continue
        line = LineString([(sx, sy), (ex, ey)])
        g = transform_geometry(line, cx, cy, angle, bottom=bottom)
        all_local_geoms.append(g)
        out_graphics.append(
            SilkGraphicGeom(
                record_id=f"{comp_id}:{rec.record_id}",
                layer_id=eff_lid,
                geom=g.buffer(width * 0.5, cap_style="round", quad_segs=4),
                filled=False,
                component_id=comp_id,
            )
        )

    for rec in fp_sec.get_records("ARC"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        eff_lid = flip_layer_for_bottom(lid) if bottom else lid
        if not is_silkscreen_layer(eff_lid):
            continue
        pts = tessellate_arc(
            p.get("startX"),
            p.get("startY"),
            p.get("endX"),
            p.get("endY"),
            p.get("angle"),
            arc_type=str(p.get("arcType", "DOT")),
        )
        if len(pts) < 2:
            continue
        width = max(float(p.get("width") or 6.0), 4.0)
        g = transform_geometry(LineString(pts), cx, cy, angle, bottom=bottom)
        all_local_geoms.append(g)
        out_graphics.append(
            SilkGraphicGeom(
                record_id=f"{comp_id}:{rec.record_id}",
                layer_id=eff_lid,
                geom=g.buffer(width * 0.5, cap_style="round", quad_segs=4),
                filled=False,
                component_id=comp_id,
            )
        )

    for rec in fp_sec.get_records("FILL"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        eff_lid = flip_layer_for_bottom(lid) if bottom else lid
        if not is_silkscreen_layer(eff_lid):
            continue
        poly = decode_complex_polygon(p.get("path"), mode="union")
        if poly is None or poly.is_empty:
            continue
        g = transform_geometry(poly, cx, cy, angle, bottom=bottom)
        all_local_geoms.append(g)
        out_graphics.append(
            SilkGraphicGeom(
                record_id=f"{comp_id}:{rec.record_id}",
                layer_id=eff_lid,
                geom=g,
                filled=True,
                component_id=comp_id,
            )
        )

    return all_local_geoms


def _index_embedded_fonts(doc: BoardDocument) -> dict[tuple[str, str, float], tuple[float, float]]:
    """Index embedded `FONT` records `(text, fontFamily, fontSize_mil) -> (width_mil, height_mil)`."""
    metrics: dict[tuple[str, str, float], tuple[float, float]] = {}
    for fsec in doc.sections:
        if fsec.doc_type != "FONT" or fsec.deleted:
            continue
        for key, rec in fsec.active_records.items():
            p = rec.payload or {}
            w, h = p.get("width"), p.get("height")
            if not (isinstance(w, (int, float)) and isinstance(h, (int, float)) and w > 0 and h > 0):
                continue
            kid = parse_keyed_id(key)
            if kid and len(kid) >= 3 and isinstance(kid[0], str) and isinstance(kid[1], str):
                try:
                    # Key stores fontSize in 10-mil units (e.g. 4.5 for fontSize=45 mil)
                    fs_mil = round(float(kid[2]) * 10.0, 2)
                except (TypeError, ValueError):
                    continue
                metrics[(kid[0], kid[1], fs_mil)] = (float(w), float(h))
    return metrics


def build_board_model(doc: BoardDocument) -> BoardModel:
    """Convert a parsed `BoardDocument` into a Shapely `BoardModel` with `STRtree` indexes."""
    t0 = time.perf_counter()
    sec = doc.pcb_section
    if sec is None:
        raise ValueError(f"No valid PCB section found in {doc.path}")

    board_outline = _extract_board_outline(sec)
    copper_layers = _extract_copper_layers(sec)

    # Index component attributes (`Footprint`, `Designator`) by parent COMPONENT id
    comp_attrs: dict[str, dict[str, str]] = {}
    for rec in sec.get_records("ATTR"):
        p = rec.payload or {}
        parent_id = p.get("parentId")
        key = p.get("key")
        val = p.get("value")
        if isinstance(parent_id, str) and parent_id and isinstance(key, str) and isinstance(val, str):
            comp_attrs.setdefault(parent_id, {})[key] = val

    # Index PAD_NET by (component_id, pad_local_id) and fallback (component_id, pad_num)
    pad_net_by_local: dict[tuple[str, str], str] = {}
    pad_net_by_num: dict[tuple[str, str], str] = {}
    for rec in sec.get_records("PAD_NET"):
        kid = parse_keyed_id(rec.record_id or "")
        p = rec.payload or {}
        net = p.get("padNet")
        if kid and len(kid) >= 4 and isinstance(net, str):
            comp_id, pad_num, pad_local_id = str(kid[1]), str(kid[2]), str(kid[3])
            if pad_local_id:
                pad_net_by_local[(comp_id, pad_local_id)] = net
            if pad_num:
                pad_net_by_num[(comp_id, pad_num)] = net

    components: list[ComponentGeom] = []
    pads: list[PadGeom] = []
    tracks: list[TrackGeom] = []
    vias: list[ViaGeom] = []
    pours: list[PourGeom] = []
    silk_texts: list[SilkTextGeom] = []
    silk_graphics: list[SilkGraphicGeom] = []
    regions: list[RegionGeom] = []

    fp_map = doc.footprint_sections

    # 1. Components + embedded footprints -> pads & silkscreen graphics
    for rec in sec.get_records("COMPONENT"):
        p = rec.payload or {}
        comp_id = rec.record_id or ""
        cx = float(p.get("x") or 0.0)
        cy = float(p.get("y") or 0.0)
        angle = float(p.get("angle") or 0.0)
        layer_id = int(p.get("layerId") or LayerId.TOP)
        bottom = layer_id == LayerId.BOTTOM

        attrs_for_comp = comp_attrs.get(comp_id, {})
        refdes = attrs_for_comp.get("Designator", "")
        fp_uuid = attrs_for_comp.get("Footprint")
        device_name = _parse_device_name(p)

        comp_geoms: list[BaseGeometry] = []
        comp_pad_ids: list[str] = []

        fp_sec = fp_map.get(fp_uuid or "")
        if fp_sec is not None:
            for pad_rec in fp_sec.get_records("PAD"):
                pp = pad_rec.payload or {}
                local_copper, local_hole = build_pad_geometry(pp)
                if local_copper is None or local_copper.is_empty:
                    continue
                g_copper = transform_geometry(local_copper, cx, cy, angle, bottom=bottom)
                g_hole = (
                    transform_geometry(local_hole, cx, cy, angle, bottom=bottom)
                    if local_hole is not None
                    else None
                )
                plid = int(pp.get("layerId") or LayerId.TOP)
                eff_lid = flip_layer_for_bottom(plid) if bottom else plid
                pad_num = str(pp.get("num", ""))
                net_name = (
                    pad_net_by_local.get((comp_id, pad_rec.record_id or ""))
                    or pad_net_by_num.get((comp_id, pad_num))
                    or str(pp.get("netName") or "")
                )
                pid = f"{comp_id}:{pad_rec.record_id}"
                centroid = g_copper.centroid
                pads.append(
                    PadGeom(
                        record_id=pid,
                        layer_id=eff_lid,
                        net_name=net_name,
                        pad_num=pad_num,
                        component_id=comp_id,
                        refdes=refdes or None,
                        geom=g_copper,
                        hole_geom=g_hole,
                        solder_mask_geom=_pad_solder_mask(g_copper, pp, eff_lid),
                        center_mil=(centroid.x, centroid.y),
                        plated=bool(pp.get("plated", True)),
                    )
                )
                comp_pad_ids.append(pid)
                comp_geoms.append(g_copper)

            fp_gfx = _instantiate_footprint_graphics(
                fp_sec, comp_id, cx, cy, angle, bottom, silk_graphics
            )
            comp_geoms.extend(fp_gfx)

        comp_bbox: BaseGeometry | None = None
        if comp_geoms:
            minx = min(g.bounds[0] for g in comp_geoms)
            miny = min(g.bounds[1] for g in comp_geoms)
            maxx = max(g.bounds[2] for g in comp_geoms)
            maxy = max(g.bounds[3] for g in comp_geoms)
            comp_bbox = box(minx, miny, maxx, maxy)

        components.append(
            ComponentGeom(
                record_id=comp_id,
                refdes=refdes,
                layer_id=layer_id,
                x_mil=cx,
                y_mil=cy,
                angle_deg=angle,
                footprint_uuid=fp_uuid,
                device_name=device_name,
                bbox=comp_bbox,
                pad_ids=comp_pad_ids,
            )
        )

    # 2. Standalone board-level PAD records
    for rec in sec.get_records("PAD"):
        pp = rec.payload or {}
        copper, hole = build_pad_geometry(pp)
        if copper is None or copper.is_empty:
            continue
        lid = int(pp.get("layerId") or LayerId.TOP)
        centroid = copper.centroid
        pads.append(
            PadGeom(
                record_id=rec.record_id or "",
                layer_id=lid,
                net_name=str(pp.get("netName") or ""),
                pad_num=str(pp.get("num", "")),
                component_id=None,
                refdes=None,
                geom=copper,
                hole_geom=hole,
                solder_mask_geom=_pad_solder_mask(copper, pp, lid),
                center_mil=(centroid.x, centroid.y),
                plated=bool(pp.get("plated", True)),
            )
        )

    # 3. LINE traces & silkscreen lines
    for rec in sec.get_records("LINE"):
        p = rec.payload or {}
        lid = p.get("layerId")
        width = float(p.get("width") or 0.0)
        sx, sy, ex, ey = p.get("startX"), p.get("startY"), p.get("endX"), p.get("endY")
        if not (isinstance(lid, int) and width > 0 and all(isinstance(v, (int, float)) for v in (sx, sy, ex, ey))):
            continue
        if math.hypot(ex - sx, ey - sy) < 0.1:
            continue
        cl = LineString([(sx, sy), (ex, ey)])
        poly = cl.buffer(width * 0.5, cap_style="round", quad_segs=4)
        if is_copper_layer(lid):
            tracks.append(
                TrackGeom(
                    record_id=rec.record_id or "",
                    layer_id=lid,
                    net_name=str(p.get("netName") or ""),
                    width_mil=width,
                    centerline=cl,
                    geom=poly,
                    kind="LINE",
                )
            )
        elif is_silkscreen_layer(lid):
            silk_graphics.append(
                SilkGraphicGeom(record_id=rec.record_id or "", layer_id=lid, geom=poly, filled=False)
            )

    # 4. ARC traces & silkscreen arcs
    for rec in sec.get_records("ARC"):
        p = rec.payload or {}
        lid = p.get("layerId")
        width = float(p.get("width") or 0.0)
        if not (isinstance(lid, int) and width > 0):
            continue
        pts = tessellate_arc(
            p.get("startX"),
            p.get("startY"),
            p.get("endX"),
            p.get("endY"),
            p.get("angle"),
            arc_type=str(p.get("arcType", "DOT")),
        )
        if len(pts) < 2:
            continue
        cl = LineString(pts)
        poly = cl.buffer(width * 0.5, cap_style="round", quad_segs=6)
        if is_copper_layer(lid):
            tracks.append(
                TrackGeom(
                    record_id=rec.record_id or "",
                    layer_id=lid,
                    net_name=str(p.get("netName") or ""),
                    width_mil=width,
                    centerline=cl,
                    geom=poly,
                    kind="ARC",
                )
            )
        elif is_silkscreen_layer(lid):
            silk_graphics.append(
                SilkGraphicGeom(record_id=rec.record_id or "", layer_id=lid, geom=poly, filled=False)
            )

    # 5. Board-level POLY on copper or silkscreen layers (handles both single and nested subpaths)
    for rec in sec.get_records("POLY"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int) or lid == LayerId.OUTLINE:
            continue
        raw_path = p.get("path")
        if not isinstance(raw_path, list) or not raw_path:
            continue
        width = max(float(p.get("width") or 0.0), 4.0)
        subpaths = raw_path if isinstance(raw_path[0], list) else [raw_path]
        for sub_idx, sub in enumerate(subpaths):
            line = decode_single_path(sub, closed=False)
            if line is None or line.is_empty:
                continue
            poly = line.buffer(width * 0.5, cap_style="round", quad_segs=6)
            rec_key = f"{rec.record_id or ''}:{sub_idx}" if len(subpaths) > 1 else (rec.record_id or "")
            if is_copper_layer(lid) and isinstance(line, LineString):
                tracks.append(
                    TrackGeom(
                        record_id=rec_key,
                        layer_id=lid,
                        net_name=str(p.get("netName") or ""),
                        width_mil=width,
                        centerline=line,
                        geom=poly,
                        kind="POLY",
                    )
                )
            elif is_silkscreen_layer(lid):
                silk_graphics.append(
                    SilkGraphicGeom(record_id=rec_key, layer_id=lid, geom=poly, filled=False)
                )

    # 6. Board-level FILL on copper or silkscreen layers
    for rec in sec.get_records("FILL"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        poly = decode_complex_polygon(p.get("path"), mode="union")
        if poly is None or poly.is_empty:
            continue
        if is_copper_layer(lid):
            pours.append(
                PourGeom(
                    record_id=rec.record_id or "",
                    layer_id=lid,
                    net_name=str(p.get("netName") or ""),
                    order=0,
                    name="FILL",
                    outline_geom=poly,
                    copper_geom=poly,
                    has_cached_poured=True,
                )
            )
        elif is_silkscreen_layer(lid):
            silk_graphics.append(
                SilkGraphicGeom(record_id=rec.record_id or "", layer_id=lid, geom=poly, filled=True)
            )

    # 7. VIA
    for rec in sec.get_records("VIA"):
        p = rec.payload or {}
        cx = float(p.get("centerX") or 0.0)
        cy = float(p.get("centerY") or 0.0)
        dia = float(p.get("viaDiameter") or 0.0)
        hole_dia = float(p.get("holeDiameter") or 0.0)
        if dia <= 0:
            continue
        vias.append(
            ViaGeom(
                record_id=rec.record_id or "",
                net_name=str(p.get("netName") or ""),
                center_mil=(cx, cy),
                hole_diameter_mil=hole_dia,
                via_diameter_mil=dia,
                via_type=str(p.get("viaType") or "NORMAL"),
                geom=Point(cx, cy).buffer(dia * 0.5, quad_segs=10),
                hole_geom=Point(cx, cy).buffer(max(hole_dia * 0.5, 0.5), quad_segs=8),
            )
        )

    # 8. POUR + matched POURED + LAYER_FILL
    poured_by_pour_id: dict[str, list[dict[str, Any]]] = {}
    for rec in sec.get_records("POURED"):
        kid = parse_keyed_id(rec.record_id or "")
        if kid and len(kid) >= 2 and kid[0] == "POURED" and rec.payload:
            pf = rec.payload.get("pourFill")
            if isinstance(pf, list):
                poured_by_pour_id[str(kid[1])] = pf

    for rec in sec.get_records("POUR"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        outline = decode_complex_polygon(p.get("path"), mode="first_only")
        pf_items = poured_by_pour_id.get(rec.record_id or "")
        copper = _decode_poured_copper(outline, pf_items) if pf_items else None
        pours.append(
            PourGeom(
                record_id=rec.record_id or "",
                layer_id=lid,
                net_name=str(p.get("netName") or ""),
                order=int(p.get("order") or 0),
                name=str(p.get("name") or ""),
                outline_geom=outline,
                copper_geom=copper,
                has_cached_poured=copper is not None,
            )
        )

    for rec in sec.get_records("LAYER_FILL"):
        kid = parse_keyed_id(rec.record_id or "")
        lid = kid[1] if kid and len(kid) >= 2 and isinstance(kid[1], int) else None
        fills = (rec.payload or {}).get("fill")
        if lid is None or not isinstance(fills, list):
            continue
        for idx, item in enumerate(fills):
            if not isinstance(item, dict):
                continue
            poly = decode_complex_polygon(item.get("path"), mode="outer_holes")
            if poly is not None and not poly.is_empty:
                pours.append(
                    PourGeom(
                        record_id=f"{rec.record_id}:{item.get('id', idx)}",
                        layer_id=lid,
                        net_name=str(item.get("netName") or ""),
                        order=0,
                        name="LAYER_FILL",
                        outline_geom=poly,
                        copper_geom=poly,
                        has_cached_poured=True,
                    )
                )

    # 9. Silkscreen texts: STRING + visible ATTR on TopSilk / BottomSilk
    font_metrics = _index_embedded_fonts(doc)

    for rec in sec.get_records("STRING"):
        p = rec.payload or {}
        lid = p.get("layerId")
        text = str(p.get("text") or "")
        if not (isinstance(lid, int) and is_silkscreen_layer(lid) and text):
            continue
        fs_mil = round(float(p.get("fontSize") or 45.0), 2)
        ff = str(p.get("fontFamily") or "")
        exact_sz = font_metrics.get((text, ff, fs_mil))
        bbox = build_text_bbox(
            p,
            text,
            exact_size_mil=exact_sz,
            bottom_layer=(lid == LayerId.BOTTOM_SILK),
        )
        if bbox is None:
            continue
        silk_texts.append(
            SilkTextGeom(
                record_id=rec.record_id or "",
                source_type="STRING",
                layer_id=lid,
                text=text,
                x_mil=float(p["x"]),
                y_mil=float(p["y"]),
                angle_deg=float(p.get("angle") or 0.0) % 360.0,
                font_size_mil=float(p.get("fontSize") or 45.0),
                stroke_width_mil=float(p.get("strokeWidth") or 6.0),
                origin=str(p.get("origin") or "LEFT_BOTTOM"),
                mirror=bool(p.get("mirror", False)),
                geom=bbox,
            )
        )

    for rec in sec.get_records("ATTR"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not (isinstance(lid, int) and is_silkscreen_layer(lid)):
            continue
        key_vis = bool(p.get("keyVisible"))
        val_vis = bool(p.get("valueVisible"))
        if not (key_vis or val_vis):
            continue
        key = str(p.get("key") or "")
        val = str(p.get("value") or "")
        if key_vis and val_vis:
            text = f"{key}:{val}"
        elif val_vis:
            text = val
        else:
            text = key
        if not text:
            continue
        fs_mil = round(float(p.get("fontSize") or 45.0), 2)
        ff = str(p.get("fontFamily") or "")
        exact_sz = font_metrics.get((text, ff, fs_mil))
        bbox = build_text_bbox(
            p,
            text,
            exact_size_mil=exact_sz,
            bottom_layer=(lid == LayerId.BOTTOM_SILK),
        )
        if bbox is None:
            continue
        parent_id = str(p.get("parentId") or "") or None
        refdes = comp_attrs.get(parent_id, {}).get("Designator") if parent_id else None
        silk_texts.append(
            SilkTextGeom(
                record_id=rec.record_id or "",
                source_type="ATTR",
                layer_id=lid,
                text=text,
                x_mil=float(p["x"]),
                y_mil=float(p["y"]),
                angle_deg=float(p.get("angle") or 0.0) % 360.0,
                font_size_mil=float(p.get("fontSize") or 45.0),
                stroke_width_mil=float(p.get("strokeWidth") or 6.0),
                origin=str(p.get("origin") or "LEFT_BOTTOM"),
                mirror=bool(p.get("mirror", False)),
                geom=bbox,
                parent_id=parent_id,
                refdes=refdes,
                attr_key=key,
            )
        )

    # 10. REGION (keepout / constraint)
    for rec in sec.get_records("REGION"):
        p = rec.payload or {}
        lid = p.get("layerId")
        if not isinstance(lid, int):
            continue
        poly = decode_complex_polygon(p.get("path"), mode="first_only")
        if poly is None or poly.is_empty:
            continue
        regions.append(
            RegionGeom(
                record_id=rec.record_id or "",
                layer_id=lid,
                region_type=str(p.get("regionType") or "PROHIBIT"),
                prohibit_types=list(p.get("prohibitType") or []),
                geom=poly,
            )
        )

    # Compute overall board bounds in mil (prefer physical copper over silkscreen when board outline is absent
    # so silkscreen repositioning never shifts fallback board bounds or congestion grid origins).
    if board_outline is not None and not board_outline.is_empty:
        bounds_mil = board_outline.bounds
    else:
        copper_geoms = [
            g
            for g in (
                [p.geom for p in pads]
                + [t.geom for t in tracks]
                + [v.geom for v in vias]
                + [pr.copper_geom for pr in pours if pr.copper_geom is not None]
            )
            if not g.is_empty
        ]
        fallback_geoms = copper_geoms or [s.geom for s in silk_texts if not s.geom.is_empty]
        all_bounds = [g.bounds for g in fallback_geoms]
        if all_bounds:
            bounds_mil = (
                min(b[0] for b in all_bounds),
                min(b[1] for b in all_bounds),
                max(b[2] for b in all_bounds),
                max(b[3] for b in all_bounds),
            )
        else:
            bounds_mil = (0.0, 0.0, 1000.0, 1000.0)

    model = BoardModel(
        source_path=str(doc.path),
        title=sec.meta_title() or doc.path.stem,
        copper_layers=copper_layers,
        board_outline=board_outline,
        bounds_mil=bounds_mil,
        components=components,
        pads=pads,
        tracks=tracks,
        vias=vias,
        pours=pours,
        silk_texts=silk_texts,
        silk_graphics=silk_graphics,
        regions=regions,
        build_ms=(time.perf_counter() - t0) * 1000.0,
    )
    model.build_indexes()
    return model
