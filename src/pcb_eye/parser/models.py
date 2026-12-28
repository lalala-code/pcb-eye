"""Data models for EasyEDA Pro (.eprj3 / .epcb2) parsing and Spatial IR."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MIL_TO_MM: float = 0.0254


def mil_to_mm(mils: float) -> float:
    """Convert EasyEDA Pro PCB mil coordinates to millimeters."""
    return round(mils * MIL_TO_MM, 6)


def mm_to_mil(mm: float) -> float:
    """Convert millimeters to EasyEDA Pro PCB mil coordinates."""
    return round(mm / MIL_TO_MM, 6)


@dataclass(slots=True)
class LogRecord:
    """A single parsed log entry from an `.epcb2` or `.esch2` file."""

    record_type: str
    ticket: int
    record_id: str
    payload: dict[str, Any] | None
    line_number: int
    deleted: bool = False


@dataclass(slots=True)
class ProjectLayout:
    """Discovered file layout of an `.eprj3` project or standalone `.epcb2` file."""

    root: Path
    project_file: Path | None = None
    pcb_files: list[Path] = field(default_factory=list)
    sch_files: list[Path] = field(default_factory=list)
    panel_files: list[Path] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "project_file": str(self.project_file) if self.project_file else None,
            "pcb_files": [str(p) for p in self.pcb_files],
            "sch_files": [str(p) for p in self.sch_files],
            "panel_files": [str(p) for p in self.panel_files],
        }


@dataclass(slots=True)
class BoardDocument:
    """Replayed state snapshot of a single `.epcb2` PCB document."""

    path: Path
    total_lines: int
    parsed_records: int
    active_records: dict[str, LogRecord] = field(default_factory=dict)
    deleted_ids: set[str] = field(default_factory=set)
    malformed_lines: list[dict[str, Any]] = field(default_factory=list)
    max_ticket: int = 0

    @property
    def type_counts(self) -> dict[str, int]:
        counts = Counter(rec.record_type for rec in self.active_records.values())
        return dict(sorted(counts.items()))

    def summary(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "total_lines": self.total_lines,
            "parsed_records": self.parsed_records,
            "active_record_count": len(self.active_records),
            "deleted_record_count": len(self.deleted_ids),
            "malformed_line_count": len(self.malformed_lines),
            "max_ticket": self.max_ticket,
            "type_counts": self.type_counts,
        }

    def probe_schema(self, sample_limit: int = 3) -> dict[str, Any]:
        """Inspect real payload keys for key primitive types (Week-1 PoC probe).

        Specifically highlights POUR/copper and STRING/TEXT records to verify how
        exported `.epcb2` files encode copper fill polygons and silkscreen geometry.
        """
        key_union_by_type: dict[str, set[str]] = {}
        samples_by_type: dict[str, list[dict[str, Any]]] = {}

        for rec in self.active_records.values():
            rtype = rec.record_type
            payload = rec.payload or {}
            key_union_by_type.setdefault(rtype, set()).update(payload.keys())
            bucket = samples_by_type.setdefault(rtype, [])
            if len(bucket) < sample_limit:
                bucket.append(
                    {
                        "id": rec.record_id,
                        "ticket": rec.ticket,
                        "keys": sorted(payload.keys()),
                        "preview": _compact_preview(payload),
                    }
                )

        pour_types = [t for t in key_union_by_type if "POUR" in t or "COPPER" in t or "FILL" in t]
        text_types = [t for t in key_union_by_type if "STRING" in t or "TEXT" in t]

        return {
            "all_types_keys": {
                rtype: sorted(keys) for rtype, keys in sorted(key_union_by_type.items())
            },
            "poc_focus": {
                "copper_and_pour_types": {
                    t: {
                        "keys": sorted(key_union_by_type[t]),
                        "samples": samples_by_type.get(t, []),
                    }
                    for t in sorted(pour_types)
                },
                "silkscreen_text_types": {
                    t: {
                        "keys": sorted(key_union_by_type[t]),
                        "samples": samples_by_type.get(t, []),
                    }
                    for t in sorted(text_types)
                },
            },
            "malformed_samples": self.malformed_lines[:5],
        }


def _compact_preview(payload: dict[str, Any], max_items: int = 12) -> dict[str, Any]:
    """Build a bounded preview dict avoiding huge raw point arrays."""
    preview: dict[str, Any] = {}
    for idx, (key, value) in enumerate(payload.items()):
        if idx >= max_items:
            preview["..."] = f"+{len(payload) - max_items} more keys"
            break
        if isinstance(value, list) and len(value) > 8:
            preview[key] = f"<list len={len(value)}>"
        elif isinstance(value, str) and len(value) > 120:
            preview[key] = f"{value[:117]}..."
        elif isinstance(value, dict) and len(value) > 8:
            preview[key] = f"<dict keys={len(value)}>"
        else:
            preview[key] = value
    return preview
