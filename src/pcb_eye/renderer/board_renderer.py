"""Zero-dependency Pillow 2D PCB renderer with true polygon holes and mm coordinate grid."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

from pcb_eye.geometry.spatial_ir import BoardModel
from pcb_eye.parser.layers import LayerId, is_copper_layer, layer_name
from pcb_eye.parser.models import mil_to_mm, mm_to_mil

# Color palette (R, G, B, A)
BG_COLOR = (14, 17, 23, 255)
BOARD_SUBSTRATE_COLOR = (23, 38, 30, 255)
GRID_COLOR = (38, 46, 58, 255)
RULER_TEXT_COLOR = (158, 172, 190, 255)
OUTLINE_COLOR = (245, 197, 66, 255)

LAYER_POUR_COLORS: dict[int, tuple[int, int, int, int]] = {
    LayerId.TOP: (196, 62, 62, 85),
    LayerId.BOTTOM: (56, 128, 214, 85),
    LayerId.INNER_1: (46, 184, 114, 95),
    LayerId.INNER_2: (224, 140, 48, 95),
    LayerId.INNER_3: (158, 92, 224, 95),
    LayerId.INNER_4: (48, 184, 204, 95),
}

LAYER_COPPER_COLORS: dict[int, tuple[int, int, int, int]] = {
    LayerId.TOP: (232, 82, 82, 225),
    LayerId.BOTTOM: (74, 152, 240, 225),
    LayerId.INNER_1: (62, 209, 134, 220),
    LayerId.INNER_2: (245, 166, 66, 220),
    LayerId.INNER_3: (180, 118, 245, 220),
    LayerId.INNER_4: (72, 206, 224, 220),
    LayerId.MULTI: (235, 194, 72, 240),
}

SILK_COLORS: dict[int, tuple[int, int, int, int]] = {
    LayerId.TOP_SILK: (240, 244, 248, 235),
    LayerId.BOTTOM_SILK: (102, 217, 239, 210),
}

SILK_TEXT_BOX_COLORS: dict[int, tuple[int, int, int, int]] = {
    LayerId.TOP_SILK: (255, 255, 255, 190),
    LayerId.BOTTOM_SILK: (102, 217, 239, 170),
}

VIA_COPPER_COLOR = (212, 220, 228, 240)
HOLE_COLOR = (12, 15, 20, 255)
HIGHLIGHT_NET_COLOR = (255, 240, 56, 255)
REGION_COLOR = (255, 92, 168, 70)

VALID_PRESETS = ("overview", "top", "bottom", "inner")

_LATIN_FONTS: tuple[str, ...] = (
    "segoeui.ttf",
    "arial.ttf",
    "DejaVuSans.ttf",
    "LiberationSans-Regular.ttf",
)
_CJK_FONTS: tuple[str, ...] = (
    "msyh.ttc",
    "NotoSansSC-VF.ttf",
    "simhei.ttf",
    "simsun.ttc",
    "PingFang.ttc",
    "NotoSansCJK-Regular.ttc",
    "wqy-zenhei.ttc",
)


@lru_cache(maxsize=64)
def _cached_font(size: int, prefer_cjk: bool) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidates = (_CJK_FONTS + _LATIN_FONTS) if prefer_cjk else (_LATIN_FONTS + _CJK_FONTS)
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def load_font(size: int, text: str = "") -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Load a crisp TrueType font, automatically switching to CJK fonts for non-ASCII labels."""
    prefer_cjk = any(ord(ch) > 127 for ch in text)
    return _cached_font(size, prefer_cjk)


@dataclass(slots=True)
class WorldToCanvas:
    """Affine mapper from EasyEDA Pro Y-up `mil` world coordinates to Pillow Y-down pixels."""

    min_x_mil: float
    min_y_mil: float
    max_x_mil: float
    max_y_mil: float
    scale_px_per_mil: float
    pad_left: int
    pad_top: int
    width_px: int
    height_px: int

    def to_px(self, x_mil: float, y_mil: float) -> tuple[float, float]:
        px = self.pad_left + (x_mil - self.min_x_mil) * self.scale_px_per_mil
        py = self.pad_top + (self.max_y_mil - y_mil) * self.scale_px_per_mil
        return (px, py)

    def ring_to_px(self, coords: Iterable[tuple[float, ...]]) -> list[tuple[float, float]]:
        return [self.to_px(pt[0], pt[1]) for pt in coords]


