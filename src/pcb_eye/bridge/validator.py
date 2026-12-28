"""Wrapper around EasyEDA's official zero-dependency `validate-source.js` CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def find_validator_script(explicit_path: str | Path | None = None) -> Path | None:
    """Locate EasyEDA's `validate-source.js` from explicit arg, env var, or `vendor/`."""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path).expanduser())

    env_val = os.environ.get("EASYEDA_VALIDATOR_PATH")
    if env_val:
        candidates.append(Path(env_val).expanduser())

    search_roots = [Path.cwd()]
    # Also resolve relative to repo root when invoked outside cwd
    package_root = Path(__file__).resolve().parents[3]
    if package_root not in search_roots:
        search_roots.append(package_root)

    for root in search_roots:
        candidates.extend(
            [
                root / "vendor" / "easyeda-format-skill" / "skill_zh-cn" / "validate-source.js",
                root / "vendor" / "easyeda-format-skill" / "skill_en" / "validate-source.js",
                root / "vendor" / "easyeda-format-skill" / "validate-source.js",
            ]
        )

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _run_validator_process(
    args: list[str],
    *,
    stdin_text: str | None = None,
    validator_path: str | Path | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        raise RuntimeError("Node.js (`node`) is required to run EasyEDA `validate-source.js`.")

    script = find_validator_script(validator_path)
    if script is None:
        raise FileNotFoundError(
            "EasyEDA `validate-source.js` not found. Clone `easyeda/easyeda-format-skill` into "
            "`vendor/easyeda-format-skill` or set `EASYEDA_VALIDATOR_PATH`."
        )

    cmd = [node_bin, str(script), *args]
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )

    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()
    if not stdout:
        raise RuntimeError(
            f"validate-source.js returned empty stdout (exit={proc.returncode}): {stderr}"
        )

    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"validate-source.js produced non-JSON output (exit={proc.returncode}): {stdout[:300]}"
        ) from exc

    return {
        "ok": bool(parsed.get("ok", False)),
        "exit_code": proc.returncode,
        "validator_path": str(script),
        "input": parsed.get("input", {}),
        "docs": parsed.get("docs", []),
        "summary": parsed.get("summary", {}),
        "problems": parsed.get("problems", []),
    }


def _build_flags(
    *,
    doc_type: str | None = None,
    lenient: bool = False,
    quiet: bool = False,
    fail_on_warning: bool = False,
    max_problems: int | None = None,
) -> list[str]:
    flags = ["--json"]
    if doc_type:
        flags.extend(["--doc", doc_type])
    if lenient:
        flags.append("--lenient")
    if quiet:
        flags.append("--quiet")
    if fail_on_warning:
        flags.append("--fail-on-warning")
    if max_problems is not None:
        flags.extend(["--max-problems", str(max_problems)])
    return flags


def validate_source_file(
    file_path: str | Path,
    *,
    doc_type: str | None = None,
    lenient: bool = False,
    quiet: bool = False,
    fail_on_warning: bool = False,
    max_problems: int | None = None,
    validator_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate an `.epcb2` / `.esch2` / `.epan2` source file via official `validate-source.js` or `lceda-pro format validate`."""
    target = Path(file_path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"Source file does not exist: {target}")

    script = find_validator_script(validator_path)
    if script is None or shutil.which("node") is None:
        from pcb_eye.bridge.lceda_cli import (
            find_lceda_pro_executable,
            validate_source_with_lceda_pro,
        )

        lceda_exe = find_lceda_pro_executable()
        if lceda_exe is not None:
            return validate_source_with_lceda_pro(
                target, lenient=lenient, lceda_path=lceda_exe
            )

    flags = _build_flags(
        doc_type=doc_type,
        lenient=lenient,
        quiet=quiet,
        fail_on_warning=fail_on_warning,
        max_problems=max_problems,
    )
    return _run_validator_process(
        [str(target), *flags],
        validator_path=validator_path,
    )


def validate_source_text(
    source_text: str,
    *,
    doc_type: str | None = None,
    lenient: bool = False,
    quiet: bool = False,
    fail_on_warning: bool = False,
    max_problems: int | None = None,
    validator_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate in-memory EasyEDA record-stream text via stdin (`-`) before writing to disk."""
    flags = _build_flags(
        doc_type=doc_type,
        lenient=lenient,
        quiet=quiet,
        fail_on_warning=fail_on_warning,
        max_problems=max_problems,
    )
    return _run_validator_process(
        ["-", *flags],
        stdin_text=source_text,
        validator_path=validator_path,
    )
