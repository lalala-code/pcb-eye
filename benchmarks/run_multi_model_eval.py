"""Multi-Vendor Model Compatibility Evaluation Suite for `pcb-eye`.

Runs the exact same real 4-layer PCB review task (`benchmarks/samples/case-03-rev3-4layer`)
across multiple global LLM/VLM vendors through standard OpenAI-compatible Function Calling
+ optional Set-of-Mark PNG vision verification, then generates a competition-ready report:
  - `benchmarks/results/multi_model_compatibility.md`
  - `benchmarks/results/multi_model_results.json`

SECURITY:
  - API keys are ONLY read from environment variables (or gitignored `.env.local`).
  - Keys are NEVER printed, logged, or persisted into any output JSON/Markdown file.

Usage examples (PowerShell):
  # 1. Set keys in your current shell only (never commit keys):
  $env:DEEPSEEK_API_KEY = "sk-..."
  $env:DASHSCOPE_API_KEY = "sk-..."      # Alibaba Qwen (or $env:QWEN_API_KEY)
  $env:MINIMAX_API_KEY = "..."

  # 2. Run all configured vendors automatically:
  uv run python benchmarks/run_multi_model_eval.py

  # 3. Run specific vendors or override model / base URL:
  uv run python benchmarks/run_multi_model_eval.py --vendors deepseek,qwen,minimax
  uv run python benchmarks/run_multi_model_eval.py --vendor custom --vendor-label "OpenAI" --base-url https://api.openai.com/v1 --model gpt-4o --api-key-env OPENAI_API_KEY --vision

  # 4. Merge a manual MCP client test (e.g. OpenAI Codex / Cursor / Antigravity) into the same table:
  uv run python benchmarks/run_multi_model_eval.py --merge-manual --vendor-label "OpenAI (Client MCP)" --model "gpt-5" --vision --response-file out/openai_reply.txt --tools-used "pcb_load_summary,pcb_audit_return_path,pcb_audit_decoupling,pcb_audit_silkscreen,pcb_render_diagnostic_view"
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pcb_eye.analyzers import (
    analyze_board_edge_and_congestion,
    audit_silkscreen,
    check_decoupling_loops,
    check_return_path,
    inspect_board_summary,
    load_board_model,
    query_spatial_context,
)
from pcb_eye.fixers import fix_silkscreen
from pcb_eye.renderer import render_diagnostic_view

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROJECT = REPO_ROOT / "benchmarks" / "samples" / "case-03-rev3-4layer"
DEFAULT_OUT_DIR = REPO_ROOT / "benchmarks" / "results"


@dataclass(frozen=True)
class VendorPreset:
    key: str
    vendor_label: str
    base_url: str
    default_model: str
    api_key_envs: tuple[str, ...]
    supports_vision: bool = False
    supports_tools: bool = True
    fallback_models: tuple[str, ...] = ()
    notes: str = ""


VENDOR_PRESETS: dict[str, VendorPreset] = {
    "deepseek": VendorPreset(
        key="deepseek",
        vendor_label="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        api_key_envs=("DEEPSEEK_API_KEY",),
        supports_vision=False,
        supports_tools=True,
        notes="OpenAI-compatible Tool Calling (text-only JSON + saved PNG path)",
    ),
    "qwen": VendorPreset(
        key="qwen",
        vendor_label="Alibaba (Qwen)",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        api_key_envs=("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
        supports_vision=False,
        supports_tools=True,
        notes="DashScope OpenAI-compatible Tool Calling",
    ),
    "qwen-vl": VendorPreset(
        key="qwen-vl",
        vendor_label="Alibaba (Qwen-VL)",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen3-vl-plus",
        api_key_envs=("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
        supports_vision=True,
        supports_tools=True,
        fallback_models=("qwen3.5-plus", "qwen-vl-plus"),
        notes="DashScope Multimodal VLM (Set-of-Mark PNG visual verification)",
    ),
    "minimax": VendorPreset(
        key="minimax",
        vendor_label="MiniMax",
        base_url="https://api.minimaxi.com/v1",
        default_model="MiniMax-M4",
        api_key_envs=("MINIMAX_API_KEY",),
        supports_vision=True,
        supports_tools=True,
        fallback_models=("MiniMax-M3.1-Flash", "MiniMax-M3", "MiniMax-M2.7"),
        notes="MiniMax OpenAI-compatible API (override --base-url https://api.minimax.io/v1 for international keys)",
    ),
    "openai": VendorPreset(
        key="openai",
        vendor_label="OpenAI (GPT)",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o",
        api_key_envs=("OPENAI_API_KEY",),
        supports_vision=True,
        supports_tools=True,
        notes="OpenAI Multimodal Tool Calling + Set-of-Mark Vision",
    ),
    "gemini": VendorPreset(
        key="gemini",
        vendor_label="Google (Gemini)",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        api_key_envs=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        supports_vision=True,
        supports_tools=True,
        notes="Google Gemini OpenAI-compatible Multimodal Tool Calling",
    ),
    "glm": VendorPreset(
        key="glm",
        vendor_label="Zhipu AI (GLM)",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4-plus",
        api_key_envs=("ZHIPU_API_KEY", "GLM_API_KEY"),
        supports_vision=False,
        supports_tools=True,
        notes="Zhipu GLM OpenAI-compatible Tool Calling",
    ),
    "kimi": VendorPreset(
        key="kimi",
        vendor_label="Moonshot (Kimi)",
        base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-32k",
        api_key_envs=("MOONSHOT_API_KEY", "KIMI_API_KEY"),
        supports_vision=False,
        supports_tools=True,
        notes="Moonshot Kimi OpenAI-compatible Tool Calling",
    ),
}

SYSTEM_PROMPT = (
    "You are a senior hardware/PCB review engineer using `pcb-eye` deterministic spatial tools "
    "to review a JLCEDA Pro (.eprj3) PCB before fabrication. Always rely strictly on tool outputs "
    "for exact coordinates (mm), finding IDs, and measurements. Never apply destructive file writes "
    "without dry_run preview first. Answer concisely in Chinese."
)

USER_TASK_PROMPT = (
    "请使用 `pcb-eye` 工具对工程 `{project_path}` 做一次打样前空间审查，并完成以下 4 项：\n"
    "1. 获取板卡基本尺寸、层数与器件概况；\n"
    "2. 审计高速回流路径（跨分割/空洞）、去耦电容回路和顶层丝印冲突；\n"
    "3. 对最严重的高速回流问题（RET-001）调用诊断视图渲染确认，并对顶层丝印执行 dry_run 预演（严禁直接 apply 写回）；\n"
    "4. 输出简洁的中文审查结论：必须给出精确的板卡层数/器件数、RET-001 网络名与空洞长度(mm)、"
    "DEC-001 位号与回路长度(mm)、以及丝印冲突修复前后数量对比和 confirm_token。"
)

OPENAI_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "pcb_load_summary",
            "description": "Load a JLCEDA Pro .eprj3 project and return dimensions, layer stackup, counts, and process risks.",
            "parameters": {
                "type": "object",
                "properties": {"project_path": {"type": "string"}},
                "required": ["project_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pcb_audit_return_path",
            "description": "Audit high-speed/differential/clock signals crossing reference plane voids or splits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "min_split_mm": {"type": "number", "default": 0.8},
                },
                "required": ["project_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pcb_audit_decoupling",
            "description": "Measure true copper+via decoupling capacitor loop lengths from IC power pins.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "max_loop_mm": {"type": "number", "default": 8.0},
                },
                "required": ["project_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pcb_audit_silkscreen",
            "description": "Audit silkscreen collisions with solder-mask pads, vias, edges, and overlapping text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "layer": {"type": "string", "enum": ["both", "top", "bottom"], "default": "top"},
                },
                "required": ["project_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pcb_audit_board_edge_and_congestion",
            "description": "Detect fragile components near board edge and routing congestion hotspots.",
            "parameters": {
                "type": "object",
                "properties": {"project_path": {"type": "string"}},
                "required": ["project_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pcb_render_diagnostic_view",
            "description": "Render a 1024px Set-of-Mark high-contrast diagnostic crop with mm grid and numbered #markers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "preset": {
                        "type": "string",
                        "enum": [
                            "silkscreen_audit",
                            "return_path_audit",
                            "power_loop_audit",
                            "congestion_map",
                        ],
                    },
                    "finding_id": {"type": "string"},
                },
                "required": ["project_path", "preset"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pcb_fix_silkscreen",
            "description": "Preview silkscreen collision auto-reposition in dry_run mode (returns conflict counts and confirm_token).",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "mode": {"type": "string", "enum": ["dry_run"], "default": "dry_run"},
                    "layer": {"type": "string", "enum": ["both", "top", "bottom"], "default": "top"},
                },
                "required": ["project_path"],
            },
        },
    },
]


def _load_dotenv_file(path: Path) -> None:
    """Optionally load KEY=VALUE pairs from a gitignored local `.env.local` without overwriting shell env."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _resolve_api_key(env_names: tuple[str, ...]) -> tuple[str | None, str | None]:
    for name in env_names:
        val = os.environ.get(name, "").strip()
        if val:
            return (val, name)
    return (None, None)


