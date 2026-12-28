"""Tests for Week-4 silkscreen auto-fixer, backup/rollback, differential validator, P1 analyzers, and 8/8 MCP tools."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from pathlib import Path

import pytest

from pcb_eye.analyzers import (
    analyze_board_edge_and_congestion,
    find_free_space,
    query_spatial_context,
)
from pcb_eye.cli import main as cli_main
from pcb_eye.fixers import (
    append_pcb_records,
    fix_silkscreen,
    rollback_latest_snapshot,
    sha256_file,
)
from pcb_eye.geometry import build_board_model
from pcb_eye.mcp_server import create_server
from pcb_eye.parser import parse_epcb2_text
from tests.test_analyzers_p0 import SEEDED_DEFECT_EPCB2


def test_append_pcb_records_stays_inside_pcb_section() -> None:
    # Seeded file has PCB section first, followed by two FOOTPRINT sections.
    patched, inserted_lines = append_pcb_records(
        SEEDED_DEFECT_EPCB2,
        [("STRING", "edge_str", {"text": "EDGE_TXT", "x": 500, "y": 500})],
    )
    assert len(inserted_lines) == 1
    # Re-parsing must place the updated record inside the PCB section, NOT inside FOOTPRINT
    doc = parse_epcb2_text(patched)
    assert len(doc.sections) == 3
    assert doc.pcb_section is not None
    assert doc.pcb_section.active_records["edge_str"].payload["x"] == 500
    assert "edge_str" not in doc.sections[1].active_records
    assert "edge_str" not in doc.sections[2].active_records


def test_p1_edge_congestion_query_and_free_space(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = build_board_model(parse_epcb2_text(SEEDED_DEFECT_EPCB2))

    # Congestion & edge analyzer
    edge_res = analyze_board_edge_and_congestion(model, edge_clearance_mm=1.0)
    assert edge_res.summary["hotspot_count"] >= 1
    assert len(edge_res.extra["hotspots"]) >= 1

    # Spatial context query near U1 & C1 at (5.08, 5.08) mm
    ctx = query_spatial_context(model, center_x_mm=5.08, center_y_mm=5.08, radius_mm=5.0)
    assert ctx["component_count"] >= 2
    assert ctx["net_count"] >= 2
    assert 0.0 <= ctx["free_area_ratio"] <= 1.0

    # Maximal Empty Rectangle free-space finder on 25.4x25.4mm board
    fs = find_free_space(model, width_mm=6.0, height_mm=4.0, layer="top")
    assert fs["found_count"] >= 1
    assert fs["candidates"][0]["available_size_mm"]["width"] >= 4.0

    # CLI smoke for query & free-space
    epcb2 = tmp_path / "seeded.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")
    assert cli_main(["query", str(epcb2), "--x", "5", "--y", "5", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["component_count"] >= 2
    assert cli_main(["free-space", str(epcb2), "--width", "5", "--height", "4", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["found_count"] >= 1


def test_fix_silkscreen_dry_run_apply_and_rollback_closed_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "proj"
    (proj / "pcb").mkdir(parents=True)
    epcb2 = proj / "pcb" / "PCB1.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")
    orig_sha = sha256_file(epcb2)

    # 1. Dry-run must NOT modify file on disk, must resolve seeded silkscreen conflicts, and create diff PNG
    diff_png = tmp_path / "diff.png"
    dry = fix_silkscreen(proj, mode="dry_run", diff_image_out=diff_png)
    assert dry["status"] == "dry_run_ready"
    assert dry["applied"] is False
    assert dry["conflicts_before"] >= 3
    assert dry["conflicts_after"] < dry["conflicts_before"]
    assert dry["validation"]["passed"] is True
    assert diff_png.is_file() and diff_png.stat().st_size > 2000
    assert sha256_file(epcb2) == orig_sha

    # 2. Apply with mismatched confirm_token must fail safely
    with pytest.raises(ValueError, match="confirm_token mismatch"):
        fix_silkscreen(proj, mode="apply", confirm_token="wrongtoken00")
    assert sha256_file(epcb2) == orig_sha

    # 3. Apply with valid token creates backup and writes validated patch
    applied = fix_silkscreen(proj, mode="apply", confirm_token=dry["confirm_token"])
    assert applied["status"] == "applied"
    assert applied["applied"] is True
    assert Path(applied["backup_snapshot"]).is_dir()
    assert sha256_file(epcb2) != orig_sha

    # 4. Rollback via CLI restores exact original SHA-256
    code = cli_main(["rollback", str(proj), "--json"])
    assert code == 0
    rb = json.loads(capsys.readouterr().out)
    assert rb["status"] == "rolled_back"
    assert rb["sha256"] == orig_sha
    assert sha256_file(epcb2) == orig_sha


def test_all_remaining_mcp_tools_live(tmp_path: Path) -> None:
    epcb2 = tmp_path / "seeded.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")
    server = create_server()

    async def _invoke() -> None:
        # 1. pcb_audit_board_edge_and_congestion
        r1 = await server.call_tool(
            "pcb_audit_board_edge_and_congestion", {"project_path": str(epcb2)}
        )
        assert not getattr(r1, "is_error", False)

        # 2. pcb_query_spatial_context + find_free_space
        r2 = await server.call_tool(
            "pcb_query_spatial_context",
            {
                "project_path": str(epcb2),
                "center_x_mm": 5.0,
                "center_y_mm": 5.0,
                "radius_mm": 8.0,
                "find_free_space_mm": [4.0, 3.0],
            },
        )
        assert not getattr(r2, "is_error", False)

        # 3. pcb_fix_silkscreen dry_run returns TextContent + BEFORE/AFTER ImageContent
        r3 = await server.call_tool(
            "pcb_fix_silkscreen",
            {"project_path": str(epcb2), "mode": "dry_run", "include_preview_image": True},
        )
        assert not getattr(r3, "is_error", False)
        items = r3.content if hasattr(r3, "content") else r3
        txt = next(it for it in items if getattr(it, "type", None) == "text")
        img = next(it for it in items if getattr(it, "type", None) == "image")
        meta = json.loads(txt.text)
        assert meta["status"] == "dry_run_ready"
        assert base64.b64decode(img.data).startswith(b"\x89PNG\r\n\x1a\n")

        # 4. pcb_fix_silkscreen apply with confirm_token succeeds
        r4 = await server.call_tool(
            "pcb_fix_silkscreen",
            {
                "project_path": str(epcb2),
                "mode": "apply",
                "confirm_token": meta["confirm_token"],
                "include_preview_image": False,
            },
        )
        assert not getattr(r4, "is_error", False)
        rollback_latest_snapshot(epcb2)

    asyncio.run(_invoke())


def test_real_4layer_board_silkscreen_fix_closed_loop_if_fetched(tmp_path: Path) -> None:
    src = Path(__file__).resolve().parents[1] / "benchmarks" / "samples" / "case-03-rev3-4layer"
    if not src.is_dir():
        pytest.skip("Real benchmark boards not fetched; run `uv run python benchmarks/fetch_samples.py`")

    work = tmp_path / "case03_copy"
    shutil.copytree(src, work)
    res = fix_silkscreen(work, mode="apply", layer="top")
    assert res["applied"] is True
    assert res["validation"]["passed"] is True
    assert res["validation"]["new_error_delta"] == 0
    assert res["conflicts_before"] == 16
    assert res["conflicts_after"] == 0
    assert res["conflicts_resolved"] == 16

    # Regression check: discover_project must ignore `.pcb-eye-backup/` snapshots
    from pcb_eye.parser import discover_project

    layout = discover_project(work)
    assert len(layout.pcb_files) == 1
    assert ".pcb-eye-backup" not in layout.pcb_files[0].parts

    rb = rollback_latest_snapshot(work)
    assert rb["status"] == "rolled_back"
