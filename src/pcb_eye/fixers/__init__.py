"""Safe writeback fixers: silkscreen optimizer, backup snapshots, rollback, and validator guardrails."""

from pcb_eye.fixers.patcher import (
    BACKUP_DIR_NAME,
    append_pcb_records,
    create_backup_snapshot,
    rollback_latest_snapshot,
    sha256_file,
    validate_patch_differential,
)
from pcb_eye.fixers.silkscreen_fixer import SilkMovePlan, fix_silkscreen

__all__ = [
    "BACKUP_DIR_NAME",
    "SilkMovePlan",
    "append_pcb_records",
    "create_backup_snapshot",
    "fix_silkscreen",
    "rollback_latest_snapshot",
    "sha256_file",
    "validate_patch_differential",
]