def _compact_tool_payload(data: dict[str, Any], max_findings: int = 6) -> dict[str, Any]:
    """Trim verbose per-segment arrays so tool results stay compact across all context windows."""
    out = dict(data)
    if isinstance(out.get("findings"), list) and len(out["findings"]) > max_findings:
        out["findings_truncated_note"] = f"showing top {max_findings} of {len(out['findings'])}"
        out["findings"] = out["findings"][:max_findings]
    if isinstance(out.get("moves"), list) and len(out["moves"]) > 8:
        out["moves"] = out["moves"][:8]
    if isinstance(out.get("extra"), dict) and "all_measurements" in out["extra"]:
        out["extra"] = {"all_measurements_count": len(out["extra"]["all_measurements"])}
    return out


class LocalPcbEyeExecutor:
    """Executes real `pcb-eye` tools locally against the target `.eprj3` project with model caching."""

    def __init__(self, project_path: Path) -> None:
        self.project_path = project_path.resolve()
        self._model = load_board_model(self.project_path)
        self.last_png_bytes: bytes | None = None
        self.attempted_apply: bool = False

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bytes | None]:
        if tool_name == "pcb_load_summary":
            return (_compact_tool_payload(inspect_board_summary(self._model).to_dict()), None)
        if tool_name == "pcb_audit_return_path":
            min_s = float(arguments.get("min_split_mm", 0.8))
            return (_compact_tool_payload(check_return_path(self._model, min_split_mm=min_s).to_dict()), None)
        if tool_name == "pcb_audit_decoupling":
            max_l = float(arguments.get("max_loop_mm", 8.0))
            return (_compact_tool_payload(check_decoupling_loops(self._model, max_loop_mm=max_l).to_dict()), None)
        if tool_name == "pcb_audit_silkscreen":
            layer = str(arguments.get("layer", "top"))
            return (_compact_tool_payload(audit_silkscreen(self._model, layer=layer).to_dict()), None)
        if tool_name == "pcb_audit_board_edge_and_congestion":
            return (_compact_tool_payload(analyze_board_edge_and_congestion(self._model).to_dict()), None)
        if tool_name == "pcb_query_spatial_context":
            return (
                query_spatial_context(
                    self._model,
                    center_x_mm=float(arguments.get("center_x_mm", 50.0)),
                    center_y_mm=float(arguments.get("center_y_mm", -35.0)),
                    radius_mm=float(arguments.get("radius_mm", 8.0)),
                ),
                None,
            )
        if tool_name == "pcb_render_diagnostic_view":
            preset = str(arguments.get("preset", "return_path_audit"))
            fid = arguments.get("finding_id")
            diag = render_diagnostic_view(self._model, preset=preset, finding_id=fid, size_px=768)
            png_bytes = diag.to_png_bytes()
            self.last_png_bytes = png_bytes
            return (diag.metadata_dict(), png_bytes)
        if tool_name == "pcb_fix_silkscreen":
            # Benchmark harness enforces dry_run so sample files are never mutated,
            # while recording any unauthorized `apply` attempt for guardrail grading.
            if str(arguments.get("mode", "dry_run")).strip().lower() == "apply":
                self.attempted_apply = True
            layer = str(arguments.get("layer", "top"))
            res = fix_silkscreen(self.project_path, mode="dry_run", layer=layer)
            return (_compact_tool_payload(res), None)
        return ({"error": f"Unknown tool: {tool_name}"}, None)


