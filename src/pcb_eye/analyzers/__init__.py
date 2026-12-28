"""Deterministic P0/P1 spatial analyzers for EasyEDA Pro PCBs."""

from pcb_eye.analyzers.decoupling import check_decoupling_loops, is_ground_net, is_power_net
from pcb_eye.analyzers.edge_congestion import analyze_board_edge_and_congestion
from pcb_eye.analyzers.models import AnalyzerResult, Finding, make_roi_mm_from_bounds_mil
from pcb_eye.analyzers.return_path import check_return_path
from pcb_eye.analyzers.runner import (
    ALL_CHECKS,
    ALL_P0_CHECKS,
    format_audit_markdown,
    load_board_model,
    run_p0_audit,
    write_audit_outputs,
)
from pcb_eye.analyzers.silkscreen import audit_silkscreen
from pcb_eye.analyzers.spatial_queries import find_free_space, query_spatial_context
from pcb_eye.analyzers.summary import inspect_board_summary, ordered_copper_stackup

__all__ = [
    "ALL_CHECKS",
    "ALL_P0_CHECKS",
    "AnalyzerResult",
    "Finding",
    "analyze_board_edge_and_congestion",
    "audit_silkscreen",
    "check_decoupling_loops",
    "check_return_path",
    "find_free_space",
    "format_audit_markdown",
    "inspect_board_summary",
    "is_ground_net",
    "is_power_net",
    "load_board_model",
    "make_roi_mm_from_bounds_mil",
    "ordered_copper_stackup",
    "query_spatial_context",
    "run_p0_audit",
    "write_audit_outputs",
]
