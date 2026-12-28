"""Tests for Week-5 AC-07: CJK font rendering, adversarial edge cases, and quantified benchmark suite."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pcb_eye.analyzers import (
    find_free_space,
    query_spatial_context,
    run_p0_audit,
)
from pcb_eye.fixers import fix_silkscreen, validate_patch_differential
from pcb_eye.geometry import build_board_model
from pcb_eye.parser import parse_epcb2, parse_epcb2_text
from pcb_eye.renderer import render_board_image, render_diagnostic_view
from pcb_eye.renderer.board_renderer import load_font


def _load_benchmark_module():
    bench_path = Path(__file__).resolve().parents[1] / "benchmarks" / "run_benchmark.py"
    spec = importlib.util.spec_from_file_location("pcb_eye_run_benchmark", bench_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_cjk_font_fallback_and_rendering(tmp_path: Path) -> None:
    font_ascii = load_font(12, "U1")
    font_cjk = load_font(12, ">_ AI 画板")
    assert font_ascii is not None
    assert font_cjk is not None

    epcb2_txt = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"CJKTest","uuid":"cjk1"}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,600,800,600,0,0]]}|\n'
        '{"type":"PAD","ticket":3,"id":"p1"}||{"layerId":1,"netName":"GND","centerX":200,"centerY":300,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0}}|\n'
        '{"type":"STRING","ticket":4,"id":"s1"}||{"layerId":3,"text":">_ AI 画板","x":200,"y":300,"fontSize":45,"strokeWidth":6,"origin":"CENTER_MIDDLE","angle":0}\n'
    )
    model = build_board_model(parse_epcb2_text(epcb2_txt))
    img_overview = render_board_image(model, preset="overview", max_dim_px=480)
    diag = render_diagnostic_view(model, preset="silkscreen_audit", size_px=480)
    assert img_overview.width > 0 and diag.image.width > 0


def test_adversarial_edge_cases_graceful_degradation(tmp_path: Path) -> None:
    cases = {
        "empty_board": '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"Empty","uuid":"e1"}\n',
        "malformed_mixed": (
            '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"Messy","uuid":"m1"}|\n'
            "BROKEN_LINE_WITHOUT_DELIM|\n"
            '{"type":"PAD","ticket":2,"id":"p1"}||{INVALID_JSON|\n'
            '{"type":"PAD","ticket":3,"id":"p2"}||{"layerId":1,"net":"VCC","x":100,"y":100,"shape":["R",0,0,40,40,0,0]}|\n'
            '{"type":"STRING","ticket":4,"id":"s1"}||{"layerId":3,"text":"中文丝印","x":100,"y":100,"fontSize":40,"strokeWidth":6}\n'
        ),
        "no_outline_only_tracks": (
            '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"NoOutline","uuid":"n1"}|\n'
            '{"type":"LINE","ticket":2,"id":"l1"}||{"layerId":1,"netName":"SPI_CLK","startX":0,"startY":0,"endX":400,"endY":0,"width":10}|\n'
            '{"type":"VIA","ticket":3,"id":"v1"}||{"netName":"GND","centerX":200,"centerY":200,"viaDiameter":24,"holeDiameter":12}\n'
        ),
    }

    for name, content in cases.items():
        p = tmp_path / f"{name}.epcb2"
        p.write_text(content, encoding="utf-8")
        doc = parse_epcb2(p)
        if name == "malformed_mixed":
            assert len(doc.malformed_lines) == 2
        model = build_board_model(doc)
        audit = run_p0_audit(model)
        assert "total_findings" in audit
        q = query_spatial_context(model, center_x_mm=2.5, center_y_mm=2.5, radius_mm=5.0)
        assert "component_count" in q and "free_area_ratio" in q
        fs = find_free_space(model, width_mm=2.0, height_mm=2.0, layer="top")
        assert "candidates" in fs
        img = render_board_image(model, preset="overview", max_dim_px=360)
        assert img.width > 0
        for preset in ("silkscreen_audit", "return_path_audit", "power_loop_audit", "congestion_map"):
            diag = render_diagnostic_view(model, preset=preset, size_px=360)
            assert diag.image.width > 0
        fx = fix_silkscreen(p, mode="dry_run", layer="both")
        assert fx["status"] == "dry_run_ready"


def test_500_component_4layer_stress_board() -> None:
    bench = _load_benchmark_module()
    raw = bench.generate_500_component_4layer_board()
    model = build_board_model(parse_epcb2_text(raw))
    assert len(model.components) == 500
    assert len(model.tracks) == 2500
    assert len(model.vias) == 400
    audit = run_p0_audit(model)
    assert audit["results"]["return_path"]["findings"]
    assert audit["results"]["silkscreen"]["findings"]


def test_benchmark_20_cases_all_pass() -> None:
    bench = _load_benchmark_module()
    outcomes = bench.run_20_ground_truth_cases()
    # Runs 20 cases when real boards are fetched, or all synthetic cases otherwise
    assert len(outcomes) >= 10
    failed = [c.case_id for c in outcomes if not c.passed]
    assert not failed, f"Failed benchmark cases: {failed}"


def test_cli_audit_gbk_console_encoding_no_crash(tmp_path: Path) -> None:
    """Regression: CLI audit with mm^2 + CJK silkscreen must never crash on Windows GBK consoles."""
    epcb2 = tmp_path / "gbk_test.epcb2"
    epcb2.write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"GBKTest","uuid":"g1"}|\n'
        '{"type":"BOARD","ticket":2,"id":"BOARD"}||{"path":[["R",0,600,800,600,0,0]]}|\n'
        '{"type":"PAD","ticket":3,"id":"p1"}||{"layerId":1,"netName":"GND","centerX":200,"centerY":300,"defaultPad":{"padType":"RECT","width":40,"height":40,"radius":0}}|\n'
        '{"type":"STRING","ticket":4,"id":"s1"}||{"layerId":3,"text":"中文测试丝印","x":200,"y":300,"fontSize":45,"strokeWidth":6,"origin":"CENTER_MIDDLE","angle":0}\n',
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0"}
    proc = subprocess.run(
        [sys.executable, "-m", "pcb_eye", "audit", str(epcb2), "--all"],
        env=env,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("gbk", errors="replace")


def test_benchmark_clean_room_without_fetched_samples(tmp_path: Path) -> None:
    """Regression: run_benchmark.py must work cleanly even before fetch_samples.py is executed."""
    bench = _load_benchmark_module()
    orig_dir = bench.SAMPLES_DIR
    try:
        bench.SAMPLES_DIR = tmp_path / "missing_samples"
        out_dir = tmp_path / "out"
        rc = bench.main(["--out", str(out_dir)])
        assert rc == 0
        assert (out_dir / "benchmark_report.md").is_file()
        assert (out_dir / "benchmark_report.json").is_file()
    finally:
        bench.SAMPLES_DIR = orig_dir


def test_differential_validator_graceful_when_node_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: missing Node.js binary must gracefully skip external validation rather than crashing."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    sample = '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","title":"NoNode","uuid":"n1"}\n'
    res = validate_patch_differential(sample, sample, [])
    assert res["validator_available"] is False
    assert res["passed"] is True


def test_lceda_pro_drc_bridge_mocked_closed_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit test for JLCEDA Pro headless DRC bridge ensuring session open -> invoke -> close lifecycle."""
    from pcb_eye.bridge import lceda_cli

    proj_dir = tmp_path / "demo_proj"
    proj_dir.mkdir()
    eprj3 = proj_dir / "demo.eprj3"
    eprj3.write_text("{}", encoding="utf-8")
    fake_exe = tmp_path / "lceda-pro.exe"
    fake_exe.write_text("", encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run_json(_exe: Path, args: list[str], *, timeout: float = 90.0) -> dict:
        calls.append(args)
        if args[0] == "open":
            return {"ok": True, "value": {"sessionId": "sess-123", "mode": "HALF_OFFLINE"}}
        if args[0] == "invoke":
            return {
                "ok": True,
                "durationMs": 1200,
                "value": {
                    "pcbName": "PCB1",
                    "pcbUuid": "u1",
                    "state": "passed",
                    "totalCount": 0,
                    "failedItems": 0,
                    "groups": [{"name": "Clearance Error", "count": 0}],
                    "violations": [],
                },
            }
        if args[0] == "session" and args[1] == "close":
            return {"ok": True}
        raise AssertionError(f"Unexpected lceda-pro args: {args}")

    monkeypatch.setattr(lceda_cli, "_run_lceda_json", fake_run_json)
    res = lceda_cli.run_lceda_drc(proj_dir, lceda_path=fake_exe)
    assert res["ok"] is True
    assert res["total_violations"] == 0
    assert res["pcb_name"] == "PCB1"
    assert [c[0] for c in calls] == ["open", "invoke", "session"]
    assert "--destroy" in calls[-1]
