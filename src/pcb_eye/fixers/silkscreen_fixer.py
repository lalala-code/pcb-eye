"""Heuristic silkscreen collision auto-reposition solver with dry-run preview and guarded writeback."""

from __future__ import annotations

import copy
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon
from shapely.prepared import prep
from shapely.strtree import STRtree

from pcb_eye.analyzers.runner import ALL_CHECKS, run_p0_audit
from pcb_eye.analyzers.silkscreen import audit_silkscreen
from pcb_eye.bridge.lceda_cli import run_lceda_drc
from pcb_eye.fixers.patcher import (
    append_pcb_records,
    create_backup_snapshot,
    rollback_latest_snapshot,
    sha256_text,
    validate_patch_differential,
)
from pcb_eye.geometry import (
    BoardModel,
    ComponentGeom,
    SilkTextGeom,
    build_board_model,
    build_text_bbox,
)
from pcb_eye.parser import (
    LayerId,
    discover_project,
    layer_name,
    mil_to_mm,
    mm_to_mil,
    parse_epcb2,
    parse_epcb2_text,
)
from pcb_eye.renderer import compose_before_after, render_diagnostic_view

_MIL2_TO_MM2 = 0.0254**2
_W_PAD = 10000.0
_W_EDGE = 5000.0
_W_TEXT = 3000.0
_W_VIA = 1500.0
_W_GFX = 120.0
_W_DIST = 8.0


@dataclass(slots=True)
class SilkMovePlan:
    record_id: str
    source_type: str
    layer: str
    text: str
    refdes: str | None
    old_x_mm: float
    old_y_mm: float
    old_angle: float
    new_x_mm: float
    new_y_mm: float
    new_angle: float
    old_score: float
    new_score: float
    old_x_mil: float
    old_y_mil: float
    new_x_mil: float
    new_y_mil: float
    new_payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "source_type": self.source_type,
            "layer": self.layer,
            "text": self.text,
            "refdes": self.refdes,
            "from_mm": {"x": self.old_x_mm, "y": self.old_y_mm, "angle": self.old_angle},
            "to_mm": {"x": self.new_x_mm, "y": self.new_y_mm, "angle": self.new_angle},
            "displacement_mm": round(
                math.hypot(self.new_x_mm - self.old_x_mm, self.new_y_mm - self.old_y_mm), 3
            ),
            "score_before": round(self.old_score, 2),
            "score_after": round(self.new_score, 2),
        }


