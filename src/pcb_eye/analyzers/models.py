"""Unified structured finding and report models for all pcb-eye spatial analyzers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pcb_eye.parser.models import mil_to_mm


def make_roi_mm_from_bounds_mil(
    bounds_mil: tuple[float, float, float, float],
    *,
    pad_mm: float = 3.0,
    min_span_mm: float = 8.0,
) -> list[float]:
    """Compute a VLM-friendly `[xmin, ymin, xmax, ymax]` crop window in mm around a defect."""
    x0 = mil_to_mm(bounds_mil[0]) - pad_mm
    y0 = mil_to_mm(bounds_mil[1]) - pad_mm
    x1 = mil_to_mm(bounds_mil[2]) + pad_mm
    y1 = mil_to_mm(bounds_mil[3]) + pad_mm

    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    half_w = max((x1 - x0) * 0.5, min_span_mm * 0.5)
    half_h = max((y1 - y0) * 0.5, min_span_mm * 0.5)
    return [
        round(cx - half_w, 3),
        round(cy - half_h, 3),
        round(cx + half_w, 3),
        round(cy + half_h, 3),
    ]


@dataclass(slots=True)
class Finding:
    """Single deterministic spatial audit finding with Set-of-Mark-ready coordinates."""

    finding_id: str
    category: str  # board_summary | silkscreen | return_path | decoupling
    severity: str  # error | warning | info
    code: str
    layer: str
    summary: str
    location_mm: dict[str, float]
    roi_mm: list[float]
    entities: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "category": self.category,
            "severity": self.severity,
            "code": self.code,
            "layer": self.layer,
            "summary": self.summary,
            "location_mm": self.location_mm,
            "roi_mm": self.roi_mm,
            "entities": self.entities,
            "metrics": self.metrics,
        }


@dataclass
class AnalyzerResult:
    """Structured output of a single deterministic spatial analyzer."""

    analyzer: str
    board_path: str
    summary: dict[str, Any]
    findings: list[Finding] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def severity_counts(self) -> dict[str, int]:
        counts = {"error": 0, "warning": 0, "info": 0}
        for f in self.findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "analyzer": self.analyzer,
            "board_path": self.board_path,
            "severity_counts": self.severity_counts(),
            "finding_count": len(self.findings),
            "summary": self.summary,
            "findings": [f.to_dict() for f in self.findings],
        }
        if self.extra:
            payload.update(self.extra)
        return payload
