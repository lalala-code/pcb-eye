"""Command-line interface for `pcb-eye`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from pcb_eye import __version__
from pcb_eye.analyzers import (
    ALL_CHECKS,
    find_free_space,
    load_board_model,
    query_spatial_context,
    run_p0_audit,
    write_audit_outputs,
)
from pcb_eye.bridge import (
    SUPPORTED_MCP_CLIENTS,
    format_doctor_text,
    generate_mcp_setup,
    run_doctor,
    run_lceda_drc,
    validate_source_file,
)
from pcb_eye.fixers import fix_silkscreen, rollback_latest_snapshot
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
            else ALL_CHECKS
        )
        net_patterns = (
            [p.strip() for p in args.net_patterns.split(",") if p.strip()]
            if args.net_patterns
            else None
        )
        power_net_patterns = (
            [p.strip() for p in args.power_net_patterns.split(",") if p.strip()]
            if args.power_net_patterns
            else None
        )
        model = load_board_model(args.project, board_index=args.board_index)
        report = run_p0_audit(
            model,
            checks=checks,
            silkscreen_layer=args.silk_layer,
            net_patterns=net_patterns,
            min_split_mm=args.min_split_mm,
            stitch_radius_mm=args.stitch_radius_mm,
            max_loop_mm=args.max_loop_mm,
            power_net_patterns=power_net_patterns,
            edge_clearance_mm=args.edge_clearance_mm,
        )
        written = write_audit_outputs(report, args.out) if args.out else None
        if args.render_top > 0 and not args.out:
            print(
                "warning: --render-top ignored because --out <dir> was not specified.",
                file=sys.stderr,
            )
        if args.out and args.render_top > 0:
            crop_dir = f"{args.out}/crops"
            crop_files: list[str] = []
            preset_map = {
                "silkscreen": "silkscreen_audit",
                "return_path": "return_path_audit",
                "decoupling": "power_loop_audit",
                "edge_congestion": "congestion_map",
            }
            for check_key, preset_name in preset_map.items():
                if check_key not in report["results"]:
                    continue
                if preset_name == "congestion_map":
                    if report["results"][check_key]["findings"]:
                        diag = render_diagnostic_view(model, preset=preset_name, size_px=1024)
                        crop_files.append(str(diag.save(f"{crop_dir}/CONGESTION_MAP.png")))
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


def _cmd_fix_silkscreen(args: argparse.Namespace) -> int:
    mode = "apply" if args.apply else "dry_run"
    try:
        res = fix_silkscreen(
            args.project,
            mode=mode,
            confirm_token=args.confirm_token,
            layer=args.layer,
            board_index=args.board_index,
            include_large_labels=args.include_large,
            diff_image_out=args.diff_out,
            validator_path=args.validator,
            verify_drc=args.verify_drc,
            lceda_path=args.lceda_path,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        val = res["validation"]
        val_txt = "PASSED" if val.get("passed") else "FAILED"
        print(
            f"fix-silkscreen [{res['status']}] {res['pcb_file']}\n"
            f"  conflicts: {res['conflicts_before']} -> {res['conflicts_after']} "
            f"(resolved={res['conflicts_resolved']}, moved={res['moved_count']}, skipped_large={res['skipped_large_count']})\n"
            f"  validator: {val_txt} (before_err={val.get('before_errors')}, after_err={val.get('after_errors')}, delta={val.get('new_error_delta')})\n"
            f"  confirm_token: {res['confirm_token']}"
        )
        if res.get("backup_snapshot"):
            print(f"  backup: {res['backup_snapshot']}")
        if res.get("full_audit_diff"):
            fad = res["full_audit_diff"]
            reg_txt = "REGRESSION_DETECTED" if fad.get("non_silkscreen_regression") else "ZERO_REGRESSION"
            print(
                f"  board-diff: {reg_txt} (total={fad['total_before']}->{fad['total_after']}, "
                f"ret={fad['return_path']['delta']:+d}, dec={fad['decoupling']['delta']:+d}, "
                f"edge={fad['edge_congestion']['delta']:+d})"
            )
        if res.get("drc_verification"):
            dv = res["drc_verification"]
            drc_txt = "PASSED" if dv.get("passed") else "ROLLED_BACK"
            print(
                f"  lceda-drc: {drc_txt} (before={dv.get('before_violations')}, "
                f"after={dv.get('after_violations')}, delta={dv.get('new_violations_delta')})"
            )
        if res.get("diff_image"):
            print(f"  diff_image: {res['diff_image']}")
        for m in res["moves"][:10]:
            print(
                f"    - {m['text']:<8} ({m['source_type']}) "
                f"({m['from_mm']['x']},{m['from_mm']['y']}) -> ({m['to_mm']['x']},{m['to_mm']['y']}) mm "
                f"(delta={m['displacement_mm']}mm)"
            )
    no_regression = not bool(res.get("full_audit_diff", {}).get("non_silkscreen_regression", False))
    drc_ok = res.get("drc_verification", {}).get("passed", True)
    return 0 if (res["validation"].get("passed", True) and no_regression and drc_ok) else 1


def _cmd_rollback(args: argparse.Namespace) -> int:
    try:
        res = rollback_latest_snapshot(args.project)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"rollback [OK] restored {res['restored_file']}\n"
            f"  from snapshot: {res['snapshot_dir']}\n"
            f"  sha256: {res['sha256']}"
        )
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    try:
        model = load_board_model(args.project, board_index=args.board_index)
        res = query_spatial_context(
            model,
            center_x_mm=args.x,
            center_y_mm=args.y,
            radius_mm=args.radius,
            layer=args.layer,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"query @ ({args.x}, {args.y}) mm r={args.radius}mm [{args.layer}]: "
            f"components={res['component_count']} nets={res['net_count']} "
            f"vias={res['via_count']} free_ratio={res['free_area_ratio']}"
        )
    return 0


def _cmd_free_space(args: argparse.Namespace) -> int:
    try:
        model = load_board_model(args.project, board_index=args.board_index)
        center = (args.near_x, args.near_y) if (args.near_x is not None and args.near_y is not None) else None
        res = find_free_space(
            model,
            width_mm=args.width,
            height_mm=args.height,
            layer=args.layer,
            search_center_mm=center,
            search_radius_mm=args.radius,
            clearance_mm=args.clearance,
            max_results=args.top,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"free-space {args.width}x{args.height}mm [{args.layer}]: found {res['found_count']} candidate(s)"
        )
        for i, c in enumerate(res["candidates"], start=1):
            print(
                f"  #{i} center=({c['center_mm']['x']},{c['center_mm']['y']})mm "
                f"avail={c['available_size_mm']['width']}x{c['available_size_mm']['height']}mm "
                f"rot={c['recommended_rotation_deg']}deg"
            )
    return 0


def _cmd_drc(args: argparse.Namespace) -> int:
    try:
        res = run_lceda_drc(
            args.project,
            board_index=args.board_index,
            mode=args.mode,
            lceda_path=args.lceda_path,
            timeout_s=args.timeout,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"lceda-pro drc [{res['state']}] {res['pcb_name']} ({res['project_file']})\n"
            f"  violations={res['total_violations']} failed_items={res['failed_items']} "
            f"duration_ms={res['duration_ms']}"
        )
        for g in res.get("groups", []):
            if g.get("count", 0) > 0:
                print(f"    - {g['name']}: {g['count']}")
        for v in res.get("violations", [])[:10]:
            print(f"    * [{v.get('errorType')}] {v.get('ruleName')}: {v.get('explanation')}")
    return 0 if res.get("total_violations", 0) == 0 and res.get("failed_items", 0) == 0 else 1


def _cmd_setup_mcp(args: argparse.Namespace) -> int:
    try:
        res = generate_mcp_setup(
            args.client,
            config_path=args.config,
            write=args.write,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"pcb-eye setup-mcp [{res['client']}]")
        if res.get("target_path"):
            action = "WROTE" if res.get("written") else "DRY-RUN (pass --write to save)"
            print(f"  target : {res['target_path']} [{action}]")
        if res.get("command"):
            print(f"  command: {res['command']}")
        if res.get("snippet"):
            print(res["snippet"])
        print(f"  skill  : {res['skill_path']}")
    return 0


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

    p_audit = sub.add_parser("audit", help="Run P0+P1 deterministic spatial audits on an .eprj3 project.")
    p_audit.add_argument("project", help="Path to an .eprj3 folder, .eprj3 file, or .epcb2 file.")
    p_audit.add_argument("--all", action="store_true", help="Run all P0+P1 spatial primitives (default).")
    p_audit.add_argument(
        "--only",
        default=None,
        help="Comma-separated subset of checks: summary,silkscreen,return_path,decoupling,edge_congestion.",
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
    p_audit.add_argument(
        "--stitch-radius-mm",
        type=float,
        default=2.5,
        help="Max allowed distance to a return stitching via or bridging capacitor at layer transitions (mm).",
    )
    p_audit.add_argument("--max-loop-mm", type=float, default=8.0, help="Max allowed decoupling loop length (mm).")
    p_audit.add_argument(
        "--power-net-patterns",
        default=None,
        help="Optional comma-separated extra regex patterns for custom power rail names in decoupling audit.",
    )
    p_audit.add_argument(
        "--edge-clearance-mm", type=float, default=1.0, help="Min board-edge clearance for fragile parts (mm)."
    )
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

    p_fix = sub.add_parser("fix-silkscreen", help="Auto-reposition colliding silkscreen labels with dry-run & validation.")
    p_fix.add_argument("project", help="Path to an .eprj3 folder, .eprj3 file, or .epcb2 file.")
    mode_group = p_fix.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--dry-run", action="store_true", help="Preview before/after comparison without writing.")
    mode_group.add_argument("--apply", action="store_true", help="Write back with backup snapshot and differential validation.")
    p_fix.add_argument("--layer", choices=["both", "top", "bottom"], default="both")
    p_fix.add_argument(
        "--confirm-token",
        default=None,
        help="Optional 12-char token from --dry-run to guard --apply against stale plans.",
    )
    p_fix.add_argument("--diff-out", default=None, help="Optional PNG path to save BEFORE vs AFTER comparison image.")
    p_fix.add_argument("--include-large", action="store_true", help="Also move decorative STRING labels wider than 12mm.")
    p_fix.add_argument("--validator", default=None, help="Explicit path to EasyEDA validate-source.js.")
    p_fix.add_argument(
        "--verify-drc",
        action="store_true",
        help="Run headless JLCEDA Pro official DRC before & after --apply, auto-rolling back if new violations appear.",
    )
    p_fix.add_argument("--lceda-path", default=None, help="Explicit path to lceda-pro executable for --verify-drc.")
    p_fix.add_argument("--board-index", type=int, default=0)
    p_fix.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_fix.set_defaults(handler=_cmd_fix_silkscreen)

    p_rollback = sub.add_parser("rollback", help="Restore the latest backup snapshot for a project.")
    p_rollback.add_argument("project", help="Path to an .eprj3 folder, .eprj3 file, or .epcb2 file.")
    p_rollback.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_rollback.set_defaults(handler=_cmd_rollback)

    p_query = sub.add_parser("query", help="Query nearby components, nets, and vias around a coordinate (mm).")
    p_query.add_argument("project", help="Path to an .eprj3 project or .epcb2 file.")
    p_query.add_argument("--x", type=float, required=True, help="Center X coordinate (mm).")
    p_query.add_argument("--y", type=float, required=True, help="Center Y coordinate (mm).")
    p_query.add_argument("--radius", type=float, default=5.0, help="Search radius (mm).")
    p_query.add_argument("--layer", choices=["both", "top", "bottom"], default="both")
    p_query.add_argument("--board-index", type=int, default=0)
    p_query.add_argument("--json", action="store_true")
    p_query.set_defaults(handler=_cmd_query)

    p_free = sub.add_parser("free-space", help="Find collision-free component placement boxes (Maximal Empty Rectangles).")
    p_free.add_argument("project", help="Path to an .eprj3 project or .epcb2 file.")
    p_free.add_argument("--width", type=float, required=True, help="Required footprint width (mm).")
    p_free.add_argument("--height", type=float, required=True, help="Required footprint height (mm).")
    p_free.add_argument("--layer", choices=["top", "bottom"], default="top")
    p_free.add_argument("--near-x", type=float, default=None, help="Optional preferred X coordinate (mm).")
    p_free.add_argument("--near-y", type=float, default=None, help="Optional preferred Y coordinate (mm).")
    p_free.add_argument("--radius", type=float, default=None, help="Optional search radius around near point (mm).")
    p_free.add_argument("--clearance", type=float, default=0.4, help="Clearance margin (mm).")
    p_free.add_argument("--top", type=int, default=5, help="Max candidate regions to return.")
    p_free.add_argument("--board-index", type=int, default=0)
    p_free.add_argument("--json", action="store_true")
    p_free.set_defaults(handler=_cmd_free_space)

    p_drc = sub.add_parser(
        "drc",
        help="Run official headless JLCEDA Pro desktop DRC (`eda.pcb_Drc.checkDetailed`) on an .eprj3 project.",
    )
    p_drc.add_argument("project", help="Path to an .eprj3 project folder or .eprj3 manifest file.")
    p_drc.add_argument("--board-index", type=int, default=0, help="PCB index inside project.")
    p_drc.add_argument(
        "--mode",
        choices=["half_offline", "offline", "online"],
        default="half_offline",
        help="JLCEDA Pro headless session mode.",
    )
    p_drc.add_argument("--lceda-path", default=None, help="Explicit path to lceda-pro executable.")
    p_drc.add_argument("--timeout", type=float, default=90.0, help="Timeout in seconds.")
    p_drc.add_argument("--json", action="store_true", help="Output raw DRC JSON.")
    p_drc.set_defaults(handler=_cmd_drc)

    p_setup = sub.add_parser(
        "setup-mcp",
        help="Generate or write MCP client registration config for Cursor, Claude Code, Codex, or standard JSON.",
    )
    p_setup.add_argument(
        "--client",
        choices=list(SUPPORTED_MCP_CLIENTS),
        default="json",
        help="Target MCP client format.",
    )
    p_setup.add_argument("--config", default=None, help="Optional custom config file path to merge into.")
    p_setup.add_argument("--write", action="store_true", help="Write/merge config directly into target file.")
    p_setup.add_argument("--json", action="store_true", help="Output result as JSON.")
    p_setup.set_defaults(handler=_cmd_setup_mcp)

    p_mcp = sub.add_parser("mcp", help="Run the pcb-eye FastMCP server over stdio.")
    p_mcp.set_defaults(handler=_cmd_mcp)

    return parser


def _configure_safe_stdio() -> None:
    """Prevent UnicodeEncodeError on non-UTF8 terminals (e.g., Windows GBK/cp936)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: Sequence[str] | None = None) -> int:
    _configure_safe_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
