"""EasyEDA Pro (.eprj3 / .epcb2) parsing utilities."""

from pcb_eye.parser.eprj3 import discover_project, inspect_project, parse_epcb2, parse_epcb2_line
from pcb_eye.parser.models import (
    MIL_TO_MM,
    BoardDocument,
    LogRecord,
    ProjectLayout,
    mil_to_mm,
    mm_to_mil,
)

__all__ = [
    "MIL_TO_MM",
    "BoardDocument",
    "LogRecord",
    "ProjectLayout",
    "discover_project",
    "inspect_project",
    "mil_to_mm",
    "mm_to_mil",
    "parse_epcb2",
    "parse_epcb2_line",
]
