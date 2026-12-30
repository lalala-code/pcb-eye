"""Tests for SI plane-transition/stitching copper connectivity, void-avoiding decoupling geodesics,
error attribution, fingerprint/severity full-board diff guard, enhanced diagnostic renders, and BOM-safe setup-mcp."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import pytest
from shapely.geometry import LineString
from shapely.ops import unary_union

from pcb_eye.analyzers.decoupling import check_decoupling_loops
from pcb_eye.analyzers.return_path import check_return_path
from pcb_eye.bridge.mcp_setup import generate_mcp_setup
from pcb_eye.fixers.patcher import append_pcb_records, validate_patch_differential
from pcb_eye.fixers.silkscreen_fixer import compute_full_audit_diff, fix_silkscreen
from pcb_eye.geometry import build_board_model
from pcb_eye.parser import parse_epcb2, parse_epcb2_text
from pcb_eye.parser.models import MIL_TO_MM, mm_to_mil
from pcb_eye.renderer import render_diagnostic_view

_FP_CAP2 = (
    '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","client":"1f0f511a4641034c","uuid":"fp_cap2"}|\n'
    '{"type":"PAD","ticket":1,"id":"cp1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"1","centerX":0,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":30,"height":30,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|\n'
    '{"type":"PAD","ticket":1,"id":"cp2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"2","centerX":50,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":30,"height":30,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}'
)

_FP_IC3 = (
    '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","client":"1f0f511a4641034c","uuid":"fp_ic3"}|\n'
    '{"type":"PAD","ticket":1,"id":"p1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"1","centerX":0,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|\n'
    '{"type":"PAD","ticket":1,"id":"p2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"2","centerX":0,"centerY":-50,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|\n'
    '{"type":"PAD","ticket":1,"id":"p3"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"3","centerX":50,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}'
)


def _make_4layer_transition_epcb2(
    *,
    inner2_net: str,
    signal_net: str,
    add_gnd_stitch_via: bool = False,
    add_bridging_cap: bool = False,
    connect_bridging_cap: bool = False,
) -> str:
    """Build a valid 4-layer .epcb2 where a high-speed net transitions Top -> Bottom through a via."""
    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|',
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"SI_Transition_Test","source":"","zIndex":0}|',
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1000,1000,0,0]]}|',
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|',
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|',
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",15]"}||{"layerId":15,"layerType":"INNER","layerName":"Inner1","use":true,"show":true,"locked":false,"activeColor":"#00ff00","activateTransparency":1,"inactiveColor":"#00ff00","inactiveTransparency":1}|',
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",16]"}||{"layerId":16,"layerType":"INNER","layerName":"Inner2","use":true,"show":true,"locked":false,"activeColor":"#ff00ff","activateTransparency":1,"inactiveColor":"#ff00ff","inactiveTransparency":1}|',
        # Solid Inner1 GND pour (POURED uses 10-mil units -> 0..100 covers 0..1000 mil!)
        '{"type":"POUR","ticket":3,"id":"pour_i1"}||{"groupId":0,"layerId":15,"locked":false,"zIndex":-1,"netName":"GND","width":6,"name":"I1_GND","order":1,"path":[["R",0,1000,1000,1000,0,0]],"pourType":{"pourType":"SOLID","fineness":4},"keepIsland":false}|',
        '{"type":"POURED","ticket":3,"id":"[\\"POURED\\",\\"pour_i1\\"]"}||{"pourFill":[{"id":"pf1","strokeWidth":0,"fill":true,"path":[[0,0,"L",100,0,100,100,0,100,0,0]]}]}|',
        # Solid Inner2 pour (`GND` or `5V`)
        f'{{"type":"POUR","ticket":4,"id":"pour_i2"}}||{{"groupId":0,"layerId":16,"locked":false,"zIndex":-1,"netName":"{inner2_net}","width":6,"name":"I2_REF","order":1,"path":[["R",0,1000,1000,1000,0,0]],"pourType":{{"pourType":"SOLID","fineness":4}},"keepIsland":false}}|',
        '{"type":"POURED","ticket":4,"id":"[\\"POURED\\",\\"pour_i2\\"]"}||{"pourFill":[{"id":"pf2","strokeWidth":0,"fill":true,"path":[[0,0,"L",100,0,100,100,0,100,0,0]]}]}|',
        # High-speed signal on Top -> Via at (500, 500) -> Bottom
        f'{{"type":"LINE","ticket":5,"id":"t_top"}}||{{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"{signal_net}","startX":200,"startY":500,"endX":500,"endY":500,"width":8}}|',
        f'{{"type":"VIA","ticket":6,"id":"v_sig"}}||{{"groupId":0,"locked":false,"netName":"{signal_net}","ruleName":"Default","centerX":500,"centerY":500,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}}|',
        f'{{"type":"LINE","ticket":7,"id":"t_bot"}}||{{"groupId":0,"layerId":2,"locked":false,"zIndex":-1,"netName":"{signal_net}","startX":500,"startY":500,"endX":800,"endY":500,"width":8}}|',
    ]
    ticket = 8
    if add_gnd_stitch_via:
        # 40 mil ≈ 1.016 mm away from signal via (500, 500)
        lines.append(
            f'{{"type":"VIA","ticket":{ticket},"id":"v_stitch"}}||{{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":540,"centerY":500,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}}|'
        )
        ticket += 1
    if add_bridging_cap:
        # 2-pad capacitor C1 bridging inner2_net <-> GND ~1.27 mm away from (500, 500)
        lines.append(
            f'{{"type":"COMPONENT","ticket":{ticket},"id":"comp_c1"}}||{{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":525,"y":500,"angle":0,"attrs":{{}},"footprintPrimitives":true}}|'
        )
        lines.append(
            f'{{"type":"ATTR","ticket":{ticket},"id":"comp_c1_fp"}}||{{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}}|'
        )
        lines.append(
            f'{{"type":"ATTR","ticket":{ticket},"id":"comp_c1_des"}}||{{"parentId":"comp_c1","layerId":3,"x":550,"y":540,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}}|'
        )
        lines.append(
            f'{{"type":"PAD_NET","ticket":{ticket},"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}}||{{"padNet":"{inner2_net}","padLen":0}}|'
        )
        lines.append(
            f'{{"type":"PAD_NET","ticket":{ticket},"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}}||{{"padNet":"GND","padLen":0}}|'
        )
        if connect_bridging_cap:
            ticket += 1
            # Physically tie C1 pad 1 (525,500) to Inner2(`inner2_net`) and pad 2 (575,500) to Inner1(`GND`)
            lines.append(
                f'{{"type":"VIA","ticket":{ticket},"id":"v_cap_pwr"}}||{{"groupId":0,"locked":false,"netName":"{inner2_net}","ruleName":"Default","centerX":525,"centerY":500,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}}|'
            )
            lines.append(
                f'{{"type":"VIA","ticket":{ticket},"id":"v_cap_gnd"}}||{{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":575,"centerY":500,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}}|'
            )
        lines.append(_FP_CAP2)
    else:
        lines[-1] = lines[-1].rstrip("|")

    return "\n".join(lines)


def test_return_path_missing_stitch_via_and_stitch_resolution() -> None:
    """Top->Bottom transition between two GND planes requires a nearby connected GND stitching via."""
    raw_bad = _make_4layer_transition_epcb2(inner2_net="GND", signal_net="USB_DP", add_gnd_stitch_via=False)
    model_bad = build_board_model(parse_epcb2_text(raw_bad))
    res_bad = check_return_path(model_bad, stitch_radius_mm=2.5)
    stitch_findings = [f for f in res_bad.findings if f.code == "RETURN_PATH_MISSING_STITCH_VIA"]
    assert len(stitch_findings) == 1
    assert stitch_findings[0].entities["net_name"] == "USB_DP"
    assert stitch_findings[0].entities["reference_net"] == "GND"
    assert "fix_hint" in stitch_findings[0].metrics
    assert res_bad.summary["checked_layer_transitions"] >= 1

    # Diagnostic view renders cleanly with transition halo & Fix Hint banner
    diag = render_diagnostic_view(model_bad, preset="return_path_audit", finding_id=stitch_findings[0].finding_id)
    assert diag.image.width >= 300 and diag.image.height >= 300
    assert len(diag.markers) == 1

    # Adding a GND stitching via touching both planes 1.02 mm away eliminates the warning
    raw_good = _make_4layer_transition_epcb2(inner2_net="GND", signal_net="USB_DP", add_gnd_stitch_via=True)
    model_good = build_board_model(parse_epcb2_text(raw_good))
    res_good = check_return_path(model_good, stitch_radius_mm=2.5)
    assert not [f for f in res_good.findings if f.code == "RETURN_PATH_MISSING_STITCH_VIA"]


def test_return_path_ref_plane_change_requires_physical_cap_connectivity() -> None:
    """Floating nearby bridging cap MUST NOT silence RETURN_PATH_REF_PLANE_CHANGE; connected cap resolves it."""
    # 1. No bridging cap -> error
    raw_none = _make_4layer_transition_epcb2(inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=False)
    res_none = check_return_path(build_board_model(parse_epcb2_text(raw_none)), stitch_radius_mm=2.5)
    f_none = [f for f in res_none.findings if f.code == "RETURN_PATH_REF_PLANE_CHANGE"]
    assert len(f_none) == 1
    assert f_none[0].severity == "error"
    assert f_none[0].entities["start_ref_nets"] == ["GND"]
    assert f_none[0].entities["end_ref_nets"] == ["5V"]

    # 2. Floating/unconnected bridging cap (PAD_NET only, no vias/traces) -> STILL error + reported as unconnected!
    raw_float = _make_4layer_transition_epcb2(
        inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=True, connect_bridging_cap=False
    )
    res_float = check_return_path(build_board_model(parse_epcb2_text(raw_float)), stitch_radius_mm=2.5)
    f_float = [f for f in res_float.findings if f.code == "RETURN_PATH_REF_PLANE_CHANGE"]
    assert len(f_float) == 1
    assert f_float[0].entities["unconnected_nearby_caps"] == ["C1"]

    # 3. Physically connected bridging cap (with vias to both Inner1 GND & Inner2 5V) -> clean!
    raw_conn = _make_4layer_transition_epcb2(
        inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=True, connect_bridging_cap=True
    )
    res_conn = check_return_path(build_board_model(parse_epcb2_text(raw_conn)), stitch_radius_mm=2.5)
    assert not [f for f in res_conn.findings if f.code == "RETURN_PATH_REF_PLANE_CHANGE"]


def test_return_path_isolated_copper_island_still_flags_both_cap_and_stitch_via() -> None:
    """Bridging cap or stitching via tied only to an isolated same-layer copper island must NOT silence alerts."""
    from shapely.geometry import Point, box

    # Case A: Bridging cap connected to an isolated Inner1(GND) copper island separated by a slot
    raw_cap = _make_4layer_transition_epcb2(
        inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=True, connect_bridging_cap=True
    )
    raw_cap = raw_cap.replace('"x":525,"y":500', '"x":525,"y":560')
    for vx in (525, 575):
        raw_cap = raw_cap.replace(f'"centerX":{vx},"centerY":500', f'"centerX":{vx},"centerY":560')
    model_cap = build_board_model(parse_epcb2_text(raw_cap))
    for pour in model_cap.pours:
        for via in model_cap.vias:
            if via.net_name != pour.net_name and pour.copper_geom is not None:
                pour.copper_geom = pour.copper_geom.difference(Point(via.center_mil).buffer(18))
        if pour.net_name == "GND" and pour.copper_geom is not None:
            # Slice a vertical slot isolating the right-side island containing C1's GND via (x=575)
            pour.copper_geom = pour.copper_geom.difference(box(535, -5, 560, 1005))
    res_cap = check_return_path(model_cap, stitch_radius_mm=2.5)
    assert any(f.code == "RETURN_PATH_REF_PLANE_CHANGE" for f in res_cap.findings)

    # Case B: Same-net GND stitching via placed in an isolated Inner1(GND) island just 0.7mm away
    raw_st = _make_4layer_transition_epcb2(
        inner2_net="GND", signal_net="USB_DP", add_gnd_stitch_via=True
    )
    model_st = build_board_model(parse_epcb2_text(raw_st))
    for pour in model_st.pours:
        if pour.layer_id == 15 and pour.copper_geom is not None:
            # Narrow slot at x=512..528 isolates stitch via at x=540 from signal trace on x=200..500!
            pour.copper_geom = pour.copper_geom.difference(box(512, -5, 528, 1005))
    res_st = check_return_path(model_st, stitch_radius_mm=2.5)
    assert any(f.code == "RETURN_PATH_MISSING_STITCH_VIA" for f in res_st.findings)


def test_decoupling_unrouted_ground_emits_error_and_blocks_fake_loop() -> None:
    """Open GND return pad must emit DECOUPLING_UNROUTED_GROUND and never fabricate closed-loop metrics."""
    base = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"OpenGndTest","source":"","zIndex":0}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1000,1000,0,0]]}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|\n'
        '{"type":"COMPONENT","ticket":3,"id":"comp_u1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":300,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_fp"}||{"parentId":"comp_u1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_des"}||{"parentId":"comp_u1","layerId":3,"x":200,"y":360,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"3\\",\\"p3\\"]"}||{"padNet":"IO","padLen":0}|\n'
        '{"type":"COMPONENT","ticket":4,"id":"comp_c1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":400,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_c1_fp"}||{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_c1_des"}||{"parentId":"comp_c1","layerId":3,"x":225,"y":460,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"LINE","ticket":5,"id":"l_3v3"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":200,"startY":300,"endX":200,"endY":400,"width":8}|\n'
    )
    open_epcb2 = base + f"{_FP_IC3}|\n{_FP_CAP2}"
    res_open = check_decoupling_loops(build_board_model(parse_epcb2_text(open_epcb2)), max_loop_mm=8.0)
    assert [f.code for f in res_open.findings] == ["DECOUPLING_UNROUTED_GROUND"]
    assert res_open.findings[0].severity == "error"
    assert res_open.findings[0].metrics["total_loop_mm"] is None
    assert res_open.extra["all_measurements"] == []

    # Connecting GND track between U1.2 (200,250) and C1.2 (250,400) closes the loop cleanly (< 8 mm)
    closed_epcb2 = (
        base
        + '{"type":"LINE","ticket":6,"id":"l_gnd"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":200,"startY":250,"endX":250,"endY":400,"width":8}|\n'
        + f"{_FP_IC3}|\n{_FP_CAP2}"
    )
    res_closed = check_decoupling_loops(build_board_model(parse_epcb2_text(closed_epcb2)), max_loop_mm=8.0)
    assert not res_closed.findings
    assert len(res_closed.extra["all_measurements"]) == 1
    assert res_closed.extra["all_measurements"][0]["total_loop_mm"] > 5.0


def test_planar_t_junction_and_x_junction_copper_connectivity() -> None:
    """Mid-trace pad taps, T-junction stubs, and X-crossing traces must stay electrically connected."""
    # 1. Decoupling via continuous 3V3 bus + T-junction GND stubs + X-crossing trace
    tj_epcb2 = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"TJunc","source":"","zIndex":0}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1000,1000,0,0]]}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|\n'
        '{"type":"COMPONENT","ticket":3,"id":"comp_u1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_fp"}||{"parentId":"comp_u1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_des"}||{"parentId":"comp_u1","layerId":3,"x":200,"y":560,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"3\\",\\"p3\\"]"}||{"padNet":"IO","padLen":0}|\n'
        '{"type":"COMPONENT","ticket":4,"id":"comp_c1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":350,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_c1_fp"}||{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_c1_des"}||{"parentId":"comp_c1","layerId":3,"x":375,"y":560,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        # Continuous 3V3 bus (endpoints far away at x=50 and x=900 -> U1.1 and C1.1 sit mid-trace!)
        '{"type":"LINE","ticket":5,"id":"bus_3v3"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":50,"startY":500,"endX":900,"endY":500,"width":12}|\n'
        # Horizontal GND bus at y=420 + vertical stubs crossing it in an X/T junction!
        '{"type":"LINE","ticket":6,"id":"bus_gnd"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":50,"startY":420,"endX":900,"endY":420,"width":12}|\n'
        '{"type":"LINE","ticket":7,"id":"stub_u1_gnd"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":200,"startY":450,"endX":200,"endY":380,"width":12}|\n'
        '{"type":"LINE","ticket":8,"id":"stub_c1_gnd"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":400,"startY":500,"endX":400,"endY":420,"width":12}|\n'
        f"{_FP_IC3}|\n"
        f"{_FP_CAP2}"
    )
    res_tj = check_decoupling_loops(build_board_model(parse_epcb2_text(tj_epcb2)), max_loop_mm=20.0)
    assert not [f for f in res_tj.findings if f.code in {"DECOUPLING_UNROUTED_POWER", "DECOUPLING_UNROUTED_GROUND"}]
    assert len(res_tj.extra["all_measurements"]) == 1
    m = res_tj.extra["all_measurements"][0]
    assert 3.5 <= m["power_path_mm"] <= 4.1  # 150 mil = 3.81 mm
    assert 7.0 <= m["gnd_path_mm"] <= 8.5  # 30 + 200 + 80 = 310 mil ≈ 7.87 mm

    # 2. Bridging cap connected to Inner2(5V) via mid-trace T-junction on Top 5V bus -> resolves plane switch!
    raw = _make_4layer_transition_epcb2(
        inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=True, connect_bridging_cap=False
    )
    # Add continuous Top 5V bus tapping C1.1 (525,500) mid-trace to a 5V via at (600,500), plus direct GND via at C1.2 (575,500)
    extra_lines = (
        '{"type":"LINE","ticket":20,"id":"bus_5v"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"5V","startX":480,"startY":500,"endX":700,"endY":500,"width":10}|\n'
        '{"type":"VIA","ticket":21,"id":"v_5v_mid"}||{"groupId":0,"locked":false,"netName":"5V","ruleName":"Default","centerX":600,"centerY":500,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}|\n'
        '{"type":"VIA","ticket":22,"id":"v_gnd_c1"}||{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":575,"centerY":500,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}|\n'
    )
    patched = raw.replace('{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT"', extra_lines + '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT"', 1)
    res_ret = check_return_path(build_board_model(parse_epcb2_text(patched)), stitch_radius_mm=2.5)
    assert not [f for f in res_ret.findings if f.code == "RETURN_PATH_REF_PLANE_CHANGE"]


def test_decoupling_loop_area_inductance_and_shared_cap() -> None:
    """Decoupling analyzer reports loop_area_mm2, estimated_inductance_nh, fix_hint, and DECOUPLING_SHARED_CAP."""
    epcb2 = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"Decoupling_Shared_Test","source":"","zIndex":0}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1200,1000,0,0]]}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|\n'
        '{"type":"COMPONENT","ticket":3,"id":"comp_u1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_fp"}||{"parentId":"comp_u1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_des"}||{"parentId":"comp_u1","layerId":3,"x":200,"y":560,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"3\\",\\"p3\\"]"}||{"padNet":"SIG1","padLen":0}|\n'
        '{"type":"COMPONENT","ticket":4,"id":"comp_u2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":900,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_u2_fp"}||{"parentId":"comp_u2","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_u2_des"}||{"parentId":"comp_u2","layerId":3,"x":900,"y":560,"key":"Designator","value":"U2","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_u2\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_u2\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_u2\\",\\"3\\",\\"p3\\"]"}||{"padNet":"SIG2","padLen":0}|\n'
        '{"type":"COMPONENT","ticket":5,"id":"comp_c1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":550,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":5,"id":"comp_c1_fp"}||{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":5,"id":"comp_c1_des"}||{"parentId":"comp_c1","layerId":3,"x":575,"y":560,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"LINE","ticket":6,"id":"l_v1a"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":200,"startY":500,"endX":375,"endY":650,"width":12}|\n'
        '{"type":"LINE","ticket":6,"id":"l_v1b"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":375,"startY":650,"endX":550,"endY":500,"width":12}|\n'
        '{"type":"LINE","ticket":7,"id":"l_g1a"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":600,"startY":500,"endX":400,"endY":300,"width":12}|\n'
        '{"type":"LINE","ticket":7,"id":"l_g1b"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":400,"startY":300,"endX":200,"endY":450,"width":12}|\n'
        '{"type":"LINE","ticket":8,"id":"l_v2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":550,"startY":500,"endX":900,"endY":500,"width":12}|\n'
        '{"type":"LINE","ticket":8,"id":"l_g2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":600,"startY":500,"endX":900,"endY":450,"width":12}|\n'
        f"{_FP_IC3}|\n"
        f"{_FP_CAP2}"
    )
    model = build_board_model(parse_epcb2_text(epcb2))
    res = check_decoupling_loops(model, max_loop_mm=8.0)

    loop_findings = [f for f in res.findings if f.code in {"DECOUPLING_LONG_LOOP", "DECOUPLING_FAKE_CLOSE_LOOP"}]
    shared_findings = [f for f in res.findings if f.code == "DECOUPLING_SHARED_CAP"]

    assert len(loop_findings) == 2
    u1_finding = next(f for f in loop_findings if f.entities["ic_refdes"] == "U1")
    assert u1_finding.metrics["loop_area_mm2"] > 10.0
    assert u1_finding.metrics["estimated_inductance_nh"] > 10.0
    assert "fix_hint" in u1_finding.metrics

    assert len(shared_findings) == 1
    assert shared_findings[0].entities["cap_refdes"] == "C1"
    assert shared_findings[0].entities["shared_ics"] == ["U1", "U2"]
    assert shared_findings[0].metrics["shared_ic_count"] == 2
    assert res.summary["shared_cap_count"] == 1
    assert res.summary["worst_inductance_nh"] > 10.0

    # Default ROI includes all power & GND loop vertices
    x0, y0, x1, y1 = u1_finding.roi_mm
    for pt in (*u1_finding.metrics["power_path_coords_mm"], *u1_finding.metrics["gnd_path_coords_mm"]):
        assert x0 <= pt[0] <= x1 and y0 <= pt[1] <= y1

    diag = render_diagnostic_view(model, preset="power_loop_audit", finding_id=u1_finding.finding_id)
    assert diag.image.width >= 300 and diag.image.height >= 300
    assert len(diag.markers) >= 1


def test_decoupling_void_avoiding_geodesic_stays_inside_copper_and_roi() -> None:
    """GND pour shortest path must detour around copper voids (0.00 mm gap) and fit inside default ROI."""
    epcb2 = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"VoidGeodesic","source":"","zIndex":0}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1000,1000,0,0]]}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|\n'
        '{"type":"COMPONENT","ticket":3,"id":"comp_u1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":350,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_fp"}||{"parentId":"comp_u1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_des"}||{"parentId":"comp_u1","layerId":3,"x":200,"y":410,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"3\\",\\"p3\\"]"}||{"padNet":"IO","padLen":0}|\n'
        '{"type":"COMPONENT","ticket":4,"id":"comp_c1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":400,"y":350,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_c1_fp"}||{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_c1_des"}||{"parentId":"comp_c1","layerId":3,"x":425,"y":410,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"LINE","ticket":5,"id":"l_3v3"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":200,"startY":350,"endX":400,"endY":350,"width":12}|\n'
        # GND vias at U1.2 (200,300) and C1.2 (450,350) connected to Bottom slotted GND pour
        '{"type":"VIA","ticket":6,"id":"v_g1"}||{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":200,"centerY":300,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}|\n'
        '{"type":"VIA","ticket":7,"id":"v_g2"}||{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":450,"centerY":350,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}|\n'
        # Bottom GND pour with a large void/slot (270..380 x 180..650) right between the two vias
        '{"type":"POUR","ticket":8,"id":"gnd_slot"}||{"groupId":0,"layerId":2,"locked":false,"zIndex":-1,"netName":"GND","width":6,"name":"GND_S","order":1,"path":[["R",100,800,500,700,0,0]],"pourType":{"pourType":"SOLID","fineness":4},"keepIsland":false}|\n'
        '{"type":"POURED","ticket":8,"id":"[\\"POURED\\",\\"gnd_slot\\"]"}||{"pourFill":[{"id":"pf1","strokeWidth":0,"fill":true,"path":[[10,10,"L",60,10,60,80,10,80,10,10],[27,18,"L",38,18,38,65,27,65,27,18]]}]}|\n'
        f"{_FP_IC3}|\n"
        f"{_FP_CAP2}"
    )
    model = build_board_model(parse_epcb2_text(epcb2))
    res = check_decoupling_loops(model, max_loop_mm=8.0)
    f = next(x for x in res.findings if x.code in {"DECOUPLING_LONG_LOOP", "DECOUPLING_FAKE_CLOSE_LOOP"})

    # Straight chord between vias is ~6.48mm; detouring around the slot must exceed 8.0mm
    assert f.metrics["gnd_path_mm"] > 8.0
    # Verify 0.000 mm of the returned GND polyline falls outside parsed GND copper!
    gnd_geoms = [o.geom for o in (*model.tracks, *model.pads, *model.vias) if o.net_name == "GND"]
    gnd_geoms.extend(p.copper_geom for p in model.pours if p.net_name == "GND" and p.copper_geom is not None)
    gnd_union = unary_union(gnd_geoms)
    for a, b in pairwise(f.metrics["gnd_path_coords_mm"]):
        seg = LineString([(mm_to_mil(a[0]), mm_to_mil(a[1])), (mm_to_mil(b[0]), mm_to_mil(b[1]))])
        gap_mm = seg.difference(gnd_union).length * MIL_TO_MM
        assert gap_mm < 0.02, f"GND segment {a}->{b} crossed void by {gap_mm:.4f} mm"

    # Verify all loop vertices lie inside default ROI
    x0, y0, x1, y1 = f.roi_mm
    for pt in (*f.metrics["power_path_coords_mm"], *f.metrics["gnd_path_coords_mm"]):
        assert x0 <= pt[0] <= x1 and y0 <= pt[1] <= y1

    # Also verify real 4-layer board DEC-001 if fetched
    c03_pcb = Path(__file__).resolve().parents[1] / "benchmarks" / "samples" / "case-03-rev3-4layer" / "pcb" / "PCB1.epcb2"
    if c03_pcb.is_file():
        m3 = build_board_model(parse_epcb2(c03_pcb))
        f3 = next(
            x
            for x in check_decoupling_loops(m3).findings
            if x.entities.get("ic_refdes") == "U3" and x.entities.get("ic_pad_num") == "28"
        )
        g3 = [o.geom for o in (*m3.tracks, *m3.pads, *m3.vias) if o.net_name == "GND"]
        g3.extend(p.copper_geom for p in m3.pours if p.net_name == "GND" and p.copper_geom is not None)
        for a, b in pairwise(f3.metrics["gnd_path_coords_mm"]):
            seg = LineString([(mm_to_mil(a[0]), mm_to_mil(a[1])), (mm_to_mil(b[0]), mm_to_mil(b[1]))])
            fp = unary_union([g for g in g3 if g.intersects(seg)])
            gap_mm = seg.difference(fp).length * MIL_TO_MM if not fp.is_empty else seg.length * MIL_TO_MM
            assert gap_mm < 0.02
        rx0, ry0, rx1, ry1 = f3.roi_mm
        for pt in (*f3.metrics["power_path_coords_mm"], *f3.metrics["gnd_path_coords_mm"]):
            assert rx0 <= pt[0] <= rx1 and ry0 <= pt[1] <= ry1


def test_differential_validator_error_attribution_and_no_doc_type_mismatch() -> None:
    """Multi-section .epcb2 validation avoids spurious EXPECTED_DOC_TYPE_MISMATCH and reports attribution."""
    multi_section = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"MultiSec","source":"","zIndex":0}|\n'
        '{"type":"STRING","ticket":2,"id":"s1"}||{"groupId":0,"layerId":3,"locked":false,"zIndex":-1,"x":100,"y":100,"text":"R1","fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false}|\n'
        f"{_FP_CAP2}"
    )
    patched, inserted = append_pcb_records(
        multi_section,
        [
            (
                "STRING",
                "s1",
                {
                    "groupId": 0,
                    "layerId": 3,
                    "locked": False,
                    "zIndex": -1,
                    "x": 160,
                    "y": 140,
                    "text": "R1",
                    "fontFamily": "default",
                    "fontSize": 40,
                    "strokeWidth": 6,
                    "bold": False,
                    "italic": False,
                    "origin": "LEFT_BOTTOM",
                    "angle": 0,
                    "reverse": False,
                    "expansion": 0,
                    "mirror": False,
                },
            )
        ],
    )
    val = validate_patch_differential(multi_section, patched, inserted)
    if val["validator_available"]:
        assert val["passed"] is True
        assert val["new_error_delta"] <= 0
        assert "validator_engine" in val
        assert "before_warnings" in val and "after_warnings" in val
        assert "before_errors_by_code" in val and "after_errors_by_code" in val
        attr = val["error_attribution"]
        assert attr["inserted_by_pcb_eye"] == 0
        assert "EXPECTED_DOC_TYPE_MISMATCH" not in val["after_errors_by_code"]


def test_fix_silkscreen_full_audit_diff_zero_regression_and_fingerprint_guard(tmp_path: Path) -> None:
    """full_audit_diff detects zero regression on clean fix AND catches swapped findings or severity escalation."""
    proj = tmp_path / "silk_diff_proj"
    pcb_dir = proj / "pcb"
    pcb_dir.mkdir(parents=True)
    epcb2 = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"DiffGuard","source":"","zIndex":0}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,600,800,600,0,0]]}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|\n'
        '{"type":"COMPONENT","ticket":3,"id":"comp_r1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":400,"y":300,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_r1_fp"}||{"parentId":"comp_r1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_r1_des"}||{"parentId":"comp_r1","layerId":3,"x":400,"y":300,"key":"Designator","value":"R1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_r1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"N1","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_r1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"N2","padLen":0}|\n'
        f"{_FP_CAP2}"
    )
    (pcb_dir / "PCB1.epcb2").write_text(epcb2, encoding="utf-8", newline="\n")

    res = fix_silkscreen(proj, mode="dry_run", layer="top")
    assert res["status"] == "dry_run_ready"
    assert res["conflicts_before"] >= 1
    assert res["conflicts_after"] == 0

    diff = res["full_audit_diff"]
    assert diff["non_silkscreen_regression"] is False
    for chk in ("summary", "silkscreen", "return_path", "decoupling", "edge_congestion"):
        assert chk in diff
        if chk != "silkscreen":
            assert diff[chk]["delta"] == 0
            assert diff[chk]["added"] == 0
            assert diff[chk]["severity_escalated"] == 0
    assert diff["silkscreen"]["delta"] < 0
    assert diff["silkscreen"]["removed"] >= 1

    # Fingerprint identity & severity regression tests even when total finding count stays identical (delta == 0)!
    base_audit = {
        "total_findings": 1,
        "results": {
            "summary": {"finding_count": 0, "findings": []},
            "silkscreen": {"finding_count": 0, "findings": []},
            "return_path": {
                "finding_count": 1,
                "findings": [
                    {
                        "code": "RETURN_PATH_VOID",
                        "severity": "warning",
                        "layer": "Top",
                        "entities": {"net_name": "USB_DM", "signal_layer": "Top"},
                        "location_mm": {"x": 10.0, "y": 20.0},
                    }
                ],
            },
            "decoupling": {"finding_count": 0, "findings": []},
            "edge_congestion": {"finding_count": 0, "findings": []},
        },
    }
    # Case A: 1 old finding replaced by 1 different new finding -> count delta=0, MUST still flag regression!
    swapped = copy.deepcopy(base_audit)
    swapped["results"]["return_path"]["findings"][0]["entities"]["net_name"] = "SPI_CLK"
    d_swap = compute_full_audit_diff(base_audit, swapped)
    assert d_swap["return_path"]["delta"] == 0
    assert d_swap["return_path"]["added"] == 1
    assert d_swap["non_silkscreen_regression"] is True

    # Case B: Same finding escalated warning -> error -> count delta=0, MUST still flag regression!
    escalated = copy.deepcopy(base_audit)
    escalated["results"]["return_path"]["findings"][0]["severity"] = "error"
    d_esc = compute_full_audit_diff(base_audit, escalated)
    assert d_esc["return_path"]["delta"] == 0
    assert d_esc["return_path"]["severity_escalated"] == 1
    assert d_esc["non_silkscreen_regression"] is True


def test_setup_mcp_bom_and_corrupt_json_safety_and_cli(tmp_path: Path) -> None:
    """setup-mcp handles UTF-8 BOM without losing servers, refuses corrupt JSON overwrite, and runs via CLI."""
    # 1. Cursor safe merge with UTF-8 BOM (`utf-8-sig`) preserving existing servers
    cursor_cfg = tmp_path / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    cursor_cfg.write_text(
        json.dumps({"mcpServers": {"existing-tool": {"command": "echo", "args": ["ok"]}}}),
        encoding="utf-8-sig",
    )
    res_cursor = generate_mcp_setup("cursor", config_path=cursor_cfg, write=True)
    assert res_cursor["written"] is True
    loaded = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "existing-tool" in loaded["mcpServers"]
    assert "pcb-eye" in loaded["mcpServers"]

    # 2. Corrupt JSON config MUST raise ValueError and MUST NOT overwrite the original file!
    bad_cfg = tmp_path / ".cursor" / "broken_mcp.json"
    bad_raw = '{"mcpServers": {"keep-me": {"command": "x"}'  # truncated JSON
    bad_cfg.write_text(bad_raw, encoding="utf-8")
    with pytest.raises(ValueError, match="refusing to overwrite"):
        generate_mcp_setup("cursor", config_path=bad_cfg, write=True)
    assert bad_cfg.read_text(encoding="utf-8") == bad_raw

    # 3. Codex TOML idempotent write (including BOM-prefixed existing file)
    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text("[mcp_servers.other]\ncommand = \"echo\"\n", encoding="utf-8-sig")
    res_codex1 = generate_mcp_setup("codex", config_path=codex_cfg, write=True)
    assert res_codex1["written"] is True
    txt1 = codex_cfg.read_text(encoding="utf-8")
    assert "[mcp_servers.other]" in txt1
    assert "[mcp_servers.pcb-eye]" in txt1
    res_codex2 = generate_mcp_setup("codex", config_path=codex_cfg, write=True)
    assert res_codex2["written"] is False
    assert codex_cfg.read_text(encoding="utf-8") == txt1

    # 4. Claude Code & JSON modes + CLI smoke test
    res_claude = generate_mcp_setup("claude-code")
    assert "claude mcp add pcb-eye" in res_claude["command"]
    res_json = generate_mcp_setup("json")
    assert "pcb-eye" in res_json["config"]["mcpServers"]

    proc = subprocess.run(
        [sys.executable, "-m", "pcb_eye.cli", "setup-mcp", "--client", "json", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["client"] == "json"
    assert "pcb-eye" in cli_payload["config"]["mcpServers"]


def test_setup_mcp_wheel_fallback_and_quoted_codex_toml(tmp_path: Path) -> None:
    """When run outside a source checkout (e.g. wheel install), setup-mcp falls back to `pcb-eye mcp`."""
    non_repo = tmp_path / "site_packages_sim"
    non_repo.mkdir()

    res_json = generate_mcp_setup("json", repo_root=non_repo)
    assert res_json["entry"] == {"command": "pcb-eye", "args": ["mcp"]}
    assert res_json["skill_path"] is None

    res_claude = generate_mcp_setup("claude-code", repo_root=non_repo)
    assert res_claude["command"] == "claude mcp add pcb-eye -- pcb-eye mcp"

    # Codex TOML already using quoted key `[mcp_servers."pcb-eye"]` must not be duplicated
    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    original = '[mcp_servers."pcb-eye"]\ncommand = "pcb-eye"\nargs = ["mcp"]\n'
    codex_cfg.write_text(original, encoding="utf-8")
    res_codex = generate_mcp_setup("codex", repo_root=non_repo, config_path=codex_cfg, write=True)
    assert res_codex["written"] is False
    assert codex_cfg.read_text(encoding="utf-8") == original


def test_discover_project_demotes_cbb_reuse_blocks(tmp_path: Path) -> None:
    """Reuse blocks declared in `profile.blockSymbols` (e.g. `CBB1.epcb2`) sort after main PCBs."""
    from pcb_eye.parser import discover_project

    proj_dir = tmp_path / "demo_proj"
    pcb_dir = proj_dir / "pcb"
    pcb_dir.mkdir(parents=True)
    (pcb_dir / "CBB1.epcb2").write_text("", encoding="utf-8")
    (pcb_dir / "PCB1.epcb2").write_text("", encoding="utf-8")
    (proj_dir / "demo_proj.eprj3").write_text(
        json.dumps(
            {
                "name": "demo_proj",
                "profile": {
                    "blockSymbols": {"blk1": {"title": "CBB1", "docType": 17}},
                    "pcbs": {"p1": {"title": "PCB1"}, "p2": {"title": "CBB1"}},
                },
            }
        ),
        encoding="utf-8",
    )

    layout = discover_project(proj_dir)
    assert [p.name for p in layout.pcb_files] == ["PCB1.epcb2", "CBB1.epcb2"]


def test_industrial_motherboard_power_and_ground_net_classification() -> None:
    """Power/ground rail matchers handle +3V3_DUAL/+VCCCORE/GND_AUD while excluding sense/enable pins."""
    from pcb_eye.analyzers.decoupling import is_ground_net, is_power_net

    for rail in ("+3V3_DUAL", "+5V_DUAL", "+VCCCORE", "+VCCPRIM_1P8V", "+3.3VA", "+VPP", "P3V3_S5", "VDDQ"):
        assert is_power_net(rail), f"Expected power rail: {rail}"
    for sig in ("VCC_SENSE", "5V_EN", "3V3_PGOOD", "RT3628_VREF", "USB_DP", "GND", "GND_AUD"):
        assert not is_power_net(sig), f"Must not misclassify as bulk power rail: {sig}"
    for gnd in ("GND", "AGND", "DGND", "PGND", "GND_AUD", "GND_USB", "VSS", "VSS_CORE"):
        assert is_ground_net(gnd), f"Expected ground net: {gnd}"


def test_shortest_path_metrics_never_crashes_after_edge_pruning() -> None:
    """Pruning unreachable provisional pour edges on the final pass must never raise KeyError."""
    import networkx as nx
    from shapely.geometry import Polygon
    from shapely.prepared import prep

    from pcb_eye.analyzers.decoupling import _NetGraph, _shortest_path_metrics

    # Build a synthetic graph with >50 provisional impossible-geodesic parallel bridges + 1 valid fallback
    g = nx.Graph()
    coords: dict[str, tuple[float, float]] = {"SRC": (0.0, 0.0), "DST": (200.0, 0.0)}
    # A tiny 2x2 polygon far away from DST so geodesic between mid->DST fails and prunes edges
    tiny_poly = Polygon([(0, 0), (5, 0), (5, 5), (0, 5)])
    island_polys = {"ISL": (tiny_poly, prep(tiny_poly))}
    for k in range(52):
        mid = f"M{k}"
        coords[mid] = (100.0, float(k))
        g.add_edge("SRC", mid, weight=0.1, length_mm=0.1, verified_copper=True)
        g.add_edge(mid, "DST", weight=0.1, length_mm=0.1, verified_copper=False, pour_island="ISL")
    # Valid verified copper fallback path
    g.add_edge("SRC", "DST", weight=12.5, length_mm=12.5, verified_copper=True)

    ng = _NetGraph(
        net_name="GND",
        graph=g,
        coords_mil=coords,
        pour_islands_by_node={},
        island_polys=island_polys,
    )
    target, length_mm, vias, pts = _shortest_path_metrics(ng, "SRC", ["DST"])
    assert target == "DST"
    assert length_mm is not None and length_mm > 0.0
    assert vias == 0 and len(pts) >= 2


def test_clustered_pour_island_stays_single_connected_component() -> None:
    """Two >k=7 terminal clusters on opposite ends of ONE solid copper island must stay connected."""
    import networkx as nx

    from pcb_eye.analyzers.decoupling import _build_net_graph, _shortest_path_metrics

    def _rec(rtype: str, rid: str | None, ticket: int, payload: dict) -> str:
        hdr: dict[str, object] = {"type": rtype, "ticket": ticket}
        if rid is not None:
            hdr["id"] = rid
        return f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(payload, separators=(',', ':'))}|"

    # Build a 2L board with one large solid GND pour spanning x=0..1200 mil, and two dense 10-via clusters
    # at x=100..136 and x=1000..1036 (>7 nodes each so pure k=7 k-NN would split them into 2 components!).
    extra_vias = []
    for k in range(10):
        extra_vias.append(
            _rec(
                "VIA",
                f"va{k}",
                20 + k,
                {
                    "centerX": 100.0 + k * 4.0,
                    "centerY": 100.0,
                    "viaDiameter": 16.0,
                    "holeDiameter": 8.0,
                    "netName": "GND",
                    "viaType": "NORMAL",
                },
            )
        )
        extra_vias.append(
            _rec(
                "VIA",
                f"vb{k}",
                40 + k,
                {
                    "centerX": 1000.0 + k * 4.0,
                    "centerY": 100.0,
                    "viaDiameter": 16.0,
                    "holeDiameter": 8.0,
                    "netName": "GND",
                    "viaType": "NORMAL",
                },
            )
        )

    lines = [
        _rec("DOCHEAD", None, 1, {"docType": "PCB", "title": "CLUSTER_POUR"}),
        _rec("LAYER", '["LAYER",1]', 2, {"use": True, "layerId": 1}),
        _rec("LAYER", '["LAYER",2]', 3, {"use": True, "layerId": 2}),
        _rec("BOARD", "BOARD", 4, {"path": [["R", 0, 200, 1200, 200, 0, 0]]}),
        _rec("POUR", "p_gnd", 5, {"layerId": 2, "netName": "GND", "path": [["R", 20, 180, 1160, 160, 0, 0]]}),
        _rec(
            "POURED",
            '["POURED","p_gnd"]',
            6,
            {"pourFill": [{"fill": True, "path": [["R", 2, 18, 116, 16, 0, 0]]}]},
        ),
        *extra_vias,
    ]
    model = build_board_model(parse_epcb2_text("\n".join(lines)))
    ng = _build_net_graph(model, "GND")
    via_nodes = [n for n in ng.graph.nodes if n.startswith("VIA:")]
    assert len(via_nodes) == 20
    assert nx.number_connected_components(ng.graph.subgraph(via_nodes)) == 1

    dst, dist_mm, _, pts = _shortest_path_metrics(ng, "VIA:va0", ["VIA:vb0"])
    assert dst == "VIA:vb0"
    assert dist_mm is not None and 22.0 <= dist_mm <= 23.5
    assert len(pts) >= 2


def test_fix_silkscreen_on_outlineless_board_has_zero_congestion_regression(tmp_path: Path) -> None:
    """Boards without a BOARD outline must keep stable fallback bounds & congestion grid when silkscreen moves."""
    def _rec(rtype: str, rid: str | None, ticket: int, payload: dict) -> str:
        hdr: dict[str, object] = {"type": rtype, "ticket": ticket}
        if rid is not None:
            hdr["id"] = rid
        return f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(payload, separators=(',', ':'))}|"

    # Deliberately omit BOARD outline, include a track + via + silkscreen label colliding with the via on edge
    lines = [
        _rec("DOCHEAD", None, 1, {"docType": "PCB", "title": "NO_OUTLINE"}),
        _rec("LAYER", '["LAYER",1]', 2, {"use": True, "layerId": 1}),
        _rec("LAYER", '["LAYER",2]', 3, {"use": True, "layerId": 2}),
        _rec("LINE", "t1", 4, {"layerId": 1, "netName": "NET1", "startX": 100, "startY": 100, "endX": 400, "endY": 100, "width": 10}),
        _rec("VIA", "v1", 5, {"centerX": 100, "centerY": 100, "viaDiameter": 24, "holeDiameter": 12, "netName": "NET1", "viaType": "NORMAL"}),
        _rec(
            "STRING",
            "s1",
            6,
            {
                "groupId": 0,
                "layerId": 3,
                "locked": False,
                "zIndex": 1,
                "x": 95,
                "y": 95,
                "text": "U1",
                "fontFamily": "default",
                "fontSize": 45,
                "strokeWidth": 6,
                "bold": False,
                "italic": False,
                "origin": "LEFT_BOTTOM",
                "angle": 0,
                "reverse": False,
                "expansion": 0,
                "mirror": False,
            },
        ),
    ]
    epcb = tmp_path / "no_outline.epcb2"
    epcb.write_text("\n".join(lines) + "\n", encoding="utf-8")

    fx = fix_silkscreen(epcb, mode="dry_run", layer="top")
    assert fx["conflicts_before"] == 1
    assert fx["conflicts_after"] == 0
    assert fx["full_audit_diff"]["non_silkscreen_regression"] is False
    assert fx["status"] == "dry_run_ready"


def test_board_outline_stitches_open_poly_segments_and_subtracts_mounting_holes() -> None:
    """Open POLY(layer=11) board edges + CIRCLE mounting holes must stitch into one board body with cutouts."""
    def _rec(rtype: str, rid: str | None, ticket: int, payload: dict) -> str:
        hdr: dict[str, object] = {"type": rtype, "ticket": ticket}
        if rid is not None:
            hdr["id"] = rid
        return f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(payload, separators=(',', ':'))}|"

    # 4 open POLY(layer=11) edges with slight 0.01 mil rounding jitter + 1 CIRCLE mounting hole inside
    lines = [
        _rec("DOCHEAD", None, 1, {"docType": "PCB", "title": "OPEN_POLY_OUTLINE"}),
        _rec("LAYER", '["LAYER",1]', 2, {"use": True, "layerId": 1}),
        _rec("POLY", "h1", 3, {"layerId": 11, "width": 10, "path": ["CIRCLE", 500, 500, 50]}),
        _rec("POLY", "e1", 4, {"layerId": 11, "width": 4, "path": [0.0, 0.0, "L", 1000.0, 0.0]}),
        _rec("POLY", "e2", 5, {"layerId": 11, "width": 4, "path": [1000.008, 0.0, "L", 1000.0, 1000.0]}),
        _rec("POLY", "e3", 6, {"layerId": 11, "width": 4, "path": [1000.0, 1000.0, "L", 0.0, 1000.0]}),
        _rec("POLY", "e4", 7, {"layerId": 11, "width": 4, "path": [0.0, 1000.0, "L", 0.0, 0.0]}),
    ]
    model = build_board_model(parse_epcb2_text("\n".join(lines)))
    assert model.board_outline is not None
    # 1000x1000 mil = 6.4516 cm^2 minus pi*50^2 mil^2 (~0.05 cm^2) => ~6.40 cm^2 (NOT 0.05 cm^2!)
    assert 6.30 <= model.area_cm2 <= 6.46
    assert len(getattr(model.board_outline, "interiors", [])) == 1


def test_board_outline_deduplicates_overlapping_outlines_and_preserves_mounting_holes() -> None:
    """Duplicate identical POLY(layer=11) outlines must not self-subtract or drop interior mounting holes."""
    def _rec(rtype: str, rid: str | None, ticket: int, payload: dict) -> str:
        hdr: dict[str, object] = {"type": rtype, "ticket": ticket}
        if rid is not None:
            hdr["id"] = rid
        return f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(payload, separators=(',', ':'))}|"

    lines = [
        _rec("DOCHEAD", None, 1, {"docType": "PCB", "title": "DUP_OUTLINE"}),
        _rec("LAYER", '["LAYER",1]', 2, {"use": True, "layerId": 1}),
        # Two identical overlapping outer board rectangles + one interior mounting hole
        _rec("POLY", "o1", 3, {"layerId": 11, "width": 4, "path": ["R", 0, 1000, 1000, 1000, 0, 0]}),
        _rec("POLY", "o2", 4, {"layerId": 11, "width": 4, "path": ["R", 0, 1000, 1000, 1000, 0, 0]}),
        _rec("POLY", "h1", 5, {"layerId": 11, "width": 4, "path": ["CIRCLE", 500, 500, 50]}),
    ]
    model = build_board_model(parse_epcb2_text("\n".join(lines)))
    assert model.board_outline is not None
    assert 6.30 <= model.area_cm2 <= 6.46
    assert len(getattr(model.board_outline, "interiors", [])) == 1


def test_rollback_stays_inside_copied_project_and_respects_specific_pcb_file(tmp_path: Path) -> None:
    """Rolling back a copied project must never overwrite the original directory and must honor specific PCB file targets."""
    import shutil

    from pcb_eye.fixers.patcher import create_backup_snapshot, rollback_latest_snapshot

    orig_proj = tmp_path / "orig_proj"
    (orig_proj / "pcb").mkdir(parents=True)
    pcb1 = orig_proj / "pcb" / "PCB1.epcb2"
    pcb2 = orig_proj / "pcb" / "PCB2.epcb2"
    pcb1.write_text('{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"B1"}\n', encoding="utf-8")
    pcb2.write_text('{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"B2_ORIG"}\n', encoding="utf-8")

    # Backup PCB2 first, then PCB1 later (so PCB1 is the globally newest snapshot)
    create_backup_snapshot(orig_proj, pcb2, reason="test-b2")
    create_backup_snapshot(orig_proj, pcb1, reason="test-b1")

    # Copy the whole project (including `.pcb-eye-backup/`) to a sandbox folder
    copied_proj = tmp_path / "copied_proj"
    shutil.copytree(orig_proj, copied_proj)

    # Mutate both orig_proj and copied_proj PCB2
    orig_marker = '{"type":"DOCHEAD","ticket":9}||{"docType":"PCB","title":"ORIG_DO_NOT_TOUCH"}\n'
    pcb2.write_text(orig_marker, encoding="utf-8")
    copied_pcb2 = copied_proj / "pcb" / "PCB2.epcb2"
    copied_pcb1 = copied_proj / "pcb" / "PCB1.epcb2"
    copied_pcb1_mut = '{"type":"DOCHEAD","ticket":9}||{"docType":"PCB","title":"B1_STAY_MUTATED"}\n'
    copied_pcb1.write_text(copied_pcb1_mut, encoding="utf-8")
    copied_pcb2.write_text('{"type":"DOCHEAD","ticket":9}||{"docType":"PCB","title":"B2_MUTATED"}\n', encoding="utf-8")

    rb = rollback_latest_snapshot(copied_pcb2)
    assert Path(rb["restored_file"]).resolve() == copied_pcb2.resolve()
    assert "B2_ORIG" in copied_pcb2.read_text(encoding="utf-8")
    # PCB1 in copied_proj must NOT be touched because user rolled back PCB2 specifically
    assert copied_pcb1.read_text(encoding="utf-8") == copied_pcb1_mut
    # Original project outside copied_proj must NEVER be overwritten!
    assert pcb2.read_text(encoding="utf-8") == orig_marker


def test_congestion_renderer_matches_edge_congestion_analyzer_grid() -> None:
    """`congestion_map` renderer and `edge_congestion` analyzer must use the exact same world-aligned grid."""
    from pcb_eye.analyzers.edge_congestion import analyze_board_edge_and_congestion

    raw = _make_4layer_transition_epcb2(inner2_net="GND", signal_net="USB_DP", add_gnd_stitch_via=True)
    model = build_board_model(parse_epcb2_text(raw))

    audit_res = analyze_board_edge_and_congestion(model, cell_mm=2.5)
    cong_findings = [f for f in audit_res.findings if f.code == "ROUTING_CONGESTION_HOTSPOT"]
    diag = render_diagnostic_view(model, preset="congestion_map", size_px=512)

    assert cong_findings and diag.markers
    assert diag.markers[0]["location_mm"] == cong_findings[0].location_mm
    assert diag.markers[0]["density_score"] == cong_findings[0].metrics["density_score"]


def test_find_free_space_outside_board_and_cli_nonzero_on_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Out-of-bounds free-space queries must return 0 candidates, and CLI must exit 1 on regression blocks."""
    from pcb_eye import cli
    from pcb_eye.analyzers.spatial_queries import find_free_space, query_spatial_context

    raw = _make_4layer_transition_epcb2(inner2_net="GND", signal_net="USB_DP")
    model = build_board_model(parse_epcb2_text(raw))

    res = find_free_space(
        model, width_mm=2.0, height_mm=2.0, layer="top", search_center_mm=(500.0, 500.0), search_radius_mm=5.0
    )
    assert res["found_count"] == 0
    assert res["candidates"] == []

    with pytest.raises(ValueError, match="Invalid layer"):
        query_spatial_context(model, center_x_mm=10.0, center_y_mm=10.0, layer="front")

    fake_epcb = tmp_path / "b.epcb2"
    fake_epcb.write_text(raw, encoding="utf-8")

    def _fake_fix(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "status": "blocked_by_regression",
            "pcb_file": str(fake_epcb),
            "conflicts_before": 1,
            "conflicts_after": 0,
            "conflicts_resolved": 1,
            "moved_count": 1,
            "skipped_large_count": 0,
            "confirm_token": "abc123def456",
            "validation": {"passed": True, "before_errors": 0, "after_errors": 0, "new_error_delta": 0},
            "full_audit_diff": {
                "total_before": 1,
                "total_after": 2,
                "return_path": {"delta": 1},
                "decoupling": {"delta": 0},
                "edge_congestion": {"delta": 0},
                "non_silkscreen_regression": True,
            },
            "moves": [],
        }

    monkeypatch.setattr(cli, "fix_silkscreen", _fake_fix)
    rc = cli.main(["fix-silkscreen", str(fake_epcb), "--apply"])
    assert rc == 1


