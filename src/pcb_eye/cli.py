"""Command-line interface for `pcb-eye`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from pcb_eye import __version__
from pcb_eye.bridge import format_doctor_text, run_doctor
from pcb_eye.parser import inspect_project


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
            f"  lines={board['total_lines']} parsed={board['parsed_records']} "
            f"active={board['active_record_count']} deleted={board['deleted_record_count']} "
            f"malformed={board['malformed_line_count']} max_ticket={board['max_ticket']}"
        )
        if board["type_counts"]:
            summary_pairs = ", ".join(f"{k}:{v}" for k, v in board["type_counts"].items())
            print(f"  types: {summary_pairs}")
        if args.probe and "probe" in board:
            focus = board["probe"]["poc_focus"]
            print(f"  [PoC] copper/pour types: {list(focus['copper_and_pour_types'].keys())}")
            print(f"  [PoC] silkscreen text types: {list(focus['silkscreen_text_types'].keys())}")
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
        help="Include Week-1 PoC schema probe (POUR/FILL and STRING/TEXT payload keys).",
    )
    p_inspect.set_defaults(handler=_cmd_inspect)

    p_audit = sub.add_parser("audit", help="[Week 2] Run deterministic spatial audits on an .eprj3 project.")
    p_audit.add_argument("project", help="Path to an .eprj3 project.")
    p_audit.add_argument("--all", action="store_true", help="Run all enabled spatial primitives.")
    p_audit.add_argument("--out", default="./report", help="Directory for Markdown/HTML and PNG outputs.")
    p_audit.set_defaults(handler=lambda _a: _cmd_unimplemented("Week 2", "audit"))

    p_render = sub.add_parser("render", help="[Week 3] Render a VLM visual-prompting diagnostic PNG crop.")
    p_render.add_argument("project", help="Path to an .eprj3 project.")
    p_render.add_argument(
        "--preset",
        choices=["silkscreen_audit", "return_path_audit", "power_loop_audit", "congestion_map"],
        default="silkscreen_audit",
    )
    p_render.add_argument("--net", default=None, help="Target net name to highlight.")
    p_render.add_argument("--out", default="crop.png", help="Output PNG path.")
    p_render.set_defaults(handler=lambda _a: _cmd_unimplemented("Week 3", "render"))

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
