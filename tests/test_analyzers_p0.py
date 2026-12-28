"""Unit and real-board tests for Week-2 P0 spatial analyzers, CLI audit, and MCP tools."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pcb_eye.analyzers import (
    audit_silkscreen,
    check_decoupling_loops,
    check_return_path,
    inspect_board_summary,
    load_board_model,
    ordered_copper_stackup,
    run_p0_audit,
)
from pcb_eye.cli import main as cli_main
from pcb_eye.geometry import build_board_model
from pcb_eye.parser import LayerId, parse_epcb2_text

# Synthetic board deliberately seeded with:
# - SILK_OVER_PAD ("R1" sitting right on pad at (200, 200))
# - SILK_OVER_TEXT ("U1" overlapping "R1")
# - SILK_OVER_BOARD_EDGE ("EDGE_TXT" hanging past x=1000)
# - RETURN_PATH_VOID ("USB_DP" on Top crossing a 200 mil / 5.08 mm void in Bottom GND pour)
# - DECOUPLING_LONG_LOOP (U1 3V3 pin -> C1 routed via long 600 mil / 15.24 mm detour)
# - JLC_SMALL_VIA_COST_RISK (via hole 6 mil = 0.152 mm on a 2-layer board)
SEEDED_DEFECT_EPCB2 = """\
{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616"}|
{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"SeededAuditBoard","source":"","zIndex":0}|
{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,1000,1000,1000,0,0]]}|
{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top","use":true,"show":true,"locked":false,"activeColor":"#ff0000","activateTransparency":1,"inactiveColor":"#ff0000","inactiveTransparency":1}|
{"type":"LAYER","ticket":2,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":true,"show":true,"locked":false,"activeColor":"#0000ff","activateTransparency":1,"inactiveColor":"#0000ff","inactiveTransparency":1}|
{"type":"COMPONENT","ticket":3,"id":"comp_u1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":200,"y":200,"angle":0,"attrs":{},"footprintPrimitives":true}|
{"type":"ATTR","ticket":3,"id":"comp_u1_fp"}||{"parentId":"comp_u1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_ic3","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|
{"type":"ATTR","ticket":3,"id":"comp_u1_des"}||{"parentId":"comp_u1","layerId":3,"x":200,"y":200,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":45,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|
{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"1\\",\\"p1\\"]"}||{"padNet":"3V3","padLen":0}|
{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"2\\",\\"p2\\"]"}||{"padNet":"GND","padLen":0}|
{"type":"PAD_NET","ticket":3,"id":"[\\"PAD_NET\\",\\"comp_u1\\",\\"3\\",\\"p3\\"]"}||{"padNet":"USB_DP","padLen":0}|
{"type":"COMPONENT","ticket":4,"id":"comp_c1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":300,"y":200,"angle":0,"attrs":{},"footprintPrimitives":true}|
{"type":"ATTR","ticket":4,"id":"comp_c1_fp"}||{"parentId":"comp_c1","layerId":3,"x":null,"y":null,"key":"Footprint","value":"fp_cap2","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|
{"type":"ATTR","ticket":4,"id":"comp_c1_des"}||{"parentId":"comp_c1","layerId":3,"x":205,"y":205,"key":"Designator","value":"C1","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":45,"strokeWidth":6,"bold":false,"italic":false,"origin":"CENTER_MIDDLE","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|
{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"1\\",\\"cp1\\"]"}||{"padNet":"3V3","padLen":0}|
{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"comp_c1\\",\\"2\\",\\"cp2\\"]"}||{"padNet":"GND","padLen":0}|
{"type":"STRING","ticket":5,"id":"edge_str"}||{"groupId":0,"layerId":3,"locked":false,"zIndex":-1,"x":960,"y":900,"text":"EDGE_TXT","fontFamily":"default","fontSize":50,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false}|
{"type":"LINE","ticket":6,"id":"usb_trk"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"USB_DP","startX":100,"startY":600,"endX":900,"endY":600,"width":8}|
{"type":"LINE","ticket":6,"id":"vbus_trk"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"USB_VBUS","startX":100,"startY":700,"endX":900,"endY":700,"width":15}|
{"type":"LINE","ticket":7,"id":"pwr_detour_1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":200,"startY":200,"endX":200,"endY":500,"width":10}|
{"type":"LINE","ticket":7,"id":"pwr_detour_2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":200,"startY":500,"endX":300,"endY":500,"width":10}|
{"type":"LINE","ticket":7,"id":"pwr_detour_3"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"3V3","startX":300,"startY":500,"endX":300,"endY":200,"width":10}|
{"type":"LINE","ticket":8,"id":"gnd_ret"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"GND","startX":250,"startY":200,"endX":350,"endY":200,"width":10}|
{"type":"VIA","ticket":9,"id":"tiny_via"}||{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":500,"centerY":500,"holeDiameter":6,"viaDiameter":14,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}|
{"type":"POUR","ticket":10,"id":"pour_gnd_left"}||{"groupId":0,"layerId":2,"locked":false,"zIndex":-1,"netName":"GND","width":6,"name":"GND_L","order":1,"path":[["R",0,1000,400,1000,0,0]],"pourType":{"pourType":"SOLID","fineness":4},"keepIsland":false}|
{"type":"POURED","ticket":10,"id":"[\\"POURED\\",\\"pour_gnd_left\\"]"}||{"pourFill":[{"id":"pf1","strokeWidth":0,"fill":true,"path":[[0,0,"L",40,0,40,100,0,100,0,0]]}]}|
{"type":"POUR","ticket":11,"id":"pour_5v_right"}||{"groupId":0,"layerId":2,"locked":false,"zIndex":-1,"netName":"5V","width":6,"name":"5V_R","order":1,"path":[["R",600,1000,400,1000,0,0]],"pourType":{"pourType":"SOLID","fineness":4},"keepIsland":false}|
{"type":"POURED","ticket":11,"id":"[\\"POURED\\",\\"pour_5v_right\\"]"}||{"pourFill":[{"id":"pf2","strokeWidth":0,"fill":true,"path":[[60,0,"L",100,0,100,100,60,100,60,0]]}]}|
{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","client":"1f0f511a4641034c","uuid":"fp_ic3"}|
{"type":"PAD","ticket":1,"id":"p1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"1","centerX":0,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|
{"type":"PAD","ticket":1,"id":"p2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"2","centerX":50,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|
{"type":"PAD","ticket":1,"id":"p3"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"3","centerX":100,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|
{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","client":"1f0f511a4641034c","uuid":"fp_cap2"}|
{"type":"PAD","ticket":1,"id":"cp1"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"1","centerX":0,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":30,"height":30,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}|
{"type":"PAD","ticket":1,"id":"cp2"}||{"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"","num":"2","centerX":50,"centerY":0,"padAngle":0,"hole":null,"defaultPad":{"padType":"RECT","width":30,"height":30,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":null,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0}"""


def test_ordered_copper_stackup() -> None:
    assert ordered_copper_stackup([LayerId.TOP, LayerId.BOTTOM, LayerId.INNER_2, LayerId.INNER_1]) == [
        LayerId.TOP,
        LayerId.INNER_1,
        LayerId.INNER_2,
        LayerId.BOTTOM,
    ]


def test_seeded_defects_all_four_p0_analyzers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = build_board_model(parse_epcb2_text(SEEDED_DEFECT_EPCB2))

    # 1. Board summary catches small via (6 mil = 0.152 mm < 0.30 mm on 2L)
    res_sum = inspect_board_summary(model)
    sum_codes = {f.code for f in res_sum.findings}
    assert "JLC_SMALL_VIA_COST_RISK" in sum_codes
    assert res_sum.summary["pour_coverage_pct"]["Bottom"] == pytest.approx(80.0, abs=1.0)

    # 2. Silkscreen audit catches pad overlap, text overlap, and board edge overhang
    res_silk = audit_silkscreen(model)
    silk_codes = {f.code for f in res_silk.findings}
    assert "SILK_OVER_PAD" in silk_codes
    assert "SILK_OVER_TEXT" in silk_codes
    assert "SILK_OVER_BOARD_EDGE" in silk_codes

    # 3. Return-path audit catches USB_DP crossing 5.08 mm GND->5V split, and ignores USB_VBUS power net
    res_ret = check_return_path(model, min_split_mm=0.8)
    assert "USB_DP" in res_ret.summary["matched_high_speed_nets"]
    assert "USB_VBUS" not in res_ret.summary["matched_high_speed_nets"]
    assert len(res_ret.findings) == 1
    assert res_ret.findings[0].code == "RETURN_PATH_PLANE_SPLIT"
    assert res_ret.findings[0].metrics["split_length_mm"] == pytest.approx(5.08, abs=0.1)

    # 4. Decoupling loop audit catches U1.1 -> C1 fake-close detour (straight-line 2.54mm, loop ~20.32mm)
    res_dec = check_decoupling_loops(model, max_loop_mm=8.0)
    assert len(res_dec.findings) == 1
    f_dec = res_dec.findings[0]
    assert f_dec.code == "DECOUPLING_FAKE_CLOSE_LOOP"
    assert f_dec.metrics["euclidean_mm"] == pytest.approx(2.54, abs=0.05)
    assert f_dec.metrics["power_path_mm"] == pytest.approx(17.78, abs=0.15)
    assert f_dec.metrics["total_loop_mm"] > 18.0

    # 5. CLI `pcb-eye audit --all --out ... --json` end-to-end
    epcb2 = tmp_path / "seeded.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")
    report_dir = tmp_path / "report"
    code = cli_main(["audit", str(epcb2), "--all", "--out", str(report_dir), "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_findings"] >= 6
    assert (report_dir / "audit_report.json").is_file()
    assert (report_dir / "audit_report.md").is_file()


def test_real_boards_p0_audit_if_fetched() -> None:
    samples_root = Path(__file__).resolve().parents[1] / "benchmarks" / "samples"
    four_layer = samples_root / "case-03-rev3-4layer"
    ra6e2 = samples_root / "case-02-ra6e2-mcu"
    if not (four_layer.is_dir() and ra6e2.is_dir()):
        pytest.skip("Real benchmark boards not fetched; run `uv run python benchmarks/fetch_samples.py`")

    # 4-layer board: verify real USB_DM/DP return-path voids & U3/U2/U1 decoupling loops
    rep4 = run_p0_audit(load_board_model(four_layer))
    assert rep4["results"]["summary"]["summary"]["copper_layer_count"] == 4
    assert rep4["results"]["return_path"]["finding_count"] >= 3
    assert rep4["results"]["decoupling"]["finding_count"] >= 3
    assert rep4["results"]["silkscreen"]["finding_count"] >= 10

    # RA6E2 board: USB_VBUS must NOT be misclassified as high-speed; fake-close caps detected
    rep2 = run_p0_audit(load_board_model(ra6e2))
    assert "USB_VBUS" not in rep2["results"]["return_path"]["summary"]["matched_high_speed_nets"]
    dec_codes = {f["code"] for f in rep2["results"]["decoupling"]["findings"]}
    assert "DECOUPLING_FAKE_CLOSE_LOOP" in dec_codes
