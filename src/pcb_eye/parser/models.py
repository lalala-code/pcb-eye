"""Data models for EasyEDA Pro (.eprj3 / .epcb2) parsing and Spatial IR."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pcb_eye.parser.layers import LayerId, is_copper_layer, is_silkscreen_layer, layer_name

MIL_TO_MM: float = 0.0254


def mil_to_mm(mils: float) -> float:
    """Convert EasyEDA Pro PCB mil coordinates to millimeters."""
    return round(mils * MIL_TO_MM, 6)


def mm_to_mil(mm: float) -> float:
    """Convert millimeters to EasyEDA Pro PCB mil coordinates."""
    return round(mm / MIL_TO_MM, 6)


def parse_keyed_id(record_id: str) -> list[Any] | None:
    """Parse EasyEDA keyed JSON-array IDs like `["POURED", "<id>"]` or `["PAD_NET", ...]`."""
    if not record_id or not (record_id.startswith("[") and record_id.endswith("]")):
        return None
    try:
        parsed = json.loads(record_id)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, list) else None


@dataclass(slots=True)
class LogRecord:
    """A single parsed log entry from an `.epcb2` / `.esch2` record stream."""

    record_type: str
    ticket: int
    record_id: str | None
    payload: dict[str, Any] | None
    line_number: int
    client: str = ""
    data_raw: str = ""
    deleted: bool = False


@dataclass(slots=True)
class DocumentSection:
    """A single `DOCHEAD`-delimited document section inside an EasyEDA source file."""

    index: int
    doc_type: str = ""
    uuid: str = ""
    client: str = ""
    deleted: bool = False
    orphan: bool = False
    total_records: int = 0
    max_ticket: int = 0
    active_records: dict[str, LogRecord] = field(default_factory=dict)
    deleted_ids: set[str] = field(default_factory=set)

    @property
    def type_counts(self) -> dict[str, int]:
        counts = Counter(rec.record_type for rec in self.active_records.values())
        return dict(sorted(counts.items()))

    @property
    def layer_counts(self) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for rec in self.active_records.values():
            payload = rec.payload or {}
            layer_id = payload.get("layerId")
            if isinstance(layer_id, int):
                counts[f"{layer_id}:{layer_name(layer_id)}"] += 1
        return dict(sorted(counts.items(), key=lambda item: int(item[0].split(":", 1)[0])))

    def get_records(self, record_type: str) -> list[LogRecord]:
        return [rec for rec in self.active_records.values() if rec.record_type == record_type]

    def meta_title(self) -> str | None:
        meta = self.active_records.get("META")
        if meta and meta.payload and isinstance(meta.payload.get("title"), str):
            return meta.payload["title"]
        return None

    def pcb_overview(self) -> dict[str, Any]:
        """Compute high-signal PCB metrics aligned with the official EasyEDA Pro schema."""
        pours = self.get_records("POUR")
        pour_ids = {rec.record_id for rec in pours if rec.record_id}
        poureds = self.get_records("POURED")
        matched_poured = 0
        for rec in poureds:
            keyed = parse_keyed_id(rec.record_id or "")
            if keyed and len(keyed) >= 2 and keyed[0] == "POURED" and keyed[1] in pour_ids:
                matched_poured += 1

        silk_strings = 0
        for rec in self.get_records("STRING"):
            payload = rec.payload or {}
            layer_id = payload.get("layerId")
            text = payload.get("text")
            if isinstance(layer_id, int) and is_silkscreen_layer(layer_id) and text:
                silk_strings += 1

        silk_attrs = 0
        for rec in self.get_records("ATTR"):
            payload = rec.payload or {}
            layer_id = payload.get("layerId")
            visible = bool(payload.get("valueVisible") or payload.get("keyVisible"))
            has_pos = payload.get("x") is not None and payload.get("y") is not None
            if (
                isinstance(layer_id, int)
                and is_silkscreen_layer(layer_id)
                and visible
                and has_pos
            ):
                silk_attrs += 1

        has_outline = "BOARD" in self.active_records or any(
            rec.record_type in {"POLY", "LINE", "ARC"}
            and isinstance((rec.payload or {}).get("layerId"), int)
            and (rec.payload or {}).get("layerId") == LayerId.OUTLINE
            for rec in self.active_records.values()
        )

        used_copper_layers: list[str] = []
        for rec in self.get_records("LAYER"):
            payload = rec.payload or {}
            if not payload.get("use"):
                continue
            keyed = parse_keyed_id(rec.record_id or "")
            lid = (
                keyed[1]
                if keyed and len(keyed) >= 2 and isinstance(keyed[1], int)
                else payload.get("layerId")
            )
            if isinstance(lid, int) and is_copper_layer(lid) and lid != LayerId.MULTI:
                used_copper_layers.append(f"{lid}:{layer_name(lid)}")
        used_copper_layers.sort(key=lambda item: int(item.split(":", 1)[0]))

        return {
            "doc_type": self.doc_type or "(orphan)",
            "uuid": self.uuid,
            "title": self.meta_title(),
            "deleted": self.deleted,
            "has_board_outline": has_outline,
            "copper_layer_count": len(used_copper_layers),
            "copper_layers": used_copper_layers,
            "active_record_count": len(self.active_records),
            "deleted_record_count": len(self.deleted_ids),
            "max_ticket": self.max_ticket,
            "component_count": len(self.get_records("COMPONENT")),
            "pad_net_count": len(self.get_records("PAD_NET")),
            "pour_count": len(pours),
            "poured_count": len(poureds),
            "poured_matched_count": matched_poured,
            "layer_fill_count": len(self.get_records("LAYER_FILL")),
            "silkscreen_string_count": silk_strings,
            "silkscreen_visible_attr_count": silk_attrs,
            "layer_counts": self.layer_counts,
            "type_counts": self.type_counts,
        }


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
    """Replayed multi-section state snapshot of a single `.epcb2` source file."""

    path: Path
    total_lines: int
    parsed_records: int
    sections: list[DocumentSection] = field(default_factory=list)
    malformed_lines: list[dict[str, Any]] = field(default_factory=list)
    max_ticket: int = 0

    @property
    def pcb_section(self) -> DocumentSection | None:
        for sec in self.sections:
            if sec.doc_type == "PCB" and not sec.deleted:
                return sec
        for sec in self.sections:
            if not sec.deleted:
                return sec
        return self.sections[0] if self.sections else None

    @property
    def footprint_sections(self) -> dict[str, DocumentSection]:
        return {
            sec.uuid: sec
            for sec in self.sections
            if sec.doc_type == "FOOTPRINT" and not sec.deleted and sec.uuid
        }

    @property
    def active_records(self) -> dict[str, LogRecord]:
        """Active records of the primary PCB section (convenience accessor)."""
        sec = self.pcb_section
        return sec.active_records if sec is not None else {}

    @property
    def deleted_ids(self) -> set[str]:
        """Deleted atom IDs of the primary PCB section."""
        sec = self.pcb_section
        return sec.deleted_ids if sec is not None else set()

    @property
    def type_counts(self) -> dict[str, int]:
        sec = self.pcb_section
        return sec.type_counts if sec is not None else {}

    def summary(self) -> dict[str, Any]:
        sec = self.pcb_section
        doc_type_counts = Counter(s.doc_type or "(orphan)" for s in self.sections)
        return {
            "path": str(self.path),
            "total_lines": self.total_lines,
            "parsed_records": self.parsed_records,
            "section_count": len(self.sections),
            "doc_types": dict(sorted(doc_type_counts.items())),
            "embedded_footprint_count": len(self.footprint_sections),
            "active_record_count": len(self.active_records),
            "deleted_record_count": len(self.deleted_ids),
            "malformed_line_count": len(self.malformed_lines),
            "max_ticket": self.max_ticket,
            "type_counts": self.type_counts,
            "pcb_overview": sec.pcb_overview() if sec is not None else None,
        }

    def probe_schema(self, sample_limit: int = 3) -> dict[str, Any]:
        """Inspect real payload keys for key PCB primitives (Week-1 PoC probe)."""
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

        copper_types = [
            t for t in key_union_by_type if t in {"POUR", "POURED", "FILL", "LAYER_FILL", "REGION"}
        ]
        silk_types = [t for t in key_union_by_type if t in {"STRING", "ATTR", "TEXT"}]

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
                    for t in sorted(copper_types)
                },
                "silkscreen_text_types": {
                    t: {
                        "keys": sorted(key_union_by_type[t]),
                        "samples": samples_by_type.get(t, []),
                    }
                    for t in sorted(silk_types)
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
