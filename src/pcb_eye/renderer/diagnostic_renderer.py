"""VLM Visual Prompting / Set-of-Mark diagnostic renderer (4 high-contrast presets + diff composer)."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import box

from pcb_eye.analyzers.decoupling import check_decoupling_loops
from pcb_eye.analyzers.models import AnalyzerResult, Finding
from pcb_eye.analyzers.return_path import check_return_path
from pcb_eye.analyzers.silkscreen import audit_silkscreen
from pcb_eye.analyzers.summary import ordered_copper_stackup
from pcb_eye.geometry.spatial_ir import BoardModel
from pcb_eye.parser.layers import LayerId, layer_name
from pcb_eye.parser.models import MIL_TO_MM, mil_to_mm, mm_to_mil
from pcb_eye.renderer.board_renderer import (
    WorldToCanvas,
    _choose_grid_step_mm,
    _draw_filled_geoms_with_holes,
    _draw_outline_geoms,
    load_font,
)

DIAGNOSTIC_PRESETS: tuple[str, ...] = (
    "silkscreen_audit",
    "return_path_audit",
    "power_loop_audit",
    "congestion_map",
)

# High-contrast VLM dark palette
_DIAG_BG = (8, 10, 14, 255)
_DIAG_SUBSTRATE = (14, 18, 24, 255)
_DIAG_GRID = (34, 42, 54, 255)
_DIAG_RULER = (176, 190, 208, 255)
_DIAG_HEADER = (238, 244, 252, 255)
_DIAG_OUTLINE = (245, 197, 66, 230)

_SILK_PAD_GRAY = (92, 102, 114, 220)
_SILK_VIA_RING = (76, 140, 152, 210)
_SILK_HOLE_DARK = (12, 14, 18, 255)
_SILK_BODY_YELLOW = (212, 184, 86, 150)
_SILK_OK_WHITE = (238, 244, 250, 235)
_SILK_BAD_RED_FILL = (255, 42, 72, 130)
_SILK_BAD_RED_EDGE = (255, 56, 86, 255)

_RET_REF_CYAN = (0, 206, 230, 115)
_RET_CONTEXT_GRAY = (64, 72, 84, 75)
_RET_TRACE_RED = (255, 46, 68, 245)
_RET_SPLIT_YELLOW = (255, 234, 0, 255)

_PWR_CONTEXT = (66, 74, 86, 75)
_PWR_POUR_FAINT = (52, 92, 116, 65)
_PWR_IC_ORANGE = (255, 144, 32, 235)
_PWR_CAP_GREEN = (42, 228, 108, 240)
_PWR_PATH_MAGENTA = (224, 64, 251, 255)
_PWR_GND_CYAN = (56, 189, 248, 240)

_BADGE_BG_ERR = (232, 36, 68, 255)
_BADGE_BG_WARN = (242, 158, 24, 255)
_BADGE_BG_INFO = (42, 132, 232, 255)


def _load_font(size: int, text: str = "") -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    return load_font(size, text)


@dataclass
class DiagnosticRenderResult:
    """Packaged diagnostic crop image + structured Set-of-Mark mapping for VLM consumers."""

    image: Image.Image
    preset: str
    roi_mm: list[float]
    markers: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_png_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.image.save(buf, format="PNG")
        return buf.getvalue()

    def save(self, out_path: str | Path) -> Path:
        target = Path(out_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(target, format="PNG")
        return target

    def metadata_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "image_size_px": [self.image.width, self.image.height],
            "roi_mm": self.roi_mm,
            "marker_count": len(self.markers),
            "markers": self.markers,
            "summary": self.summary,
        }


def _make_mapper_for_roi(
    roi_mm: tuple[float, float, float, float],
    size_px: int,
) -> WorldToCanvas:
    min_x = mm_to_mil(roi_mm[0])
    min_y = mm_to_mil(roi_mm[1])
    max_x = mm_to_mil(roi_mm[2])
    max_y = mm_to_mil(roi_mm[3])
    span_x = max(max_x - min_x, 20.0)
    span_y = max(max_y - min_y, 20.0)

    pad_left, pad_right, pad_top, pad_bottom = 64, 24, 44, 72
    avail_w = max(size_px - pad_left - pad_right, 256)
    avail_h = max(size_px - pad_top - pad_bottom, 256)
    scale = min(avail_w / span_x, avail_h / span_y)

    plot_w = max(math.ceil(span_x * scale), 128)
    plot_h = max(math.ceil(span_y * scale), 128)
    return WorldToCanvas(
        min_x_mil=min_x,
        min_y_mil=min_y,
        max_x_mil=max_x,
        max_y_mil=max_y,
        scale_px_per_mil=scale,
        pad_left=pad_left,
        pad_top=pad_top,
        width_px=plot_w + pad_left + pad_right,
        height_px=plot_h + pad_top + pad_bottom,
    )


def _clip_to_plot_frame(canvas: Image.Image, mapper: WorldToCanvas) -> None:
    """Clear the 4 outer chrome margins so geometry never bleeds over header, rulers, or legend."""
    draw = ImageDraw.Draw(canvas)
    x0 = mapper.pad_left
    y0 = mapper.pad_top
    x1 = mapper.width_px - 24
    y1 = mapper.height_px - 72
    draw.rectangle([0, 0, mapper.width_px, y0 - 1], fill=_DIAG_BG)
    draw.rectangle([0, y1 + 1, mapper.width_px, mapper.height_px], fill=_DIAG_BG)
    draw.rectangle([0, 0, x0 - 1, mapper.height_px], fill=_DIAG_BG)
    draw.rectangle([x1 + 1, 0, mapper.width_px, mapper.height_px], fill=_DIAG_BG)


def _draw_diag_chrome(
    canvas: Image.Image,
    mapper: WorldToCanvas,
    title: str,
    preset: str,
    legend_items: list[tuple[tuple[int, int, int, int], str]],
    *,
    draw_grid: bool = True,
    action_hint: str | None = None,
) -> None:
    draw = ImageDraw.Draw(canvas)
    font_hdr = _load_font(14)
    font_sm = _load_font(11)

    min_x_mm = mil_to_mm(mapper.min_x_mil)
    max_x_mm = mil_to_mm(mapper.max_x_mil)
    min_y_mm = mil_to_mm(mapper.min_y_mil)
    max_y_mm = mil_to_mm(mapper.max_y_mil)
    span_mm = max(max_x_mm - min_x_mm, max_y_mm - min_y_mm, 1.0)
    step_mm = _choose_grid_step_mm(span_mm)

    x0, y0 = mapper.to_px(mapper.min_x_mil, mapper.max_y_mil)
    x1, y1 = mapper.to_px(mapper.max_x_mil, mapper.min_y_mil)

    xv = math.ceil(min_x_mm / step_mm) * step_mm
    while xv <= max_x_mm + 1e-6:
        px, _ = mapper.to_px(mm_to_mil(xv), mapper.min_y_mil)
        if draw_grid:
            draw.line([(px, y0), (px, y1)], fill=_DIAG_GRID, width=1)
        draw.text((px - 12, y1 + 5), f"{xv:g}", fill=_DIAG_RULER, font=font_sm)
        xv += step_mm

    yv = math.ceil(min_y_mm / step_mm) * step_mm
    while yv <= max_y_mm + 1e-6:
        _, py = mapper.to_px(mapper.min_x_mil, mm_to_mil(yv))
        if draw_grid:
            draw.line([(x0, py), (x1, py)], fill=_DIAG_GRID, width=1)
        draw.text((6, py - 7), f"{yv:g}", fill=_DIAG_RULER, font=font_sm)
        yv += step_mm

    draw.rectangle([x0, y0, x1, y1], outline=(78, 92, 112, 255), width=1)
    draw.text(
        (14, 12),
        f"pcb-eye [{preset}] | {title} | grid={step_mm:g}mm | ROI=[{min_x_mm:.1f},{min_y_mm:.1f}]..[{max_x_mm:.1f},{max_y_mm:.1f}]mm",
        fill=_DIAG_HEADER,
        font=font_hdr,
    )

    # Color-coded legend bar along the bottom for zero-shot VLM clarity
    lx = float(mapper.pad_left)
    ly = float(mapper.height_px - 42)
    for swatch_color, label in legend_items:
        rgb = (swatch_color[0], swatch_color[1], swatch_color[2], 255)
        draw.rectangle([lx, ly + 1, lx + 12, ly + 13], fill=rgb, outline=(220, 228, 240, 255))
        draw.text((lx + 17, ly), label, fill=_DIAG_RULER, font=font_sm)
        lx += 28 + len(label) * 6.8
        if lx > mapper.width_px - 80:
            break

    # Actionable engineering fix hint bar along the very bottom
    if action_hint:
        hint_txt = f"Fix Hint: {action_hint}"
        font_hint = _load_font(11, hint_txt)
        max_w = max(mapper.width_px - mapper.pad_left - 24, 180)
        while len(hint_txt) > 24 and draw.textlength(hint_txt, font=font_hint) > max_w:
            hint_txt = hint_txt[:-4] + "..."
        draw.text(
            (mapper.pad_left, mapper.height_px - 22),
            hint_txt,
            fill=(255, 224, 118, 255),
            font=font_hint,
        )


def _rects_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad: float = 3.0,
) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def _draw_som_badge(
    draw: ImageDraw.ImageDraw,
    target_px: tuple[float, float],
    marker_num: int,
    severity: str,
    mapper: WorldToCanvas,
    *,
    tag_text: str | None = None,
    offset_idx: int = 0,
    occupied_rects: list[tuple[float, float, float, float]] | None = None,
) -> None:
    """Draw a high-contrast Set-of-Mark `#N` numbered badge with collision-avoiding leader placement."""
    tx, ty = target_px
    r = 13
    font_sm = _load_font(11, tag_text) if tag_text else None
    pill_w = max(draw.textlength(tag_text, font=font_sm) + 12, 42) if (tag_text and font_sm) else 0.0

    min_x = mapper.pad_left + 18.0
    max_x = mapper.width_px - 36.0
    min_y = mapper.pad_top + 18.0
    max_y = mapper.height_px - 86.0

    angles = (-45, -135, 45, 135, -90, 90, 0, 180)
    start_k = offset_idx % len(angles)
    ordered_angles = [angles[(start_k + i) % len(angles)] for i in range(len(angles))]
    dists = (28.0, 48.0, 70.0, 94.0)

    def _layout_at(cx: float, cy: float) -> tuple[float, float, float, float, tuple[float, float, float, float]]:
        bx_c = min(max(cx, min_x), max_x)
        by_c = min(max(cy, min_y), max_y)
        if pill_w > 0:
            px_c = bx_c + r + 5.0
            if px_c + pill_w > mapper.width_px - 10.0:
                px_c = bx_c - r - 5.0 - pill_w
            py_c = by_c - 9.0
            rect = (
                min(bx_c - r - 2.0, px_c),
                min(by_c - r - 2.0, py_c),
                max(bx_c + r + 2.0, px_c + pill_w),
                max(by_c + r + 2.0, py_c + 18.0),
            )
            return (bx_c, by_c, px_c, py_c, rect)
        rect = (bx_c - r - 2.0, by_c - r - 2.0, bx_c + r + 2.0, by_c + r + 2.0)
        return (bx_c, by_c, 0.0, 0.0, rect)

    chosen = _layout_at(
        tx + math.cos(math.radians(ordered_angles[0])) * dists[0],
        ty + math.sin(math.radians(ordered_angles[0])) * dists[0],
    )
    if occupied_rects is not None:
        best_overlap = float("inf")
        for dist in dists:
            found_clear = False
            for deg in ordered_angles:
                ang = math.radians(deg)
                cand = _layout_at(tx + math.cos(ang) * dist, ty + math.sin(ang) * dist)
                crect = cand[4]
                ov_count = sum(1 for o in occupied_rects if _rects_overlap(crect, o))
                if ov_count == 0:
                    chosen = cand
                    found_clear = True
                    break
                if ov_count < best_overlap:
                    best_overlap = ov_count
                    chosen = cand
            if found_clear:
                break
        occupied_rects.append(chosen[4])

    bx, by, pill_x, pill_y, _ = chosen

    bg = _BADGE_BG_ERR if severity == "error" else (_BADGE_BG_WARN if severity == "warning" else _BADGE_BG_INFO)
    # Target crosshair dot + leader line
    draw.line([(tx, ty), (bx, by)], fill=(255, 255, 255, 220), width=2)
    draw.ellipse([tx - 4, ty - 4, tx + 4, ty + 4], fill=bg, outline=(255, 255, 255, 255), width=1)

    label = f"#{marker_num}"
    font = _load_font(12)
    draw.ellipse([bx - r - 2, by - r - 2, bx + r + 2, by + r + 2], fill=(0, 0, 0, 230))
    draw.ellipse([bx - r, by - r, bx + r, by + r], fill=bg, outline=(255, 255, 255, 255), width=2)
    draw.text((bx - (7 if marker_num < 10 else 10), by - 7), label, fill=(255, 255, 255, 255), font=font)

    if tag_text and font_sm is not None:
        draw.rectangle(
            [pill_x, pill_y, pill_x + pill_w, pill_y + 18],
            fill=(14, 18, 26, 230),
            outline=bg,
            width=1,
        )
        draw.text((pill_x + 5, pill_y + 2), tag_text, fill=(248, 250, 252, 255), font=font_sm)


def _draw_dashed_polyline(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    color: tuple[int, int, int, int],
    *,
    width: int = 3,
    dash_px: float = 10.0,
    gap_px: float = 6.0,
) -> None:
    if len(pts) < 2:
        return
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-3:
            continue
        dx, dy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
        pos = 0.0
        while pos < seg_len:
            end = min(pos + dash_px, seg_len)
            draw.line(
                [(x0 + dx * pos, y0 + dy * pos), (x0 + dx * end, y0 + dy * end)],
                fill=color,
                width=width,
            )
            pos += dash_px + gap_px


def _draw_hatched_split_polyline(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    color: tuple[int, int, int, int],
    *,
    width: int = 5,
) -> None:
    """Draw a high-visibility yellow line with diagonal cross-hatches highlighting a return-path split."""
    if len(pts) < 2:
        return
    draw.line(pts, fill=color, width=width)
    # Add diagonal slash ticks every 10 px for unmistakable visual prominence
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 4.0:
            continue
        dx, dy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
        nx, ny = -dy, dx
        pos = 5.0
        while pos < seg_len - 2.0:
            cx, cy = x0 + dx * pos, y0 + dy * pos
            tick = 7.0
            draw.line(
                [
                    (cx - (nx + dx * 0.5) * tick, cy - (ny + dy * 0.5) * tick),
                    (cx + (nx + dx * 0.5) * tick, cy + (ny + dy * 0.5) * tick),
                ],
                fill=color,
                width=2,
            )
            pos += 10.0


def _resolve_roi_and_findings(
    model: BoardModel,
    audit_res: AnalyzerResult,
    *,
    finding_id: str | None = None,
    net_name: str | None = None,
    roi_mm: tuple[float, float, float, float] | None = None,
    max_markers: int = 12,
) -> tuple[tuple[float, float, float, float], list[Finding]]:
    findings = list(audit_res.findings)

    if finding_id:
        matched = [f for f in findings if f.finding_id.upper() == finding_id.strip().upper()]
        if not matched:
            raise ValueError(
                f"Finding '{finding_id}' not found in {audit_res.analyzer} "
                f"(available: {[f.finding_id for f in findings[:10]]})."
            )
        target = matched[0]
        r = roi_mm or tuple(target.roi_mm)
        # Include any nearby findings that also fall inside the ROI
        roi_box = box(mm_to_mil(r[0]), mm_to_mil(r[1]), mm_to_mil(r[2]), mm_to_mil(r[3]))
        visible = [target]
        for f in findings:
            if f.finding_id == target.finding_id:
                continue
            fx, fy = mm_to_mil(f.location_mm["x"]), mm_to_mil(f.location_mm["y"])
            if roi_box.contains(box(fx - 1, fy - 1, fx + 1, fy + 1)):
                visible.append(f)
        return ((float(r[0]), float(r[1]), float(r[2]), float(r[3])), visible[:max_markers])

    if net_name:
        net_findings = [
            f
            for f in findings
            if f.entities.get("net_name") == net_name or f.entities.get("power_net") == net_name
        ]
        if roi_mm is None:
            if net_findings:
                xs = [v for f in net_findings for v in (f.roi_mm[0], f.roi_mm[2])]
                ys = [v for f in net_findings for v in (f.roi_mm[1], f.roi_mm[3])]
                roi_mm = (min(xs), min(ys), max(xs), max(ys))
            else:
                net_geoms = [t.geom for t in model.tracks if t.net_name == net_name]
                if net_geoms:
                    minx = min(g.bounds[0] for g in net_geoms)
                    miny = min(g.bounds[1] for g in net_geoms)
                    maxx = max(g.bounds[2] for g in net_geoms)
                    maxy = max(g.bounds[3] for g in net_geoms)
                    roi_mm = (
                        mil_to_mm(minx) - 4.0,
                        mil_to_mm(miny) - 4.0,
                        mil_to_mm(maxx) + 4.0,
                        mil_to_mm(maxy) + 4.0,
                    )
        findings = net_findings or findings

    if roi_mm is None:
        if findings:
            # Focus tightly around top finding when none specified
            r0 = findings[0].roi_mm
            roi_mm = (float(r0[0]), float(r0[1]), float(r0[2]), float(r0[3]))
        else:
            bx0, by0, bx1, by1 = model.bounds_mil
            margin_mm = 2.0
            roi_mm = (
                mil_to_mm(bx0) - margin_mm,
                mil_to_mm(by0) - margin_mm,
                mil_to_mm(bx1) + margin_mm,
                mil_to_mm(by1) + margin_mm,
            )

    roi_box = box(mm_to_mil(roi_mm[0]), mm_to_mil(roi_mm[1]), mm_to_mil(roi_mm[2]), mm_to_mil(roi_mm[3]))
    in_roi = [
        f
        for f in findings
        if roi_box.intersects(
            box(
                mm_to_mil(f.location_mm["x"]) - 1.0,
                mm_to_mil(f.location_mm["y"]) - 1.0,
                mm_to_mil(f.location_mm["x"]) + 1.0,
                mm_to_mil(f.location_mm["y"]) + 1.0,
            )
        )
    ]
    return (roi_mm, (in_roi or findings)[:max_markers])


def _render_silkscreen_audit(
    model: BoardModel,
    *,
    finding_id: str | None,
    roi_mm: tuple[float, float, float, float] | None,
    size_px: int,
    layer: str = "both",
) -> DiagnosticRenderResult:
    audit_res = audit_silkscreen(model, layer=layer)
    resolved_roi, visible_findings = _resolve_roi_and_findings(
        model, audit_res, finding_id=finding_id, roi_mm=roi_mm
    )
    mapper = _make_mapper_for_roi(resolved_roi, size_px)
    canvas = Image.new("RGBA", (mapper.width_px, mapper.height_px), _DIAG_BG)

    if model.board_outline is not None:
        _draw_filled_geoms_with_holes(canvas, [model.board_outline], _DIAG_SUBSTRATE, mapper)

    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "silkscreen_audit",
        [
            (_SILK_PAD_GRAY, "Solder Mask Pads"),
            (_SILK_BODY_YELLOW, "Component Outline"),
            (_SILK_OK_WHITE, "Clean Silkscreen"),
            (_SILK_BAD_RED_EDGE, "Colliding Silkscreen"),
        ],
    )

    roi_box = box(mapper.min_x_mil, mapper.min_y_mil, mapper.max_x_mil, mapper.max_y_mil)
    focus_layers = {LayerId.TOP_SILK, LayerId.BOTTOM_SILK}
    if visible_findings and finding_id:
        primary_layer = visible_findings[0].layer
        focus_layers = {LayerId.BOTTOM_SILK} if primary_layer == "BottomSilk" else {LayerId.TOP_SILK}
    elif layer == "top":
        focus_layers = {LayerId.TOP_SILK}
    elif layer == "bottom":
        focus_layers = {LayerId.BOTTOM_SILK}

    # Pads (solder mask openings) & vias in gray
    pad_layers = {LayerId.MULTI}
    if LayerId.TOP_SILK in focus_layers:
        pad_layers.add(LayerId.TOP)
    if LayerId.BOTTOM_SILK in focus_layers:
        pad_layers.add(LayerId.BOTTOM)

    pad_masks = [p.solder_mask_geom for p in model.pads if p.layer_id in pad_layers and p.geom.intersects(roi_box)]
    if pad_masks:
        _draw_filled_geoms_with_holes(canvas, pad_masks, _SILK_PAD_GRAY, mapper)

    vias = [v for v in model.vias_index.query_geom(roi_box)]
    if vias:
        _draw_filled_geoms_with_holes(canvas, [v.geom for v in vias], _SILK_VIA_RING, mapper)
        _draw_filled_geoms_with_holes(canvas, [v.hole_geom for v in vias], _SILK_HOLE_DARK, mapper)

    # Component silkscreen graphics in pale yellow
    gfx = [g.geom for g in model.silk_graphics if g.layer_id in focus_layers and g.geom.intersects(roi_box)]
    if gfx:
        _draw_filled_geoms_with_holes(canvas, gfx, _SILK_BODY_YELLOW, mapper)

    # Collect ALL record IDs flagged as colliding (not capped to max_markers) so every bad label renders red
    bad_text_ids: set[str] = set()
    total_in_roi = 0
    for f in audit_res.findings:
        fx, fy = mm_to_mil(f.location_mm["x"]), mm_to_mil(f.location_mm["y"])
        if roi_box.intersects(box(fx - 1.0, fy - 1.0, fx + 1.0, fy + 1.0)):
            total_in_roi += 1
        tid = f.entities.get("text_record_id")
        if isinstance(tid, str):
            bad_text_ids.add(tid)
        for side_key in ("text_a", "text_b"):
            sub = f.entities.get(side_key)
            if isinstance(sub, dict) and isinstance(sub.get("record_id"), str):
                bad_text_ids.add(sub["record_id"])

    visible_texts = [
        t for t in model.silk_texts_index.query_geom(roi_box) if t.layer_id in focus_layers
    ]
    clean_texts = [t for t in visible_texts if t.record_id not in bad_text_ids]
    bad_texts = [t for t in visible_texts if t.record_id in bad_text_ids]

    draw = ImageDraw.Draw(canvas)

    if clean_texts:
        _draw_outline_geoms(draw, [t.geom for t in clean_texts], _SILK_OK_WHITE, mapper, width=2)
        for t in clean_texts:
            cx, cy = mapper.to_px(t.geom.centroid.x, t.geom.centroid.y)
            snippet = t.text[:14]
            font_txt = _load_font(12, snippet)
            tw = draw.textlength(snippet, font=font_txt)
            draw.text((cx - tw * 0.5, cy - 6), snippet, fill=_SILK_OK_WHITE, font=font_txt)

    if bad_texts:
        _draw_filled_geoms_with_holes(canvas, [t.geom for t in bad_texts], _SILK_BAD_RED_FILL, mapper)
        draw = ImageDraw.Draw(canvas)
        _draw_outline_geoms(draw, [t.geom for t in bad_texts], _SILK_BAD_RED_EDGE, mapper, width=3)
        for t in bad_texts:
            cx, cy = mapper.to_px(t.geom.centroid.x, t.geom.centroid.y)
            snippet = t.text[:16]
            font_txt = _load_font(12, snippet)
            tw = draw.textlength(snippet, font=font_txt)
            draw.text((cx - tw * 0.5, cy - 6), snippet, fill=(255, 255, 255, 255), font=font_txt)

    if model.board_outline is not None:
        _draw_outline_geoms(draw, [model.board_outline], _DIAG_OUTLINE, mapper, width=2)

    conflict_cnt = max(total_in_roi, len(visible_findings))
    silk_hint = (
        f"Run 'pcb-eye fix-silkscreen --dry-run' to relocate {conflict_cnt} colliding silkscreen text(s) into verified free space."
        if conflict_cnt > 0
        else "No silkscreen collisions in ROI."
    )
    _clip_to_plot_frame(canvas, mapper)
    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "silkscreen_audit",
        [
            (_SILK_PAD_GRAY, "Solder Mask Pads"),
            (_SILK_BODY_YELLOW, "Component Outline"),
            (_SILK_OK_WHITE, "Clean Silkscreen"),
            (_SILK_BAD_RED_EDGE, "Colliding Silkscreen"),
        ],
        draw_grid=False,
        action_hint=silk_hint,
    )
    draw = ImageDraw.Draw(canvas)

    markers: list[dict[str, Any]] = []
    occupied: list[tuple[float, float, float, float]] = []
    for idx, f in enumerate(visible_findings, start=1):
        px = mapper.to_px(mm_to_mil(f.location_mm["x"]), mm_to_mil(f.location_mm["y"]))
        tag = f"{f.entities.get('text') or f.finding_id} ({f.code.replace('SILK_', '')})"
        _draw_som_badge(
            draw,
            px,
            idx,
            f.severity,
            mapper,
            tag_text=tag,
            offset_idx=idx - 1,
            occupied_rects=occupied,
        )
        markers.append(
            {
                "marker": f"#{idx}",
                "finding_id": f.finding_id,
                "severity": f.severity,
                "code": f.code,
                "location_mm": f.location_mm,
                "summary": f.summary,
            }
        )

    return DiagnosticRenderResult(
        image=canvas,
        preset="silkscreen_audit",
        roi_mm=[round(v, 3) for v in resolved_roi],
        markers=markers,
        summary=audit_res.summary,
    )


def _render_return_path_audit(
    model: BoardModel,
    *,
    finding_id: str | None,
    net_name: str | None,
    roi_mm: tuple[float, float, float, float] | None,
    size_px: int,
) -> DiagnosticRenderResult:
    audit_res = check_return_path(model)
    resolved_roi, visible_findings = _resolve_roi_and_findings(
        model, audit_res, finding_id=finding_id, net_name=net_name, roi_mm=roi_mm
    )
    mapper = _make_mapper_for_roi(resolved_roi, size_px)
    canvas = Image.new("RGBA", (mapper.width_px, mapper.height_px), _DIAG_BG)

    if model.board_outline is not None:
        _draw_filled_geoms_with_holes(canvas, [model.board_outline], _DIAG_SUBSTRATE, mapper)

    # Determine primary signal layer and adjacent reference layer to isolate
    stackup = ordered_copper_stackup(model.copper_layers)
    sig_layer = LayerId.TOP
    ref_layer = stackup[1] if len(stackup) > 1 else LayerId.BOTTOM
    highlight_nets: set[str] = set()
    if net_name:
        highlight_nets.add(net_name)
    for f in visible_findings:
        n = f.entities.get("net_name")
        if isinstance(n, str):
            highlight_nets.add(n)

    if visible_findings:
        sig_name = visible_findings[0].entities.get("signal_layer")
        ref_name = visible_findings[0].entities.get("reference_layer")
        for lid in stackup:
            if layer_name(lid) == sig_name:
                sig_layer = lid
            if layer_name(lid) == ref_name:
                ref_layer = lid

    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "return_path_audit",
        [
            (_RET_REF_CYAN, f"Ref Plane ({layer_name(ref_layer)})"),
            (_RET_TRACE_RED, f"High-Speed Net ({layer_name(sig_layer)})"),
            (_RET_SPLIT_YELLOW, "Split / Void Crossing"),
        ],
    )

    roi_box = box(mapper.min_x_mil, mapper.min_y_mil, mapper.max_x_mil, mapper.max_y_mil)

    # 1. Reference plane copper in translucent bright cyan (holes show up pitch dark!)
    ref_pours = [
        p.copper_geom
        for p in model.pours
        if p.layer_id == ref_layer and p.copper_geom is not None and p.copper_geom.intersects(roi_box)
    ]
    if ref_pours:
        _draw_filled_geoms_with_holes(canvas, ref_pours, _RET_REF_CYAN, mapper)

    # 2. Faint context pads on signal layer
    ctx_pads = [
        p.geom for p in model.pads if p.layer_id in (sig_layer, LayerId.MULTI) and p.geom.intersects(roi_box)
    ]
    if ctx_pads:
        _draw_filled_geoms_with_holes(canvas, ctx_pads, _RET_CONTEXT_GRAY, mapper)

    # 2b. Subtle component refdes context in ROI so engineers/VLMs can orient immediately
    draw_ctx = ImageDraw.Draw(canvas)
    for comp in model.components:
        if comp.bbox is None or not comp.refdes or not comp.bbox.intersects(roi_box):
            continue
        _draw_outline_geoms(draw_ctx, [comp.bbox], (130, 145, 165, 95), mapper, width=1)
        cx, cy = mapper.to_px(comp.bbox.centroid.x, comp.bbox.centroid.y)
        draw_ctx.text((cx - 8, cy - 5), comp.refdes, fill=(185, 200, 218, 175), font=_load_font(10, comp.refdes))

    # 3. Target high-speed traces in blazing red
    hs_tracks = [
        t.geom
        for t in model.tracks
        if t.layer_id == sig_layer
        and (not highlight_nets or t.net_name in highlight_nets)
        and t.geom.intersects(roi_box)
    ]
    if hs_tracks:
        _draw_filled_geoms_with_holes(canvas, hs_tracks, _RET_TRACE_RED, mapper)

    # 4. Vias rendered with crisp white ring outlines
    draw = ImageDraw.Draw(canvas)
    for via in model.vias_index.query_geom(roi_box):
        vx, vy = mapper.to_px(via.center_mil[0], via.center_mil[1])
        vr = max(via.via_diameter_mil * 0.5 * mapper.scale_px_per_mil, 3.0)
        draw.ellipse([vx - vr, vy - vr, vx + vr, vy + vr], outline=(220, 232, 245, 190), width=1)

    # 5. Bright yellow hatched split overlays + transition-via halos (clipped to plot frame)
    badge_specs: list[tuple[tuple[float, float], int, str, str]] = []
    markers: list[dict[str, Any]] = []
    for idx, f in enumerate(visible_findings, start=1):
        coords_mm = f.metrics.get("split_coords_mm") or []
        if len(coords_mm) >= 2:
            pts_px = [mapper.to_px(mm_to_mil(pt[0]), mm_to_mil(pt[1])) for pt in coords_mm]
            _draw_hatched_split_polyline(draw, pts_px, _RET_SPLIT_YELLOW, width=5)

        px = mapper.to_px(mm_to_mil(f.location_mm["x"]), mm_to_mil(f.location_mm["y"]))
        if f.code in {"RETURN_PATH_REF_PLANE_CHANGE", "RETURN_PATH_MISSING_STITCH_VIA"}:
            # Highlight un-stitched transition via with a concentric bright yellow/magenta target ring
            draw.ellipse([px[0] - 11, px[1] - 11, px[0] + 11, px[1] + 11], outline=_RET_SPLIT_YELLOW, width=3)
            draw.ellipse([px[0] - 16, px[1] - 16, px[0] + 16, px[1] + 16], outline=_PWR_PATH_MAGENTA, width=2)
            net_lbl = str(f.entities.get("net_name", ""))
            if f.code == "RETURN_PATH_REF_PLANE_CHANGE":
                s_nets = f.entities.get("start_ref_nets") or ["?"]
                e_nets = f.entities.get("end_ref_nets") or ["?"]
                tag = f"{net_lbl} {s_nets[0]}->{e_nets[0]}"
            else:
                tag = f"{net_lbl} no-stitch"
        else:
            split_mm = f.metrics.get("split_length_mm")
            tag = f"{f.entities.get('net_name', '')} {split_mm:.2f}mm" if isinstance(split_mm, (int, float)) else f.finding_id
        badge_specs.append((px, idx, f.severity, tag))
        markers.append(
            {
                "marker": f"#{idx}",
                "finding_id": f.finding_id,
                "severity": f.severity,
                "code": f.code,
                "location_mm": f.location_mm,
                "summary": f.summary,
            }
        )

    if model.board_outline is not None:
        _draw_outline_geoms(draw, [model.board_outline], _DIAG_OUTLINE, mapper, width=2)

    ret_hint = str(visible_findings[0].metrics.get("fix_hint", "")) if visible_findings else None
    _clip_to_plot_frame(canvas, mapper)
    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "return_path_audit",
        [
            (_RET_REF_CYAN, f"Ref Plane ({layer_name(ref_layer)})"),
            (_RET_TRACE_RED, f"High-Speed Net ({layer_name(sig_layer)})"),
            (_RET_SPLIT_YELLOW, "Split / Plane Switch"),
        ],
        draw_grid=False,
        action_hint=ret_hint,
    )
    draw = ImageDraw.Draw(canvas)
    occupied: list[tuple[float, float, float, float]] = []
    for px, idx, sev, tag in badge_specs:
        _draw_som_badge(
            draw, px, idx, sev, mapper, tag_text=tag, offset_idx=idx - 1, occupied_rects=occupied
        )

    return DiagnosticRenderResult(
        image=canvas,
        preset="return_path_audit",
        roi_mm=[round(v, 3) for v in resolved_roi],
        markers=markers,
        summary={
            **audit_res.summary,
            "displayed_signal_layer": layer_name(sig_layer),
            "displayed_reference_layer": layer_name(ref_layer),
        },
    )


def _render_power_loop_audit(
    model: BoardModel,
    *,
    finding_id: str | None,
    net_name: str | None,
    roi_mm: tuple[float, float, float, float] | None,
    size_px: int,
) -> DiagnosticRenderResult:
    audit_res = check_decoupling_loops(model)
    resolved_roi, visible_findings = _resolve_roi_and_findings(
        model, audit_res, finding_id=finding_id, net_name=net_name, roi_mm=roi_mm, max_markers=6
    )
    mapper = _make_mapper_for_roi(resolved_roi, size_px)
    canvas = Image.new("RGBA", (mapper.width_px, mapper.height_px), _DIAG_BG)

    if model.board_outline is not None:
        _draw_filled_geoms_with_holes(canvas, [model.board_outline], _DIAG_SUBSTRATE, mapper)

    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "power_loop_audit",
        [
            (_PWR_IC_ORANGE, "IC Power Pin"),
            (_PWR_CAP_GREEN, "Decoupling Cap"),
            (_PWR_PATH_MAGENTA, "Power Path"),
            (_PWR_GND_CYAN, "GND Return Path"),
        ],
    )

    roi_box = box(mapper.min_x_mil, mapper.min_y_mil, mapper.max_x_mil, mapper.max_y_mil)

    # 1. Faint copper pours + context tracks/pads
    pours = [p.copper_geom for p in model.pours if p.copper_geom is not None and p.copper_geom.intersects(roi_box)]
    if pours:
        _draw_filled_geoms_with_holes(canvas, pours, _PWR_POUR_FAINT, mapper)

    ctx_tracks = [t.geom for t in model.tracks if t.geom.intersects(roi_box)]
    if ctx_tracks:
        _draw_filled_geoms_with_holes(canvas, ctx_tracks, _PWR_CONTEXT, mapper)

    ctx_pads = [p.geom for p in model.pads if p.geom.intersects(roi_box)]
    if ctx_pads:
        _draw_filled_geoms_with_holes(canvas, ctx_pads, (84, 94, 108, 120), mapper)

    # 2. Highlight target ICs (orange) and decoupling capacitors (green)
    ic_refdes_set = {str(f.entities.get("ic_refdes", "")) for f in visible_findings}
    cap_refdes_set = {str(f.entities.get("cap_refdes", "")) for f in visible_findings}

    ic_pads = [p.geom for p in model.pads if p.refdes in ic_refdes_set and p.geom.intersects(roi_box)]
    cap_pads = [p.geom for p in model.pads if p.refdes in cap_refdes_set and p.geom.intersects(roi_box)]
    if ic_pads:
        _draw_filled_geoms_with_holes(canvas, ic_pads, _PWR_IC_ORANGE, mapper)
    if cap_pads:
        _draw_filled_geoms_with_holes(canvas, cap_pads, _PWR_CAP_GREEN, mapper)

    draw = ImageDraw.Draw(canvas)
    font_lbl = _load_font(12)

    for comp in model.components:
        if comp.bbox is None or not comp.bbox.intersects(roi_box):
            continue
        if comp.refdes in ic_refdes_set:
            _draw_outline_geoms(draw, [comp.bbox], _PWR_IC_ORANGE, mapper, width=2)
            cx, cy = mapper.to_px(comp.bbox.centroid.x, comp.bbox.centroid.y)
            draw.text((cx - 10, cy - 6), comp.refdes, fill=_PWR_IC_ORANGE, font=font_lbl)
        elif comp.refdes in cap_refdes_set:
            _draw_outline_geoms(draw, [comp.bbox], _PWR_CAP_GREEN, mapper, width=2)
            cx, cy = mapper.to_px(comp.bbox.centroid.x, comp.bbox.centroid.y)
            draw.text((cx - 8, cy - 6), comp.refdes, fill=_PWR_CAP_GREEN, font=font_lbl)

    # 2b. Label exact IC power pins and decoupling capacitor pad numbers (e.g. U1.42, C7.1)
    font_pin = _load_font(10)
    target_ic_pins = {
        (str(f.entities.get("ic_refdes", "")), str(f.entities.get("ic_pad_num", "")))
        for f in visible_findings
    }
    for pad in model.pads:
        if not pad.geom.intersects(roi_box):
            continue
        if (pad.refdes, pad.pad_num) in target_ic_pins:
            px, py = mapper.to_px(pad.center_mil[0], pad.center_mil[1])
            lbl = f"{pad.refdes}.{pad.pad_num}"
            tw = draw.textlength(lbl, font=font_pin)
            draw.rectangle([px - tw / 2 - 2, py - 14, px + tw / 2 + 2, py - 2], fill=(16, 18, 24, 215))
            draw.text((px - tw / 2, py - 13), lbl, fill=(255, 224, 150, 255), font=font_pin)
        elif pad.refdes in cap_refdes_set and pad.pad_num:
            px, py = mapper.to_px(pad.center_mil[0], pad.center_mil[1])
            draw.text((px - 3, py - 5), pad.pad_num, fill=(10, 24, 14, 255), font=font_pin)

    # 3. Draw actual shortest routed power path (thick magenta) & GND return path (dashed cyan)
    badge_specs: list[tuple[tuple[float, float], int, str, str]] = []
    markers: list[dict[str, Any]] = []
    for idx, f in enumerate(visible_findings, start=1):
        pwr_pts = [mapper.to_px(mm_to_mil(pt[0]), mm_to_mil(pt[1])) for pt in f.metrics.get("power_path_coords_mm", [])]
        gnd_pts = [mapper.to_px(mm_to_mil(pt[0]), mm_to_mil(pt[1])) for pt in f.metrics.get("gnd_path_coords_mm", [])]
        if len(pwr_pts) >= 2:
            draw.line(pwr_pts, fill=_PWR_PATH_MAGENTA, width=5)
            # Subtle white straight-line reference between start and end
            _draw_dashed_polyline(draw, [pwr_pts[0], pwr_pts[-1]], (255, 255, 255, 160), width=1, dash_px=4, gap_px=4)
        if len(gnd_pts) >= 2:
            _draw_dashed_polyline(draw, gnd_pts, _PWR_GND_CYAN, width=4, dash_px=9, gap_px=5)

        px = mapper.to_px(mm_to_mil(f.location_mm["x"]), mm_to_mil(f.location_mm["y"]))
        loop_mm = f.metrics.get("total_loop_mm")
        est_nh = f.metrics.get("estimated_inductance_nh")
        ic_r = f.entities.get("ic_refdes", "")
        ic_p = f.entities.get("ic_pad_num", "")
        cap_r = f.entities.get("cap_refdes", "")
        pin_id = f"{ic_r}.{ic_p}" if ic_p else ic_r
        if isinstance(loop_mm, (int, float)) and isinstance(est_nh, (int, float)):
            tag = f"{pin_id}->{cap_r} {loop_mm:.1f}mm (~{est_nh:.1f}nH)"
        elif isinstance(loop_mm, (int, float)):
            tag = f"{pin_id}->{cap_r} {loop_mm:.1f}mm"
        elif f.code == "DECOUPLING_SHARED_CAP":
            tag = f"{cap_r} shared ({f.metrics.get('shared_ic_count', 2)} ICs)"
        elif f.code == "DECOUPLING_UNROUTED_GROUND":
            tag = f"{pin_id}->{cap_r} OPEN GND"
        elif f.code == "DECOUPLING_UNROUTED_POWER":
            tag = f"{pin_id} OPEN PWR"
        else:
            tag = f.finding_id
        badge_specs.append((px, idx, f.severity, tag))
        markers.append(
            {
                "marker": f"#{idx}",
                "finding_id": f.finding_id,
                "severity": f.severity,
                "code": f.code,
                "location_mm": f.location_mm,
                "summary": f.summary,
            }
        )

    if model.board_outline is not None:
        _draw_outline_geoms(draw, [model.board_outline], _DIAG_OUTLINE, mapper, width=2)

    pwr_hint = str(visible_findings[0].metrics.get("fix_hint", "")) if visible_findings else None
    _clip_to_plot_frame(canvas, mapper)
    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "power_loop_audit",
        [
            (_PWR_IC_ORANGE, "IC Power Pin"),
            (_PWR_CAP_GREEN, "Decoupling Cap"),
            (_PWR_PATH_MAGENTA, "Power Path"),
            (_PWR_GND_CYAN, "GND Return Path"),
        ],
        draw_grid=False,
        action_hint=pwr_hint,
    )
    draw = ImageDraw.Draw(canvas)
    occupied: list[tuple[float, float, float, float]] = []
    for px, idx, sev, tag in badge_specs:
        _draw_som_badge(
            draw, px, idx, sev, mapper, tag_text=tag, offset_idx=idx - 1, occupied_rects=occupied
        )

    return DiagnosticRenderResult(
        image=canvas,
        preset="power_loop_audit",
        roi_mm=[round(v, 3) for v in resolved_roi],
        markers=markers,
        summary=audit_res.summary,
    )


def _heat_rgba(norm: float) -> tuple[int, int, int, int]:
    """Map normalized density in [0, 1] to translucent Blue -> Cyan -> Yellow -> Red heatmap."""
    t = max(0.0, min(1.0, norm))
    if t < 0.08:
        return (0, 0, 0, 0)
    if t < 0.35:
        u = (t - 0.08) / 0.27
        return (int(20 + 20 * u), int(100 + 120 * u), 235, int(65 + 75 * u))
    if t < 0.65:
        u = (t - 0.35) / 0.30
        return (int(40 + 215 * u), int(220 + 20 * u), int(235 * (1.0 - u)), int(140 + 40 * u))
    u = (t - 0.65) / 0.35
    return (255, int(240 * (1.0 - u * 0.85)), int(24 * (1.0 - u)), int(180 + 45 * u))


def _render_congestion_map(
    model: BoardModel,
    *,
    roi_mm: tuple[float, float, float, float] | None,
    size_px: int,
    cell_mm: float = 2.5,
    top_hotspots: int = 5,
) -> DiagnosticRenderResult:
    # Grid-bin routing length + via + pad density using the exact same world-aligned grid as edge_congestion.py
    raw_bx0, raw_by0, bx1, by1 = model.bounds_mil
    if roi_mm is None:
        margin_mm = 2.0
        resolved_roi = (
            mil_to_mm(raw_bx0) - margin_mm,
            mil_to_mm(raw_by0) - margin_mm,
            mil_to_mm(bx1) + margin_mm,
            mil_to_mm(by1) + margin_mm,
        )
    else:
        resolved_roi = roi_mm

    mapper = _make_mapper_for_roi(resolved_roi, size_px)
    canvas = Image.new("RGBA", (mapper.width_px, mapper.height_px), _DIAG_BG)

    if model.board_outline is not None:
        _draw_filled_geoms_with_holes(canvas, [model.board_outline], _DIAG_SUBSTRATE, mapper)

    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "congestion_map",
        [
            ((36, 175, 235, 255), "Low Density"),
            ((255, 230, 40, 255), "Medium Density"),
            ((255, 48, 36, 255), "Congestion Hotspot"),
        ],
    )

    cell_mil = mm_to_mil(max(cell_mm, 0.5))
    bx0 = math.floor(raw_bx0 / cell_mil) * cell_mil
    by0 = math.floor(raw_by0 / cell_mil) * cell_mil
    cols = max(1, math.ceil((bx1 - bx0) / cell_mil))
    rows = max(1, math.ceil((by1 - by0) / cell_mil))
    scores: list[list[float]] = [[0.0 for _ in range(cols)] for _ in range(rows)]

    for trk in model.tracks:
        minx, miny, maxx, maxy = trk.geom.bounds
        c0 = max(0, int((minx - bx0) // cell_mil))
        c1 = min(cols - 1, int((maxx - bx0) // cell_mil))
        r0 = max(0, int((miny - by0) // cell_mil))
        r1 = min(rows - 1, int((maxy - by0) // cell_mil))
        weight = max(trk.centerline.length * MIL_TO_MM / max((c1 - c0 + 1) * (r1 - r0 + 1), 1), 0.2)
        for rr in range(r0, r1 + 1):
            for cc in range(c0, c1 + 1):
                scores[rr][cc] += weight

    for via in model.vias:
        cc = int((via.center_mil[0] - bx0) // cell_mil)
        rr = int((via.center_mil[1] - by0) // cell_mil)
        if 0 <= rr < rows and 0 <= cc < cols:
            scores[rr][cc] += 1.5

    for pad in model.pads:
        cc = int((pad.center_mil[0] - bx0) // cell_mil)
        rr = int((pad.center_mil[1] - by0) // cell_mil)
        if 0 <= rr < rows and 0 <= cc < cols:
            scores[rr][cc] += 0.6

    max_score = max((scores[r][c] for r in range(rows) for c in range(cols)), default=1.0)
    max_score = max(max_score, 1e-6)

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    ranked_cells: list[tuple[float, int, int]] = []

    for r in range(rows):
        for c in range(cols):
            val = scores[r][c]
            if val <= 0:
                continue
            ranked_cells.append((val, r, c))
            rgba = _heat_rgba(val / max_score)
            if rgba[3] == 0:
                continue
            wx0 = bx0 + c * cell_mil
            wy0 = by0 + r * cell_mil
            wx1 = min(wx0 + cell_mil, bx1)
            wy1 = min(wy0 + cell_mil, by1)
            px0, py0 = mapper.to_px(wx0, wy1)
            px1, py1 = mapper.to_px(wx1, wy0)
            odraw.rectangle([px0, py0, px1, py1], fill=rgba)

    canvas.alpha_composite(overlay)

    # Subtle trace/via wireframe on top so VLM sees physical layout underneath heatmap
    roi_box = box(mapper.min_x_mil, mapper.min_y_mil, mapper.max_x_mil, mapper.max_y_mil)
    tracks = [t.geom for t in model.tracks if t.geom.intersects(roi_box)]
    if tracks:
        _draw_filled_geoms_with_holes(canvas, tracks, (240, 244, 250, 55), mapper)

    draw = ImageDraw.Draw(canvas)
    if model.board_outline is not None:
        _draw_outline_geoms(draw, [model.board_outline], _DIAG_OUTLINE, mapper, width=2)

    # Pick non-adjacent top hotspots for Set-of-Mark #1..#K badges
    ranked_cells.sort(key=lambda item: item[0], reverse=True)
    chosen: list[tuple[float, int, int]] = []
    for val, r, c in ranked_cells:
        if len(chosen) >= top_hotspots:
            break
        if any(abs(r - pr) <= 1 and abs(c - pc) <= 1 for _, pr, pc in chosen):
            continue
        chosen.append((val, r, c))

    badge_specs: list[tuple[tuple[float, float], int, str, str]] = []
    markers: list[dict[str, Any]] = []
    for idx, (val, r, c) in enumerate(chosen, start=1):
        wx0 = bx0 + c * cell_mil
        wy0 = by0 + r * cell_mil
        wx1 = min(wx0 + cell_mil, bx1)
        wy1 = min(wy0 + cell_mil, by1)
        cx_mil, cy_mil = (wx0 + wx1) * 0.5, (wy0 + wy1) * 0.5
        px0, py0 = mapper.to_px(wx0, wy1)
        px1, py1 = mapper.to_px(wx1, wy0)
        draw.rectangle([px0, py0, px1, py1], outline=(255, 255, 255, 240), width=2)

        ratio = val / max_score
        sev = "error" if ratio >= 0.8 else "warning"
        badge_specs.append((mapper.to_px(cx_mil, cy_mil), idx, sev, f"score={val:.1f}"))
        markers.append(
            {
                "marker": f"#{idx}",
                "finding_id": f"CONG-{idx:03d}",
                "severity": sev,
                "code": "ROUTING_CONGESTION_HOTSPOT",
                "location_mm": {"x": round(mil_to_mm(cx_mil), 3), "y": round(mil_to_mm(cy_mil), 3)},
                "density_score": round(val, 2),
                "normalized_score": round(ratio, 3),
            }
        )

    cong_hint = (
        f"Inspect top congestion hotspot #1 ({markers[0]['location_mm']['x']}, {markers[0]['location_mm']['y']}) mm "
        f"with 'pcb-eye query' to fan out tracks or adjust placement."
        if markers
        else None
    )
    _clip_to_plot_frame(canvas, mapper)
    _draw_diag_chrome(
        canvas,
        mapper,
        model.title,
        "congestion_map",
        [
            ((36, 175, 235, 255), "Low Density"),
            ((255, 230, 40, 255), "Medium Density"),
            ((255, 48, 36, 255), "Congestion Hotspot"),
        ],
        draw_grid=False,
        action_hint=cong_hint,
    )
    draw = ImageDraw.Draw(canvas)
    occupied: list[tuple[float, float, float, float]] = []
    for px, idx, sev, tag in badge_specs:
        _draw_som_badge(
            draw, px, idx, sev, mapper, tag_text=tag, offset_idx=idx - 1, occupied_rects=occupied
        )

    return DiagnosticRenderResult(
        image=canvas,
        preset="congestion_map",
        roi_mm=[round(v, 3) for v in resolved_roi],
        markers=markers,
        summary={
            "grid_cell_mm": cell_mm,
            "grid_shape": [rows, cols],
            "max_density_score": round(max_score, 2),
            "hotspot_count": len(markers),
        },
    )


def render_diagnostic_view(
    model: BoardModel,
    *,
    preset: str = "silkscreen_audit",
    finding_id: str | None = None,
    net_name: str | None = None,
    roi_mm: tuple[float, float, float, float] | None = None,
    size_px: int = 1024,
    layer: str = "both",
) -> DiagnosticRenderResult:
    """Render a VLM-oriented Set-of-Mark diagnostic PNG crop + marker metadata."""
    if preset == "silkscreen_audit":
        return _render_silkscreen_audit(
            model, finding_id=finding_id, roi_mm=roi_mm, size_px=size_px, layer=layer
        )
    if preset == "return_path_audit":
        return _render_return_path_audit(
            model, finding_id=finding_id, net_name=net_name, roi_mm=roi_mm, size_px=size_px
        )
    if preset == "power_loop_audit":
        return _render_power_loop_audit(
            model, finding_id=finding_id, net_name=net_name, roi_mm=roi_mm, size_px=size_px
        )
    if preset == "congestion_map":
        return _render_congestion_map(model, roi_mm=roi_mm, size_px=size_px)
    raise ValueError(
        f"Unsupported diagnostic preset '{preset}'. Expected one of {DIAGNOSTIC_PRESETS}."
    )


def compose_before_after(
    before_img: Image.Image,
    after_img: Image.Image,
    *,
    title: str = "Before vs After",
    before_label: str = "BEFORE",
    after_label: str = "AFTER",
) -> Image.Image:
    """Compose a crisp side-by-side comparison PNG (used for dry-run / writeback previews)."""
    gap = 16
    top_bar = 44
    label_bar = 28
    h = max(before_img.height, after_img.height)
    w_total = before_img.width + after_img.width + gap * 3
    h_total = top_bar + label_bar + h + gap

    out = Image.new("RGBA", (w_total, h_total), _DIAG_BG)
    draw = ImageDraw.Draw(out)
    font_title = _load_font(16, title)
    font_before = _load_font(13, before_label)
    font_after = _load_font(13, after_label)

    draw.text((gap, 12), f"pcb-eye | {title}", fill=_DIAG_HEADER, font=font_title)
    draw.text((gap, top_bar + 4), before_label, fill=(255, 96, 108, 255), font=font_before)
    draw.text(
        (gap * 2 + before_img.width, top_bar + 4),
        after_label,
        fill=(56, 232, 124, 255),
        font=font_after,
    )

    y_img = top_bar + label_bar
    out.alpha_composite(before_img.convert("RGBA"), (gap, y_img))
    out.alpha_composite(after_img.convert("RGBA"), (gap * 2 + before_img.width, y_img))
    # Subtle divider line
    div_x = gap + before_img.width + gap // 2
    draw.line([(div_x, top_bar), (div_x, h_total - gap)], fill=(76, 90, 110, 255), width=2)
    return out
