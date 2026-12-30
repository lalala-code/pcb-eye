"""Safe `.epcb2` incremental log patcher, backup snapshots, rollback, and differential validator."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pcb_eye.bridge.lceda_cli import find_lceda_pro_executable, validate_source_with_lceda_pro
from pcb_eye.bridge.validator import find_validator_script, validate_source_text
from pcb_eye.parser import discover_project, parse_epcb2_line

BACKUP_DIR_NAME = ".pcb-eye-backup"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _find_pcb_section_insert_index(lines: list[str]) -> tuple[int, int]:
    """Locate `(insert_line_idx, max_ticket)` for the primary non-deleted `PCB` DOCHEAD section.

    Returns the 0-based index in `lines` immediately before the next `DOCHEAD` (or `len(lines)`
    if the PCB section runs to EOF), ensuring appended records always land inside the `PCB`
    document section rather than inside trailing embedded `FOOTPRINT`/`FONT` sections.
    """
    in_pcb = False
    pcb_found = False
    insert_idx = len(lines)
    max_ticket = 0

    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            rec = parse_epcb2_line(stripped, idx + 1)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue

        if rec.record_type == "DOCHEAD":
            if in_pcb:
                insert_idx = idx
                break
            doc_type = (rec.payload or {}).get("docType")
            if doc_type == "PCB":
                in_pcb = True
                pcb_found = True
                max_ticket = max(max_ticket, rec.ticket)
            continue

        if in_pcb:
            max_ticket = max(max_ticket, rec.ticket)

    if not pcb_found:
        # Fallback for single-section headerless files
        for idx, raw in enumerate(lines):
            if not raw.strip():
                continue
            try:
                rec = parse_epcb2_line(raw, idx + 1)
                max_ticket = max(max_ticket, rec.ticket)
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        return (len(lines), max_ticket)

    return (insert_idx, max_ticket)


def append_pcb_records(
    original_text: str,
    updates: list[tuple[str, str, dict[str, Any]]],
) -> tuple[str, list[int]]:
    """Append updated `(record_type, record_id, payload)` records inside the PCB section.

    Strictly follows EasyEDA Pro record framing:
    - LF (`\\n`) line endings only (no CRLF)
    - Every line except the very last line of the file ends with `|`
    - `ticket` monotonically increases above the PCB section's `max_ticket`
    """
    if not updates:
        return (original_text, [])

    has_bom = original_text.startswith("\ufeff")
    clean = original_text.removeprefix("\ufeff")
    raw_lines = clean.splitlines()
    # Strip trailing empty lines so last-line delimiter logic stays exact
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()

    insert_idx, max_ticket = _find_pcb_section_insert_index(raw_lines)
    appending_at_eof = insert_idx == len(raw_lines)

    # If appending at EOF, ensure the previous last line ends with `|` delimiter
    if appending_at_eof and raw_lines and not raw_lines[-1].endswith("|"):
        raw_lines[-1] = raw_lines[-1] + "|"

    new_lines: list[str] = []
    inserted_line_numbers: list[int] = []
    next_ticket = max_ticket
    for pos, (rec_type, rec_id, payload) in enumerate(updates):
        next_ticket += 1
        header = json.dumps(
            {"type": rec_type, "ticket": next_ticket, "id": rec_id},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        is_very_last_line = appending_at_eof and (pos == len(updates) - 1)
        suffix = "" if is_very_last_line else "|"
        new_lines.append(f"{header}||{body}{suffix}")
        inserted_line_numbers.append(insert_idx + pos + 1)

    merged = [*raw_lines[:insert_idx], *new_lines, *raw_lines[insert_idx:]]
    result_text = "\n".join(merged)
    if has_bom:
        result_text = "\ufeff" + result_text
    return (result_text, inserted_line_numbers)


def validate_patch_differential(
    original_text: str,
    patched_text: str,
    inserted_line_numbers: list[int],
    *,
    validator_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run differential official `validate-source.js` verification on patched `.epcb2` text.

    Ensures zero newly introduced errors overall AND zero errors on any inserted line.
    (Legacy real-world JLCEDA exports can carry pre-existing untouched warnings/errors.)
    """
    script = find_validator_script(validator_path)
    use_node_script = script is not None and shutil.which("node") is not None
    lceda_exe = None if use_node_script else find_lceda_pro_executable()

    if use_node_script and script is not None:
        validator_engine = "validate-source.js"
        validator_label = str(script)
        # Do not force `--doc PCB` on multi-section `.epcb2` streams (avoids spurious
        # `EXPECTED_DOC_TYPE_MISMATCH` warnings on embedded FOOTPRINT/SYMBOL/FONT sections).
        before = validate_source_text(original_text, doc_type=None, validator_path=script)
        after = validate_source_text(patched_text, doc_type=None, validator_path=script)
    elif lceda_exe is not None:
        validator_engine = "lceda-pro format validate"
        validator_label = f"{lceda_exe} format validate"
        with tempfile.TemporaryDirectory(prefix="pcb_eye_lceda_val_") as td:
            f_before = Path(td) / "before.epcb2"
            f_after = Path(td) / "after.epcb2"
            f_before.write_text(original_text, encoding="utf-8", newline="\n")
            f_after.write_text(patched_text, encoding="utf-8", newline="\n")
            before = validate_source_with_lceda_pro(f_before, lceda_path=lceda_exe)
            after = validate_source_with_lceda_pro(f_after, lceda_path=lceda_exe)
    else:
        reason = (
            "Node.js (`node`) not found in PATH and JLCEDA Pro CLI unavailable; skipped external schema check."
            if script is not None
            else "Neither validate-source.js nor JLCEDA Pro CLI installed; skipped external schema check."
        )
        return {
            "validator_available": False,
            "passed": True,
            "note": reason,
        }

    before_summary = before.get("summary", {})
    after_summary = after.get("summary", {})
    before_err = int(before_summary.get("error", 0))
    after_err = int(after_summary.get("error", 0))
    before_warn = int(before_summary.get("warning", 0))
    after_warn = int(after_summary.get("warning", 0))
    inserted_set = set(inserted_line_numbers)

    def _error_counts_by_code(result: dict[str, Any]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for prob in result.get("problems", []):
            if prob.get("severity") == "error":
                code = str(prob.get("code") or "UNKNOWN")
                counts[code] = counts.get(code, 0) + 1
        return counts

    before_err_by_code = _error_counts_by_code(before)
    after_err_by_code = _error_counts_by_code(after)

    inserted_errors = [
        prob
        for prob in after.get("problems", [])
        if prob.get("severity") == "error" and prob.get("fileLine") in inserted_set
    ]
    new_error_delta = after_err - before_err
    passed = (new_error_delta <= 0) and (len(inserted_errors) == 0)

    # Distinguish legacy schema-version drift from true structural/patch defects
    compat_codes = {"SCHEMA_TYPE", "SCHEMA_MIN", "SCHEMA_PATTERN", "SCHEMA_ENUM"}
    legacy_compat_count = sum(v for k, v in after_err_by_code.items() if k in compat_codes)
    legacy_required_count = after_err_by_code.get("SCHEMA_REQUIRED", 0)
    legacy_other_count = max(after_err - legacy_compat_count - legacy_required_count - len(inserted_errors), 0)

    return {
        "validator_available": True,
        "validator_engine": validator_engine,
        "validator_path": validator_label,
        "passed": passed,
        "before_errors": before_err,
        "after_errors": after_err,
        "before_warnings": before_warn,
        "after_warnings": after_warn,
        "new_error_delta": new_error_delta,
        "before_errors_by_code": before_err_by_code,
        "after_errors_by_code": after_err_by_code,
        "error_attribution": {
            "inserted_by_pcb_eye": len(inserted_errors),
            "legacy_schema_compat": legacy_compat_count,
            "legacy_missing_required": legacy_required_count,
            "legacy_other": legacy_other_count,
        },
        "inserted_line_errors": inserted_errors,
        "after_ok_strict": bool(after.get("ok", False)),
    }


def create_backup_snapshot(
    project_root: Path,
    pcb_file: Path,
    *,
    reason: str = "fix-silkscreen",
    patch_summary: dict[str, Any] | None = None,
) -> Path:
    """Copy `pcb_file` into `<project_root>/.pcb-eye-backup/<timestamp>/` with manifest.json."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    snap_dir = project_root / BACKUP_DIR_NAME / f"{ts}_{pcb_file.stem}"
    snap_dir.mkdir(parents=True, exist_ok=True)

    backup_copy = snap_dir / pcb_file.name
    shutil.copy2(pcb_file, backup_copy)

    pcb_resolved = pcb_file.resolve()
    root_resolved = project_root.resolve()
    rel_path: str | None = None
    try:
        rel_path = pcb_resolved.relative_to(root_resolved).as_posix()
    except ValueError:
        rel_path = None

    manifest = {
        "timestamp_utc": ts,
        "reason": reason,
        "original_path": str(pcb_resolved),
        "relative_path": rel_path,
        "file_name": pcb_file.name,
        "backup_path": str(backup_copy.resolve()),
        "sha256_before": sha256_file(pcb_file),
        "patch_summary": patch_summary or {},
    }
    (snap_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return snap_dir


def rollback_latest_snapshot(project_path: str | Path) -> dict[str, Any]:
    """Restore the most recent `.pcb-eye-backup` snapshot for a project or `.epcb2` file."""
    target_input = Path(project_path).expanduser().resolve()
    requested_pcb_file = (
        target_input if (target_input.is_file() and target_input.suffix.lower() in {".epcb2", ".epru", ".epro"}) else None
    )

    layout = discover_project(project_path)
    root_resolved = layout.root.resolve()
    backup_root = root_resolved / BACKUP_DIR_NAME
    if not backup_root.is_dir() and requested_pcb_file is not None:
        parent_backup = root_resolved.parent / BACKUP_DIR_NAME
        if parent_backup.is_dir():
            root_resolved = root_resolved.parent
            backup_root = parent_backup
    if not backup_root.is_dir():
        raise FileNotFoundError(f"No backup directory found at {backup_root}")

    manifests = sorted(backup_root.glob("*/manifest.json"), reverse=True)
    if not manifests:
        raise FileNotFoundError(f"No backup snapshots found under {backup_root}")

    selected: tuple[Path, dict[str, Any]] | None = None
    requested_rel = (
        requested_pcb_file.relative_to(root_resolved).as_posix()
        if requested_pcb_file is not None and requested_pcb_file.is_relative_to(root_resolved)
        else None
    )
    for mp in manifests:
        cand = json.loads(mp.read_text(encoding="utf-8"))
        if requested_pcb_file is not None:
            cand_rel = cand.get("relative_path")
            cand_name = cand.get("file_name") or Path(str(cand.get("original_path", ""))).name
            if requested_rel and cand_rel and cand_rel != requested_rel:
                continue
            if cand_name != requested_pcb_file.name:
                continue
        selected = (mp, cand)
        break

    if selected is None:
        raise FileNotFoundError(
            f"No backup snapshot matching '{requested_pcb_file.name if requested_pcb_file else project_path}' "
            f"found under {backup_root}"
        )

    latest_manifest_path, manifest = selected
    recorded_backup = Path(str(manifest.get("backup_path", "")))
    local_backup = latest_manifest_path.parent / (manifest.get("file_name") or recorded_backup.name)
    if local_backup.is_file():
        backup_path = local_backup
    elif recorded_backup.is_file() and recorded_backup.resolve().is_relative_to(root_resolved):
        backup_path = recorded_backup.resolve()
    else:
        raise FileNotFoundError(f"Backup file missing in snapshot {latest_manifest_path.parent}")

    # Always resolve restore target strictly inside `layout.root` so copying a project folder
    # with `.pcb-eye-backup/` can never overwrite the original directory outside `layout.root`.
    original_path: Path | None = None
    if requested_pcb_file is not None and requested_pcb_file.is_relative_to(root_resolved):
        original_path = requested_pcb_file
    elif isinstance(manifest.get("relative_path"), str) and manifest["relative_path"]:
        cand_target = (root_resolved / manifest["relative_path"]).resolve()
        if cand_target.is_relative_to(root_resolved):
            original_path = cand_target
    if original_path is None:
        rec_orig = Path(str(manifest.get("original_path", "")))
        if rec_orig.is_absolute() and rec_orig.resolve().is_relative_to(root_resolved):
            original_path = rec_orig.resolve()
        else:
            fname = manifest.get("file_name") or rec_orig.name
            matched_pcbs = [p for p in layout.pcb_files if p.name == fname]
            if matched_pcbs:
                original_path = matched_pcbs[0].resolve()
            elif layout.pcb_files:
                original_path = layout.pcb_files[0].resolve()
    if original_path is None or not original_path.is_relative_to(root_resolved):
        raise ValueError(
            f"Refusing rollback: target path '{manifest.get('original_path')}' escapes project root '{root_resolved}'."
        )

    original_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup_path, original_path)
    restored_sha = sha256_file(original_path)
    expected_sha = manifest.get("sha256_before")
    if expected_sha and restored_sha != expected_sha:
        raise RuntimeError(
            f"SHA-256 mismatch after rollback: expected {expected_sha}, got {restored_sha}"
        )

    return {
        "status": "rolled_back",
        "restored_file": str(original_path),
        "snapshot_dir": str(latest_manifest_path.parent),
        "timestamp_utc": manifest.get("timestamp_utc"),
        "sha256": restored_sha,
    }