def _score_candidate_box(
    cand_box: Polygon,
    layer_id: int,
    record_id: str,
    anchor_mil: tuple[float, float],
    angle_deg: float,
    model: BoardModel,
    safe_board: Any,
    prep_safe_board: Any,
    live_text_boxes: dict[str, tuple[int, Polygon, tuple[float, float, float, float]]],
    silk_gfx_index_by_layer: dict[int, tuple[list[Any], STRtree]],
) -> float:
    """Evaluate multi-objective placement penalty (lower is strictly better)."""
    score = 0.0

    # 1. Pad solder mask overlap (highest penalty)
    copper_lids = (LayerId.BOTTOM, LayerId.MULTI) if layer_id == LayerId.BOTTOM_SILK else (LayerId.TOP, LayerId.MULTI)
    probe = cand_box.buffer(6.0)
    for clid in copper_lids:
        idx = model.pads_by_layer.get(clid)
        if idx is None:
            continue
        for pad in idx.query_geom(probe):
            inter = cand_box.intersection(pad.solder_mask_geom)
            if not inter.is_empty:
                score += inter.area * _MIL2_TO_MM2 * _W_PAD

    # 2. Board outline margin violation
    if safe_board is not None and (prep_safe_board is None or not prep_safe_board.contains(cand_box)):
        outside = cand_box.difference(safe_board)
        if not outside.is_empty:
            score += outside.area * _MIL2_TO_MM2 * _W_EDGE

    # 3. Overlap with other live silkscreen labels on the same side (plus 0.15 mm visual breathing margin)
    cand_text_margin = probe
    cx0, cy0, cx1, cy1 = cand_text_margin.bounds
    for other_id, (other_lid, other_box, ob) in live_text_boxes.items():
        if other_id == record_id or other_lid != layer_id:
            continue
        if cx1 < ob[0] or cx0 > ob[2] or cy1 < ob[1] or cy0 > ob[3]:
            continue
        if cand_box.intersects(other_box):
            inter = cand_box.intersection(other_box)
            if not inter.is_empty:
                score += inter.area * _MIL2_TO_MM2 * _W_TEXT
        elif cand_text_margin.intersects(other_box):
            near = cand_text_margin.intersection(other_box)
            if not near.is_empty:
                score += near.area * _MIL2_TO_MM2 * (_W_TEXT * 0.12)

    # 4. Via drill hole overlap
    for via in model.vias_index.query_geom(cand_box):
        inter = cand_box.intersection(via.hole_geom)
        if not inter.is_empty:
            score += inter.area * _MIL2_TO_MM2 * _W_VIA

    # 5. Component silkscreen outline graphic overlap (indexed via STRtree for dense switch/IC boards)
    gfx_entry = silk_gfx_index_by_layer.get(layer_id)
    if gfx_entry is not None:
        gfx_list, gfx_tree = gfx_entry
        for g_idx in gfx_tree.query(cand_box, predicate="intersects"):
            inter = cand_box.intersection(gfx_list[int(g_idx)])
            if not inter.is_empty:
                score += inter.area * _MIL2_TO_MM2 * _W_GFX

    # 6. Proximity to own component / original anchor + upright orientation preference
    c = cand_box.centroid
    dist_mm = math.hypot(c.x - anchor_mil[0], c.y - anchor_mil[1]) * 0.0254
    score += dist_mm * _W_DIST
    if round(angle_deg) % 90 != 0:
        score += 5.0
    elif round(angle_deg) % 180 != 0:
        score += 1.5

    return score


def _generate_candidate_poses(
    st: SilkTextGeom,
    host_comp: ComponentGeom | None,
) -> list[tuple[float, float, float]]:
    """Generate deterministic `(x_mil, y_mil, angle_deg)` candidate poses around host/origin."""
    poses: list[tuple[float, float, float]] = [(st.x_mil, st.y_mil, st.angle_deg)]

    # Candidate angles: prefer upright 0° and 90° plus current angle
    base_angles = [0.0, 90.0]
    if st.angle_deg not in base_angles:
        base_angles.append(st.angle_deg)

    # Ring 1: around host component bbox (8 cardinal + diagonal positions × 2 clearance rings)
    if host_comp is not None and host_comp.bbox is not None and not host_comp.bbox.is_empty:
        minx, miny, maxx, maxy = host_comp.bbox.bounds
        hcx, hcy = (minx + maxx) * 0.5, (miny + maxy) * 0.5
        hw, hh = (maxx - minx) * 0.5, (maxy - miny) * 0.5
        text_h = max(st.font_size_mil, 35.0)
        text_w = max(st.geom.bounds[2] - st.geom.bounds[0], st.geom.bounds[3] - st.geom.bounds[1], 40.0)

        for ring_pad in (18.0, 42.0, 72.0):
            dx = hw + text_w * 0.45 + ring_pad
            dy = hh + text_h * 0.6 + ring_pad
            offsets = [
                (0.0, dy),
                (0.0, -dy),
                (dx, 0.0),
                (-dx, 0.0),
                (dx * 0.8, dy * 0.8),
                (-dx * 0.8, dy * 0.8),
                (dx * 0.8, -dy * 0.8),
                (-dx * 0.8, -dy * 0.8),
            ]
            for ox, oy in offsets:
                for ang in base_angles[:2]:
                    poses.append((round(hcx + ox, 3), round(hcy + oy, 3), ang))

    # Ring 2: local multi-radius nudges around current text anchor
    for step_mm in (0.4, 0.7, 1.0, 1.5, 2.2, 3.2, 4.2):
        step_mil = mm_to_mil(step_mm)
        for deg in range(0, 360, 30):
            rad = math.radians(deg)
            nx = round(st.x_mil + step_mil * math.cos(rad), 3)
            ny = round(st.y_mil + step_mil * math.sin(rad), 3)
            for ang in base_angles[:2]:
                poses.append((nx, ny, ang))

    return poses


