---
name: pcb-visual-review
description: Closed-loop PCB visual review for JLCEDA Pro (.eprj3) boards using pcb-eye MCP/CLI tools. Trigger when auditing a board for silkscreen collisions, high-speed return-path splits, or decoupling loops, verifying geometric findings with Set-of-Mark crops to filter false positives, or safely applying automated silkscreen fixes with DRC verification.
---

Review JLCEDA Pro `.eprj3` PCBs by pairing **deterministic geometry** (exact coordinates, zero hallucination) with **Set-of-Mark visual verification** (engineering context that rules miss) and **guarded writeback**.

## Workflow

Execute these steps in order; complete each step's exit check before advancing.

1. **Preflight & summary**
   - Run `pcb-eye doctor` if tool readiness is unverified in the session.
   - Call `pcb_load_summary(project_path)` to inspect board count, primitive types, and layer overview before issuing narrow audits.
   - *Done when*: board path, layer count, and record counts are confirmed with zero unreadable-file errors.

2. **Deterministic spatial audit**
   - Run the relevant P0/P1 audit tools for the user's goal (`pcb_audit_silkscreen`, `pcb_audit_return_path`, `pcb_audit_decoupling`, `pcb_audit_board_edge_and_congestion`).
   - Treat returned coordinates, overlap areas, split lengths, and loop lengths as ground-truth measurements.
   - *Done when*: every candidate finding has a `finding_id`, exact `mm` coordinates, and severity.

3. **Set-of-Mark visual verification**
   - For ambiguous or high-severity findings, call `pcb_render_diagnostic_view(project_path, preset=..., finding_id=...)` to inspect a high-contrast ROI crop with `mm` grid and numbered `#id` markers.
   - Classify each visually inspected finding as **confirmed defect** or **intentional design (false positive)** (for example, antenna keepout zone labeled `ANT`, high-voltage isolation slot, or deliberate board cutout).
   - When proposing a manual layout adjustment, call `pcb_query_spatial_context` to verify clearance before quoting target coordinates.
   - *Done when*: every reported high-severity finding is backed by both deterministic metrics and visual confirmation, with false positives explicitly separated.

4. **Guarded writeback (only when fixing silkscreen)**
   - Call `pcb_fix_silkscreen(project_path, mode="dry_run")` first and present the before/after comparison image and change count to the user.
   - Obtain explicit user confirmation before applying writes.
   - Call `pcb_fix_silkscreen(project_path, mode="apply", confirm_token=..., verify_drc=True)` (or run `pcb_run_official_drc(project_path)` separately when a local JLCEDA Pro desktop client >= V4.1.70 is installed); verify backup snapshot creation, official differential format validation, and zero newly introduced DRC errors.
   - If validation or DRC fails, call `pcb_rollback_snapshot(project_path)` (or `pcb-eye rollback <project_path>`) immediately and report the error.
   - *Done when*: patch validation passes (or rollback completes cleanly) and the final summary reports exact before/after conflict counts.

## Reporting discipline

- Cite exact `finding_id`, component refdes/net name, and `mm` coordinates from tool output rather than estimating visually from raw board images.
- Keep confirmed issues, filtered false positives, and unverified limitations in separate sections.
