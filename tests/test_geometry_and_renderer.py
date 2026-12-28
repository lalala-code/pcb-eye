"""Tests for Shapely path decoding, transforms, Spatial IR, STRtree, and Pillow renderer."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from shapely.geometry import Point

from pcb_eye.cli import main as cli_main
from pcb_eye.geometry import (
    build_board_model,
    build_pad_geometry,
    decode_complex_polygon,
    decode_single_path,
    tessellate_arc,
    transform_point,
)
from pcb_eye.parser import LayerId, parse_epcb2, parse_epcb2_text
from pcb_eye.renderer import render_board_image
from tests.test_parser_poc import CANONICAL_EPCB2


def test_tessellate_arc_cw_and_ccw() -> None:
    # Real board corner arc: (14.1, -130) -> (130, -14.1), angle=-90 (CW), center=(130, -130), r=115.9
    pts = tessellate_arc(14.1, -130.0, 130.0, -14.1, -90.0)
    assert len(pts) >= 18
    assert math.isclose(pts[0][0], 14.1, abs_tol=1e-6)
    assert math.isclose(pts[-1][1], -14.1, abs_tol=1e-6)
    mid = pts[len(pts) // 2]
    # Midpoint of CW top-left corner arc must be near (130 - r/sqrt2, -130 + r/sqrt2)
    expected_r = 115.9
    assert math.isclose(mid[0], 130.0 - expected_r / math.sqrt(2), abs_tol=1.0)
    assert math.isclose(mid[1], -130.0 + expected_r / math.sqrt(2), abs_tol=1.0)

    # Degenerate angles must return empty
    assert tessellate_arc(0, 0, 100, 0, 0.0) == []
    assert tessellate_arc(0, 0, 100, 0, 360.0) == []


def test_decode_rect_circle_and_outer_holes() -> None:
    # EasyEDA ["R", x, y, w, h, rot, r] has (x, y) as TOP-LEFT in Y-up coordinates
    rect = decode_single_path(["R", 0, 940, 1475, 940, 0, 0], closed=True)
    assert rect is not None
    assert rect.bounds == pytest.approx((0.0, 0.0, 1475.0, 940.0), abs=1e-4)

    circle = decode_single_path(["CIRCLE", 100, -50, 25], closed=True)
    assert circle is not None
    assert circle.area == pytest.approx(math.pi * 25.0**2, rel=0.02)

    # Outer square 100x100 minus inner 20x20 hole
    outer = [0, 0, "L", 100, 0, 100, 100, 0, 100, 0, 0]
    hole = [40, 40, "L", 40, 60, 60, 60, 60, 40, 40, 40]
    pour = decode_complex_polygon([outer, hole], mode="outer_holes")
    assert pour is not None
    assert pour.area == pytest.approx(10000.0 - 400.0, abs=1e-3)
    assert not pour.contains(Point(50, 50))
    assert pour.contains(Point(10, 10))


def test_verified_top_and_bottom_transforms() -> None:
    # Top component at (100, 200), angle=+90 CCW: (10, 0) -> (100, 210)
    gx, gy = transform_point(10.0, 0.0, 100.0, 200.0, 90.0, bottom=False)
    assert (gx, gy) == pytest.approx((100.0, 210.0), abs=1e-6)

    # Bottom component (verified on 26/26 real pads): flip local Y first, then CCW +angle
    # SOT23-5 pad 2 at (0, -45.42), angle=+90 -> flip Y => (0, +45.42) -> rot +90 => (-45.42, 0)
    bx, by = transform_point(0.0, -45.42, 1000.0, -2000.0, 90.0, bottom=True)
    assert (bx, by) == pytest.approx((954.58, -2000.0), abs=1e-6)


def test_build_pad_shapes() -> None:
    rect_pad, hole = build_pad_geometry(
        {
            "centerX": 10,
            "centerY": 20,
            "padAngle": 0,
            "defaultPad": {"padType": "RECT", "width": 40, "height": 20, "radius": 2},
            "hole": {"holeType": "ROUND", "width": 12, "height": 12},
        }
    )
    assert rect_pad is not None and hole is not None
    assert rect_pad.centroid.x == pytest.approx(10.0, abs=1e-4)
    assert rect_pad.centroid.y == pytest.approx(20.0, abs=1e-4)

    oval_pad, _ = build_pad_geometry(
        {
            "centerX": 0,
            "centerY": 0,
            "padAngle": 90,
            "defaultPad": {"padType": "OVAL", "width": 60, "height": 20},
            "hole": None,
        }
    )
    assert oval_pad is not None
    # After 90 deg rotation, height (~60) > width (~20)
    minx, miny, maxx, maxy = oval_pad.bounds
    assert (maxy - miny) > (maxx - minx) * 2.5


def test_board_model_strtree_and_render_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = parse_epcb2_text(CANONICAL_EPCB2)
    model = build_board_model(doc)

    summary = model.summary_mm()
    assert summary["width_mm"] == pytest.approx(25.4, abs=0.01)
    assert summary["height_mm"] == pytest.approx(25.4, abs=0.01)
    assert summary["within_jlc_10x10cm"] is True
    assert summary["counts"]["tracks"] == 1
    assert summary["counts"]["pours_with_copper"] == 1
    assert summary["counts"]["silk_texts"] == 2  # 1 STRING + 1 visible ATTR

    # STRtree spatial query must find the USB_DP trace on Top layer
    hits = model.tracks_by_layer[LayerId.TOP].query_bbox(150, 190, 250, 210)
    assert len(hits) == 1
    assert hits[0].net_name == "USB_DP"

    # Direct Pillow render
    img = render_board_image(model, preset="overview", max_dim_px=640, highlight_net="USB_DP")
    assert img.width > 100 and img.height > 100

    # CLI render smoke test
    epcb2 = tmp_path / "canonical.epcb2"
    out_png = tmp_path / "out.png"
    epcb2.write_text(CANONICAL_EPCB2, encoding="utf-8", newline="\n")
    code = cli_main(
        ["render", str(epcb2), "--preset", "top", "--size", "512", "--out", str(out_png), "--json"]
    )
    assert code == 0
    assert out_png.is_file() and out_png.stat().st_size > 1000
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"


def test_real_boards_geometry_and_render_if_fetched(tmp_path: Path) -> None:
    samples_root = Path(__file__).resolve().parents[1] / "benchmarks" / "samples"
    cases = [
        ("case-01-eprj3-example/pcb/PCB1.epcb2", 37.465, 23.876, 25, 2),
        ("case-02-ra6e2-mcu/pcb/PCB1.epcb2", 53.34, 22.86, 164, 6),
        ("case-03-rev3-4layer/pcb/PCB1.epcb2", 96.52, 49.53, 719, 4),
    ]
    present = [(samples_root / rel, w, h, pads, pours) for rel, w, h, pads, pours in cases if (samples_root / rel).is_file()]
    if not present:
        pytest.skip("Real benchmark boards not fetched; run `uv run python benchmarks/fetch_samples.py`")

    for pcb_path, exp_w, exp_h, exp_pads, exp_pours in present:
        model = build_board_model(parse_epcb2(pcb_path))
        s = model.summary_mm()
        assert s["width_mm"] == pytest.approx(exp_w, abs=0.1)
        assert s["height_mm"] == pytest.approx(exp_h, abs=0.1)
        assert s["counts"]["pads"] == exp_pads
        assert s["counts"]["pours_with_copper"] == exp_pours
        assert len(model.silk_texts_index) == s["counts"]["silk_texts"]

    # Smoke-render the 4-layer board ROI crop to verify fast sub-board rendering
    four_layer = samples_root / "case-03-rev3-4layer/pcb/PCB1.epcb2"
    if four_layer.is_file():
        model4 = build_board_model(parse_epcb2(four_layer))
        img = render_board_image(model4, preset="top", max_dim_px=640, roi_mm=(35.0, -45.0, 65.0, -25.0))
        out = tmp_path / "roi4.png"
        img.save(out)
        assert out.stat().st_size > 2000
