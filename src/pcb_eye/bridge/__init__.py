"""External toolchain bridges: doctor diagnostics, validate-source.js, and lceda-pro CLI."""

from pcb_eye.bridge.env_check import format_doctor_text, run_doctor
from pcb_eye.bridge.lceda_cli import (
    find_lceda_pro_executable,
    probe_lceda_pro,
    run_lceda_drc,
    validate_source_with_lceda_pro,
)
from pcb_eye.bridge.mcp_setup import SUPPORTED_MCP_CLIENTS, generate_mcp_setup
from pcb_eye.bridge.validator import (
    find_validator_script,
    validate_source_file,
    validate_source_text,
)

__all__ = [
    "SUPPORTED_MCP_CLIENTS",
    "find_lceda_pro_executable",
    "find_validator_script",
    "format_doctor_text",
    "generate_mcp_setup",
    "probe_lceda_pro",
    "run_doctor",
    "run_lceda_drc",
    "validate_source_file",
    "validate_source_text",
    "validate_source_with_lceda_pro",
]
