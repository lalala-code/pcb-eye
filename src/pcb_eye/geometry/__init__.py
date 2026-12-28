"""Shapely Spatial IR, EasyEDA path decoder, verified coordinate transforms, and STRtree index."""

from pcb_eye.geometry.path_decoder import (
    decode_complex_polygon,
    decode_single_path,
    tessellate_arc,
)
from pcb_eye.geometry.spatial_ir import (
    BoardModel,
    ComponentGeom,
    PadGeom,
    PourGeom,
    RegionGeom,
    SilkGraphicGeom,
    SilkTextGeom,
    SpatialIndex,
    TrackGeom,
    ViaGeom,
    build_board_model,
)
from pcb_eye.geometry.transforms import (
    build_pad_geometry,
    build_text_bbox,
    transform_geometry,
    transform_point,
)

__all__ = [
    "BoardModel",
    "ComponentGeom",
    "PadGeom",
    "PourGeom",
    "RegionGeom",
    "SilkGraphicGeom",
    "SilkTextGeom",
    "SpatialIndex",
    "TrackGeom",
    "ViaGeom",
    "build_board_model",
    "build_pad_geometry",
    "build_text_bbox",
    "decode_complex_polygon",
    "decode_single_path",
    "tessellate_arc",
    "transform_geometry",
    "transform_point",
]
