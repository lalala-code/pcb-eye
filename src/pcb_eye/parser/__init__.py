"""EasyEDA Pro (.eprj3 / .epcb2) parsing utilities and layer definitions."""

from pcb_eye.parser.eprj3 import (
    discover_project,
    inspect_project,
    parse_epcb2,
    parse_epcb2_line,
    parse_epcb2_text,
)
from pcb_eye.parser.layers import (
    LayerId,
    flip_layer_for_bottom,
    is_copper_layer,
    is_silkscreen_layer,
    is_solder_mask_layer,
    layer_name,
)
from pcb_eye.parser.models import (
    MIL_TO_MM,
    BoardDocument,
    DocumentSection,
    LogRecord,
    ProjectLayout,
    mil_to_mm,
    mm_to_mil,
    parse_keyed_id,
)

__all__ = [
    "MIL_TO_MM",
    "BoardDocument",
    "DocumentSection",
    "LayerId",
    "LogRecord",
    "ProjectLayout",
    "discover_project",
    "flip_layer_for_bottom",
    "inspect_project",
    "is_copper_layer",
    "is_silkscreen_layer",
    "is_solder_mask_layer",
    "layer_name",
    "mil_to_mm",
    "mm_to_mil",
    "parse_epcb2",
    "parse_epcb2_line",
    "parse_epcb2_text",
    "parse_keyed_id",
]