_SEV_RANK: dict[str, int] = {"info": 0, "warning": 1, "error": 2}
_ID_ENTITY_KEYS: tuple[str, ...] = (
    "text_record_id",
    "via_id",
    "net_name",
    "signal_layer",
    "reference_layer",
    "target_signal_layer",
    "ic_refdes",
    "ic_pad_num",
    "cap_refdes",
    "power_net",
    "refdes",
    "component_id",
    "pad_id",
)


def _finding_fingerprint(finding: dict[str, Any]) -> str:
    """Build a stable physical identity key independent of sequential finding_id numbering."""
    code = str(finding.get("code", ""))
    layer = str(finding.get("layer", ""))
    ent = finding.get("entities") or {}
    parts: list[str] = [code, layer]
    for key in _ID_ENTITY_KEYS:
        val = ent.get(key)
        if val not in (None, "", []):
            parts.append(f"{key}={val}")
    for pair_key in ("text_a", "text_b"):
        sub = ent.get(pair_key)
        if isinstance(sub, dict) and sub.get("record_id"):
            parts.append(f"{pair_key}={sub['record_id']}")
    loc = finding.get("location_mm") or {}
    if "x" in loc and "y" in loc:
        parts.append(f"xy=({round(float(loc['x']), 1)},{round(float(loc['y']), 1)})")
    return "|".join(parts)


def compute_full_audit_diff(
    full_before: dict[str, Any],
    full_after: dict[str, Any],
) -> dict[str, Any]:
    """Compare full-board audits before/after by finding identity fingerprint & severity rank."""
    per_check_diff: dict[str, dict[str, Any]] = {}
    non_silk_regression = False

    for chk in ALL_CHECKS:
        b_list = list(full_before["results"][chk]["findings"])
        a_list = list(full_after["results"][chk]["findings"])
        b_cnt = len(b_list)
        a_cnt = len(a_list)
        d_cnt = a_cnt - b_cnt

        b_counts: Counter[str] = Counter()
        a_counts: Counter[str] = Counter()
        b_max_sev: dict[str, int] = {}
        a_max_sev: dict[str, int] = {}

        for f in b_list:
            fp = _finding_fingerprint(f)
            b_counts[fp] += 1
            rank = _SEV_RANK.get(str(f.get("severity", "info")), 0)
            b_max_sev[fp] = max(b_max_sev.get(fp, -1), rank)

        for f in a_list:
            fp = _finding_fingerprint(f)
            a_counts[fp] += 1
            rank = _SEV_RANK.get(str(f.get("severity", "info")), 0)
            a_max_sev[fp] = max(a_max_sev.get(fp, -1), rank)

        added_keys = sorted((a_counts - b_counts).elements())
        removed_keys = sorted((b_counts - a_counts).elements())
        escalated_keys = sorted(
            fp for fp in (set(b_max_sev) & set(a_max_sev)) if a_max_sev[fp] > b_max_sev[fp]
        )

        check_regressed = (len(added_keys) > 0) or (len(escalated_keys) > 0) or (d_cnt > 0)
        if chk != "silkscreen" and check_regressed:
            non_silk_regression = True

        per_check_diff[chk] = {
            "before": b_cnt,
            "after": a_cnt,
            "delta": d_cnt,
            "added": len(added_keys),
            "removed": len(removed_keys),
            "severity_escalated": len(escalated_keys),
            "added_fingerprints": added_keys[:5],
            "escalated_fingerprints": escalated_keys[:5],
        }

    return {
        **per_check_diff,
        "total_before": int(full_before["total_findings"]),
        "total_after": int(full_after["total_findings"]),
        "total_delta": int(full_after["total_findings"]) - int(full_before["total_findings"]),
        "non_silkscreen_regression": non_silk_regression,
    }