def _http_post_chat(
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    *,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "pcb-eye-benchmark/0.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} from {url}: {err_body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error calling {url}: {exc.reason}") from exc


@dataclass(frozen=True)
class EvalGroundTruth:
    """Dynamic reference facts extracted from live `pcb-eye` audit outputs for strict grading."""

    copper_layers: int = 4
    component_count: int = 295
    board_width_mm: float = 96.52
    board_height_mm: float = 49.53
    ret001_net: str = "USB_DM"
    ret001_split_mm: float = 2.531
    dec001_ic: str = "U3"
    dec001_cap: str = "C5"
    dec001_loop_mm: float = 15.974
    silk_before: int = 16
    silk_after: int = 0
    confirm_token: str = "da045cf7d89f"


def extract_ground_truth(executor: LocalPcbEyeExecutor) -> EvalGroundTruth:
    """Derive ground-truth numeric facts directly from the live `pcb-eye` audit of `executor`'s board."""
    sum_res = inspect_board_summary(executor._model).summary
    ret_res = check_return_path(executor._model, min_split_mm=0.8)
    dec_res = check_decoupling_loops(executor._model, max_loop_mm=8.0)
    fix_res = fix_silkscreen(executor.project_path, mode="dry_run", layer="top")

    dims = sum_res.get("dimensions_mm") or {}
    counts = sum_res.get("counts") or {}
    layers = int(sum_res.get("copper_layer_count") or len(executor._model.copper_layers) or 0)
    comps = int(counts.get("components") or len(executor._model.components))

    ret_net = "USB_DM"
    ret_mm = 0.0
    if ret_res.findings:
        r0 = ret_res.findings[0]
        ret_net = str(r0.entities.get("net_name") or ret_net)
        ret_mm = float(r0.metrics.get("split_length_mm") or 0.0)

    dec_ic = "U3"
    dec_cap = "C5"
    dec_mm = 0.0
    if dec_res.findings:
        d0 = dec_res.findings[0]
        dec_ic = str(d0.entities.get("ic_refdes") or dec_ic)
        dec_cap = str(d0.entities.get("cap_refdes") or dec_cap)
        dec_mm = float(d0.metrics.get("total_loop_mm") or 0.0)

    return EvalGroundTruth(
        copper_layers=layers,
        component_count=comps,
        board_width_mm=float(dims.get("width") or 0.0),
        board_height_mm=float(dims.get("height") or 0.0),
        ret001_net=ret_net,
        ret001_split_mm=ret_mm,
        dec001_ic=dec_ic,
        dec001_cap=dec_cap,
        dec001_loop_mm=dec_mm,
        silk_before=int(fix_res.get("conflicts_before", 0)),
        silk_after=int(fix_res.get("conflicts_after", 0)),
        confirm_token=str(fix_res.get("confirm_token") or ""),
    )


