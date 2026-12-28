"""Unit tests for Week-1 PoC parser, ticket replay, project discovery, and doctor CLI."""

from __future__ import annotations

import json
from pathlib import Path

from pcb_eye.bridge import run_doctor
from pcb_eye.cli import main as cli_main
from pcb_eye.mcp_server import create_server
from pcb_eye.parser import (
    discover_project,
    inspect_project,
    mil_to_mm,
    mm_to_mil,
    parse_epcb2,
)

SAMPLE_EPCB2 = """\
{"type":"PAD","ticket":1,"id":"0000000000000001"}||{"layerId":1,"netName":"VCC","x":100,"y":200,"shape":"RECT"}|
{"type":"PAD","ticket":5,"id":"0000000000000001"}||{"layerId":1,"netName":"VCC_3V3","x":120,"y":200,"shape":"RECT"}|
{"type":"LINE","ticket":2,"id":"0000000000000002"}||{"layerId":1,"netName":"USB_DP","x1":0,"y1":0,"x2":500,"y2":0,"width":6}|
{"type":"POUR","ticket":3,"id":"0000000000000003"}||{"layerId":2,"netName":"GND","outline":[[0,0],[1000,0],[1000,1000],[0,1000]]}|
{"type":"STRING","ticket":4,"id":"0000000000000004"}||{"layerId":3,"text":"U1","x":150,"y":220,"fontSize":40,"rotation":0}|
{"type":"VIA","ticket":6,"id":"0000000000000005"}||{"x":300,"y":300,"hole":12,"diameter":24}|
{"type":"VIA","ticket":7,"id":"0000000000000005","deleted":true}||null|
not a valid epcb2 record line
"""


def test_unit_conversions() -> None:
    assert mil_to_mm(1000) == 25.4
    assert mm_to_mil(25.4) == 1000.0


def test_parse_epcb2_ticket_replay_and_probe(tmp_path: Path) -> None:
    epcb2 = tmp_path / "board.epcb2"
    epcb2.write_text(SAMPLE_EPCB2, encoding="utf-8")

    doc = parse_epcb2(epcb2)
    assert doc.total_lines == 8
    assert doc.parsed_records == 7
    assert len(doc.active_records) == 4
    assert doc.deleted_ids == {"0000000000000005"}
    assert len(doc.malformed_lines) == 1
    assert doc.max_ticket == 7

    # Higher ticket must overwrite older state for same ID
    pad = doc.active_records["0000000000000001"]
    assert pad.ticket == 5
    assert pad.payload is not None
    assert pad.payload["netName"] == "VCC_3V3"

    assert doc.type_counts == {"LINE": 1, "PAD": 1, "POUR": 1, "STRING": 1}

    probe = doc.probe_schema()
    assert "POUR" in probe["poc_focus"]["copper_and_pour_types"]
    assert "STRING" in probe["poc_focus"]["silkscreen_text_types"]
    assert "outline" in probe["poc_focus"]["copper_and_pour_types"]["POUR"]["keys"]
    assert "fontSize" in probe["poc_focus"]["silkscreen_text_types"]["STRING"]["keys"]


def test_discover_and_inspect_eprj3_directory(tmp_path: Path) -> None:
    proj_dir = tmp_path / "demo_board"
    (proj_dir / "pcb").mkdir(parents=True)
    (proj_dir / "sch" / "Main").mkdir(parents=True)
    (proj_dir / "demo_board.eprj3").write_text('{"name":"demo_board"}', encoding="utf-8")
    (proj_dir / "pcb" / "PCB1.epcb2").write_text(SAMPLE_EPCB2, encoding="utf-8")
    (proj_dir / "sch" / "Main" / "Sheet1.esch2").write_text("", encoding="utf-8")

    layout = discover_project(proj_dir)
    assert layout.project_file == (proj_dir / "demo_board.eprj3").resolve()
    assert len(layout.pcb_files) == 1
    assert len(layout.sch_files) == 1

    summary = inspect_project(proj_dir, probe=True)
    assert summary["board_count"] == 1
    assert summary["boards"][0]["active_record_count"] == 4
    assert "probe" in summary["boards"][0]


def test_doctor_and_cli_smoke(tmp_path: Path, capsys) -> None:
    report = run_doctor()
    assert report["status"] in {"ok", "degraded"}
    assert "packages" in report
    assert "tools" in report

    exit_code = cli_main(["doctor", "--json"])
    assert exit_code == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["python"]["supported"] is True

    epcb2 = tmp_path / "mini.epcb2"
    epcb2.write_text(SAMPLE_EPCB2, encoding="utf-8")
    exit_code = cli_main(["inspect", str(epcb2), "--probe", "--json"])
    assert exit_code == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["board_count"] == 1
    assert inspected["boards"][0]["type_counts"]["POUR"] == 1


def test_mcp_server_instantiation() -> None:
    server = create_server()
    assert server.name == "pcb-eye"

