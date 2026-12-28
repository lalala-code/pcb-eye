"""Command-line interface for `pcb-eye`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from pcb_eye import __version__
from pcb_eye.analyzers import ALL_P0_CHECKS, load_board_model, run_p0_audit, write_audit_outputs
from pcb_eye.bridge import format_doctor_text, run_doctor, validate_source_file
from pcb_eye.geometry import build_board_model
from pcb_eye.parser import discover_project, inspect_project, parse_epcb2
from pcb_eye.renderer import (
    ALL_RENDER_PRESETS,
    DIAGNOSTIC_PRESETS,
    render_board_to_file,
    render_diagnostic_view,
)


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(validator_path=args.validator)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_doctor_text(report))
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    try:
        result = inspect_project(args.project, probe=args.probe)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    project = result["project"]
    print(f"Project root : {project['root']}")
    print(f"Project file : {project['project_file'] or '(none)'}")
    print(
        f"Documents    : {len(project['pcb_files'])} PCB, "
        f"{len(project['sch_files'])} SCH, {len(project['panel_files'])} PANEL"
    )
    for board in result["boards"]:
        print()
        print(f"Board: {board['path']}")
        print(
            f"  sections={board['section_count']} lines={board['total_lines']} "
            f"parsed={board['parsed_records']} active={board['active_record_count']} "
            f"deleted={board['deleted_record_count']} malformed={board['malformed_line_count']} "
            f"max_ticket={board['max_ticket']}"
        )
        overview = board.get("pcb_overview")
        if overview:
            print(
                f"  overview: components={overview['component_count']} "
                f"pours={overview['pour_count']} (poured={overview['poured_matched_count']}/{overview['poured_count']}) "
                f"layer_fills={overview['layer_fill_count']} "
                f"silk_text={overview['silkscreen_string_count']}string+{overview['silkscreen_visible_attr_count']}attr"
            )
        if board["type_counts"]:
            summary_pairs = ", ".join(f"{k}:{v}" for k, v in board["type_counts"].items())
            print(f"  types: {summary_pairs}")
        if args.probe and "probe" in board:
            focus = board["probe"]["poc_focus"]
            print(f"  [PoC] copper/pour types: {list(focus['copper_and_pour_types'].keys())}")
            print(f"  [PoC] silkscreen text types: {list(focus['silkscreen_text_types'].keys())}")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    try:
        result = validate_source_file(
            args.file,
            doc_type=args.doc,
            lenient=args.lenient,
            quiet=args.quiet,
            fail_on_warning=args.fail_on_warning,
            validator_path=args.validator,
        )
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "OK" if result["ok"] else "FAILED"
        summary = result.get("summary", {})
        print(
            f"validate [{status}] {args.file} "
            f"(errors={summary.get('error', 0)}, warnings={summary.get('warning', 0)}, info={summary.get('info', 0)})"
        )
        for prob in result.get("problems", [])[:20]:
            sev = str(prob.get("severity", "info")).upper()
            code = prob.get("code", "")
            line = prob.get("fileLine", "?")
            msg = prob.get("message", "")
            print(f"  [{sev}] {code} (line {line}): {msg}")

    return 0 if result["ok"] and result["exit_code"] == 0 else 1


def _cmd_render(args: argparse.Namespace) -> int:
    try:
        layout = discover_project(args.project)
        if not layout.pcb_files:
            print(f"error: no .epcb2 board found under {args.project}", file=sys.stderr)
            return 1
        board_idx = args.board_index
        if board_idx < 0 or board_idx >= len(layout.pcb_files):
            print(
                f"error: board_index {board_idx} out of range (found {len(layout.pcb_files)} PCB files)",
                file=sys.stderr,
            )
            return 1
        doc = parse_epcb2(layout.pcb_files[board_idx])
        model = build_board_model(doc)

        roi_mm: tuple[float, float, float, float] | None = None
        if args.roi:
            parts = [float(x.strip()) for x in args.roi.split(",")]
            if len(parts) != 4:
                raise ValueError("--roi must have 4 comma-separated numbers: xmin,ymin,xmax,ymax (mm)")
            roi_mm = (parts[0], parts[1], parts[2], parts[3])

        if args.preset in DIAGNOSTIC_PRESETS:
            diag = render_diagnostic_view(
                model,
                preset=args.preset,
                finding_id=args.finding,
                net_name=args.net,
                roi_mm=roi_mm,
                size_px=args.size,
                layer=args.silk_layer,
            )
            saved = diag.save(args.out)
            payload = {
                "status": "ok",
                "output": str(saved),
                "diagnostic": diag.metadata_dict(),
                "board": model.summary_mm(),
            }
        else:
            saved = render_board_to_file(
                model,
                args.out,
                preset=args.preset,
                max_dim_px=args.size,
                roi_mm=roi_mm,
                highlight_net=args.net,
            )
            payload = {
                "status": "ok",
                "output": str(saved),
                "preset": args.preset,
                "board": model.summary_mm(),
            }
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        b = payload["board"]
        print(
            f"Rendered [{args.preset}] -> {saved}\n"
            f"  board={b['title']} ({b['width_mm']}x{b['height_mm']} mm, {b['copper_layer_count']}L) "
            f"components={b['counts']['components']} pads={b['counts']['pads']} "
            f"tracks={b['counts']['tracks']} vias={b['counts']['vias']} "
            f"pours={b['counts']['pours_with_copper']}/{b['counts']['pours']} "
            f"build={b['build_ms']}ms"
        )
        if "diagnostic" in payload:
            dm = payload["diagnostic"]
            print(f"  diagnostic: roi_mm={dm['roi_mm']} markers={dm['marker_count']}")
            for m in dm["markers"][:6]:
                print(f"    {m['marker']} {m['finding_id']} [{m['severity']}] {m['code']}")
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    try:
        checks = (
            tuple(c.strip() for c in args.only.split(",") if c.strip())
            if args.only
            else ALL_P0_CHECKS
        )
        net_patterns = (
            [p.strip() for p in args.net_patterns.split(",") if p.strip()]
            if args.net_patterns
            else None
        )
        model = load_board_model(args.project, board_index=args.board_index)
        report = run_p0_audit(
            model,
            checks=checks,
            silkscreen_layer=args.silk_layer,
            net_patterns=net_patterns,
            min_split_mm=args.min_split_mm,
            max_loop_mm=args.max_loop_mm,
        )
        written = write_audit_outputs(report, args.out) if args.out else None
        if args.out and args.render_top > 0:
            crop_dir = f"{args.out}/crops"
            crop_files: list[str] = []
            preset_map = {
                "silkscreen": "silkscreen_audit",
                "return_path": "return_path_audit",
                "decoupling": "power_loop_audit",
            }
            for check_key, preset_name in preset_map.items():
                if check_key not in report["results"]:
                    continue
                for f in report["results"][check_key]["findings"][: args.render_top]:
                    fid = f["finding_id"]
                    diag = render_diagnostic_view(
                        model, preset=preset_name, finding_id=fid, size_px=1024
                    )
                    crop_files.append(str(diag.save(f"{crop_dir}/{fid}.png")))
            if written is not None:
                written["diagnostic_crops"] = crop_files
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if written is not None:
        report["written_files"] = written

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    sc = report["severity_counts"]
    print(
        f"pcb-eye audit [{report['title']}] -> {report['total_findings']} finding(s) "
        f"(error={sc['error']}, warning={sc['warning']}, info={sc['info']})"
    )
    for name, sec in report["results"].items():
        print(f"  - {name:<12}: {sec['finding_count']} finding(s) {sec['severity_counts']}")
        for f in sec["findings"][:5]:
            loc = f["location_mm"]
            print(
                f"      [{f['severity'].upper():<7}] {f['finding_id']} {f['code']} "
                f"@ ({loc['x']},{loc['y']})mm: {f['summary']}"
            )
    if written is not None:
        print(f"Report saved: {written['markdown']}")
    return 0


def _cmd_unimplemented(milestone: str, feature: str) -> int:
    payload = {
        "status": "not_implemented",
        "feature": feature,
        "planned_milestone": milestone,
        "hint": "See docs/architecture.md for the 6-week milestone roadmap.",
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
    return 2


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from pcb_eye.mcp_server import run_stdio

    return run_stdio()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pcb-eye",
        description="Spatial perception and visual inspection engine for JLCEDA Pro (.eprj3) PCBs.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doctor = sub.add_parser("doctor", help="Check Python packages, Node, lceda-pro CLI, and validator status.")
    p_doctor.add_argument("--json", action="store_true", help="Output diagnostics as JSON.")
    p_doctor.add_argument("--validator", default=None, help="Explicit path to EasyEDA validate-source.js.")
    p_doctor.set_defaults(handler=_cmd_doctor)

    p_inspect = sub.add_parser("inspect", help="Parse an .eprj3 folder or .epcb2 file and inspect structure.")
    p_inspect.add_argument("project", help="Path to an .eprj3 folder, .eprj3 file, or .epcb2 file.")
    p_inspect.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_inspect.add_argument(
        "--probe",
        action="store_true",
        help="Include Week-1 PoC schema probe (POUR/POURED/LAYER_FILL and STRING/ATTR payload keys).",
    )
    p_inspect.set_defaults(handler=_cmd_inspect)

    p_validate = sub.add_parser(
        "validate",
        help="Validate an .epcb2/.esch2/.epan2 source file via official EasyEDA validate-source.js.",
    )
    p_validate.add_argument("file", help="Path to an EasyEDA record-stream source file (e.g. .epcb2).")
    p_validate.add_argument("--doc", default=None, help="Expected DOCHEAD docType (e.g. PCB).")
    p_validate.add_argument("--lenient", action="store_true", help="Downgrade missing required fields to warnings.")
    p_validate.add_argument("--quiet", action="store_true", help="Hide info-level diagnostics.")
    p_validate.add_argument("--fail-on-warning", action="store_true", help="Return non-zero on warnings.")
    p_validate.add_argument("--validator", default=None, help="Explicit path to validate-source.js.")
    p_validate.add_argument("--json", action="store_true", help="Output full validator JSON.")
    p_validate.set_defaults(handler=_cmd_validate)

    p_audit = sub.add_parser("audit", help="Run P0 deterministic spatial audits on an .eprj3 project.")
    p_audit.add_argument("project", help="Path to an .eprj3 folder, .eprj3 file, or .epcb2 file.")
    p_audit.add_argument("--all", action="store_true", help="Run all P0 spatial primitives (default).")
    p_audit.add_argument(
        "--only",
        default=None,
        help="Comma-separated subset of checks: summary,silkscreen,return_path,decoupling.",
    )
    p_audit.add_argument(
        "--silk-layer",
        choices=["both", "top", "bottom"],
        default="both",
        help="Silkscreen side(s) to audit.",
    )
    p_audit.add_argument(
        "--net-patterns",
        default=None,
        help="Comma-separated regex patterns for high-speed return-path audit.",
    )
    p_audit.add_argument("--min-split-mm", type=float, default=0.8, help="Min reference split gap to flag (mm).")
    p_audit.add_argument("--max-loop-mm", type=float, default=8.0, help="Max allowed decoupling loop length (mm).")
    p_audit.add_argument("--board-index", type=int, default=0, help="Index when project has multiple .epcb2 files.")
    p_audit.add_argument("--out", default=None, help="Optional directory to save audit_report.json and .md.")
    p_audit.add_argument(
        "--render-top",
        type=int,
        default=0,
        help="Render top N Set-of-Mark diagnostic PNG crops per category into <out>/crops/.",
    )
    p_audit.add_argument("--json", action="store_true", help="Output full structured JSON.")
    p_audit.set_defaults(handler=_cmd_audit)

    p_render = sub.add_parser("render", help="Render a PCB board view or VLM Set-of-Mark diagnostic crop to PNG.")
    p_render.add_argument("project", help="Path to an .eprj3 folder, .eprj3 file, or .epcb2 file.")
    p_render.add_argument(
        "--preset",
        choices=list(ALL_RENDER_PRESETS),
        default="overview",
        help="Render preset: overview/top/bottom/inner or silkscreen_audit/return_path_audit/power_loop_audit/congestion_map.",
    )
    p_render.add_argument("--finding", default=None, help="Focus diagnostic preset on a specific finding_id (e.g. RET-001).")
    p_render.add_argument("--net", default=None, help="Highlight or focus on a specific net name.")
    p_render.add_argument(
        "--silk-layer",
        choices=["both", "top", "bottom"],
        default="both",
        help="Silkscreen layer filter for silkscreen_audit.",
    )
    p_render.add_argument(
        "--roi",
        default=None,
        help="Optional crop box in mm: xmin,ymin,xmax,ymax.",
    )
    p_render.add_argument("--size", type=int, default=1024, help="Max output dimension in pixels.")
    p_render.add_argument("--board-index", type=int, default=0, help="Index when project has multiple .epcb2 files.")
    p_render.add_argument("--out", default="board.png", help="Output PNG path.")
    p_render.add_argument("--json", action="store_true", help="Output render metadata as JSON.")
    p_render.set_defaults(handler=_cmd_render)

    p_fix = sub.add_parser("fix-silkscreen", help="[Week 4] Auto-reposition colliding silkscreen labels.")
    p_fix.add_argument("project", help="Path to an .eprj3 project.")
    mode_group = p_fix.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--dry-run", action="store_true", help="Preview before/after comparison without writing.")
    mode_group.add_argument("--apply", action="store_true", help="Write back with backup snapshot and validation.")
    p_fix.set_defaults(handler=lambda _a: _cmd_unimplemented("Week 4", "fix-silkscreen"))

    p_rollback = sub.add_parser("rollback", help="[Week 4] Restore the latest backup snapshot for a project.")
    p_rollback.add_argument("project", help="Path to an .eprj3 project.")
    p_rollback.set_defaults(handler=lambda _a: _cmd_unimplemented("Week 4", "rollback"))

    p_mcp = sub.add_parser("mcp", help="Run the pcb-eye FastMCP server over stdio.")
    p_mcp.set_defaults(handler=_cmd_mcp)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))
