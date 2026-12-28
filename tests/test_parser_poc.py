"""Unit and integration tests for EasyEDA Pro parser, layer map, official validator, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pcb_eye.bridge import (
    find_validator_script,
    run_doctor,
    validate_source_file,
    validate_source_text,
)
from pcb_eye.cli import main as cli_main
from pcb_eye.mcp_server import create_server
from pcb_eye.parser import (
    LayerId,
    discover_project,
    flip_layer_for_bottom,
    inspect_project,
    is_copper_layer,
    is_silkscreen_layer,
    layer_name,
    mil_to_mm,
    mm_to_mil,
    parse_epcb2,
    parse_epcb2_text,
    parse_keyed_id,
)

# Canonical official-schema `.epcb2` record stream (LF-separated, trailing `|` except last line).
CANONICAL_EPCB2 = """\
{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1f0f511a4641034c","uuid":"81ace96648894616","updateTime":1777537222142,"version":"1777537222142"}|
{"type":"META","ticket":1,"id":"META"}||{"board":"b100000000000001","parent":"p100000000000001","title":"DemoPCB","source":"","zIndex":0}|
{"type":"CANVAS","ticket":1,"id":"CANVAS"}||{"originX":0,"originY":0,"unit":"mm","gridXSize":10,"gridYSize":10,"snapXSize":1,"snapYSize":1,"altSnapXSize":0.1,"altSnapYSize":0.1,"gridType":"NONE","multiGridType":"NONE","multiGridRatio":10,"highlightValue":0.5,"layerBrightness":"NORMAL"}|
{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[[0,0,"L",1000,0,1000,1000,0,1000,0,0]]}|
{"type":"COMPONENT","ticket":3,"id":"8b03d289a7c042ac"}||{"partitionId":null,"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"x":500,"y":500,"angle":0,"attrs":{"DeviceName":"{}","Devices":"[]","Footprints":"[]"},"footprintPrimitives":true}|
{"type":"ATTR","ticket":4,"id":"8b03d289a7c042acbfce15"}||{"partitionId":null,"groupId":"0","parentId":"8b03d289a7c042ac","layerId":3,"x":520,"y":540,"key":"Designator","value":"C4","keyVisible":false,"valueVisible":true,"fontFamily":"default","fontSize":45,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":null}|
{"type":"LINE","ticket":5,"id":"0000000000000002"}||{"partitionId":null,"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"USB_DP","startX":100,"startY":200,"endX":600,"endY":200,"width":6}|
{"type":"LINE","ticket":8,"id":"0000000000000002"}||{"partitionId":null,"groupId":0,"layerId":1,"locked":false,"zIndex":-1,"netName":"USB_DP","startX":100,"startY":200,"endX":750,"endY":200,"width":8}|
{"type":"POUR","ticket":6,"id":"0000000000000003"}||{"partitionId":null,"groupId":0,"layerId":2,"locked":false,"zIndex":-1,"netName":"GND","width":6,"name":"GND_BOT","order":1,"path":[[0,0,"L",1000,0,1000,1000,0,1000,0,0]],"pourType":{"pourType":"SOLID","fineness":4},"keepIsland":false}|
{"type":"POURED","ticket":7,"id":"[\\"POURED\\",\\"0000000000000003\\"]"}||{"pourFill":[{"id":"623a05e0d9b0a951","strokeWidth":0,"fill":true,"path":[[10,10,"L",990,10,990,990,10,990,10,10]]}]}|
{"type":"STRING","ticket":9,"id":"0000000000000004"}||{"partitionId":null,"groupId":0,"layerId":3,"locked":false,"zIndex":-1,"x":150,"y":220,"text":"REV1.0","fontFamily":"default","fontSize":40,"strokeWidth":6,"bold":false,"italic":false,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false}|
{"type":"VIA","ticket":10,"id":"0000000000000005"}||{"groupId":0,"locked":false,"netName":"GND","ruleName":"Default","centerX":300,"centerY":300,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null}|
{"type":"VIA","ticket":11,"id":"0000000000000005"}||"""


def test_unit_and_layer_helpers() -> None:
    assert mil_to_mm(1000) == 25.4
    assert mm_to_mil(25.4) == 1000.0
    assert layer_name(LayerId.TOP) == "Top"
    assert layer_name(LayerId.TOP_SILK) == "TopSilk"
    assert layer_name(LayerId.INNER_1) == "Inner1"
    assert layer_name(71) == "Custom1"
    assert is_copper_layer(LayerId.INNER_2) is True
    assert is_copper_layer(LayerId.TOP_SILK) is False
    assert is_silkscreen_layer(LayerId.BOTTOM_SILK) is True
    assert flip_layer_for_bottom(LayerId.TOP_SILK) == LayerId.BOTTOM_SILK
    assert parse_keyed_id('["POURED","abc"]') == ["POURED", "abc"]


def test_parse_canonical_epcb2_replay_and_overview(tmp_path: Path) -> None:
    epcb2 = tmp_path / "board.epcb2"
    epcb2.write_text(CANONICAL_EPCB2, encoding="utf-8", newline="\n")

    doc = parse_epcb2(epcb2)
    assert doc.total_lines == 13
    assert doc.parsed_records == 13
    assert len(doc.sections) == 1
    assert len(doc.malformed_lines) == 0
    assert doc.max_ticket == 11

    # Deleted VIA (empty payload after `||`) must be removed from active records
    assert "0000000000000005" in doc.deleted_ids
    assert "0000000000000005" not in doc.active_records

    # Higher ticket (8 > 5) must win for LINE
    line = doc.active_records["0000000000000002"]
    assert line.ticket == 8
    assert line.payload is not None
    assert line.payload["endX"] == 750
    assert line.payload["width"] == 8

    summary = doc.summary()
    overview = summary["pcb_overview"]
    assert overview["title"] == "DemoPCB"
    assert overview["has_board_outline"] is True
    assert overview["component_count"] == 1
    assert overview["pour_count"] == 1
    assert overview["poured_count"] == 1
    assert overview["poured_matched_count"] == 1
    assert overview["silkscreen_string_count"] == 1
    assert overview["silkscreen_visible_attr_count"] == 1

    probe = doc.probe_schema()
    assert "POUR" in probe["poc_focus"]["copper_and_pour_types"]
    assert "POURED" in probe["poc_focus"]["copper_and_pour_types"]
    assert "STRING" in probe["poc_focus"]["silkscreen_text_types"]
    assert "ATTR" in probe["poc_focus"]["silkscreen_text_types"]


def test_client_tiebreaker_and_multi_section_delete_doc() -> None:
    # Larger `client` string wins when `ticket` is equal; DELETE_DOC marks section deleted.
    multi = """\
{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"1111111111111111","uuid":"aaaaaaaaaaaaaaaa"}|
{"type":"STRING","ticket":5,"id":"0000000000000001","client":"aaaa"}||{"text":"OLDER","layerId":3}|
{"type":"STRING","ticket":5,"id":"0000000000000001","client":"zzzz"}||{"text":"WINNER","layerId":3}|
{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","client":"1111111111111111","uuid":"bbbbbbbbbbbbbbbb"}|
{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1"}|
{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","client":"1111111111111111","uuid":"cccccccccccccccc"}|
{"type":"DELETE_DOC","ticket":3}||{"isDelete":true}"""
    doc = parse_epcb2_text(multi)
    assert len(doc.sections) == 3
    assert doc.active_records["0000000000000001"].payload == {"text": "WINNER", "layerId": 3}
    assert set(doc.footprint_sections.keys()) == {"bbbbbbbbbbbbbbbb"}
    assert doc.sections[2].deleted is True


def test_discover_and_inspect_eprj3_directory(tmp_path: Path) -> None:
    proj_dir = tmp_path / "demo_board"
    (proj_dir / "pcb").mkdir(parents=True)
    (proj_dir / "sch" / "Main").mkdir(parents=True)
    (proj_dir / "demo_board.eprj3").write_text('{"name":"demo_board"}', encoding="utf-8")
    (proj_dir / "pcb" / "PCB1.epcb2").write_text(CANONICAL_EPCB2, encoding="utf-8", newline="\n")
    (proj_dir / "sch" / "Main" / "Sheet1.esch2").write_text("", encoding="utf-8")

    layout = discover_project(proj_dir)
    assert layout.project_file == (proj_dir / "demo_board.eprj3").resolve()
    assert len(layout.pcb_files) == 1
    assert len(layout.sch_files) == 1

    summary = inspect_project(proj_dir, probe=True)
    assert summary["board_count"] == 1
    assert summary["boards"][0]["pcb_overview"]["poured_matched_count"] == 1
    assert "probe" in summary["boards"][0]


def test_doctor_mcp_and_cli_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = run_doctor()
    assert report["status"] in {"ok", "degraded"}
    assert "packages" in report
    assert "tools" in report

    exit_code = cli_main(["doctor", "--json"])
    assert exit_code == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["python"]["supported"] is True

    epcb2 = tmp_path / "mini.epcb2"
    epcb2.write_text(CANONICAL_EPCB2, encoding="utf-8", newline="\n")
    exit_code = cli_main(["inspect", str(epcb2), "--probe", "--json"])
    assert exit_code == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["board_count"] == 1
    assert inspected["boards"][0]["type_counts"]["POURED"] == 1

    server = create_server()
    assert server.name == "pcb-eye"


@pytest.mark.skipif(
    find_validator_script() is None,
    reason="Official easyeda-format-skill validate-source.js not installed locally",
)
def test_official_validate_source_js_integration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Valid canonical `.epcb2` must pass with 0 errors
    valid_res = validate_source_text(CANONICAL_EPCB2, doc_type="PCB")
    assert valid_res["ok"] is True, valid_res["problems"]
    assert valid_res["summary"]["error"] == 0

    epcb2 = tmp_path / "valid.epcb2"
    epcb2.write_text(CANONICAL_EPCB2, encoding="utf-8", newline="\n")
    file_res = validate_source_file(epcb2, doc_type="PCB")
    assert file_res["ok"] is True

    # 2. CLI `validate --json` exits 0 on valid source
    code = cli_main(["validate", str(epcb2), "--doc", "PCB", "--json"])
    assert code == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["ok"] is True

    # 3. Broken source (dangling parentId on ATTR) must fail with ok=False
    broken = CANONICAL_EPCB2.replace(
        '"parentId":"8b03d289a7c042ac"', '"parentId":"ffffffffffffffff"'
    )
    broken_res = validate_source_text(broken, doc_type="PCB")
    assert broken_res["ok"] is False
    assert broken_res["summary"]["error"] >= 1


def test_real_benchmark_boards_if_fetched() -> None:
    samples_root = Path(__file__).resolve().parents[1] / "benchmarks" / "samples"
    expected = [
        ("case-01-eprj3-example/pcb/PCB1.epcb2", 2, 12, 2),
        ("case-02-ra6e2-mcu/pcb/PCB1.epcb2", 2, 35, 6),
        ("case-03-rev3-4layer/pcb/PCB1.epcb2", 4, 295, 4),
    ]
    present = [(samples_root / rel, layers, comps, matched_poured) for rel, layers, comps, matched_poured in expected if (samples_root / rel).is_file()]
    if not present:
        pytest.skip("Real benchmark boards not fetched; run `uv run python benchmarks/fetch_samples.py`")

    for pcb_path, exp_layers, exp_comps, exp_matched_poured in present:
        doc = parse_epcb2(pcb_path)
        assert len(doc.malformed_lines) == 0, f"Malformed lines in {pcb_path}"
        overview = doc.summary()["pcb_overview"]
        assert overview is not None
        assert overview["has_board_outline"] is True
        assert overview["copper_layer_count"] == exp_layers
        assert overview["component_count"] == exp_comps
        assert overview["poured_matched_count"] == exp_matched_poured
        assert len(doc.footprint_sections) > 0

