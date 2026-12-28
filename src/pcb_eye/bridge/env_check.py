"""Environment diagnostics for `pcb-eye doctor` and external tool bridges."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PYTHON_DEPENDENCIES: dict[str, dict[str, str]] = {
    "shapely": {"distribution": "shapely", "tier": "core", "purpose": "Polygon boolean ops & STRtree spatial index"},
    "networkx": {"distribution": "networkx", "tier": "core", "purpose": "Net connectivity graph & decoupling shortest paths"},
    "PIL": {"distribution": "pillow", "tier": "core", "purpose": "Zero-native-dep diagnostic ROI & Set-of-Mark rendering"},
    "mcp": {"distribution": "mcp", "tier": "core", "purpose": "FastMCP stdio Server for AI coding agents"},
    "pytest": {"distribution": "pytest", "tier": "dev", "purpose": "Unit & regression testing"},
    "matplotlib": {"distribution": "matplotlib", "tier": "optional", "purpose": "Benchmark plots and heatmap helpers"},
}


def _check_python_packages() -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for module_name, meta in PYTHON_DEPENDENCIES.items():
        spec = importlib.util.find_spec(module_name)
        installed = spec is not None
        version: str | None = None
        if installed:
            try:
                version = importlib.metadata.version(meta["distribution"])
            except importlib.metadata.PackageNotFoundError:
                version = "unknown"
        results[meta["distribution"]] = {
            "installed": installed,
            "version": version,
            "tier": meta["tier"],
            "purpose": meta["purpose"],
        }
    return results


def _run_version_probe(cmd: list[str], timeout: float = 5.0) -> dict[str, Any]:
    binary = shutil.which(cmd[0])
    if not binary:
        return {"available": False, "path": None, "output": None}
    try:
        proc = subprocess.run(
            [binary, *cmd[1:]],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        return {
            "available": True,
            "path": binary,
            "exit_code": proc.returncode,
            "output": output.splitlines()[0] if output else "",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": True,
            "path": binary,
            "exit_code": None,
            "output": f"probe error: {exc}",
        }


def _find_validator(explicit_path: str | None = None) -> dict[str, Any]:
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path).expanduser())
    env_val = os.environ.get("EASYEDA_VALIDATOR_PATH")
    if env_val:
        candidates.append(Path(env_val).expanduser())

    cwd = Path.cwd()
    candidates.extend(
        [
            cwd / "vendor" / "easyeda-format-skill" / "skill_zh-cn" / "validate-source.js",
            cwd / "vendor" / "easyeda-format-skill" / "skill_en" / "validate-source.js",
            cwd / "vendor" / "easyeda-format-skill" / "validate-source.js",
        ]
    )

    for candidate in candidates:
        if candidate.is_file():
            return {"available": True, "path": str(candidate.resolve())}
    return {
        "available": False,
        "path": None,
        "hint": "Set EASYEDA_VALIDATOR_PATH or clone easyeda/easyeda-format-skill into vendor/easyeda-format-skill.",
    }


def _probe_lceda_cli() -> dict[str, Any]:
    binary = shutil.which("lceda-pro") or shutil.which("easyeda-pro")
    if not binary:
        return {
            "available": False,
            "path": None,
            "connected": False,
            "hint": "Install JLCEDA Pro desktop client (>= V4.1.70) and ensure `lceda-pro` is in PATH.",
        }
    try:
        proc = subprocess.run(
            [binary, "doctor"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        connected = False
        parsed: Any = None
        if raw:
            try:
                parsed = json.loads(raw)
                connected = bool(isinstance(parsed, dict) and parsed.get("connected"))
            except json.JSONDecodeError:
                parsed = raw[:200]
        return {
            "available": True,
            "path": binary,
            "exit_code": proc.returncode,
            "connected": connected,
            "doctor_output": parsed,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": True,
            "path": binary,
            "connected": False,
            "error": str(exc),
        }


def run_doctor(validator_path: str | None = None) -> dict[str, Any]:
    """Run local toolchain and dependency diagnostics."""
    packages = _check_python_packages()
    missing_core = [
        name for name, info in packages.items() if info["tier"] == "core" and not info["installed"]
    ]
    node_info = _run_version_probe(["node", "--version"])
    uv_info = _run_version_probe(["uv", "--version"])
    lceda_info = _probe_lceda_cli()
    validator_info = _find_validator(validator_path)

    py_ok = sys.version_info >= (3, 10)
    status = "ok" if (py_ok and not missing_core) else "degraded"

    next_actions: list[str] = []
    if missing_core:
        next_actions.append(
            f"Install core Python dependencies ({', '.join(missing_core)}): run `uv sync --extra dev`."
        )
    if not validator_info["available"]:
        next_actions.append(
            "For safe writeback validation, clone `easyeda/easyeda-format-skill` or set `EASYEDA_VALIDATOR_PATH`."
        )
    if not lceda_info["available"]:
        next_actions.append(
            "For automated DRC verification, install JLCEDA Pro (>= V4.1.70) and expose `lceda-pro` in PATH."
        )

    return {
        "status": status,
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "supported": py_ok,
        },
        "packages": packages,
        "tools": {
            "uv": uv_info,
            "node": node_info,
            "lceda_pro": lceda_info,
            "validate_source_js": validator_info,
        },
        "missing_core_packages": missing_core,
        "next_actions": next_actions,
    }


def format_doctor_text(report: dict[str, Any]) -> str:
    """Render a concise human-readable doctor report."""
    lines = [
        f"pcb-eye doctor  [status: {report['status'].upper()}]",
        f"  Python: {report['python']['version']} ({report['python']['executable']})",
        "",
        "Python packages:",
    ]
    for name, info in report["packages"].items():
        mark = "OK  " if info["installed"] else "MISS"
        ver = info["version"] or "-"
        lines.append(f"  [{mark}] {name:<12} ({info['tier']:<8}) {ver:<10} - {info['purpose']}")

    lines.append("")
    lines.append("External tools:")
    tools = report["tools"]
    for key, label in [
        ("uv", "uv"),
        ("node", "node"),
        ("lceda_pro", "lceda-pro"),
        ("validate_source_js", "validate-source.js"),
    ]:
        info = tools[key]
        mark = "OK  " if info.get("available") else "MISS"
        detail = info.get("output") or info.get("path") or info.get("hint") or "not found"
        lines.append(f"  [{mark}] {label:<20} {detail}")

    if report["next_actions"]:
        lines.append("")
        lines.append("Next actions:")
        for action in report["next_actions"]:
            lines.append(f"  - {action}")

    return "\n".join(lines)