def fix_silkscreen(
    project_path: str | Path,
    *,
    mode: str = "dry_run",
    confirm_token: str | None = None,
    layer: str = "both",
    board_index: int = 0,
    max_text_width_mm: float = 12.0,
    include_large_labels: bool = False,
    diff_image_out: str | Path | None = None,
    validator_path: str | Path | None = None,
    verify_drc: bool = False,
    lceda_path: str | Path | None = None,
) -> dict[str, Any]:
    """Solve silkscreen collisions and safely preview (`dry_run`) or write back (`apply`)."""
    if mode not in {"dry_run", "apply"}:
        raise ValueError("mode must be 'dry_run' or 'apply'.")

    layout = discover_project(project_path)
    if not layout.pcb_files:
        raise FileNotFoundError(f"No .epcb2 PCB file found under: {project_path}")
    pcb_path = layout.pcb_files[board_index]

    original_text = pcb_path.read_text(encoding="utf-8")
    doc = parse_epcb2(pcb_path)
    sec = doc.pcb_section
    if sec is None:
        raise ValueError(f"No PCB section found in {pcb_path}")

    model_before = build_board_model(doc)
    audit_before = audit_silkscreen(model_before, layer=layer)

    # Identify unique colliding text record IDs
    colliding_ids: list[str] = []
    seen_ids: set[str] = set()
    for f in audit_before.findings:
        candidates = []
        if isinstance(f.entities.get("text_record_id"), str):
            candidates.append(f.entities["text_record_id"])
        for side_key in ("text_a", "text_b"):
            sub = f.entities.get(side_key)
            if isinstance(sub, dict) and isinstance(sub.get("record_id"), str):
                candidates.append(sub["record_id"])
        for cid in candidates:
            if cid not in seen_ids:
                seen_ids.add(cid)
                colliding_ids.append(cid)

    text_by_id: dict[str, SilkTextGeom] = {t.record_id: t for t in model_before.silk_texts}
    comp_by_id: dict[str, ComponentGeom] = {c.record_id: c for c in model_before.components}

    safe_board = None
    prep_safe_board = None
    if model_before.board_outline is not None and not model_before.board_outline.is_empty:
        shrunk = model_before.board_outline.buffer(-mm_to_mil(0.2))
        safe_board = shrunk if not shrunk.is_empty else model_before.board_outline
        prep_safe_board = prep(safe_board)

    live_boxes: dict[str, tuple[int, Polygon, tuple[float, float, float, float]]] = {
        t.record_id: (t.layer_id, t.geom, t.geom.bounds) for t in model_before.silk_texts
    }
    silk_gfx_by_layer: dict[int, list[Any]] = {}
    for g in model_before.silk_graphics:
        silk_gfx_by_layer.setdefault(g.layer_id, []).append(g.geom)
    silk_gfx_index_by_layer: dict[int, tuple[list[Any], STRtree]] = {
        lid: (glist, STRtree(glist)) for lid, glist in silk_gfx_by_layer.items() if glist
    }

    plans: list[SilkMovePlan] = []
    skipped_large: list[dict[str, Any]] = []

    for rec_id in colliding_ids:
        st = text_by_id.get(rec_id)
        raw_rec = sec.active_records.get(rec_id)
        if st is None or raw_rec is None or raw_rec.payload is None:
            continue

        # Skip giant decorative board banners by default so only refdes / compact labels move
        tb = st.geom.bounds
        w_mm = mil_to_mm(max(tb[2] - tb[0], tb[3] - tb[1]))
        if not include_large_labels and st.source_type == "STRING" and w_mm > max_text_width_mm:
            skipped_large.append(
                {
                    "record_id": rec_id,
                    "text": st.text,
                    "span_mm": round(w_mm, 2),
                    "reason": f"Decorative/large STRING (> {max_text_width_mm} mm); pass include_large_labels=True to move.",
                }
            )
            continue

        host_comp = comp_by_id.get(st.parent_id or "")
        if host_comp is not None and host_comp.bbox is not None:
            anchor_mil = (host_comp.bbox.centroid.x, host_comp.bbox.centroid.y)
        else:
            anchor_mil = (st.geom.centroid.x, st.geom.centroid.y)

        # Preserve exact font box dimensions when evaluating candidate moves
        tb_cur = st.geom.bounds
        cur_payload = raw_rec.payload
        exact_sz: tuple[float, float] | None = None
        if round(st.angle_deg) % 180 == 0:
            exact_sz = (tb_cur[2] - tb_cur[0], tb_cur[3] - tb_cur[1])
        elif round(st.angle_deg) % 180 == 90:
            exact_sz = (tb_cur[3] - tb_cur[1], tb_cur[2] - tb_cur[0])

        base_score = _score_candidate_box(
            st.geom,
            st.layer_id,
            rec_id,
            anchor_mil,
            st.angle_deg,
            model_before,
            safe_board,
            prep_safe_board,
            live_boxes,
            silk_gfx_index_by_layer,
        )

        best_score = base_score
        best_pose: tuple[float, float, float] | None = None
        best_box: Polygon | None = None

        for cx, cy, ang in _generate_candidate_poses(st, host_comp):
            trial_payload = {**cur_payload, "x": cx, "y": cy, "angle": ang}
            cand_box = build_text_bbox(
                trial_payload,
                st.text,
                exact_size_mil=exact_sz,
                bottom_layer=(st.layer_id == LayerId.BOTTOM_SILK),
            )
            if cand_box is None:
                continue
            sc = _score_candidate_box(
                cand_box,
                st.layer_id,
                rec_id,
                anchor_mil,
                ang,
                model_before,
                safe_board,
                prep_safe_board,
                live_boxes,
                silk_gfx_index_by_layer,
            )
            if sc < best_score - 1e-3:
                best_score = sc
                best_pose = (cx, cy, ang)
                best_box = cand_box

        if best_pose is not None and best_box is not None:
            nx, ny, nang = best_pose
            new_payload = copy.deepcopy(cur_payload)
            new_payload["x"] = nx
            new_payload["y"] = ny
            new_payload["angle"] = nang
            live_boxes[rec_id] = (st.layer_id, best_box, best_box.bounds)
            plans.append(
                SilkMovePlan(
                    record_id=rec_id,
                    source_type=st.source_type,
                    layer=layer_name(st.layer_id),
                    text=st.text,
                    refdes=st.refdes,
                    old_x_mm=round(mil_to_mm(st.x_mil), 3),
                    old_y_mm=round(mil_to_mm(st.y_mil), 3),
                    old_angle=st.angle_deg,
                    new_x_mm=round(mil_to_mm(nx), 3),
                    new_y_mm=round(mil_to_mm(ny), 3),
                    new_angle=nang,
                    old_score=base_score,
                    new_score=best_score,
                    old_x_mil=st.x_mil,
                    old_y_mil=st.y_mil,
                    new_x_mil=nx,
                    new_y_mil=ny,
                    new_payload=new_payload,
                )
            )

    updates = [(p.source_type, p.record_id, p.new_payload) for p in plans]
    patched_text, inserted_lines = append_pcb_records(original_text, updates)
    token = sha256_text(patched_text)[:12]

    # Re-parse patched text in memory to measure exact post-fix conflict count & full-board risk diff!
    model_after = build_board_model(parse_epcb2_text(patched_text, path=pcb_path))
    audit_after = audit_silkscreen(model_after, layer=layer)

    full_before = run_p0_audit(model_before, checks=ALL_CHECKS, silkscreen_layer="both")
    full_after = run_p0_audit(model_after, checks=ALL_CHECKS, silkscreen_layer="both")
    full_audit_diff = compute_full_audit_diff(full_before, full_after)
    non_silk_regression = bool(full_audit_diff["non_silkscreen_regression"])

    # Official differential validation BEFORE touching disk
    validation = validate_patch_differential(
        original_text, patched_text, inserted_lines, validator_path=validator_path
    )

    # Optional before/after visual comparison PNG focused around moved labels
    saved_diff_path: str | None = None
    if diff_image_out is not None:
        roi_tuple: tuple[float, float, float, float] | None = None
        if plans:
            xs = [v for p in plans for v in (p.old_x_mm, p.new_x_mm)]
            ys = [v for p in plans for v in (p.old_y_mm, p.new_y_mm)]
            roi_tuple = (min(xs) - 4.0, min(ys) - 4.0, max(xs) + 4.0, max(ys) + 4.0)
        before_view = render_diagnostic_view(
            model_before, preset="silkscreen_audit", roi_mm=roi_tuple, size_px=768, layer=layer
        )
        after_view = render_diagnostic_view(
            model_after, preset="silkscreen_audit", roi_mm=roi_tuple, size_px=768, layer=layer
        )
        diff_img = compose_before_after(
            before_view.image,
            after_view.image,
            title=f"Silkscreen Auto-Fix ({model_before.title}): {len(plans)} label(s) moved",
            before_label=f"BEFORE ({len(audit_before.findings)} conflicts)",
            after_label=f"AFTER ({len(audit_after.findings)} conflicts)",
        )
        target_png = Path(diff_image_out).expanduser().resolve()
        target_png.parent.mkdir(parents=True, exist_ok=True)
        diff_img.save(target_png, format="PNG")
        saved_diff_path = str(target_png)

    result: dict[str, Any] = {
        "mode": mode,
        "pcb_file": str(pcb_path),
        "applied": False,
        "confirm_token": token,
        "conflicts_before": len(audit_before.findings),
        "conflicts_after": len(audit_after.findings),
        "conflicts_resolved": len(audit_before.findings) - len(audit_after.findings),
        "moved_count": len(plans),
        "skipped_large_count": len(skipped_large),
        "validation": validation,
        "full_audit_diff": full_audit_diff,
        "diff_image": saved_diff_path,
        "moves": [p.to_dict() for p in plans],
        "skipped_large": skipped_large,
    }

    if mode == "dry_run":
        ok_dry = validation["passed"] and not non_silk_regression
        result["status"] = "dry_run_ready" if ok_dry else "validation_failed"
        return result

    # Apply mode guardrails
    if confirm_token is not None and confirm_token != token:
        raise ValueError(
            f"confirm_token mismatch: expected '{token}' from dry_run, got '{confirm_token}'."
        )
    if not validation["passed"]:
        result["status"] = "blocked_by_validator"
        return result
    if non_silk_regression:
        result["status"] = "blocked_by_regression"
        return result
    if not plans:
        result["status"] = "no_changes_needed"
        return result

    drc_before: dict[str, Any] | None = None
    if verify_drc:
        drc_before = run_lceda_drc(layout.root, board_index=board_index, lceda_path=lceda_path)

    snap_dir = create_backup_snapshot(
        layout.root,
        pcb_path,
        reason="fix-silkscreen",
        patch_summary={
            "moved_count": len(plans),
            "conflicts_before": len(audit_before.findings),
            "conflicts_after": len(audit_after.findings),
            "confirm_token": token,
        },
    )
    pcb_path.write_text(patched_text, encoding="utf-8", newline="\n")
    result["backup_snapshot"] = str(snap_dir)

    if verify_drc and drc_before is not None:
        drc_after = run_lceda_drc(layout.root, board_index=board_index, lceda_path=lceda_path)
        before_cnt = int(drc_before.get("total_violations", 0))
        after_cnt = int(drc_after.get("total_violations", 0))
        failed_items = int(drc_after.get("failed_items", 0))
        delta = after_cnt - before_cnt
        drc_passed = delta <= 0 and failed_items == 0
        result["drc_verification"] = {
            "passed": drc_passed,
            "before_violations": before_cnt,
            "after_violations": after_cnt,
            "new_violations_delta": delta,
            "failed_items": failed_items,
            "lceda_executable": drc_after.get("lceda_executable"),
        }
        if not drc_passed:
            rb = rollback_latest_snapshot(layout.root)
            result["applied"] = False
            result["status"] = "rolled_back_by_drc"
            result["rollback"] = rb
            return result

    result["applied"] = True
    result["status"] = "applied"
    return result
