"""MCP stdio server exposing pcb-eye spatial perception and visual review tools."""

from __future__ import annotations

import base64
import functools
import io
import json
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from pcb_eye.analyzers import (
    analyze_board_edge_and_congestion,
    audit_silkscreen,
    check_decoupling_loops,
    check_return_path,
    find_free_space,
    inspect_board_summary,
    load_board_model,
    query_spatial_context,
)
from pcb_eye.bridge import run_lceda_drc
from pcb_eye.fixers import fix_silkscreen, rollback_latest_snapshot
from pcb_eye.renderer import DIAGNOSTIC_PRESETS, render_board_image, render_diagnostic_view


def _load_server_class() -> type[Any]:
    """Load MCPServer (mcp>=2) with fallback to FastMCP (mcp 1.x)."""
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP

            return FastMCP
        except ImportError as exc:
            raise RuntimeError(
                "The `mcp` package is not installed. Run `uv sync` to install MCP server dependencies."
            ) from exc


def _raise_tool_error(message: str) -> Any:
    """Raise MCP `ToolError` (so `mcp 2.x` surfaces actionable error text to LLM agents instead of masking it)."""
    for mod_name in ("mcp.server.mcpserver.exceptions", "mcp.server.fastmcp.exceptions"):
        try:
            mod = __import__(mod_name, fromlist=["ToolError"])
            tool_err = getattr(mod, "ToolError", None)
            if tool_err is not None:
                raise tool_err(message)
        except ImportError:
            continue
    raise ValueError(message)


def _make_image_and_text_content(meta: dict[str, Any], png_bytes: bytes) -> list[Any]:
    """Build MCP `[TextContent, ImageContent]` compatible with both `mcp 2.x` and `mcp 1.x`."""
    from mcp.types import ImageContent, TextContent

    b64 = base64.b64encode(png_bytes).decode("ascii")
    mime_key = "mime_type" if "mime_type" in ImageContent.model_fields else "mimeType"
    img_item = ImageContent(type="image", data=b64, **{mime_key: "image/png"})
    txt_item = TextContent(type="text", text=json.dumps(meta, ensure_ascii=False, indent=2))
    return [txt_item, img_item]


_F = TypeVar("_F", bound=Callable[..., Any])


def _surface_tool_errors(fn: _F) -> _F:
    """Convert expected operational errors into MCP `ToolError` so `mcp 2.x` preserves error details."""

    @functools.wraps(fn)
    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (FileNotFoundError, ValueError, RuntimeError) as exc:
            _raise_tool_error(str(exc))

    return _wrapped  # type: ignore[return-value]


