"""Tests for Week-3 VLM diagnostic presets, Set-of-Mark markers, before/after diff, and MCP multimodal tools."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest

from pcb_eye.cli import main as cli_main
from pcb_eye.geometry import build_board_model
from pcb_eye.mcp_server import create_server
from pcb_eye.parser import parse_epcb2_text
from pcb_eye.renderer import (
    DIAGNOSTIC_PRESETS,
    compose_before_after,
    render_diagnostic_view,
)
from tests.test_analyzers_p0 import SEEDED_DEFECT_EPCB2


def test_all_four_diagnostic_presets_and_before_after_composer(tmp_path: Path) -> None:
    model = build_board_model(parse_epcb2_text(SEEDED_DEFECT_EPCB2))

    rendered = {}
    for preset in DIAGNOSTIC_PRESETS:
        res = render_diagnostic_view(model, preset=preset, size_px=512)
        assert res.preset == preset
        assert res.image.width >= 200 and res.image.height >= 200
        assert len(res.roi_mm) == 4
        assert len(res.markers) >= 1
        png_bytes = res.to_png_bytes()
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        saved = res.save(tmp_path / f"{preset}.png")
        assert saved.is_file()
        rendered[preset] = res.image

    diff_img = compose_before_after(
        rendered["silkscreen_audit"],
        rendered["return_path_audit"],
        title="Dry-Run Preview",
    )
    assert diff_img.width > rendered["silkscreen_audit"].width * 2


def test_cli_diagnostic_render_and_audit_render_top(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epcb2 = tmp_path / "seeded.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")

    out_png = tmp_path / "ret.png"
    code = cli_main(
        [
            "render",
            str(epcb2),
            "--preset",
            "return_path_audit",
            "--finding",
            "RET-001",
            "--size",
            "512",
            "--out",
            str(out_png),
            "--json",
        ]
    )
    assert code == 0
    assert out_png.is_file()
    payload = json.loads(capsys.readouterr().out)
    assert payload["diagnostic"]["preset"] == "return_path_audit"
    assert payload["diagnostic"]["markers"][0]["finding_id"] == "RET-001"

    report_dir = tmp_path / "audit_out"
    code2 = cli_main(
        ["audit", str(epcb2), "--all", "--out", str(report_dir), "--render-top", "1", "--json"]
    )
    assert code2 == 0
    audit_payload = json.loads(capsys.readouterr().out)
    crops = audit_payload["written_files"]["diagnostic_crops"]
    assert len(crops) == 4  # 1 silkscreen + 1 return_path + 1 decoupling + 1 congestion_map
    for cpath in crops:
        assert Path(cpath).is_file()


def test_mcp_multimodal_render_and_p0_tools(tmp_path: Path) -> None:
    epcb2 = tmp_path / "seeded.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")
    server = create_server()

    async def _invoke() -> None:
        # 1. Verify P0 audit MCP tool
        sum_res = await server.call_tool("pcb_load_summary", {"project_path": str(epcb2)})
        assert not getattr(sum_res, "is_error", False)

        # 2. Verify multimodal diagnostic view MCP tool returns TextContent + PNG ImageContent
        diag_res = await server.call_tool(
            "pcb_render_diagnostic_view",
            {
                "project_path": str(epcb2),
                "preset": "power_loop_audit",
                "finding_id": "DEC-001",
                "size_px": 512,
            },
        )
        assert not getattr(diag_res, "is_error", False)
        items = diag_res.content if hasattr(diag_res, "content") else diag_res
        types = [getattr(it, "type", None) for it in items]
        assert "text" in types
        assert "image" in types

        text_item = next(it for it in items if getattr(it, "type", None) == "text")
        meta = json.loads(text_item.text)
        assert meta["preset"] == "power_loop_audit"
        assert meta["markers"][0]["finding_id"] == "DEC-001"

        img_item = next(it for it in items if getattr(it, "type", None) == "image")
        raw_png = base64.b64decode(img_item.data)
        assert raw_png.startswith(b"\x89PNG\r\n\x1a\n")

    asyncio.run(_invoke())