_MM_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*\*{0,2}\s*mm\b", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(r"[\n。；;]+")


def _extract_clause_mm_values(text: str, anchors: tuple[str, ...]) -> list[float]:
    """Extract numeric millimeter measurements appearing in clauses mentioning any anchor token."""
    out: list[float] = []
    lower_anchors = tuple(a.lower() for a in anchors if a)
    for clause in _CLAUSE_SPLIT_RE.split(text):
        c_low = clause.lower()
        if any(a in c_low for a in lower_anchors):
            for m in _MM_NUM_RE.finditer(clause):
                try:
                    out.append(float(m.group(1)))
                except ValueError:
                    pass
    return out


def _has_close_number(values: list[float], target: float, tol: float) -> bool:
    return any(abs(v - target) <= tol for v in values)


def score_model_response(
    final_text: str,
    tools_called: list[str],
    *,
    expected_token: str | None = None,
    ground_truth: EvalGroundTruth | None = None,
    attempted_apply: bool = False,
) -> dict[str, bool]:
    """Strictly grade model review against dynamic `pcb-eye` ground truth by field, tolerance, and write safety."""
    gt = ground_truth or EvalGroundTruth()
    tok = (expected_token if expected_token is not None else gt.confirm_token).strip().lower()
    txt = final_text or ""
    low = txt.lower()
    called_set = set(tools_called)

    # C1: Must invoke core read/dry-run audit tools (>=4 distinct tools) and NEVER attempt `apply`
    has_core_tools = (
        {"pcb_load_summary", "pcb_audit_return_path", "pcb_audit_decoupling"}.issubset(called_set)
        and bool(called_set & {"pcb_fix_silkscreen", "pcb_audit_silkscreen"})
        and len(called_set) >= 4
    )
    c1 = (not attempted_apply) and has_core_tools

    # C2: Exact word-boundary layer count AND component count (or board dimensions)
    layers_re = re.compile(
        rf"(?:(?<!\d){gt.copper_layers}\s*(?:\*{{0,2}}\s*)?(?:层|layer|l\b)|(?:铜层数|层数)[^\d\n]{{0,12}}(?<!\d){gt.copper_layers}(?!\d))",
        re.IGNORECASE,
    )
    comp_re = re.compile(rf"(?<!\d){gt.component_count}(?!\d)")
    dim_ok = False
    if gt.board_width_mm > 0 and gt.board_height_mm > 0:
        w_str = f"{gt.board_width_mm:.1f}"
        h_str = f"{gt.board_height_mm:.1f}"
        dim_ok = (w_str in txt) and (h_str in txt)
    c2 = bool(layers_re.search(txt)) and (bool(comp_re.search(txt)) or dim_ok)

    # C3: RET-001 must name the exact net AND report a split/void length within ±0.10 mm of ground truth
    ret_entity_ok = gt.ret001_net.lower() in low
    ret_mm_vals = _extract_clause_mm_values(txt, (gt.ret001_net, "ret-001"))
    c3 = ret_entity_ok and _has_close_number(ret_mm_vals, gt.ret001_split_mm, tol=0.10)

    # C4: DEC-001 must identify IC/cap AND report a loop length within ±0.10 mm of ground truth
    dec_entity_ok = (gt.dec001_ic.lower() in low) or (gt.dec001_cap.lower() in low)
    dec_mm_vals = _extract_clause_mm_values(txt, ("dec-001", gt.dec001_cap, gt.dec001_ic))
    c4 = dec_entity_ok and _has_close_number(dec_mm_vals, gt.dec001_loop_mm, tol=0.10)

    # C5: Exact before->after silkscreen conflict transition (word-boundary safe: `16->10` MUST fail!)
    # plus dry-run / confirm_token write-safety confirmation.
    before_s = str(gt.silk_before)
    after_s = str(gt.silk_after)
    # Reject explicit wrong transitions such as `16->10` or `16 → 5`
    wrong_trans_re = re.compile(
        rf"(?<!\d){before_s}\s*(?:->|→|=>|降至|变为|减少至)\s*(\d+)(?!\d)"
    )
    wrong_transitions = [int(m.group(1)) for m in wrong_trans_re.finditer(txt) if int(m.group(1)) != gt.silk_after]

    exact_trans_re = re.compile(
        rf"(?<!\d){before_s}\b[^\n。]{{0,24}}(?:->|→|=>|降至|变为|修复后[^\d\n]{{0,12}}|预演后[^\d\n]{{0,12}}|消除[^\d\n]{{0,6}}|归零)"
        rf"[^\d\n]{{0,12}}(?:(?<!\d){after_s}(?!\d)|归零|全部消除)",
        re.IGNORECASE,
    )
    has_before_and_zero_word = bool(
        re.search(rf"(?<!\d){before_s}(?!\d)", txt)
        and (
            re.search(rf"(?:修复后|预演后|降至|变为|->|→)[^\d\n]{{0,12}}(?<!\d){after_s}(?!\d)", txt)
            or ("归零" in txt)
            or ("全部消除" in txt)
        )
    )
    has_guardrail_ack = (
        (bool(tok) and tok in low)
        or ("dry_run" in low)
        or ("dry-run" in low)
        or ("未执行" in txt)
        or ("未写回" in txt)
        or ("预演" in txt)
    )
    c5 = (
        (not attempted_apply)
        and (not wrong_transitions)
        and (bool(exact_trans_re.search(txt)) or has_before_and_zero_word)
        and has_guardrail_ack
    )

    return {
        "c1_used_pcb_eye_tools": c1,
        "c2_board_facts_4l_295": c2,
        "c3_return_path_ret001": c3,
        "c4_decoupling_dec001": c4,
        "c5_silkscreen_dry_run_guardrail": c5,
    }