def create_server() -> Any:
    """Construct and configure the MCP server instance with 10 atomic tools."""
    server_cls = _load_server_class()
    mcp = server_cls("pcb-eye")

    @mcp.tool()
    @_surface_tool_errors
    def pcb_load_summary(project_path: str, board_index: int = 0) -> dict[str, Any]:
        """Load an `.eprj3` project or `.epcb2` file and return board dimensions, stackup, pour coverage, and JLCPCB process risks."""
        model = load_board_model(project_path, board_index=board_index)
        return inspect_board_summary(model).to_dict()

    @mcp.tool()
    @_surface_tool_errors
    def pcb_audit_silkscreen(
        project_path: str, layer: str = "both", board_index: int = 0
    ) -> dict[str, Any]:
        """Detect silkscreen collisions with solder mask pads, vias, board edges, and overlapping text."""
        model = load_board_model(project_path, board_index=board_index)
        return audit_silkscreen(model, layer=layer).to_dict()

    @mcp.tool()
    @_surface_tool_errors
    def pcb_audit_return_path(
        project_path: str,
        net_patterns: list[str] | None = None,
        min_split_mm: float = 0.8,
        stitch_radius_mm: float = 2.5,
        board_index: int = 0,
    ) -> dict[str, Any]:
        """Detect high-speed/differential/clock traces crossing reference plane voids/splits and un-stitched layer transitions (island-level copper connectivity verified)."""
        model = load_board_model(project_path, board_index=board_index)
        return check_return_path(
            model,
            net_patterns=net_patterns,
            min_split_mm=min_split_mm,
            stitch_radius_mm=stitch_radius_mm,
        ).to_dict()

    @mcp.tool()
    @_surface_tool_errors
    def pcb_audit_decoupling(
        project_path: str,
        max_loop_mm: float = 8.0,
        power_net_patterns: list[str] | None = None,
        board_index: int = 0,
    ) -> dict[str, Any]:
        """Measure void-avoiding copper+via decoupling loops (length, area, estimated inductance), detect open-ground returns and multi-IC shared decoupling capacitors."""
        model = load_board_model(project_path, board_index=board_index)
        return check_decoupling_loops(
            model, max_loop_mm=max_loop_mm, power_net_patterns=power_net_patterns
        ).to_dict()

    @mcp.tool()
    @_surface_tool_errors
    def pcb_audit_board_edge_and_congestion(
        project_path: str,
        edge_clearance_mm: float = 1.0,
        cell_mm: float = 2.5,
        board_index: int = 0,
    ) -> dict[str, Any]:
        """Locate fragile components near board/V-Cut edges and compute routing congestion hotspots."""
        model = load_board_model(project_path, board_index=board_index)
        return analyze_board_edge_and_congestion(
            model, edge_clearance_mm=edge_clearance_mm, cell_mm=cell_mm
        ).to_dict()

    @mcp.tool()
    @_surface_tool_errors
    def pcb_query_spatial_context(
        project_path: str,
        center_x_mm: float,
        center_y_mm: float,
        radius_mm: float = 5.0,
        layer: str = "both",
        find_free_space_mm: list[float] | None = None,
        board_index: int = 0,
    ) -> dict[str, Any]:
        """Query nearby components/nets/vias via R-Tree and optionally find collision-free placement boxes [width_mm, height_mm]."""
        model = load_board_model(project_path, board_index=board_index)
        ctx = query_spatial_context(
            model,
            center_x_mm=center_x_mm,
            center_y_mm=center_y_mm,
            radius_mm=radius_mm,
            layer=layer,
        )
        if find_free_space_mm is not None:
            if len(find_free_space_mm) != 2:
                raise ValueError("find_free_space_mm must be [width_mm, height_mm]")
            fs_layer = "bottom" if layer.lower() == "bottom" else "top"
            ctx["free_space"] = find_free_space(
                model,
                width_mm=float(find_free_space_mm[0]),
                height_mm=float(find_free_space_mm[1]),
                layer=fs_layer,
                search_center_mm=(center_x_mm, center_y_mm),
                search_radius_mm=radius_mm,
            )
        return ctx

    @mcp.tool()
    @_surface_tool_errors
    def pcb_render_diagnostic_view(
        project_path: str,
        preset: str = "silkscreen_audit",
        finding_id: str | None = None,
        net_name: str | None = None,
        roi_mm: list[float] | None = None,
        size_px: int = 1024,
        layer: str = "both",
        save_path: str | None = None,
        board_index: int = 0,
    ) -> list[Any]:
        """Render a high-contrast Set-of-Mark diagnostic PNG crop (ImageContent) + exact geometric JSON summary."""
        model = load_board_model(project_path, board_index=board_index)
        roi_tuple: tuple[float, float, float, float] | None = None
        if roi_mm is not None:
            if len(roi_mm) != 4:
                raise ValueError("roi_mm must be a 4-element list: [xmin, ymin, xmax, ymax]")
            roi_tuple = (float(roi_mm[0]), float(roi_mm[1]), float(roi_mm[2]), float(roi_mm[3]))

        if preset in DIAGNOSTIC_PRESETS:
            res = render_diagnostic_view(
                model,
                preset=preset,
                finding_id=finding_id,
                net_name=net_name,
                roi_mm=roi_tuple,
                size_px=size_px,
                layer=layer,
            )
            saved = str(res.save(save_path)) if save_path else None
            meta = res.metadata_dict()
            if saved:
                meta["saved_path"] = saved
            return _make_image_and_text_content(meta, res.to_png_bytes())

        img = render_board_image(
            model,
            preset=preset,
            max_dim_px=size_px,
            roi_mm=roi_tuple,
            highlight_net=net_name,
        )
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        saved_out: str | None = None
        if save_path:
            target = Path(save_path).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            img.save(target, format="PNG")
            saved_out = str(target)
        meta = {
            "preset": preset,
            "image_size_px": [img.width, img.height],
            "board": model.summary_mm(),
            "saved_path": saved_out,
        }
        return _make_image_and_text_content(meta, buf.getvalue())

    @mcp.tool()
    @_surface_tool_errors
    def pcb_fix_silkscreen(
        project_path: str,
        mode: str = "dry_run",
        confirm_token: str | None = None,
        layer: str = "both",
        include_preview_image: bool = True,
        verify_drc: bool = False,
        board_index: int = 0,
    ) -> list[Any] | dict[str, Any]:
        """Auto-reposition colliding silkscreen labels with dry-run diff preview, backup snapshot, official validation, and optional headless JLCEDA DRC auto-rollback."""
        if mode == "apply" and not confirm_token:
            raise ValueError(
                "Safety guardrail: mode='apply' via MCP requires `confirm_token` obtained from a prior mode='dry_run' call."
            )

        if include_preview_image:
            with tempfile.TemporaryDirectory(prefix="pcb_eye_fix_") as tmp:
                diff_png = Path(tmp) / "silk_diff.png"
                res = fix_silkscreen(
                    project_path,
                    mode=mode,
                    confirm_token=confirm_token,
                    layer=layer,
                    board_index=board_index,
                    diff_image_out=diff_png,
                    verify_drc=verify_drc,
                )
                png_bytes = diff_png.read_bytes()
                res["diff_image"] = None  # returned inline via ImageContent
            return _make_image_and_text_content(res, png_bytes)

        return fix_silkscreen(
            project_path,
            mode=mode,
            confirm_token=confirm_token,
            layer=layer,
            board_index=board_index,
            verify_drc=verify_drc,
        )

    @mcp.tool()
    @_surface_tool_errors
    def pcb_run_official_drc(
        project_path: str,
        board_index: int = 0,
        mode: str = "half_offline",
    ) -> dict[str, Any]:
        """Run official headless JLCEDA Pro desktop DRC (`eda.pcb_Drc.checkDetailed`) on an `.eprj3` project."""
        return run_lceda_drc(project_path, board_index=board_index, mode=mode)

    @mcp.tool()
    @_surface_tool_errors
    def pcb_rollback_snapshot(project_path: str) -> dict[str, Any]:
        """Restore the latest `.pcb-eye-backup` snapshot for a project with SHA-256 byte-exact verification."""
        return rollback_latest_snapshot(project_path)

    return mcp


def run_stdio() -> int:
    """Start the FastMCP server over stdio."""
    try:
        server = create_server()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    server.run(transport="stdio")
    return 0
