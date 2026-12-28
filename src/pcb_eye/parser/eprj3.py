"""PoC parser for EasyEDA Pro `.eprj3` project folders and `.epcb2` log files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pcb_eye.parser.models import BoardDocument, LogRecord, ProjectLayout


def discover_project(target: str | Path) -> ProjectLayout:
    """Discover `.eprj3`, `.epcb2`, `.esch2`, and `.epan2` files from a path."""
    path = Path(target).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Target path does not exist: {path}")

    if path.is_file():
        suffix = path.suffix.lower()
        if suffix == ".epcb2":
            return ProjectLayout(root=path.parent, pcb_files=[path])
        if suffix == ".eprj3":
            root = path.parent
            return ProjectLayout(
                root=root,
                project_file=path,
                pcb_files=sorted(root.rglob("*.epcb2")),
                sch_files=sorted(root.rglob("*.esch2")),
                panel_files=sorted(root.rglob("*.epan2")),
            )
        raise ValueError(
            f"Unsupported file type '{path.suffix}'. Expected an .eprj3 directory, .eprj3 file, or .epcb2 file."
        )

    project_files = sorted(path.glob("*.eprj3"))
    return ProjectLayout(
        root=path,
        project_file=project_files[0] if project_files else None,
        pcb_files=sorted(path.rglob("*.epcb2")),
        sch_files=sorted(path.rglob("*.esch2")),
        panel_files=sorted(path.rglob("*.epan2")),
    )


def parse_epcb2_line(raw_line: str, line_number: int) -> LogRecord:
    """Parse a single `.epcb2` log line into a `LogRecord`.

    Expected canonical format:
        {"type":"PAD","ticket":12,"id":"0123456789abcdef"}||{...}|
    """
    line = raw_line.strip()
    if "||" not in line:
        raise ValueError("Missing '||' header/payload delimiter")

    header_str, rest = line.split("||", 1)
    payload_str = rest.removesuffix("|")

    header = json.loads(header_str)
    if not isinstance(header, dict):
        raise TypeError("Header JSON must be an object")

    record_type = header.get("type")
    record_id = header.get("id")
    ticket = header.get("ticket", 0)

    if not isinstance(record_type, str) or not record_type:
        raise ValueError("Header missing non-empty string 'type'")
    if not isinstance(record_id, str) or not record_id:
        raise ValueError("Header missing non-empty string 'id'")
    if not isinstance(ticket, int):
        try:
            ticket = int(ticket)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Header 'ticket' is not an integer: {ticket!r}") from exc

    payload: dict[str, Any] | None
    payload_str = payload_str.strip()
    if not payload_str or payload_str == "null":
        payload = None
    else:
        parsed_payload = json.loads(payload_str)
        if parsed_payload is None:
            payload = None
        elif isinstance(parsed_payload, dict):
            payload = parsed_payload
        else:
            payload = {"value": parsed_payload}

    deleted = bool(
        header.get("deleted")
        or header.get("op") == "delete"
        or payload is None
        or (isinstance(payload, dict) and payload.get("deleted") is True)
    )

    return LogRecord(
        record_type=record_type,
        ticket=ticket,
        record_id=record_id,
        payload=payload,
        line_number=line_number,
        deleted=deleted,
    )


def parse_epcb2(path: str | Path) -> BoardDocument:
    """Replay an `.epcb2` log file by logical clock (`ticket`) into a snapshot."""
    file_path = Path(path).expanduser().resolve()
    latest_by_id: dict[str, LogRecord] = {}
    malformed: list[dict[str, Any]] = []
    total_lines = 0
    parsed_records = 0
    max_ticket = 0

    with file_path.open("r", encoding="utf-8-sig") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            total_lines += 1
            try:
                rec = parse_epcb2_line(stripped, line_number)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                malformed.append(
                    {
                        "line": line_number,
                        "error": str(exc),
                        "snippet": stripped[:120],
                    }
                )
                continue

            parsed_records += 1
            max_ticket = max(max_ticket, rec.ticket)

            existing = latest_by_id.get(rec.record_id)
            if existing is None or rec.ticket >= existing.ticket:
                latest_by_id[rec.record_id] = rec

    active_records: dict[str, LogRecord] = {}
    deleted_ids: set[str] = set()
    for record_id, rec in latest_by_id.items():
        if rec.deleted:
            deleted_ids.add(record_id)
        else:
            active_records[record_id] = rec

    return BoardDocument(
        path=file_path,
        total_lines=total_lines,
        parsed_records=parsed_records,
        active_records=active_records,
        deleted_ids=deleted_ids,
        malformed_lines=malformed,
        max_ticket=max_ticket,
    )


def inspect_project(target: str | Path, *, probe: bool = False) -> dict[str, Any]:
    """Inspect an `.eprj3` project folder or `.epcb2` file and return structured summary."""
    layout = discover_project(target)
    boards: list[dict[str, Any]] = []
    for pcb_path in layout.pcb_files:
        doc = parse_epcb2(pcb_path)
        item = doc.summary()
        if probe:
            item["probe"] = doc.probe_schema()
        boards.append(item)

    return {
        "project": layout.to_dict(),
        "board_count": len(boards),
        "boards": boards,
    }