def _iter_polygons(geom: BaseGeometry | None) -> Iterable[Polygon]:
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Polygon):
        yield geom
    elif isinstance(geom, (MultiPolygon, GeometryCollection)):
        for sub in geom.geoms:
            yield from _iter_polygons(sub)


def _draw_filled_geoms_with_holes(
    canvas: Image.Image,
    geoms: Iterable[BaseGeometry],
    color: tuple[int, int, int, int],
    mapper: WorldToCanvas,
) -> None:
    """Composite Shapely polygons (preserving interior cutout holes) onto RGBA canvas."""
    r, g, b, alpha = color
    if alpha <= 0:
        return

    mask = Image.new("L", canvas.size, 0)
    mdraw = ImageDraw.Draw(mask)
    has_any = False

    for geom in geoms:
        for poly in _iter_polygons(geom):
            ext = mapper.ring_to_px(poly.exterior.coords)
            if len(ext) < 3:
                continue
            has_any = True
            mdraw.polygon(ext, fill=255)
            for hole in poly.interiors:
                h_pts = mapper.ring_to_px(hole.coords)
                if len(h_pts) >= 3:
                    mdraw.polygon(h_pts, fill=0)

    if not has_any:
        return

    if alpha < 255:
        mask = mask.point(lambda p: (p * alpha) // 255)

    solid = Image.new("RGBA", canvas.size, (r, g, b, 255))
    solid.putalpha(mask)
    canvas.alpha_composite(solid)


def _draw_outline_geoms(
    draw: ImageDraw.ImageDraw,
    geoms: Iterable[BaseGeometry],
    color: tuple[int, int, int, int],
    mapper: WorldToCanvas,
    width: int = 2,
) -> None:
    for geom in geoms:
        if isinstance(geom, LineString):
            pts = mapper.ring_to_px(geom.coords)
            if len(pts) >= 2:
                draw.line(pts, fill=color, width=width)
        else:
            for poly in _iter_polygons(geom):
                ext = mapper.ring_to_px(poly.exterior.coords)
                if len(ext) >= 2:
                    draw.line(ext, fill=color, width=width)
                for hole in poly.interiors:
                    h_pts = mapper.ring_to_px(hole.coords)
                    if len(h_pts) >= 2:
                        draw.line(h_pts, fill=color, width=max(1, width - 1))


def _choose_grid_step_mm(span_mm: float) -> float:
    for step in (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 25.0, 50.0):
        if span_mm / step <= 14:
            return step
    return 100.0


def _draw_mm_grid_and_rulers(
    canvas: Image.Image,
    mapper: WorldToCanvas,
    title: str,
    preset: str,
) -> None:
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    min_x_mm = mil_to_mm(mapper.min_x_mil)
    max_x_mm = mil_to_mm(mapper.max_x_mil)
    min_y_mm = mil_to_mm(mapper.min_y_mil)
    max_y_mm = mil_to_mm(mapper.max_y_mil)
    span_mm = max(max_x_mm - min_x_mm, max_y_mm - min_y_mm, 1.0)
    step_mm = _choose_grid_step_mm(span_mm)

    plot_x0, plot_y0 = mapper.to_px(mapper.min_x_mil, mapper.max_y_mil)
    plot_x1, plot_y1 = mapper.to_px(mapper.max_x_mil, mapper.min_y_mil)

    x_start = math.ceil(min_x_mm / step_mm) * step_mm
    x_val = x_start
    while x_val <= max_x_mm + 1e-6:
        px, _ = mapper.to_px(mm_to_mil(x_val), mapper.min_y_mil)
        draw.line([(px, plot_y0), (px, plot_y1)], fill=GRID_COLOR, width=1)
        label = f"{x_val:g}"
        draw.text((px - 10, plot_y1 + 6), label, fill=RULER_TEXT_COLOR, font=font)
        x_val += step_mm

    y_start = math.ceil(min_y_mm / step_mm) * step_mm
    y_val = y_start
    while y_val <= max_y_mm + 1e-6:
        _, py = mapper.to_px(mapper.min_x_mil, mm_to_mil(y_val))
        draw.line([(plot_x0, py), (plot_x1, py)], fill=GRID_COLOR, width=1)
        label = f"{y_val:g}"
        draw.text((8, py - 6), label, fill=RULER_TEXT_COLOR, font=font)
        y_val += step_mm

    draw.rectangle([plot_x0, plot_y0, plot_x1, plot_y1], outline=(62, 74, 92, 255), width=1)

    header = (
        f"pcb-eye | {title} | view={preset} | "
        f"grid={step_mm:g}mm | size={max_x_mm - min_x_mm:.1f}x{max_y_mm - min_y_mm:.1f}mm"
    )
    draw.text((12, 10), header, fill=(225, 232, 240, 255), font=font)


def _select_layers_for_preset(
    model: BoardModel, preset: str
) -> tuple[list[int], list[int]]:
    """Return `(copper_layers_to_draw_in_order, silkscreen_layers_to_draw)`."""
    inner_layers = [lid for lid in model.copper_layers if 15 <= lid <= 46]
    if preset == "top":
        return ([LayerId.TOP, LayerId.MULTI], [LayerId.TOP_SILK])
    if preset == "bottom":
        return ([LayerId.BOTTOM, LayerId.MULTI], [LayerId.BOTTOM_SILK])
    if preset == "inner":
        return ([*inner_layers, LayerId.MULTI], [])
    # overview: draw bottom -> inner -> top -> multi so Top stands out cleanly
    order = [LayerId.BOTTOM, *inner_layers, LayerId.TOP, LayerId.MULTI]
    return (order, [LayerId.BOTTOM_SILK, LayerId.TOP_SILK])


def _color_for_layer(layer_id: int, *, pour: bool = False) -> tuple[int, int, int, int]:
    table = LAYER_POUR_COLORS if pour else LAYER_COPPER_COLORS
    if layer_id in table:
        return table[layer_id]
    if is_copper_layer(layer_id):
        return (120, 190, 170, 90 if pour else 210)
    return (180, 180, 180, 180)


def render_board_image(
    model: BoardModel,
    *,
    preset: str = "overview",
    max_dim_px: int = 1600,
    roi_mm: tuple[float, float, float, float] | None = None,
    highlight_net: str | None = None,
    show_silk_text_labels: bool = True,
) -> Image.Image:
    """Render a `BoardModel` into an RGBA Pillow `Image`."""
    if preset not in VALID_PRESETS:
        raise ValueError(f"Unsupported render preset '{preset}'. Expected one of {VALID_PRESETS}.")

    if roi_mm is not None:
        min_x = mm_to_mil(roi_mm[0])
        min_y = mm_to_mil(roi_mm[1])
        max_x = mm_to_mil(roi_mm[2])
        max_y = mm_to_mil(roi_mm[3])
    else:
        bx0, by0, bx1, by1 = model.bounds_mil
        margin = max((bx1 - bx0), (by1 - by0), 100.0) * 0.04
        min_x, min_y, max_x, max_y = bx0 - margin, by0 - margin, bx1 + margin, by1 + margin

    span_x = max(max_x - min_x, 10.0)
    span_y = max(max_y - min_y, 10.0)

    pad_left, pad_right, pad_top, pad_bottom = 58, 24, 38, 34
    avail_w = max(max_dim_px - pad_left - pad_right, 256)
    avail_h = max(max_dim_px - pad_top - pad_bottom, 256)
    scale = min(avail_w / span_x, avail_h / span_y)

    plot_w = max(math.ceil(span_x * scale), 64)
    plot_h = max(math.ceil(span_y * scale), 64)
    width_px = plot_w + pad_left + pad_right
    height_px = plot_h + pad_top + pad_bottom

    mapper = WorldToCanvas(
        min_x_mil=min_x,
        min_y_mil=min_y,
        max_x_mil=max_x,
        max_y_mil=max_y,
        scale_px_per_mil=scale,
        pad_left=pad_left,
        pad_top=pad_top,
        width_px=width_px,
        height_px=height_px,
    )

    canvas = Image.new("RGBA", (width_px, height_px), BG_COLOR)
    _draw_mm_grid_and_rulers(canvas, mapper, model.title, preset)

    # 1. Board substrate silhouette
    if model.board_outline is not None and not model.board_outline.is_empty:
        _draw_filled_geoms_with_holes(canvas, [model.board_outline], BOARD_SUBSTRATE_COLOR, mapper)

    copper_order, silk_layers = _select_layers_for_preset(model, preset)

    # 2. Copper pours (cached POURED + LAYER_FILL + copper FILL)
    for lid in copper_order:
        if lid == LayerId.MULTI:
            continue
        pour_geoms = [
            p.copper_geom
            for p in model.pours
            if p.layer_id == lid and p.copper_geom is not None and not p.copper_geom.is_empty
        ]
        if pour_geoms:
            _draw_filled_geoms_with_holes(
                canvas, pour_geoms, _color_for_layer(lid, pour=True), mapper
            )

    # 3. Keepout / Prohibit regions (subtle tint)
    visible_copper_set = set(copper_order)
    region_geoms = [r.geom for r in model.regions if r.layer_id in visible_copper_set]
    if region_geoms:
        _draw_filled_geoms_with_holes(canvas, region_geoms, REGION_COLOR, mapper)

    # 4. Copper tracks & pads by layer order
    for lid in copper_order:
        color = _color_for_layer(lid, pour=False)
        layer_tracks = [t.geom for t in model.tracks if t.layer_id == lid]
        if layer_tracks:
            _draw_filled_geoms_with_holes(canvas, layer_tracks, color, mapper)
        layer_pads = [p.geom for p in model.pads if p.layer_id == lid]
        if layer_pads:
            _draw_filled_geoms_with_holes(canvas, layer_pads, color, mapper)

    # 5. Highlight specific net if requested
    if highlight_net:
        hl_geoms: list[BaseGeometry] = []
        hl_geoms.extend(t.geom for t in model.tracks if t.net_name == highlight_net)
        hl_geoms.extend(p.geom for p in model.pads if p.net_name == highlight_net)
        hl_geoms.extend(v.geom for v in model.vias if v.net_name == highlight_net)
        if hl_geoms:
            _draw_filled_geoms_with_holes(canvas, hl_geoms, HIGHLIGHT_NET_COLOR, mapper)

    # 6. Vias & drill holes (pad holes + via holes)
    if model.vias:
        _draw_filled_geoms_with_holes(canvas, [v.geom for v in model.vias], VIA_COPPER_COLOR, mapper)
    holes: list[BaseGeometry] = [v.hole_geom for v in model.vias]
    holes.extend(p.hole_geom for p in model.pads if p.hole_geom is not None)
    if holes:
        _draw_filled_geoms_with_holes(canvas, holes, HOLE_COLOR, mapper)

    # 7. Silkscreen graphics & text bboxes + labels
    draw = ImageDraw.Draw(canvas)
    font = load_font(11)
    for slid in silk_layers:
        scolor = SILK_COLORS.get(slid, (240, 240, 240, 220))
        gfx = [g.geom for g in model.silk_graphics if g.layer_id == slid]
        if gfx:
            _draw_filled_geoms_with_holes(canvas, gfx, scolor, mapper)

        tcolor = SILK_TEXT_BOX_COLORS.get(slid, (255, 255, 255, 180))
        texts = [t for t in model.silk_texts if t.layer_id == slid]
        if texts:
            _draw_outline_geoms(draw, [t.geom for t in texts], tcolor, mapper, width=1)
            if show_silk_text_labels:
                for st in texts:
                    cx, cy = mapper.to_px(st.geom.centroid.x, st.geom.centroid.y)
                    snippet = st.text[:14]
                    f_lbl = load_font(11, snippet)
                    tw = draw.textlength(snippet, font=f_lbl)
                    draw.text((cx - tw * 0.5, cy - 5), snippet, fill=scolor, font=f_lbl)

    # 8. Crisp board outline on top
    if model.board_outline is not None and not model.board_outline.is_empty:
        _draw_outline_geoms(draw, [model.board_outline], OUTLINE_COLOR, mapper, width=2)

    # Legend strip at bottom-right
    legend_parts = [f"{layer_name(lid)}" for lid in copper_order if lid != LayerId.MULTI]
    if highlight_net:
        legend_parts.append(f"HL:{highlight_net}")
    legend = "Layers: " + ", ".join(legend_parts)
    draw.text((pad_left, height_px - 16), legend, fill=RULER_TEXT_COLOR, font=font)

    return canvas


def render_board_to_file(
    model: BoardModel,
    out_path: str | Path,
    *,
    preset: str = "overview",
    max_dim_px: int = 1600,
    roi_mm: tuple[float, float, float, float] | None = None,
    highlight_net: str | None = None,
) -> Path:
    """Render a `BoardModel` and save it as a PNG file."""
    target = Path(out_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    img = render_board_image(
        model,
        preset=preset,
        max_dim_px=max_dim_px,
        roi_mm=roi_mm,
        highlight_net=highlight_net,
    )
    img.save(target, format="PNG")
    return target
