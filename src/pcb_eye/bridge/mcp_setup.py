"""Automated MCP client configuration generator & writer (`pcb-eye setup-mcp`)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

SUPPORTED_MCP_CLIENTS: tuple[str, ...] = ("cursor", "claude-code", "codex", "json")
_CODEX_SECTION_RE = re.compile(
    r"""^\s*\[mcp_servers\.(?:pcb-eye|"pcb-eye"|'pcb-eye')\]""",
    flags=re.MULTILINE,
)


def _detect_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _has_repo_project(root: Path) -> bool:
    return (root / "pyproject.toml").is_file()


def _detect_skill_path(root: Path) -> str | None:
    skill = root / "skills" / "pcb-visual-review" / "SKILL.md"
    return skill.as_posix() if skill.is_file() else None


def _default_cursor_config_path() -> Path:
    return Path.cwd() / ".cursor" / "mcp.json"


def _default_codex_config_path() -> Path:
    return Path.home() / ".codex" / "config.toml"


def build_mcp_server_entry(repo_root: Path | None = None) -> dict[str, Any]:
    """Build portable stdio MCP entry for `pcb-eye` using `uv` in a source checkout or `pcb-eye` fallback."""
    root = (repo_root or _detect_repo_root()).resolve()
    root_posix = root.as_posix()
    if shutil.which("uv") and _has_repo_project(root):
        return {
            "command": "uv",
            "args": ["--directory", root_posix, "run", "pcb-eye", "mcp"],
        }
    return {
        "command": "pcb-eye",
        "args": ["mcp"],
    }


def generate_mcp_setup(
    client: str = "json",
    *,
    repo_root: Path | None = None,
    config_path: str | Path | None = None,
    write: bool = False,
) -> dict[str, Any]:
    """Generate (and optionally write) MCP client configuration for Cursor, Claude Code, Codex, or raw JSON."""
    norm = client.strip().lower()
    if norm not in SUPPORTED_MCP_CLIENTS:
        raise ValueError(f"Unsupported client '{client}'. Expected one of {SUPPORTED_MCP_CLIENTS}.")

    root = (repo_root or _detect_repo_root()).resolve()
    entry = build_mcp_server_entry(root)
    use_uv_repo = (shutil.which("uv") is not None) and _has_repo_project(root)
    skill_path = _detect_skill_path(root)

    if norm == "claude-code":
        cmd = (
            f"claude mcp add pcb-eye -- uv --directory {root.as_posix()} run pcb-eye mcp"
            if use_uv_repo
            else "claude mcp add pcb-eye -- pcb-eye mcp"
        )
        return {
            "client": norm,
            "mode": "command",
            "written": False,
            "command": cmd,
            "entry": entry,
            "skill_path": skill_path,
            "note": "Run the command above in your shell to register `pcb-eye` into Claude Code.",
        }

    if norm == "codex":
        target = Path(config_path).expanduser().resolve() if config_path else _default_codex_config_path()
        args_toml = ", ".join(json.dumps(a) for a in entry["args"])
        toml_block = (
            "\n[mcp_servers.pcb-eye]\n"
            f'command = {json.dumps(entry["command"])}\n'
            f"args = [{args_toml}]\n"
        )
        written = False
        if write:
            target.parent.mkdir(parents=True, exist_ok=True)
            existing = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
            if not _CODEX_SECTION_RE.search(existing):
                sep = "" if (not existing or existing.endswith("\n")) else "\n"
                target.write_text(existing + sep + toml_block.lstrip("\n"), encoding="utf-8")
                written = True
        return {
            "client": norm,
            "mode": "toml",
            "target_path": str(target),
            "written": written,
            "snippet": toml_block.strip(),
            "entry": entry,
            "skill_path": skill_path,
        }

    # Cursor or standard `mcpServers` JSON
    json_payload: dict[str, Any] = {"mcpServers": {"pcb-eye": entry}}
    if norm == "json":
        return {
            "client": norm,
            "mode": "json",
            "written": False,
            "config": json_payload,
            "snippet": json.dumps(json_payload, indent=2, ensure_ascii=False),
            "entry": entry,
            "skill_path": skill_path,
        }

    # Cursor `.cursor/mcp.json` safe merge (supports UTF-8 BOM and refuses to overwrite invalid JSON)
    target = Path(config_path).expanduser().resolve() if config_path else _default_cursor_config_path()
    merged: dict[str, Any] = {}
    if target.is_file():
        raw_cfg = target.read_text(encoding="utf-8-sig")
        if raw_cfg.strip():
            try:
                loaded = json.loads(raw_cfg)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Existing MCP config '{target}' is not valid JSON ({exc}); "
                    "refusing to overwrite existing servers."
                ) from exc
            if not isinstance(loaded, dict):
                raise ValueError(
                    f"Existing MCP config '{target}' root must be a JSON object; "
                    "refusing to overwrite existing servers."
                )
            merged = loaded

    if "mcpServers" in merged and not isinstance(merged["mcpServers"], dict):
        raise ValueError(
            f"Existing MCP config '{target}' has non-object 'mcpServers' field; "
            "refusing to overwrite existing servers."
        )
    servers = merged.setdefault("mcpServers", {})
    servers["pcb-eye"] = entry

    written = False
    if write:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written = True

    return {
        "client": norm,
        "mode": "json",
        "target_path": str(target),
        "written": written,
        "config": merged,
        "snippet": json.dumps(merged, indent=2, ensure_ascii=False),
        "entry": entry,
        "skill_path": skill_path,
    }
