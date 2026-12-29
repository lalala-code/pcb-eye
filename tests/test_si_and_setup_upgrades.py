"""Tests for SI plane-transition/stitching checks, decoupling inductance/shared-cap,
error attribution, full-board regression diff, enhanced diagnostic renders, and setup-mcp."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from pcb_eye.analyzers.decoupling import check_decoupling_loops
from pcb_eye.analyzers.return_path import check_return_path
from pcb_eye.bridge.mcp_setup import generate_mcp_setup
from pcb_eye.fixers.patcher import append_pcb_records, validate_patch_differential
from pcb_eye.fixers.silkscreen_fixer import fix_silkscreen
from pcb_eye.geometry import build_board_model
from pcb_eye.parser import parse_epcb2_text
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
        lines.append(_FP_CAP2)
    else:
        lines[-1] = lines[-1].rstrip("|")

    return "\n".join(lines)


def test_return_path_missing_stitch_via_and_stitch_resolution() -> None:
    """Top->Bottom transition between two GND planes requires a nearby GND stitching via."""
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

    # Adding a GND stitching via 1.02 mm away eliminates the warning
    raw_good = _make_4layer_transition_epcb2(inner2_net="GND", signal_net="USB_DP", add_gnd_stitch_via=True)
    model_good = build_board_model(parse_epcb2_text(raw_good))
    res_good = check_return_path(model_good, stitch_radius_mm=2.5)
    assert not [f for f in res_good.findings if f.code == "RETURN_PATH_MISSING_STITCH_VIA"]


def test_return_path_ref_plane_change_and_bridging_cap_resolution() -> None:
    """Top->Bottom transition switching Inner1(GND) -> Inner2(5V) flags without a nearby bridging cap."""
    raw_bad = _make_4layer_transition_epcb2(inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=False)
    model_bad = build_board_model(parse_epcb2_text(raw_bad))
    res_bad = check_return_path(model_bad, stitch_radius_mm=2.5)
    change_findings = [f for f in res_bad.findings if f.code == "RETURN_PATH_REF_PLANE_CHANGE"]
    assert len(change_findings) == 1
    assert change_findings[0].severity == "error"
    assert change_findings[0].entities["start_ref_nets"] == ["GND"]
    assert change_findings[0].entities["end_ref_nets"] == ["5V"]
    assert "100nF" in change_findings[0].metrics["fix_hint"]

    # Adding a 5V<->GND bridging capacitor ~1.27 mm away resolves the transition error
    raw_good = _make_4layer_transition_epcb2(inner2_net="5V", signal_net="SPI_CLK", add_bridging_cap=True)
    model_good = build_board_model(parse_epcb2_text(raw_good))
    res_good = check_return_path(model_good, stitch_radius_mm=2.5)
    assert not [f for f in res_good.findings if f.code == "RETURN_PATH_REF_PLANE_CHANGE"]


def test_decoupling_loop_area_inductance_and_shared_cap() -> None:
    """Decoupling analyzer reports loop_area_mm2, estimated_inductance_nh, fix_hint, and DECOUPLING_SHARED_CAP."""
    epcb2 = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|\n'
        '{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"Decoupling_Shared_Test","source":"","zIndex":0}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1200,1000,0,0]]}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|\n'
        '{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|\n'
        # U1 at (200, 500): pad 1 (3V3) at (200, 500), pad 2 (GND) at (200, 450)
        '{"type":"COMPONENT","ticket":3,"id":"comp_u1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_fp"}||{"parentId":"comp_u1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":3,"id":"comp_u1_des"}||{"parentId":"comp_u1","layerId":3,"x":200,"y":560,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"3\\",\\"p3\\"]"}||{"padNet":"SIG1","padLen":0}|\n'
        # U2 at (900, 500): pad 1 (3V3) at (900, 500), pad 2 (GND) at (900, 450)
        '{"type":"COMPONENT","ticket":4,"id":"comp_u2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":900,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_u2_fp"}||{"parentId":"comp_u2","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":4,"id":"comp_u2_des"}||{"parentId":"comp_u2","layerId":3,"x":900,"y":560,"key":"Designator","value":"U2","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_u2\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_u2\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_u2\\",\\"3\\",\\"p3\\"]"}||{"padNet":"SIG2","padLen":0}|\n'
        # Single shared cap C1 at (550, 500): pad 1 (3V3) at (550, 500), pad 2 (GND) at (600, 500)
        '{"type":"COMPONENT","ticket":5,"id":"comp_c1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":550,"y":500,"angle":0,"attrs":{},"footprintPrimitives":true}|\n'
        '{"type":"ATTR","ticket":5,"id":"comp_c1_fp"}||{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"ATTR","ticket":5,"id":"comp_c1_des"}||{"parentId":"comp_c1","layerId":3,"x":575,"y":560,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":35,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|\n'
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"3V3","padLen":0}|\n'
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"GND","padLen":0}|\n'
        # Routed 3V3 (arches upward to y=650) & GND (arches downward to y=300) so loop encloses a large area!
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

    # Power loop diagnostic view renders cleanly with pad labels, inductance tags & Fix Hint
    diag = render_diagnostic_view(model, preset="power_loop_audit", finding_id=u1_finding.finding_id)
    assert diag.image.width >= 300 and diag.image.height >= 300
    assert len(diag.markers) >= 1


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


def test_fix_silkscreen_full_audit_diff_zero_regression(tmp_path: Path) -> None:
    """fix_silkscreen returns full_audit_diff across all 5 analyzers and enforces zero non-silk regression."""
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
        # Colliding refdes sitting directly on top of pad cp1 at (400, 300)!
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
    assert diff["silkscreen"]["delta"] < 0
    assert diff["total_delta"] < 0


def test_setup_mcp_all_clients_and_cli(tmp_path: Path) -> None:
    """setup-mcp safely merges Cursor JSON, writes Codex TOML idempotently, and outputs Claude/JSON snippets."""
    # 1. Cursor safe merge preserving existing servers
    cursor_cfg = tmp_path / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    cursor_cfg.write_text(
        json.dumps({"mcpServers": {"existing-tool": {"command": "echo", "args": ["ok"]}}}),
        encoding="utf-8",
    )
    res_cursor = generate_mcp_setup("cursor", config_path=cursor_cfg, write=True)
    assert res_cursor["written"] is True
    loaded = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "existing-tool" in loaded["mcpServers"]
    assert "pcb-eye" in loaded["mcpServers"]

    # 2. Codex TOML idempotent write
    codex_cfg = tmp_path / ".codex" / "config.toml"
    res_codex1 = generate_mcp_setup("codex", config_path=codex_cfg, write=True)
    assert res_codex1["written"] is True
    txt1 = codex_cfg.read_text(encoding="utf-8")
    assert "[mcp_servers.pcb-eye]" in txt1
    res_codex2 = generate_mcp_setup("codex", config_path=codex_cfg, write=True)
    assert res_codex2["written"] is False
    assert codex_cfg.read_text(encoding="utf-8") == txt1

    # 3. Claude Code & JSON modes
    res_claude = generate_mcp_setup("claude-code")
    assert "claude mcp add pcb-eye" in res_claude["command"]
    res_json = generate_mcp_setup("json")
    assert "pcb-eye" in res_json["config"]["mcpServers"]

    # 4. CLI smoke test (`python -m pcb_eye.cli setup-mcp --client json --json`)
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
