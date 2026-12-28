"""Bridge to the local JLCEDA Pro / EasyEDA Pro (>= V4.1.70) desktop CLI (`lceda-pro`).

Auto-discovers the installed desktop binary across PATH, `LCEDA_PRO_PATH`, Windows Uninstall
Registry, and standard install locations, and provides headless official DRC execution
(`eda.pcb_Drc.checkDetailed`) plus built-in `format validate`.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pcb_eye.parser import discover_project

_DRC_INVOKE_JS = """
const deadline = Date.now() + 25000;
let pcbs = [];
while (Date.now() < deadline) {
  pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
  if (pcbs.length > 0) break;
  await new Promise((r) => setTimeout(r, 500));
}
if (pcbs.length === 0) throw new Error("Timed out waiting for project PCB tree to load");
const idx = Math.min(Math.max(Number(__CLI__.args?.boardIndex ?? 0), 0), pcbs.length - 1);
const target = pcbs[idx];
const tabId = await eda.dmt_EditorControl.openDocument(target.uuid);
if (!tabId) throw new Error("openDocument returned empty tabId for " + target.uuid);
await eda.dmt_EditorControl.activateDocument(tabId);
const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000);
if (!ready) throw new Error("waitForDocumentReady timed out for " + target.name);
const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
return {
  pcbName: target.name,
  pcbUuid: target.uuid,
  state: drc.state,
  totalCount: drc.totalCount,
  failedItems: drc.failedItems,
  groups: drc.groups || [],
  violations: (drc.violations || []).slice(0, 50),
};
""".strip()


def _find_windows_registry_install_paths() -> list[Path]:
    if platform.system() != "Windows":
        return []
    try:
        import winreg
    except ImportError:
        return []

    found: list[Path] = []
    subkeys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for root, subkey in subkeys:
        try:
            with winreg.OpenKey(root, subkey) as key:
                count = winreg.QueryInfoKey(key)[0]
                for i in range(count):
                    try:
                        name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, name) as item:
                            display, _ = winreg.QueryValueEx(item, "DisplayName")
                            disp_low = str(display).lower()
                            if not any(k in disp_low for k in ("lceda", "easyeda", "嘉立创eda")):
                                continue
                            loc, _ = winreg.QueryValueEx(item, "InstallLocation")
                            loc_path = Path(str(loc).strip().strip('"'))
                            for exe_name in ("lceda-pro.exe", "easyeda-pro.exe"):
                                cand = loc_path / exe_name
                                if cand.is_file():
                                    found.append(cand)
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def find_lceda_pro_executable(explicit_path: str | Path | None = None) -> Path | None:
    """Locate `lceda-pro` / `easyeda-pro` desktop CLI executable across PATH and OS install dirs."""
    candidates: list[Path] = []

    if explicit_path:
        candidates.append(Path(explicit_path).expanduser())

    env_path = os.environ.get("LCEDA_PRO_PATH") or os.environ.get("EASYEDA_PRO_PATH")
    if env_path:
        candidates.append(Path(env_path).expanduser())

    for cmd in ("lceda-pro", "easyeda-pro"):
        which = shutil.which(cmd)
        if which:
            candidates.append(Path(which))

    candidates.extend(_find_windows_registry_install_paths())

    system = platform.system()
    if system == "Windows":
        for drive in ("C:", "D:", "E:"):
            for folder in ("Program Files", "Program Files (x86)"):
                for app_dir, exe_name in (
                    ("lceda-pro", "lceda-pro.exe"),
                    ("LCEDA-Pro", "lceda-pro.exe"),
                    ("easyeda-pro", "easyeda-pro.exe"),
                    ("EasyEDA-Pro", "easyeda-pro.exe"),
                ):
                    candidates.append(Path(f"{drive}/{folder}/{app_dir}/{exe_name}"))
    elif system == "Darwin":
        candidates.extend(
            [
                Path("/Applications/JLCEDA Pro.app/Contents/MacOS/JLCEDA Pro"),
                Path("/Applications/EasyEDA Pro.app/Contents/MacOS/EasyEDA Pro"),
            ]
        )
    else:
        candidates.extend(
            [
                Path("/opt/lceda-pro/lceda-pro"),
                Path("/opt/easyeda-pro/easyeda-pro"),
                Path("/usr/local/bin/lceda-pro"),
            ]
        )

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def _run_lceda_json(
    exe: Path,
    args: list[str],
    *,
    timeout: float = 90.0,
) -> dict[str, Any]:
    proc = subprocess.run(
        [str(exe), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return {
            "ok": False,
            "exit_code": proc.returncode,
            "error": {"message": (proc.stderr or "empty stdout from lceda-pro").strip()},
        }
    try:
        parsed = json.loads(raw_out)
        if isinstance(parsed, dict):
            parsed.setdefault("exit_code", proc.returncode)
            return parsed
        return {"ok": False, "exit_code": proc.returncode, "raw": raw_out[:400]}
    except json.JSONDecodeError:
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "raw_stdout": raw_out,
            "raw_stderr": (proc.stderr or "").strip(),
        }


def probe_lceda_pro(explicit_path: str | Path | None = None) -> dict[str, Any]:
    """Probe installed JLCEDA Pro desktop CLI version and bridge status."""
    exe = find_lceda_pro_executable(explicit_path)
    if exe is None:
        return {
            "available": False,
            "path": None,
            "version": None,
            "connected": False,
            "hint": "Install JLCEDA Pro desktop client (>= V4.1.70), add to PATH, or set LCEDA_PRO_PATH.",
        }

    version: str | None = None
    try:
        help_res = subprocess.run(
            [str(exe), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            check=False,
        )
        for line in (help_res.stdout or "").splitlines():
            stripped = line.strip()
            if stripped:
                version = stripped
                break
    except (OSError, subprocess.SubprocessError):
        version = None

    try:
        doc_res = _run_lceda_json(exe, ["doctor"], timeout=10.0)
        val = doc_res.get("value") if isinstance(doc_res.get("value"), dict) else {}
        return {
            "available": True,
            "path": str(exe),
            "version": version,
            "output": f"{version} ({exe})" if version else str(exe),
            "connected": bool(val.get("connected", False)),
            "doctor_output": doc_res,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": True,
            "path": str(exe),
            "version": version,
            "connected": False,
            "error": str(exc),
        }


def run_lceda_drc(
    project_path: str | Path,
    *,
    board_index: int = 0,
    mode: str = "half_offline",
    lceda_path: str | Path | None = None,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    """Open an `.eprj3` project headlessly in JLCEDA Pro and execute official `eda.pcb_Drc.checkDetailed`."""
    exe = find_lceda_pro_executable(lceda_path)
    if exe is None:
        raise FileNotFoundError(
            "JLCEDA Pro desktop CLI (`lceda-pro`) not found. Install JLCEDA Pro >= V4.1.70 "
            "or set LCEDA_PRO_PATH."
        )

    layout = discover_project(project_path)
    if layout.project_file is None or not layout.project_file.is_file():
        raise FileNotFoundError(
            f"No `.eprj3` project manifest found under: {layout.root}. "
            "JLCEDA Pro CLI `open` requires an `.eprj3` project file."
        )

    opened = _run_lceda_json(
        exe,
        ["open", "--path", layout.project_file.resolve().as_posix(), "--headless", "--mode", mode],
        timeout=timeout_s,
    )
    if not opened.get("ok"):
        raise RuntimeError(f"lceda-pro open failed: {opened.get('error', opened)}")

    val = opened.get("value") or {}
    session_id = str(val.get("sessionId") or val.get("session") or val.get("id") or "")
    if not session_id:
        raise RuntimeError(f"lceda-pro open returned no sessionId: {opened}")

    closed_ok = False
    try:
        invoke_res = _run_lceda_json(
            exe,
            [
                "invoke",
                "--session",
                session_id,
                "--code",
                _DRC_INVOKE_JS,
                "--args",
                json.dumps({"boardIndex": board_index}),
                "--timeout",
                str(int(timeout_s * 1000)),
            ],
            timeout=timeout_s + 15.0,
        )
        if not invoke_res.get("ok"):
            raise RuntimeError(f"lceda-pro DRC invoke failed: {invoke_res.get('error', invoke_res)}")
        drc_val = invoke_res.get("value") or {}
        return {
            "ok": True,
            "lceda_executable": str(exe),
            "project_file": str(layout.project_file),
            "session_id": session_id,
            "mode": val.get("mode", mode.upper()),
            "duration_ms": invoke_res.get("durationMs"),
            "pcb_name": drc_val.get("pcbName"),
            "pcb_uuid": drc_val.get("pcbUuid"),
            "state": drc_val.get("state"),
            "total_violations": drc_val.get("totalCount", 0),
            "failed_items": drc_val.get("failedItems", 0),
            "groups": drc_val.get("groups", []),
            "violations": drc_val.get("violations", []),
        }
    finally:
        close_res = _run_lceda_json(
            exe, ["session", "close", "--session", session_id, "--destroy"], timeout=30.0
        )
        closed_ok = bool(close_res.get("ok"))
        _ = closed_ok


def validate_source_with_lceda_pro(
    file_path: str | Path,
    *,
    lenient: bool = False,
    lceda_path: str | Path | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Validate an `.epcb2`/`.esch2`/`.epan2` file using JLCEDA Pro's built-in `format validate`."""
    exe = find_lceda_pro_executable(lceda_path)
    if exe is None:
        raise FileNotFoundError("JLCEDA Pro desktop CLI (`lceda-pro`) not found.")
    target = Path(file_path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"Source file does not exist: {target}")

    args = ["format", "validate", "--file", target.as_posix()]
    if lenient:
        args.append("--lenient")
    raw = _run_lceda_json(exe, args, timeout=timeout_s)
    val = raw.get("value") if isinstance(raw.get("value"), dict) else raw
    return {
        "ok": bool(val.get("ok", False)),
        "exit_code": int(raw.get("exit_code", 0)),
        "validator_path": f"{exe} format validate",
        "input": val.get("input", {}),
        "docs": val.get("docs", []),
        "summary": val.get("summary", {}),
        "problems": val.get("problems", []),
    }