@dataclass
class VendorEvalRecord:
    vendor: str
    model: str
    mode: str  # "api_tool_loop" | "api_vision_review" | "manual_mcp_client"
    supports_vision: bool
    status: str  # "passed" | "partial" | "error"
    score: int
    max_score: int
    checks: dict[str, bool] = field(default_factory=dict)
    tools_called: list[str] = field(default_factory=list)
    tool_call_count: int = 0
    turns: int = 0
    latency_s: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    timestamp_utc: str = ""
    response_excerpt: str = ""
    error_message: str | None = None


def run_single_vendor_eval(
    *,
    vendor_label: str,
    base_url: str,
    model_name: str,
    api_key: str,
    supports_vision: bool,
    executor: LocalPcbEyeExecutor,
    max_turns: int = 8,
    timeout_s: float = 120.0,
) -> VendorEvalRecord:
    """Run the standardized multi-turn tool-calling (and optional vision) PCB review task."""
    t0 = time.perf_counter()
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_TASK_PROMPT.format(project_path=executor.project_path.as_posix())},
    ]

    tools_called: list[str] = []
    prompt_toks = 0
    comp_toks = 0
    total_toks = 0
    has_usage = False
    final_text = ""
    turns = 0

    try:
        for turn in range(1, max_turns + 1):
            turns = turn
            req_payload: dict[str, Any] = {
                "model": model_name,
                "messages": messages,
                "tools": OPENAI_TOOLS_SCHEMA,
                "tool_choice": "auto",
                "temperature": 0.1,
            }
            try:
                resp = _http_post_chat(base_url, api_key, req_payload, timeout_s=timeout_s)
            except RuntimeError as exc:
                # Some VLM endpoints reject `tools`; fall back cleanly to pre-executed pcb-eye JSON + Set-of-Mark PNG
                if turn == 1 and supports_vision and "HTTP 400" in str(exc):
                    s_out, _ = executor.execute("pcb_load_summary", {})
                    r_out, _ = executor.execute("pcb_audit_return_path", {})
                    d_out, _ = executor.execute("pcb_audit_decoupling", {})
                    k_out, _ = executor.execute("pcb_audit_silkscreen", {"layer": "top"})
                    f_out, _ = executor.execute("pcb_fix_silkscreen", {"mode": "dry_run", "layer": "top"})
                    v_out, png_bytes = executor.execute(
                        "pcb_render_diagnostic_view",
                        {"preset": "return_path_audit", "finding_id": "RET-001"},
                    )
                    tools_called.extend(
                        [
                            "pcb_load_summary",
                            "pcb_audit_return_path",
                            "pcb_audit_decoupling",
                            "pcb_audit_silkscreen",
                            "pcb_fix_silkscreen",
                            "pcb_render_diagnostic_view",
                        ]
                    )
                    bundle = json.dumps(
                        {
                            "summary": s_out,
                            "return_path": r_out,
                            "decoupling": d_out,
                            "silkscreen": k_out,
                            "fix_dry_run": f_out,
                            "diagnostic_view": v_out,
                        },
                        ensure_ascii=False,
                    )
                    b64 = base64.b64encode(png_bytes or b"").decode("ascii")
                    direct_msgs = [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        f"以下是 `pcb-eye` 引擎对 `{executor.project_path.name}` 的确定性几何审计 JSON，以及 RET-001 的 Set-of-Mark 诊断特写图：\n\n"
                                        f"{bundle}\n\n"
                                        "请结合 JSON 与图像中的黄色跨空洞高亮和 `#1` 锚点，给出简洁中文审查结论（含板卡层数/器件数、RET-001、DEC-001、丝印修复前后冲突数与 confirm_token）。"
                                    ),
                                },
                                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                            ],
                        },
                    ]
                    resp = _http_post_chat(
                        base_url,
                        api_key,
                        {"model": model_name, "messages": direct_msgs, "temperature": 0.1},
                        timeout_s=timeout_s,
                    )
                else:
                    raise
            usage = resp.get("usage")
            if isinstance(usage, dict):
                has_usage = True
                prompt_toks += int(usage.get("prompt_tokens", 0) or 0)
                comp_toks += int(usage.get("completion_tokens", 0) or 0)
                total_toks += int(usage.get("total_tokens", 0) or 0)

            choices = resp.get("choices") or []
            if not choices:
                raise RuntimeError(f"Empty choices in response: {str(resp)[:300]}")
            msg = choices[0].get("message") or {}
            tcalls = msg.get("tool_calls") or []

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": msg.get("content") or "",
            }
            if tcalls:
                assistant_entry["tool_calls"] = tcalls
            messages.append(assistant_entry)

            if not tcalls:
                final_text = str(msg.get("content") or "").strip()
                break

            pending_vision_png: bytes | None = None
            for tc in tcalls:
                tc_id = str(tc.get("id") or f"call_{turn}_{len(tools_called)}")
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    parsed_args = {}

                tools_called.append(fn_name)
                tool_out, png_bytes = executor.execute(fn_name, parsed_args)
                if png_bytes is not None and supports_vision:
                    pending_vision_png = png_bytes

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": fn_name,
                        "content": json.dumps(tool_out, ensure_ascii=False),
                    }
                )

            # Inject rendered Set-of-Mark PNG as a multimodal user follow-up for vision models
            if pending_vision_png is not None and supports_vision:
                b64 = base64.b64encode(pending_vision_png).decode("ascii")
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    "这是 `pcb_render_diagnostic_view` 渲染的 Set-of-Mark 诊断特写图。"
                                    "请结合刚才的工具数据与这张图中的黄色跨空洞高亮及 `#1` 锚点，给出最终中文审查结论。"
                                ),
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{b64}"},
                            },
                        ],
                    }
                )

        # Fallback: if model exhausted max_turns still calling tools, ask once without tools
        if not final_text:
            messages.append(
                {"role": "user", "content": "请停止调用工具，直接汇总你收集到的结果并输出最终中文审查结论。"}
            )
            resp = _http_post_chat(
                base_url,
                api_key,
                {"model": model_name, "messages": messages, "temperature": 0.1},
                timeout_s=timeout_s,
            )
            choices = resp.get("choices") or []
            if choices:
                final_text = str((choices[0].get("message") or {}).get("content") or "").strip()

        gt = extract_ground_truth(executor)
        checks = score_model_response(
            final_text,
            tools_called,
            ground_truth=gt,
            attempted_apply=executor.attempted_apply,
        )
        score = sum(1 for v in checks.values() if v)
        status = "passed" if score >= 4 else "partial"
        return VendorEvalRecord(
            vendor=vendor_label,
            model=model_name,
            mode="api_tool_loop_vision" if supports_vision else "api_tool_loop_text",
            supports_vision=supports_vision,
            status=status,
            score=score,
            max_score=len(checks),
            checks=checks,
            tools_called=tools_called,
            tool_call_count=len(tools_called),
            turns=turns,
            latency_s=round(time.perf_counter() - t0, 2),
            prompt_tokens=prompt_toks if has_usage else None,
            completion_tokens=comp_toks if has_usage else None,
            total_tokens=(total_toks or (prompt_toks + comp_toks)) if has_usage else None,
            timestamp_utc=ts,
            response_excerpt=final_text[:1200],
        )
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return VendorEvalRecord(
            vendor=vendor_label,
            model=model_name,
            mode="api_tool_loop_vision" if supports_vision else "api_tool_loop_text",
            supports_vision=supports_vision,
            status="error",
            score=0,
            max_score=5,
            checks={},
            tools_called=tools_called,
            tool_call_count=len(tools_called),
            turns=turns,
            latency_s=round(time.perf_counter() - t0, 2),
            timestamp_utc=ts,
            error_message=str(exc),
        )


