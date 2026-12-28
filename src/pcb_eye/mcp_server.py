"""MCP stdio server exposing pcb-eye spatial perception and visual review tools."""

from __future__ import annotations

import sys
from typing import Any

from pcb_eye.parser import inspect_project


def _not_implemented_payload(tool_name: str, milestone: str) -> dict[str, Any]:
    return {
        "status": "not_implemented",
        "tool": tool_name,
        "planned_milestone": milestone,
    }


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


def create_server() -> Any:
    """Construct and configure the MCP server instance with 8 atomic tools."""
    server_cls = _load_server_class()
    mcp = server_cls("pcb-eye")

    @mcp.tool()
    def pcb_load_summary(project_path: str, probe: bool = False) -> dict[str, Any]:
        """Load an `.eprj3` project or `.epcb2` file and return board metadata and primitive counts."""
        return inspect_project(project_path, probe=probe)

    @mcp.tool()
    def pcb_audit_silkscreen(project_path: str, layer: str = "both") -> dict[str, Any]:
        """Detect silkscreen collisions with pads, solder mask openings, board edge, and other text."""
        _ = (project_path, layer)
        return _not_implemented_payload("pcb_audit_silkscreen", "Week 2")

    @mcp.tool()
    def pcb_audit_return_path(
        project_path: str, net_patterns: list[str] | None = None
    ) -> dict[str, Any]:
        """Detect high-speed/differential/clock traces crossing reference plane splits."""
        _ = (project_path, net_patterns)
        return _not_implemented_payload("pcb_audit_return_path", "Week 2")

    @mcp.tool()
    def pcb_audit_decoupling(project_path: str, max_loop_mm: float = 8.0) -> dict[str, Any]:
        """Measure true routed copper+via decoupling loop lengths from capacitors to IC power pins."""
        _ = (project_path, max_loop_mm)
        return _not_implemented_payload("pcb_audit_decoupling", "Week 2")

    @mcp.tool()
    def pcb_audit_board_edge_and_congestion(
        project_path: str, edge_clearance_mm: float = 1.0
    ) -> dict[str, Any]:
        """Locate fragile components near board edges/V-Cut and compute routing congestion hotspots."""
        _ = (project_path, edge_clearance_mm)
        return _not_implemented_payload("pcb_audit_board_edge_and_congestion", "Week 4")

    @mcp.tool()
    def pcb_query_spatial_context(
        project_path: str,
        center_x_mm: float,
        center_y_mm: float,
        radius_mm: float = 5.0,
        find_free_space_mm: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        """Query nearby components/nets via R-Tree and optionally locate collision-free placement boxes."""
        _ = (project_path, center_x_mm, center_y_mm, radius_mm, find_free_space_mm)
        return _not_implemented_payload("pcb_query_spatial_context", "Week 4")

    @mcp.tool()
    def pcb_render_diagnostic_view(
        project_path: str,
        preset: str = "silkscreen_audit",
        finding_id: str | None = None,
        net_name: str | None = None,
        roi_mm: tuple[float, float, float, float] | None = None,
    ) -> dict[str, Any]:
        """Render a high-contrast Set-of-Mark diagnostic PNG crop with mm coordinate grid for VLM inspection."""
        _ = (project_path, preset, finding_id, net_name, roi_mm)
        return _not_implemented_payload("pcb_render_diagnostic_view", "Week 3")

    @mcp.tool()
    def pcb_fix_silkscreen(
        project_path: str,
        mode: str = "dry_run",
        confirm_token: str | None = None,
    ) -> dict[str, Any]:
        """Auto-reposition colliding silkscreen labels with dry-run preview, backup snapshot, and validation."""
        _ = (project_path, mode, confirm_token)
        return _not_implemented_payload("pcb_fix_silkscreen", "Week 4")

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
