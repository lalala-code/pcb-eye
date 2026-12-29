"""Unit tests for the multi-vendor model compatibility evaluation suite (`benchmarks/run_multi_model_eval.py`)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_analyzers_p0 import SEEDED_DEFECT_EPCB2


def _load_multi_eval():
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "run_multi_model_eval.py"
    spec = importlib.util.spec_from_file_location("pcb_eye_multi_eval", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_multi_model_tool_calling_loop_and_vision_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_multi_eval()

    epcb2 = tmp_path / "board.epcb2"
    epcb2.write_text(SEEDED_DEFECT_EPCB2, encoding="utf-8", newline="\n")
    executor = mod.LocalPcbEyeExecutor(epcb2)

    seen_payloads: list[dict[str, Any]] = []

    def fake_http(_base_url: str, _key: str, payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        seen_payloads.append(payload)
        if len(seen_payloads) == 1:
            return {
                "usage": {"prompt_tokens": 500, "completion_tokens": 80, "total_tokens": 580},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_1",
                                    "type": "function",
                                    "function": {
                                        "name": "pcb_load_summary",
                                        "arguments": json.dumps({"project_path": str(epcb2)}),
                                    },
                                },
                                {
                                    "id": "tc_2",
                                    "type": "function",
                                    "function": {
                                        "name": "pcb_render_diagnostic_view",
                                        "arguments": json.dumps(
                                            {
                                                "project_path": str(epcb2),
                                                "preset": "return_path_audit",
                                                "finding_id": "RET-001",
                                            }
                                        ),
                                    },
                                },
                            ],
                        }
                    }
                ],
            }
        return {
            "usage": {"prompt_tokens": 900, "completion_tokens": 120, "total_tokens": 1020},
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": (
                            "4 层板共 295 器件。RET-001: USB_DM 跨空洞 2.53mm；"
                            "DEC-001: U3.28->C5 回路 15.98mm；顶层丝印冲突 16->0，confirm_token=da045cf7d89f。"
                        ),
                    }
                }
            ],
        }

    monkeypatch.setattr(mod, "_http_post_chat", fake_http)
    rec = mod.run_single_vendor_eval(
        vendor_label="MockVLM",
        base_url="https://example.invalid/v1",
        model_name="mock-vl-1",
        api_key="sk-secret-never-logged",
        supports_vision=True,
        executor=executor,
    )
    assert rec.status == "passed"
    assert rec.score == 5
    assert rec.total_tokens == 1600
    assert rec.tools_called == ["pcb_load_summary", "pcb_render_diagnostic_view"]
    # Verify Set-of-Mark PNG was injected into turn 2 as multimodal `image_url`
    assert len(seen_payloads) == 2
    turn2_msgs = seen_payloads[1]["messages"]
    assert any(
        isinstance(m.get("content"), list)
        and any(part.get("type") == "image_url" for part in m["content"])
        for m in turn2_msgs
    )
    # Ensure secret key never leaks into report markdown
    md = mod.render_compatibility_markdown([mod.asdict(rec)], "case-03-rev3-4layer")
    assert "sk-secret-never-logged" not in md
    assert "MockVLM" in md and "5/5" in md


def test_multi_model_manual_merge_cli(tmp_path: Path) -> None:
    mod = _load_multi_eval()
    reply = tmp_path / "openai_reply.txt"
    reply.write_text(
        "4层板295器件，RET-001 USB_DM 2.53mm，DEC-001 U3->C5 15.98mm，丝印 16->0，token da045cf7d89f",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    rc = mod.main(
        [
            "--out",
            str(out_dir),
            "--merge-manual",
            "--vendor-label",
            "OpenAI (Client MCP)",
            "--model-override",
            "gpt-5",
            "--vision",
            "--response-file",
            str(reply),
            "--tools-used",
            "pcb_load_summary,pcb_audit_return_path,pcb_audit_decoupling,pcb_fix_silkscreen",
            "--latency",
            "18.4",
        ]
    )
    assert rc == 0
    report_json = json.loads((out_dir / "multi_model_results.json").read_text(encoding="utf-8"))
    assert len(report_json["records"]) == 1
    assert report_json["records"][0]["score"] == 5
    assert (out_dir / "multi_model_compatibility.md").is_file()