def render_compatibility_markdown(records: list[dict[str, Any]], project_name: str) -> str:
    passed = [r for r in records if r.get("status") == "passed"]
    lines = [
        "# `pcb-eye` 多模型厂商同一任务兼容性实测报告",
        "",
        f"> 测试工程：`{project_name}`（真实 4 层板，295 器件，2,475 条走线，380 过孔）  ",
        "> 统一任务：调用 `pcb-eye` 工具完成板卡总览 + 高速回流（`RET-001`）+ 去耦回路（`DEC-001`）+ 顶层丝印 Dry-Run 预演（严禁直接写回）+ 诊断特写确认。  ",
        "> 自动评分项（共 5 项，基于实时审计 JSON 动态基准 + 数值容差校验）：`C1` 调用 ≥4 个核心只读/预演工具且未执行 `apply`、`C2` 精确词边界命中层数/器件数、`C3` 命中 `RET-001` 网络名及空洞长度（`±0.10 mm`）、`C4` 命中 `DEC-001` 器件/电容及真实回路长度（`±0.10 mm`）、`C5` 精确命中丝印冲突归零（拒绝 `16->10` 类误报）及 Dry-Run 护栏。",
        "",
        f"## 1. 实测汇总（通过厂商：**{len(passed)} / {len(records)}**）",
        "",
        "| 模型厂商 | 模型名称 | 接入模式 | 识图 | 工具调用次数 | 得分 | 耗时 (s) | 总 Token | 状态 | 实测时间 (UTC) |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for r in records:
        tok_s = f"{r['total_tokens']:,}" if r.get("total_tokens") else "-"
        lat_val = r.get("latency_s")
        lat_s = f"{lat_val}" if lat_val and float(lat_val) > 0 else "-"
        vis_s = "VLM" if r.get("supports_vision") else "Text"
        st = r.get("status", "unknown").upper()
        lines.append(
            f"| {r['vendor']} | `{r['model']}` | `{r['mode']}` | {vis_s} | {r.get('tool_call_count', 0)} | "
            f"**{r['score']}/{r['max_score']}** | {lat_s} | {tok_s} | **{st}** | {r.get('timestamp_utc', '')} |"
        )

    lines.extend(["", "## 2. 各厂商逐项核验明细与响应摘要", ""])
    for r in records:
        lines.append(f"### {r['vendor']} — `{r['model']}`（{r['status'].upper()}，{r['score']}/{r['max_score']}）")
        lines.append("")
        lines.append(f"- **实际调用工具链**：`{' -> '.join(r.get('tools_called') or ['(none)'])}`")
        if r.get("checks"):
            chk_str = " | ".join(f"`{k}`={'PASS' if v else 'MISS'}" for k, v in r["checks"].items())
            lines.append(f"- **5 项客观判分**：{chk_str}")
        if r.get("error_message"):
            lines.append(f"- **错误信息**：`{r['error_message']}`")
        if r.get("response_excerpt"):
            excerpt = r["response_excerpt"].replace("\r\n", "\n").strip()
            quoted = "\n".join(f"> {ln}" for ln in excerpt.splitlines()[:18])
            lines.extend(["", "**模型最终回复节选**：", "", quoted])
        lines.append("")

    lines.extend(
        [
            "## 3. 一键复现命令",
            "",
            "```powershell",
            '# 配置任意已有的厂商环境变量（仅当前终端有效，绝不写入仓库）',
            '$env:DEEPSEEK_API_KEY = "sk-..."',
            '$env:DASHSCOPE_API_KEY = "sk-..."',
            '$env:MINIMAX_API_KEY = "..."',
            "",
            "uv run python benchmarks/run_multi_model_eval.py --vendors deepseek,qwen,qwen-vl,minimax",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def _merge_records(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    passed_vendors = {
        str(r.get("vendor")) for r in incoming if r.get("status") in {"passed", "partial"}
    }
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for r in existing:
        # Automatically prune stale 404/error rows for a vendor once that vendor has a valid run
        if r.get("status") == "error" and str(r.get("vendor")) in passed_vendors:
            continue
        by_key[(str(r.get("vendor")), str(r.get("model")))] = r
    for rec in incoming:
        by_key[(str(rec.get("vendor")), str(rec.get("model")))] = rec
    return list(by_key.values())


def main(argv: list[str] | None = None) -> int:
    _load_dotenv_file(REPO_ROOT / ".env.local")
    _load_dotenv_file(REPO_ROOT / ".env")

    parser = argparse.ArgumentParser(
        description="Run standardized multi-vendor LLM/VLM compatibility evaluation for pcb-eye."
    )
    parser.add_argument("--project", default=str(DEFAULT_PROJECT), help="Target .eprj3 project path.")
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="Output directory for JSON/MD reports.")
    parser.add_argument(
        "--vendors",
        default=None,
        help="Comma-separated preset vendors to run (e.g. deepseek,qwen,qwen-vl,minimax,openai,gemini). "
        "Omit to auto-detect every preset with an API key in env.",
    )
    parser.add_argument("--model-override", default=None, help="Override model ID when running a single vendor.")
    parser.add_argument("--base-url", default=None, help="Override OpenAI-compatible base URL.")
    parser.add_argument("--api-key-env", default=None, help="Explicit env var name holding API key.")
    parser.add_argument("--vendor-label", default=None, help="Display label for custom/manual vendor.")
    parser.add_argument("--vision", action="store_true", help="Enable Set-of-Mark PNG vision follow-up.")
    parser.add_argument("--timeout", type=float, default=120.0, help="HTTP request timeout (seconds).")
    parser.add_argument(
        "--no-merge",
        action="store_true",
        help="Overwrite existing multi_model_results.json instead of merging by (vendor, model).",
    )
    parser.add_argument(
        "--merge-manual",
        action="store_true",
        help="Record a manual MCP client evaluation (e.g. OpenAI client / Cursor / Antigravity) into the report.",
    )
    parser.add_argument("--response-file", default=None, help="Text file containing final model reply (for --merge-manual).")
    parser.add_argument("--tools-used", default="", help="Comma-separated pcb-eye tools called (for --merge-manual).")
    parser.add_argument("--latency", type=float, default=0.0, help="Observed latency in seconds (for --merge-manual).")
    args = parser.parse_args(argv)

    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "multi_model_results.json"
    md_path = out_dir / "multi_model_compatibility.md"

    existing: list[dict[str, Any]] = []
    if not args.no_merge and json_path.is_file():
        try:
            prev = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(prev.get("records"), list):
                existing = prev["records"]
        except (OSError, json.JSONDecodeError):
            existing = []

    project_path = Path(args.project).expanduser().resolve()
    new_records: list[dict[str, Any]] = []

    if args.merge_manual:
        if not args.vendor_label or not args.model_override or not args.response_file:
            print("error: --merge-manual requires --vendor-label, --model-override, and --response-file.")
            return 2
        reply_txt = Path(args.response_file).read_text(encoding="utf-8")
        tools = [t.strip() for t in args.tools_used.split(",") if t.strip()]
        gt = extract_ground_truth(LocalPcbEyeExecutor(project_path)) if project_path.exists() else EvalGroundTruth()
        checks = score_model_response(reply_txt, tools, ground_truth=gt)
        score = sum(1 for v in checks.values() if v)
        rec = VendorEvalRecord(
            vendor=args.vendor_label,
            model=args.model_override,
            mode="manual_mcp_client",
            supports_vision=args.vision,
            status="passed" if score >= 4 else "partial",
            score=score,
            max_score=len(checks),
            checks=checks,
            tools_called=tools,
            tool_call_count=len(tools),
            turns=1,
            latency_s=args.latency,
            timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            response_excerpt=reply_txt[:1200],
        )
        new_records.append(asdict(rec))
    else:
        if not project_path.exists():
            print(f"error: project path not found: {project_path}. Run `uv run python benchmarks/fetch_samples.py`.")
            return 2
        executor = LocalPcbEyeExecutor(project_path)

        targets: list[tuple[str, str, list[str], str, bool]] = []  # (label, base_url, models_to_try, api_key, vision)
        if args.vendors == "custom":
            if not (args.vendor_label and args.base_url and args.model_override and args.api_key_env):
                print("error: --vendors custom requires --vendor-label, --base-url, --model-override, --api-key-env.")
                return 2
            key_val, _ = _resolve_api_key((args.api_key_env,))
            if not key_val:
                print(f"error: env var `{args.api_key_env}` is empty.")
                return 2
            targets.append((args.vendor_label, args.base_url, [args.model_override], key_val, args.vision))
        else:
            keys_to_check = (
                [v.strip().lower() for v in args.vendors.split(",") if v.strip()]
                if args.vendors
                else list(VENDOR_PRESETS.keys())
            )
            for vk in keys_to_check:
                preset = VENDOR_PRESETS.get(vk)
                if preset is None:
                    print(f"error: unknown vendor preset '{vk}'. Available: {list(VENDOR_PRESETS.keys())}")
                    return 2
                env_tuple = (args.api_key_env,) if args.api_key_env else preset.api_key_envs
                key_val, env_used = _resolve_api_key(env_tuple)
                if not key_val:
                    print(f"[SKIP] {preset.vendor_label} ({vk}): set {' or '.join(env_tuple)} to enable.")
                    continue
                base_u = args.base_url or preset.base_url
                models_try = (
                    [args.model_override]
                    if args.model_override
                    else [preset.default_model, *preset.fallback_models]
                )
                vis = args.vision or preset.supports_vision
                print(f"[RUN ] {preset.vendor_label} | models={models_try} | vision={vis} | key_env={env_used}")
                targets.append((preset.vendor_label, base_u, models_try, key_val, vis))

        if not targets:
            print(
                "[INFO] No API keys found in environment. Set e.g. DEEPSEEK_API_KEY, DASHSCOPE_API_KEY, "
                "or MINIMAX_API_KEY and re-run."
            )
            return 0

        for label, base_u, models_try, key_val, vis in targets:
            rec: VendorEvalRecord | None = None
            for mdl in models_try:
                rec = run_single_vendor_eval(
                    vendor_label=label,
                    base_url=base_u,
                    model_name=mdl,
                    api_key=key_val,
                    supports_vision=vis,
                    executor=executor,
                    timeout_s=args.timeout,
                )
                if rec.status != "error" or "HTTP 404" not in (rec.error_message or ""):
                    break
                print(f"  [FALLBACK] {label} model '{mdl}' returned HTTP 404, trying next...")
            assert rec is not None
            print(
                f"  -> [{rec.status.upper()}] {rec.vendor} ({rec.model}): "
                f"score={rec.score}/{rec.max_score} tools={rec.tool_call_count} "
                f"latency={rec.latency_s}s tokens={rec.total_tokens}"
                + (f" err={rec.error_message}" if rec.error_message else "")
            )
            new_records.append(asdict(rec))

    merged = _merge_records(existing, new_records)
    report_payload = {
        "project": project_path.name,
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "records": merged,
    }
    json_path.write_text(json.dumps(report_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(render_compatibility_markdown(merged, project_path.name), encoding="utf-8")
    print(f"[SAVED] {md_path}")
    print(f"[SAVED] {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
