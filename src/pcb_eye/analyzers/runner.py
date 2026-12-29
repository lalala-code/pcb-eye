"""High-level audit runner and Markdown/JSON report formatter shared by CLI and MCP."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pcb_eye.analyzers.decoupling import check_decoupling_loops
from pcb_eye.analyzers.edge_congestion import analyze_board_edge_and_congestion
from pcb_eye.analyzers.models import AnalyzerResult
from pcb_eye.analyzers.return_path import check_return_path
from pcb_eye.analyzers.silkscreen import audit_silkscreen
from pcb_eye.analyzers.summary import inspect_board_summary
from pcb_eye.geometry import BoardModel, build_board_model
from pcb_eye.parser import discover_project, parse_epcb2

ALL_P0_CHECKS: tuple[str, ...] = ("summary", "silkscreen", "return_path", "decoupling")
ALL_CHECKS: tuple[str, ...] = (*ALL_P0_CHECKS, "edge_congestion")


def load_board_model(project_path: str | Path, *, board_index: int = 0) -> BoardModel:
    """Resolve an `.eprj3` project or `.epcb2` path and build its `BoardModel`."""
    layout = discover_project(project_path)
    if not layout.pcb_files:
        raise FileNotFoundError(f"No .epcb2 PCB file found under: {project_path}")
    if board_index < 0 or board_index >= len(layout.pcb_files):
        raise ValueError(
            f"board_index {board_index} out of range (found {len(layout.pcb_files)} PCB file(s))"
        )
    doc = parse_epcb2(layout.pcb_files[board_index])
    return build_board_model(doc)


def run_p0_audit(
    model: BoardModel,
    *,
    checks: tuple[str, ...] = ALL_CHECKS,
    silkscreen_layer: str = "both",
    net_patterns: list[str] | None = None,
    min_split_mm: float = 0.8,
    stitch_radius_mm: float = 2.5,
    max_loop_mm: float = 8.0,
    power_net_patterns: list[str] | None = None,
    edge_clearance_mm: float = 1.0,
) -> dict[str, Any]:
    """Run selected deterministic spatial analyzers and aggregate counts."""
    results: dict[str, AnalyzerResult] = {}
    for name in checks:
        if name == "summary":
            results["summary"] = inspect_board_summary(model)
        elif name == "silkscreen":
            results["silkscreen"] = audit_silkscreen(model, layer=silkscreen_layer)
        elif name == "return_path":
            results["return_path"] = check_return_path(
                model,
                net_patterns=net_patterns,
                min_split_mm=min_split_mm,
                stitch_radius_mm=stitch_radius_mm,
            )
        elif name == "decoupling":
            results["decoupling"] = check_decoupling_loops(
                model, max_loop_mm=max_loop_mm, power_net_patterns=power_net_patterns
            )
        elif name == "edge_congestion":
            results["edge_congestion"] = analyze_board_edge_and_congestion(
                model, edge_clearance_mm=edge_clearance_mm
            )
        else:
            raise ValueError(f"Unknown analyzer '{name}'. Expected one of {ALL_CHECKS}.")

    totals = {"error": 0, "warning": 0, "info": 0}
    total_findings = 0
    for res in results.values():
        sc = res.severity_counts()
        for k in totals:
            totals[k] += sc.get(k, 0)
        total_findings += len(res.findings)

    return {
        "board_path": model.source_path,
        "title": model.title,
        "checks_run": list(checks),
        "total_findings": total_findings,
        "severity_counts": totals,
        "results": {k: v.to_dict() for k, v in results.items()},
    }


def format_audit_markdown(report: dict[str, Any]) -> str:
    """Render a clean human- and VLM-readable Markdown audit report."""
    lines = [
        f"# `pcb-eye` Spatial Audit Report — {report['title']}",
        "",
        f"- **Board**: `{report['board_path']}`",
        f"- **Checks**: `{', '.join(report['checks_run'])}`",
        (
            f"- **Findings**: **{report['total_findings']}** "
            f"(error: {report['severity_counts']['error']}, "
            f"warning: {report['severity_counts']['warning']}, "
            f"info: {report['severity_counts']['info']})"
        ),
        "",
    ]

    results = report["results"]
    if "summary" in results:
        s = results["summary"]["summary"]
        dims = s["dimensions_mm"]
        lines.extend(
            [
                "## 1. Board Summary",
                "",
                (
                    f"- **Dimensions**: `{dims['width']} x {dims['height']} mm` (`{dims['area_cm2']} cm^2`, "
                    f"JLC 10×10cm: `{'YES' if s['within_jlc_10x10cm'] else 'NO'}`)"
                ),
                f"- **Stackup ({s['copper_layer_count']}L)**: `{', '.join(s['stackup'])}`",
                f"- **Pour coverage (%)**: `{s['pour_coverage_pct']}`",
                (
                    f"- **Entities**: {s['counts']['components_total']} components "
                    f"(Top={s['counts']['components_top']}, Bottom={s['counts']['components_bottom']}), "
                    f"{s['counts']['pads']} pads, {s['counts']['tracks']} tracks, "
                    f"{s['counts']['vias']} vias, {s['counts']['silk_texts']} silkscreen labels"
                ),
                (
                    f"- **Min trace / via hole**: `{s['manufacturing']['min_track_width_mil']} mil` / "
                    f"`{s['manufacturing']['min_via_hole_mm']} mm`"
                ),
                "",
            ]
        )

    for key, title in [
        ("summary", "Board Process Risks"),
        ("silkscreen", "Silkscreen Collision Audit"),
        ("return_path", "High-Speed Return Path Audit"),
        ("decoupling", "Decoupling Capacitor Loop Audit"),
        ("edge_congestion", "Board Edge Clearance & Routing Congestion"),
    ]:
        if key not in results:
            continue
        sec = results[key]
        findings = sec["findings"]
        lines.append(f"## {title} ({len(findings)} finding(s))")
        lines.append("")
        if not findings:
            lines.append("_No issues detected._")
            lines.append("")
            continue

        lines.append("| ID | Severity | Code | Layer | Location (mm) | Summary |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for f in findings[:50]:
            loc = f["location_mm"]
            lines.append(
                f"| `{f['finding_id']}` | **{f['severity']}** | `{f['code']}` | "
                f"`{f['layer']}` | `({loc['x']}, {loc['y']})` | {f['summary']} |"
            )
        if len(findings) > 50:
            lines.append(f"\n_... truncated {len(findings) - 50} additional findings; see `audit_report.json`._")
        lines.append("")

    return "\n".join(lines)


def write_audit_outputs(report: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    """Write `audit_report.json` and `audit_report.md` into `out_dir`."""
    target = Path(out_dir).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "audit_report.json"
    md_path = target / "audit_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(format_audit_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}