def test_mcp_all_tools_surface_actionable_tool_error(tmp_path: Path) -> None:
    """All MCP tools must surface actionable ToolError messages rather than masked internal errors."""
    import asyncio

    from mcp.server.mcpserver.exceptions import ToolError

    from pcb_eye.mcp_server import create_server

    server = create_server()
    epcb = tmp_path / "tiny.epcb2"
    epcb.write_text('{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"T"}\n', encoding="utf-8")

    async def _assert_tool_err(tool_name: str, args: dict[str, object], expected_substr: str) -> None:
        try:
            res = await server.call_tool(tool_name, args)
        except ToolError as exc:
            assert expected_substr in str(exc)
            return
        assert getattr(res, "is_error", False) or getattr(res, "isError", False)
        items = res.content if hasattr(res, "content") else res
        txt = " ".join(getattr(c, "text", "") for c in items)
        assert expected_substr in txt

    async def _run() -> None:
        await _assert_tool_err("pcb_load_summary", {"project_path": str(tmp_path / "missing.epcb2")}, "does not exist")
        await _assert_tool_err(
            "pcb_query_spatial_context",
            {"project_path": str(epcb), "center_x_mm": 0.0, "center_y_mm": 0.0, "layer": "front"},
            "Invalid layer",
        )
        await _assert_tool_err("pcb_rollback_snapshot", {"project_path": str(epcb)}, "No backup directory")

    asyncio.run(_run())
