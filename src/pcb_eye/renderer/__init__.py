"""2D PCB visual renderer (Pillow) for board overviews and VLM diagnostic views."""

from pcb_eye.renderer.board_renderer import (
    VALID_PRESETS,
    WorldToCanvas,
    render_board_image,
    render_board_to_file,
)

__all__ = [
    "VALID_PRESETS",
    "WorldToCanvas",
    "render_board_image",
    "render_board_to_file",
]
