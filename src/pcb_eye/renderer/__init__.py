"""2D PCB visual renderer (Pillow) for board overviews, VLM diagnostic views, and diffs."""

from pcb_eye.renderer.board_renderer import (
    VALID_PRESETS,
    WorldToCanvas,
    render_board_image,
    render_board_to_file,
)
from pcb_eye.renderer.diagnostic_renderer import (
    DIAGNOSTIC_PRESETS,
    DiagnosticRenderResult,
    compose_before_after,
    render_diagnostic_view,
)

ALL_RENDER_PRESETS: tuple[str, ...] = (*VALID_PRESETS, *DIAGNOSTIC_PRESETS)

__all__ = [
    "ALL_RENDER_PRESETS",
    "DIAGNOSTIC_PRESETS",
    "VALID_PRESETS",
    "DiagnosticRenderResult",
    "WorldToCanvas",
    "compose_before_after",
    "render_board_image",
    "render_board_to_file",
    "render_diagnostic_view",
]
