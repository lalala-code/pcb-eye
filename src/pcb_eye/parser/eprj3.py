"""Parser for EasyEDA Pro `.eprj3` project folders and `.epcb2` multi-section log streams."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pcb_eye.parser.models import (
    BoardDocument,
    DocumentSection,
    LogRecord,
    ProjectLayout,
    parse_keyed_id,
)

# Official type alias table from `easyeda-format-skill` (`validate-source.js`)
_TYPE_ALIASES: dict[str, str] = {
    "X_SIGNALS": "X_NET",
    "X_SIGNAL_GROUP": "X_NET_GROUP",
    "X_SIGNALS_GROUP": "X_NET_GROUP",
}

_HEADER_ONLY_TYPES: frozenset[str] = frozenset({"DOCHEAD", "DELETE_DOC", "EDIT_HEAD"})
_IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {".pcb-eye-backup", ".git", "__pycache__", "node_modules", ".venv"}
)


def _iter_project_files(root: Path, pattern: str) -> list[Path]:
    """Recursively find project files while skipping backup and VCS directories."""
    results: list[Path] = []
    for candidate in sorted(root.rglob(pattern)):
        rel_parent_parts = candidate.relative_to(root).parts[:-1]
        if any(part in _IGNORED_DIR_NAMES or part.startswith(".pcb-eye-") for part in rel_parent_parts):
            continue
        results.append(candidate)
    return results


def _order_pcb_files_by_manifest(pcb_files: list[Path], project_file: Path | None) -> list[Path]:
    """Demote reuse-block sub-PCBs (`profile.blockSymbols`, e.g. `CBB1.epcb2`) behind main PCBs."""
    if len(pcb_files) <= 1 or project_file is None or not project_file.is_file():
        return pcb_files
    try:
        manifest = json.loads(project_file.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return pcb_files
    if not isinstance(manifest, dict):
        return pcb_files

    profile = manifest.get("profile")
    if not isinstance(profile, dict):
        return pcb_files

    block_symbols = profile.get("blockSymbols")
    if not isinstance(block_symbols, dict) or not block_symbols:
        return pcb_files

    block_titles: set[str] = {
        str(entry.get("title")).strip().lower()
        for entry in block_symbols.values()
        if isinstance(entry, dict) and isinstance(entry.get("title"), str) and entry.get("title")
    }
    if not block_titles:
        return pcb_files

    return sorted(
        pcb_files,
        key=lambda p: (1 if p.stem.lower() in block_titles else 0, p.name.lower(), str(p)),
    )


def discover_project(target: str | Path) -> ProjectLayout:
    """Discover `.eprj3`, `.epcb2`, `.esch2`, and `.epan2` files from a path."""
    path = Path(target).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Target path does not exist: {path}")

    if path.is_file():
        suffix = path.suffix.lower()
        if suffix in {".epcb2", ".epru", ".epro"}:
            return ProjectLayout(root=path.parent, pcb_files=[path])
        if suffix == ".eprj3":
            root = path.parent
            return ProjectLayout(
                root=root,
                project_file=path,
                pcb_files=_order_pcb_files_by_manifest(_iter_project_files(root, "*.epcb2"), path),
                sch_files=_iter_project_files(root, "*.esch2"),
                panel_files=_iter_project_files(root, "*.epan2"),
            )
        raise ValueError(
            f"Unsupported file type '{path.suffix}'. Expected an .eprj3 directory, .eprj3 file, or .epcb2 file."
        )

    project_files = sorted(path.glob("*.eprj3"))
    proj = project_files[0] if project_files else None
    return ProjectLayout(
        root=path,
        project_file=proj,
        pcb_files=_order_pcb_files_by_manifest(_iter_project_files(path, "*.epcb2"), proj),
        sch_files=_iter_project_files(path, "*.esch2"),
        panel_files=_iter_project_files(path, "*.epan2"),
    )


def _normalize_type(raw_type: str) -> str:
    return _TYPE_ALIASES.get(raw_type, raw_type)


def _normalize_atom_key(record_id: str, record_type: str) -> str:
    """Normalize atom conflict key inside a document section (matches `validate-source.js`)."""
    if record_type == "X_NET_GROUP":
        keyed = parse_keyed_id(record_id)
        if keyed and len(keyed) == 2 and isinstance(keyed[1], str):
            return json.dumps(["X_NET_GROUP", keyed[1]], separators=(",", ":"))
        return json.dumps(["X_NET_GROUP", record_id], separators=(",", ":"))
    return record_id


def _beats(candidate: LogRecord, current: LogRecord) -> bool:
    """Official final-consistency comparator: higher ticket wins; tie-break by larger client."""
    if candidate.ticket != current.ticket:
        return candidate.ticket > current.ticket
    return candidate.client > current.client


def parse_epcb2_line(raw_line: str, line_number: int) -> LogRecord:
    """Parse a single EasyEDA Pro record line into a `LogRecord`.

    Canonical format (from `easyeda-format-skill`):
        {"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"...","uuid":"..."}|
        {"type":"PAD","ticket":12,"id":"0123456789abcdef"}||{...}|
        {"type":"STRING","ticket":15,"id":"0123456789abcdef"}|||   # empty payload = delete atom
    """
    line = raw_line.rstrip("\r\n")
    # Distinguish empty-payload delete `...|||` (ending with record delimiter `|`)
    # from `...||` (last line with no trailing delimiter).
    if line.endswith("|") and (not line.endswith("||") or line.endswith("|||")):
        line = line[:-1]

    if "||" not in line:
        raise ValueError("Missing '||' header/payload delimiter")

    header_str, payload_raw = line.split("||", 1)

    header = json.loads(header_str)
    if not isinstance(header, dict):
        raise TypeError("Header JSON must be an object")

    raw_type = header.get("type")
    if not isinstance(raw_type, str) or not raw_type:
        raise ValueError("Header missing non-empty string 'type'")
    record_type = _normalize_type(raw_type)

    record_id = header.get("id")
    if record_type not in _HEADER_ONLY_TYPES:
        if not isinstance(record_id, str) or not record_id:
            raise ValueError(f"Header missing non-empty string 'id' for type '{record_type}'")
    elif record_id is not None and not isinstance(record_id, str):
        raise TypeError("Header 'id' must be a string when present")

    ticket = header.get("ticket", 0)
    if not isinstance(ticket, int) or isinstance(ticket, bool):
        try:
            ticket = int(ticket)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Header 'ticket' is not an integer: {ticket!r}") from exc

    client = header.get("client")
    client_str = client if isinstance(client, str) else ""

    payload: dict[str, Any] | None
    trimmed_payload = payload_raw.strip()
    if trimmed_payload == "":
        payload = None
        deleted = record_type not in _HEADER_ONLY_TYPES
    else:
        parsed_payload = json.loads(trimmed_payload)
        if parsed_payload is None:
            payload = None
            deleted = record_type not in _HEADER_ONLY_TYPES
        elif isinstance(parsed_payload, dict):
            payload = parsed_payload
            deleted = False
        else:
            payload = {"value": parsed_payload}
            deleted = False

    return LogRecord(
        record_type=record_type,
        ticket=ticket,
        record_id=record_id,
        payload=payload,
        line_number=line_number,
        client=client_str,
        data_raw=payload_raw,
        deleted=deleted,
    )


def parse_epcb2_text(text: str, *, path: Path | None = None) -> BoardDocument:
    """Replay EasyEDA Pro `.epcb2` multi-section record stream text into a `BoardDocument`."""
    text = text.removeprefix("\ufeff")

    records: list[LogRecord] = []
    malformed: list[dict[str, Any]] = []
    total_lines = 0
    max_ticket = 0

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        total_lines += 1
        try:
            rec = parse_epcb2_line(raw_line, line_number)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            malformed.append(
                {
                    "line": line_number,
                    "error": str(exc),
                    "snippet": raw_line.strip()[:120],
                }
            )
            continue

        records.append(rec)
        max_ticket = max(max_ticket, rec.ticket)

    sections = _replay_sections(records)
    return BoardDocument(
        path=path or Path("<memory>"),
        total_lines=total_lines,
        parsed_records=len(records),
        sections=sections,
        malformed_lines=malformed,
        max_ticket=max_ticket,
    )


def _replay_sections(records: list[LogRecord]) -> list[DocumentSection]:
    """Split a record stream by `DOCHEAD` and replay final consistency per section."""
    grouped: list[tuple[DocumentSection, list[LogRecord]]] = []
    current_pair: tuple[DocumentSection, list[LogRecord]] | None = None
    pending_edit_heads: list[LogRecord] = []

    for rec in records:
        if rec.record_type == "DOCHEAD":
            payload = rec.payload or {}
            sec = DocumentSection(
                index=len(grouped),
                doc_type=payload.get("docType", "") if isinstance(payload.get("docType"), str) else "",
                uuid=payload.get("uuid", "") if isinstance(payload.get("uuid"), str) else "",
                client=payload.get("client", "") if isinstance(payload.get("client"), str) else "",
                orphan=False,
            )
            current_pair = (sec, [rec])
            grouped.append(current_pair)
            pending_edit_heads.clear()
            continue

        if current_pair is None:
            if rec.record_type == "EDIT_HEAD":
                pending_edit_heads.append(rec)
                continue
            sec = DocumentSection(index=len(grouped), orphan=True)
            current_pair = (sec, [*pending_edit_heads])
            pending_edit_heads.clear()
            grouped.append(current_pair)

        current_pair[1].append(rec)

    if pending_edit_heads:
        sec = DocumentSection(index=len(grouped), orphan=True)
        grouped.append((sec, [*pending_edit_heads]))

    sections: list[DocumentSection] = []
    for sec, sec_records in grouped:
        sec.total_records = len(sec_records)
        winners: dict[str, LogRecord] = {}
        delete_doc_winner: LogRecord | None = None

        for rec in sec_records:
            sec.max_ticket = max(sec.max_ticket, rec.ticket)
            if rec.record_type in {"DOCHEAD", "EDIT_HEAD"}:
                continue
            if rec.record_type == "DELETE_DOC":
                if delete_doc_winner is None or _beats(rec, delete_doc_winner):
                    delete_doc_winner = rec
                continue

            if not rec.record_id:
                continue
            key = _normalize_atom_key(rec.record_id, rec.record_type)
            existing = winners.get(key)
            if existing is None or _beats(rec, existing):
                winners[key] = rec

        if (
            delete_doc_winner is not None
            and delete_doc_winner.payload
            and isinstance(delete_doc_winner.payload.get("isDelete"), bool)
        ):
            sec.deleted = delete_doc_winner.payload["isDelete"]

        for key, winner in winners.items():
            if winner.deleted:
                sec.deleted_ids.add(key)
            else:
                sec.active_records[key] = winner

        sections.append(sec)

    return sections


def parse_epcb2(path: str | Path) -> BoardDocument:
    """Read and replay an `.epcb2` file from disk."""
    file_path = Path(path).expanduser().resolve()
    text = file_path.read_text(encoding="utf-8")
    return parse_epcb2_text(text, path=file_path)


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
