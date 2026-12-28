"""Official EasyEDA Pro PCB layer codes (`ELayerCode`) and helpers."""

from __future__ import annotations

from enum import IntEnum


class LayerId(IntEnum):
    """Standard EasyEDA Pro PCB layer numbers (aligned with `easyeda-format-skill`)."""

    TOP = 1
    BOTTOM = 2
    TOP_SILK = 3
    BOTTOM_SILK = 4
    TOP_SOLDER = 5
    BOTTOM_SOLDER = 6
    TOP_PASTE = 7
    BOTTOM_PASTE = 8
    TOP_ASSEMBLY = 9
    BOTTOM_ASSEMBLY = 10
    OUTLINE = 11
    MULTI = 12
    DOCUMENT = 13
    MECHANICAL = 14
    INNER_1 = 15
    INNER_2 = 16
    INNER_3 = 17
    INNER_4 = 18
    INNER_5 = 19
    INNER_6 = 20
    INNER_7 = 21
    INNER_8 = 22
    INNER_9 = 23
    INNER_10 = 24
    INNER_11 = 25
    INNER_12 = 26
    INNER_13 = 27
    INNER_14 = 28
    INNER_15 = 29
    INNER_16 = 30
    INNER_17 = 31
    INNER_18 = 32
    INNER_19 = 33
    INNER_20 = 34
    INNER_21 = 35
    INNER_22 = 36
    INNER_23 = 37
    INNER_24 = 38
    INNER_25 = 39
    INNER_26 = 40
    INNER_27 = 41
    INNER_28 = 42
    INNER_29 = 43
    INNER_30 = 44
    INNER_31 = 45
    INNER_32 = 46
    HOLE = 47
    COMPONENT_SHAPE = 48
    COMPONENT_MARKING = 49
    PIN_SOLDERING = 50
    PIN_FLOATING = 51
    COMPONENT_MODEL = 52
    SHELL_3D_OUTLINE = 53
    SHELL_3D_TOP = 54
    SHELL_3D_BOTTOM = 55
    DRILL_DRAWING = 56
    RATLINE = 57
    TOP_STIFFENER = 58
    BOTTOM_STIFFENER = 59


_CANONICAL_NAMES: dict[int, str] = {
    LayerId.TOP: "Top",
    LayerId.BOTTOM: "Bottom",
    LayerId.TOP_SILK: "TopSilk",
    LayerId.BOTTOM_SILK: "BottomSilk",
    LayerId.TOP_SOLDER: "TopSolder",
    LayerId.BOTTOM_SOLDER: "BottomSolder",
    LayerId.TOP_PASTE: "TopPaste",
    LayerId.BOTTOM_PASTE: "BottomPaste",
    LayerId.TOP_ASSEMBLY: "TopAssembly",
    LayerId.BOTTOM_ASSEMBLY: "BottomAssembly",
    LayerId.OUTLINE: "Outline",
    LayerId.MULTI: "Multi",
    LayerId.DOCUMENT: "Document",
    LayerId.MECHANICAL: "Mechanical",
    LayerId.HOLE: "Hole",
    LayerId.COMPONENT_SHAPE: "ComponentShape",
    LayerId.COMPONENT_MARKING: "ComponentMarking",
    LayerId.PIN_SOLDERING: "PinSoldering",
    LayerId.PIN_FLOATING: "PinFloating",
    LayerId.COMPONENT_MODEL: "ComponentModel",
    LayerId.SHELL_3D_OUTLINE: "_3DShellOutline",
    LayerId.SHELL_3D_TOP: "_3DShellTop",
    LayerId.SHELL_3D_BOTTOM: "_3DShellBottom",
    LayerId.DRILL_DRAWING: "DrillDrawing",
    LayerId.RATLINE: "Ratline",
    LayerId.TOP_STIFFENER: "TopStiffener",
    LayerId.BOTTOM_STIFFENER: "BottomStiffener",
    **{14 + idx: f"Inner{idx}" for idx in range(1, 33)},
}

_OPPOSITE_SIDE_MAP: dict[int, int] = {
    LayerId.TOP: LayerId.BOTTOM,
    LayerId.BOTTOM: LayerId.TOP,
    LayerId.TOP_SILK: LayerId.BOTTOM_SILK,
    LayerId.BOTTOM_SILK: LayerId.TOP_SILK,
    LayerId.TOP_SOLDER: LayerId.BOTTOM_SOLDER,
    LayerId.BOTTOM_SOLDER: LayerId.TOP_SOLDER,
    LayerId.TOP_PASTE: LayerId.BOTTOM_PASTE,
    LayerId.BOTTOM_PASTE: LayerId.TOP_PASTE,
    LayerId.TOP_ASSEMBLY: LayerId.BOTTOM_ASSEMBLY,
    LayerId.BOTTOM_ASSEMBLY: LayerId.TOP_ASSEMBLY,
    LayerId.TOP_STIFFENER: LayerId.BOTTOM_STIFFENER,
    LayerId.BOTTOM_STIFFENER: LayerId.TOP_STIFFENER,
}


def layer_name(layer_id: int) -> str:
    """Return canonical EasyEDA Pro layer name for a numeric `layerId`."""
    if layer_id in _CANONICAL_NAMES:
        return _CANONICAL_NAMES[layer_id]
    if 71 <= layer_id <= 270:
        return f"Custom{layer_id - 70}"
    if 361 <= layer_id <= 391:
        return f"Substrate{layer_id - 360}"
    return f"Layer_{layer_id}"


def is_copper_layer(layer_id: int) -> bool:
    """True for Top, Bottom, Multi, or Inner1..Inner32 signal/plane layers."""
    return layer_id in (LayerId.TOP, LayerId.BOTTOM, LayerId.MULTI) or (15 <= layer_id <= 46)


def is_silkscreen_layer(layer_id: int) -> bool:
    """True for TopSilk or BottomSilk."""
    return layer_id in (LayerId.TOP_SILK, LayerId.BOTTOM_SILK)


def is_solder_mask_layer(layer_id: int) -> bool:
    """True for TopSolder or BottomSolder."""
    return layer_id in (LayerId.TOP_SOLDER, LayerId.BOTTOM_SOLDER)


def flip_layer_for_bottom(layer_id: int) -> int:
    """Map a footprint's top-side layer to bottom-side when the host component is on Bottom."""
    return _OPPOSITE_SIDE_MAP.get(layer_id, layer_id)
