"""Stage 1 (knowledge) and Stage 2 (storyboard) gate validators."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from .common import (
    ALLOWED_NARRATIVE_ROLES,
    ALLOWED_STYLE_DIMENSIONS,
    ALLOWED_STYLE_OPTIONS,
    ALLOWED_TEMPLATES,
    ALLOWED_THEMES,
    ALLOWED_TTS_PROVIDERS,
    ALWAYS_EXPLICIT_FOCUS_TEMPLATES,
    HIGH_VISUAL_VARIATION_TEMPLATES,
    INTERACTIVE_SYNC_TEMPLATE_ITEM_KEY,
    POLYPHONE_WATCHLIST,
    TEMPLATE_REQUIRED_PROPS,
    count_spoken_units,
    load_dict_keys,
    pc,
    write_report,
)


def _validate_single_focus_target(
    target: Any,
    item_count: int,
    node_id_to_idx: dict[str, int],
    allow_node_ids: bool,
) -> tuple[bool, int | None, str | None]:
    """Validate one element of a segment focus target (integer index or architecture-flow node id)."""
    if isinstance(target, bool):
        return False, None, f"boolean focus target {target!r} is not allowed"
    if isinstance(target, int):
        if 0 <= target < item_count:
            return True, target, None
        return False, None, f"focus index {target} out of range [0, {item_count - 1}]"
    if isinstance(target, str):
        if allow_node_ids and target in node_id_to_idx:
            return True, node_id_to_idx[target], None
        if allow_node_ids:
            return False, None, f"focus node id '{target}' not found in templateProps.nodes ({sorted(node_id_to_idx)})"
        return False, None, f"string focus '{target}' is only allowed for 'all'/'none' or architecture-flow node ids"
    return False, None, f"unsupported focus target type {type(target).__name__}: {target!r}"


def _parse_glossary_rules(glossary: Any) -> list[tuple[str, str]]:
    """Normalizes optional storyboard glossary into (alias, canonical) pairs.

    Supports both:
      - {"non-standard alias": "Canonical Term"}
      - {"Canonical Term": ["alias1", "alias2"]}
    """
    if not isinstance(glossary, dict):
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw_k, raw_v in glossary.items():
        if not isinstance(raw_k, str) or raw_k.startswith("_"):
            continue
        k = raw_k.strip()
        if not k:
            continue
        if isinstance(raw_v, str):
            canonical = raw_v.strip()
            if canonical and k != canonical and (k, canonical) not in seen:
                seen.add((k, canonical))
                pairs.append((k, canonical))
        elif isinstance(raw_v, list):
            for item in raw_v:
                if not isinstance(item, str):
                    continue
                alias = item.strip()
                if alias and alias != k and (alias, k) not in seen:
                    seen.add((alias, k))
                    pairs.append((alias, k))
    return pairs


# ---------------------------------------------------------------------------
# Stage 1 Gate: verified_knowledge.json
# ---------------------------------------------------------------------------
def cmd_knowledge(args: argparse.Namespace) -> None:
    path = Path(args.input)
    if not path.is_file():
        raise FileNotFoundError(f"Knowledge file not found: {path}")
    data = json.loads(path.read_text("utf-8"))

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    if not isinstance(data, dict):
        errors.append({
            "scope": "root",
            "issue": "invalid_root_type",
            "detail": f"Expected JSON object at root, got {type(data).__name__}",
        })
        modules: list[Any] = []
    else:
        for req in ("schemaVersion", "topic", "modules"):
            if req not in data or not data[req]:
                errors.append({"scope": "root", "issue": "missing_required_field", "detail": f"Missing or empty '{req}'"})
        raw_modules = data.get("modules")
        if raw_modules is not None and not isinstance(raw_modules, list):
            errors.append({
                "scope": "root",
                "issue": "invalid_modules_type",
                "detail": f"Expected 'modules' to be a list, got {type(raw_modules).__name__}",
            })
            modules = []
        else:
            modules = raw_modules or []

    repo_root = Path(args.repo_root).resolve() if args.repo_root else None
    seen_ids: set[str] = set()
    total_claims = 0
    verified_claims = 0

    for idx, mod in enumerate(modules):
        if not isinstance(mod, dict):
            errors.append({
                "scope": f"module[{idx}]",
                "issue": "invalid_module_type",
                "detail": f"Expected module object, got {type(mod).__name__}",
            })
            continue
        mid = str(mod.get("id") or f"module[{idx}]")
        if mid in seen_ids:
            errors.append({"scope": mid, "issue": "duplicate_module_id", "detail": f"Duplicate module id '{mid}'"})
        seen_ids.add(mid)

        for field in ("id", "title", "summary", "evidence"):
            if not mod.get(field):
                errors.append({"scope": mid, "issue": "missing_module_field", "detail": f"Module '{mid}' missing '{field}'"})

        if not mod.get("verifiedBy"):
            warnings.append({"scope": mid, "issue": "missing_verifier_tag", "detail": f"Module '{mid}' has no 'verifiedBy' reviewer attribution"})

        raw_ev = mod.get("evidence")
        if raw_ev is not None and not isinstance(raw_ev, list):
            errors.append({
                "scope": mid,
                "issue": "invalid_evidence_type",
                "detail": f"Expected 'evidence' to be a list, got {type(raw_ev).__name__}",
            })
            ev_list: list[Any] = []
        else:
            ev_list = raw_ev or []
        for e_idx, ev in enumerate(ev_list):
            total_claims += 1
            escope = f"{mid}.evidence[{e_idx}]"
            if not isinstance(ev, dict):
                errors.append({
                    "scope": escope,
                    "issue": "invalid_evidence_item_type",
                    "detail": f"Expected evidence object, got {type(ev).__name__}",
                })
                continue
            if not ev.get("claim"):
                errors.append({"scope": escope, "issue": "missing_claim", "detail": "Evidence entry missing 'claim'"})
            src = str(ev.get("sourcePath") or "").strip()
            if not src:
                errors.append({"scope": escope, "issue": "missing_source_path", "detail": "Evidence entry missing 'sourcePath'"})
            elif repo_root and not src.startswith(("http://", "https://")):
                candidate = (repo_root / src) if not Path(src).is_absolute() else Path(src)
                if not candidate.exists():
                    errors.append({"scope": escope, "issue": "source_path_not_found", "detail": f"File not found: {candidate}"})
            if not ev.get("lineRange") and not ev.get("quote"):
                errors.append({"scope": escope, "issue": "missing_locator", "detail": "Evidence must include 'lineRange' or 'quote'"})
            if ev.get("verified") is True:
                verified_claims += 1
            else:
                errors.append({"scope": escope, "issue": "unverified_claim", "detail": "Evidence entry must have verified=true after independent review"})

    passed = len(errors) == 0
    report = {
        "stage": "stage1_knowledge",
        "passed": passed,
        "input": str(path),
        "moduleCount": len(modules),
        "totalClaims": total_claims,
        "verifiedClaims": verified_claims,
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
    write_report(report, Path(args.output))
    print(f"[stage_gate:knowledge] modules={len(modules)} claims={verified_claims}/{total_claims} errors={len(errors)} warnings={len(warnings)} passed={passed}")
    if not passed:
        sys.exit(1)


# ---------------------------------------------------------------------------
# Stage 2 Gate Helpers
# ---------------------------------------------------------------------------
def _validate_style_header(
    board: dict[str, Any],
    errors: list[dict[str, str]],
    allowed_style_dimensions: dict[str, set[str]],
) -> None:
    """Validate storyboard top-level theme, style, styleDimensions, and ttsProvider."""
    theme_val = board.get("theme")
    if theme_val is not None and str(theme_val) not in ALLOWED_THEMES:
        errors.append({"scope": "root", "issue": "unknown_theme", "detail": f"theme '{theme_val}' not in {sorted(ALLOWED_THEMES)}"})

    style_val = board.get("style")
    if style_val is not None:
        if not isinstance(style_val, dict):
            errors.append({"scope": "root", "issue": "invalid_style", "detail": "'style' must be an object"})
        else:
            for sk, sv in style_val.items():
                if sk not in ALLOWED_STYLE_OPTIONS:
                    errors.append({"scope": f"style.{sk}", "issue": "unknown_style_key", "detail": f"Unknown style axis '{sk}' (allowed: {sorted(ALLOWED_STYLE_OPTIONS)})"})
                elif str(sv) not in ALLOWED_STYLE_OPTIONS[sk]:
                    errors.append({"scope": f"style.{sk}", "issue": "unknown_style_value", "detail": f"style.{sk}='{sv}' not in {sorted(ALLOWED_STYLE_OPTIONS[sk])}"})

    style_dims_val = board.get("styleDimensions")
    if style_dims_val is not None:
        if not isinstance(style_dims_val, dict):
            errors.append({"scope": "root", "issue": "invalid_style_dimensions", "detail": "'styleDimensions' must be an object"})
        elif allowed_style_dimensions:
            for dk, dv in style_dims_val.items():
                if dk not in allowed_style_dimensions:
                    errors.append({"scope": f"styleDimensions.{dk}", "issue": "unknown_style_dimension_key", "detail": f"Unknown styleDimensions axis '{dk}' (allowed: {sorted(allowed_style_dimensions)})"})
                elif str(dv) not in allowed_style_dimensions[dk]:
                    errors.append({"scope": f"styleDimensions.{dk}", "issue": "unknown_style_dimension_value", "detail": f"styleDimensions.{dk}='{dv}' not in {sorted(allowed_style_dimensions[dk])}"})
        else:
            errors.append({
                "scope": "styleDimensions",
                "issue": "style_dimensions_schema_unavailable",
                "detail": "13-dimension style schema is unavailable; cannot validate styleDimensions (fail-fast)",
            })

    prov_val = board.get("ttsProvider")
    if prov_val is not None and str(prov_val) not in ALLOWED_TTS_PROVIDERS:
        errors.append({"scope": "root", "issue": "unknown_tts_provider", "detail": f"ttsProvider '{prov_val}' not in {sorted(ALLOWED_TTS_PROVIDERS)}"})


def _validate_shot_template(
    shot: dict[str, Any],
    sid: str,
    require_templates: bool,
    template_counts: dict[str, int],
    errors: list[dict[str, str]],
) -> str:
    """Validate a shot's template, required templateProps, and architecture-flow node uniqueness."""
    tpl = shot.get("template")
    if tpl is None:
        if require_templates:
            errors.append({"scope": sid, "issue": "missing_template", "detail": "Shot missing 'template' field"})
        else:
            template_counts["legacy_custom"] = template_counts.get("legacy_custom", 0) + 1
        return ""

    if tpl not in ALLOWED_TEMPLATES:
        errors.append({"scope": sid, "issue": "unknown_template", "detail": f"template '{tpl}' not in {sorted(ALLOWED_TEMPLATES)}"})
        return str(tpl)

    template_counts[tpl] = template_counts.get(tpl, 0) + 1
    if tpl in TEMPLATE_REQUIRED_PROPS:
        tprops = shot.get("templateProps")
        if not isinstance(tprops, dict):
            errors.append({"scope": sid, "issue": "missing_template_props", "detail": f"Template '{tpl}' requires object 'templateProps'"})
        else:
            for req_k in TEMPLATE_REQUIRED_PROPS[tpl]:
                if req_k not in tprops or not tprops[req_k]:
                    errors.append({
                        "scope": sid,
                        "issue": "missing_template_prop_key",
                        "detail": f"Template '{tpl}' missing required templateProps['{req_k}']",
                    })
            if tpl == "architecture-flow" and isinstance(tprops.get("nodes"), list):
                seen_node_ids: set[str] = set()
                for n_obj in tprops["nodes"]:
                    if isinstance(n_obj, dict) and n_obj.get("id") is not None:
                        nid = str(n_obj["id"])
                        if nid in seen_node_ids:
                            errors.append({
                                "scope": sid,
                                "issue": "duplicate_node_id",
                                "detail": f"Duplicate architecture-flow node id '{nid}'",
                            })
                        seen_node_ids.add(nid)
            if tpl == "timeline-sequence":
                actors_list = tprops.get("actors")
                steps_list = tprops.get("steps")
                actor_names = (
                    {str(a) for a in actors_list if isinstance(a, str) and a.strip()}
                    if isinstance(actors_list, list)
                    else set()
                )
                if isinstance(steps_list, list):
                    for st_idx, st_obj in enumerate(steps_list):
                        if not isinstance(st_obj, dict):
                            errors.append({
                                "scope": f"{sid}#step{st_idx:02d}",
                                "issue": "timeline_sequence_invalid_step",
                                "detail": f"timeline-sequence step[{st_idx}] must be an object with 'from', 'to', 'label'",
                            })
                            continue
                        for req_field in ("from", "to", "label"):
                            val = st_obj.get(req_field)
                            if not isinstance(val, str) or not val.strip():
                                errors.append({
                                    "scope": f"{sid}#step{st_idx:02d}",
                                    "issue": "timeline_sequence_invalid_step",
                                    "detail": f"timeline-sequence step[{st_idx}] missing non-empty '{req_field}' (required: from, to, label)",
                                })
                        if actor_names:
                            for ep in ("from", "to"):
                                val = st_obj.get(ep)
                                if isinstance(val, str) and val.strip() and val not in actor_names:
                                    errors.append({
                                        "scope": f"{sid}#step{st_idx:02d}",
                                        "issue": "timeline_sequence_unknown_actor",
                                        "detail": f"timeline-sequence step[{st_idx}].{ep}='{val}' not found in actors {sorted(actor_names)}",
                                    })
    return str(tpl)


class _PacingTracker:
    """Tracks template monotony and cognitive fatigue streaks across shots."""

    def __init__(self, warnings: list[dict[str, str]]) -> None:
        self._warnings = warnings
        self._cur_tpl: str | None = None
        self._cur_tpl_streak = 0
        self._cur_tpl_start_sid = ""
        self._prev_sid = ""
        self.max_same_tpl_streak = 0
        self.monotonous_warnings = 0

        self._cur_low_var_streak = 0
        self._cur_low_var_start_sid = ""
        self.max_low_var_streak = 0
        self.fatigue_warnings = 0

    def _flush_tpl_streak(self, end_sid: str) -> None:
        if self._cur_tpl is not None and self._cur_tpl_streak >= 3:
            self.monotonous_warnings += 1
            self._warnings.append({
                "scope": f"{self._cur_tpl_start_sid}..{end_sid}",
                "issue": "monotonous_template_streak",
                "detail": f"{self._cur_tpl_streak} consecutive shots use template '{self._cur_tpl}' (switch visual template or add a pattern interrupt)",
            })

    def _flush_low_var_streak(self, end_sid: str) -> None:
        if self._cur_low_var_streak >= 5:
            self.fatigue_warnings += 1
            self._warnings.append({
                "scope": f"{self._cur_low_var_start_sid}..{end_sid}",
                "issue": "cognitive_fatigue_risk",
                "detail": f"{self._cur_low_var_streak} consecutive shots without a high-variation template / pattern interrupt",
            })

    def record(self, sid: str, tpl_str: str) -> None:
        if tpl_str and tpl_str != "custom":
            if tpl_str == self._cur_tpl:
                self._cur_tpl_streak += 1
            else:
                self._flush_tpl_streak(self._prev_sid)
                self._cur_tpl = tpl_str
                self._cur_tpl_streak = 1
                self._cur_tpl_start_sid = sid
            if self._cur_tpl_streak > self.max_same_tpl_streak:
                self.max_same_tpl_streak = self._cur_tpl_streak
        else:
            self._flush_tpl_streak(self._prev_sid)
            self._cur_tpl = None
            self._cur_tpl_streak = 0

        if tpl_str in HIGH_VISUAL_VARIATION_TEMPLATES:
            self._flush_low_var_streak(self._prev_sid)
            self._cur_low_var_streak = 0
        else:
            if self._cur_low_var_streak == 0:
                self._cur_low_var_start_sid = sid
            self._cur_low_var_streak += 1
            if self._cur_low_var_streak > self.max_low_var_streak:
                self.max_low_var_streak = self._cur_low_var_streak
        self._prev_sid = sid

    def flush(self) -> None:
        if self._prev_sid:
            self._flush_tpl_streak(self._prev_sid)
            self._flush_low_var_streak(self._prev_sid)


def _validate_segments(
    sid: str,
    segs: list[Any],
    max_seg_units: float,
    dict_keys: set[str],
    glossary_rules: list[tuple[str, str]],
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> tuple[int, float, int, int]:
    """Validate all segments in one shot; returns (seg_count, units_sum, polyphone_hits, glossary_warnings)."""
    seg_count = 0
    units_sum = 0.0
    polyphone_hits = 0
    glossary_warnings = 0

    for idx, seg in enumerate(segs):
        seg_count += 1
        seg_scope = f"{sid}#seg{idx:02d}"
        if not isinstance(seg, (str, dict)):
            errors.append({
                "scope": seg_scope,
                "issue": "invalid_segment_type",
                "detail": f"Expected segment string or object, got {type(seg).__name__}",
            })
            continue
        text = seg if isinstance(seg, str) else str(seg.get("text") or "")
        tts_override = None if isinstance(seg, str) else seg.get("ttsText")
        if not text.strip():
            errors.append({"scope": seg_scope, "issue": "empty_segment_text", "detail": "Segment text is empty"})
            continue

        units = count_spoken_units(text)
        units_sum += units
        if units > max_seg_units:
            errors.append({
                "scope": seg_scope,
                "issue": "subtitle_too_long",
                "detail": f"{units:.1f} units > {max_seg_units} (risk of 1080p subtitle overflow; split into 2 segments)",
            })
        elif units < 4:
            warnings.append({"scope": seg_scope, "issue": "very_short_segment", "detail": f"Only {units:.1f} units: {text!r}"})

        if glossary_rules:
            for alias, canonical in glossary_rules:
                masked_text = text.replace(canonical, "")
                if alias in masked_text:
                    glossary_warnings += 1
                    warnings.append({
                        "scope": seg_scope,
                        "issue": "glossary_term_inconsistency",
                        "detail": f"Found non-standard term '{alias}' (replace with canonical glossary term '{canonical}')",
                    })

        if not tts_override:
            for token, reason in POLYPHONE_WATCHLIST:
                if token in text and not any(k in text and token in k for k in dict_keys):
                    polyphone_hits += 1
                    warnings.append({
                        "scope": seg_scope,
                        "issue": "unmapped_polyphone_candidate",
                        "detail": f"Found '{token}' ({reason}) not covered by pronunciation-dict",
                    })

        if isinstance(tts_override, str) and tts_override.strip():
            cjk_text = set(re.findall(r"[\u4e00-\u9fff]", text))
            cjk_tts = set(re.findall(r"[\u4e00-\u9fff]", tts_override))
            if len(cjk_text) >= 4:
                overlap_ratio = len(cjk_text & cjk_tts) / float(len(cjk_text))
                if overlap_ratio < 0.35:
                    errors.append({
                        "scope": seg_scope,
                        "issue": "ttstext_text_mismatch",
                        "detail": f"ttsText CJK overlap with visible text is only {overlap_ratio*100:.0f}% (<35%); possible off-by-one patch mismatch",
                    })

        if idx > 0:
            prev_seg = segs[idx - 1]
            if isinstance(prev_seg, str):
                prev_spoken = prev_seg
            elif isinstance(prev_seg, dict):
                prev_spoken = str(prev_seg.get("ttsText") or prev_seg.get("text") or "")
            else:
                prev_spoken = ""
            cur_spoken = str(tts_override or text)
            prev_norm = re.sub(r"[\s，。、；：？！,.!?;:\-\"'（）()\[\]]+", "", prev_spoken)
            cur_norm = re.sub(r"[\s，。、；：？！,.!?;:\-\"'（）()\[\]]+", "", cur_spoken)
            if len(prev_norm) >= 8 and len(cur_norm) >= 8:
                if prev_norm == cur_norm:
                    errors.append({
                        "scope": seg_scope,
                        "issue": "adjacent_duplicate_tts",
                        "detail": "Spoken text is identical to the previous segment (would read twice)",
                    })
                else:
                    a_set, b_set = set(prev_norm), set(cur_norm)
                    jaccard = len(a_set & b_set) / float(max(1, len(a_set | b_set)))
                    if jaccard >= 0.85 and abs(len(prev_norm) - len(cur_norm)) <= 4:
                        errors.append({
                            "scope": seg_scope,
                            "issue": "adjacent_duplicate_tts",
                            "detail": f"Spoken text nearly identical to previous segment (similarity {jaccard*100:.0f}%, risk of double-read)",
                        })

    return seg_count, units_sum, polyphone_hits, glossary_warnings


def _validate_av_sync(
    shot: dict[str, Any],
    sid: str,
    tpl_str: str,
    segs: list[Any],
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> tuple[int, int, int, int, dict[str, Any] | None]:
    """Validate A/V Sync focus bindings for interactive templates."""
    if tpl_str not in INTERACTIVE_SYNC_TEMPLATE_ITEM_KEY:
        return 0, 0, 0, 0, None

    tprops_sync = shot.get("templateProps")
    item_key = INTERACTIVE_SYNC_TEMPLATE_ITEM_KEY[tpl_str]
    items_val = tprops_sync.get(item_key) if isinstance(tprops_sync, dict) else None
    if not isinstance(items_val, list) or len(items_val) == 0:
        return 0, 0, 0, 0, None

    item_count = len(items_val)
    allow_node_ids = tpl_str == "architecture-flow"
    node_id_to_idx: dict[str, int] = {}
    if allow_node_ids:
        for n_i, n_obj in enumerate(items_val):
            if isinstance(n_obj, dict) and n_obj.get("id") is not None:
                node_id_to_idx[str(n_obj["id"])] = n_i

    has_explicit_focus = any(
        isinstance(s, dict) and "focus" in s and s["focus"] is not None
        for s in segs
    )
    shot_bindings: list[dict[str, Any]] = []
    for idx, seg in enumerate(segs):
        if isinstance(seg, str):
            seg_text = seg.strip()
        elif isinstance(seg, dict):
            seg_text = str(seg.get("text") or "").strip()
        else:
            seg_text = ""
        text_preview = seg_text if len(seg_text) <= 40 else f"{seg_text[:40]}…"
        if isinstance(seg, dict) and "focus" in seg and seg["focus"] is not None:
            fval_map = seg["focus"]
            if fval_map == "none":
                sync_mode = "narration-only"
            elif fval_map == "all":
                sync_mode = "overview"
            else:
                sync_mode = "linked"
            shot_bindings.append({
                "segIndex": idx,
                "syncMode": sync_mode,
                "focus": fval_map,
                "textPreview": text_preview,
            })
        else:
            shot_bindings.append({
                "segIndex": idx,
                "syncMode": "implicit",
                "focus": None,
                "textPreview": text_preview,
            })

    sync_entry = {
        "shotId": sid,
        "template": tpl_str,
        "itemCount": item_count,
        "segmentCount": len(segs),
        "bindings": shot_bindings,
    }

    sync_errors = 0
    unref_warnings = 0
    explicit_delta = 0

    if has_explicit_focus:
        explicit_delta = 1
        covered_indices: set[int] = set()
        covered_all = False
        for idx, seg in enumerate(segs):
            if not isinstance(seg, dict) or "focus" not in seg or seg["focus"] is None:
                continue
            seg_scope = f"{sid}#seg{idx:02d}"
            fval = seg["focus"]
            if fval == "all":
                covered_all = True
            elif fval == "none":
                pass
            elif isinstance(fval, list):
                if len(fval) == 0:
                    sync_errors += 1
                    errors.append({
                        "scope": seg_scope,
                        "issue": "invalid_segment_focus",
                        "detail": "focus array must not be empty (use 'none' for intro/non-highlighting beats)",
                    })
                else:
                    seg_err_msgs: list[str] = []
                    for elem in fval:
                        ok, resolved_idx, err_msg = _validate_single_focus_target(
                            elem, item_count, node_id_to_idx, allow_node_ids
                        )
                        if ok and resolved_idx is not None:
                            covered_indices.add(resolved_idx)
                        elif err_msg:
                            seg_err_msgs.append(err_msg)
                    if seg_err_msgs:
                        sync_errors += 1
                        errors.append({
                            "scope": seg_scope,
                            "issue": "invalid_segment_focus",
                            "detail": "; ".join(seg_err_msgs),
                        })
            else:
                ok, resolved_idx, err_msg = _validate_single_focus_target(
                    fval, item_count, node_id_to_idx, allow_node_ids
                )
                if ok and resolved_idx is not None:
                    covered_indices.add(resolved_idx)
                else:
                    sync_errors += 1
                    errors.append({
                        "scope": seg_scope,
                        "issue": "invalid_segment_focus",
                        "detail": err_msg or f"invalid focus value: {fval!r}",
                    })

        if not covered_all:
            for item_idx in range(item_count):
                if item_idx not in covered_indices:
                    unref_warnings += 1
                    item_desc = (
                        f"node '{items_val[item_idx].get('id', item_idx)}'"
                        if allow_node_ids and isinstance(items_val[item_idx], dict)
                        else f"{item_key}[{item_idx}]"
                    )
                    warnings.append({
                        "scope": sid,
                        "issue": "av_sync_unreferenced_item",
                        "detail": f"Template '{tpl_str}' item {item_desc} is never focused by any segment",
                    })
    elif (tpl_str in ALWAYS_EXPLICIT_FOCUS_TEMPLATES and len(segs) >= 2) or len(segs) != item_count:
        sync_errors += 1
        if tpl_str in ALWAYS_EXPLICIT_FOCUS_TEMPLATES and len(segs) == item_count:
            detail = (
                f"Template '{tpl_str}' requires explicit segments[].focus binding for multi-segment "
                f"shots ({len(segs)} segments, {item_count} {item_key}); do not rely on implicit index matching"
            )
        else:
            detail = (
                f"Template '{tpl_str}' has {len(segs)} segments != {item_count} {item_key} "
                f"without explicit segments[].focus binding (causes guaranteed A/V desync)"
            )
        errors.append({
            "scope": sid,
            "issue": "av_sync_missing_explicit_focus",
            "detail": detail,
        })

    return 1, explicit_delta, sync_errors, unref_warnings, sync_entry


# ---------------------------------------------------------------------------
# Stage 2 Gate: storyboard.json
# ---------------------------------------------------------------------------
def cmd_storyboard(
    args: argparse.Namespace,
    *,
    allowed_style_dimensions: dict[str, set[str]] | None = None,
) -> None:
    path = Path(args.input)
    if not path.is_file():
        raise FileNotFoundError(f"Storyboard file not found: {path}")
    board = json.loads(path.read_text("utf-8"))

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    if not isinstance(board, dict):
        errors.append({
            "scope": "root",
            "issue": "invalid_root_type",
            "detail": f"Expected JSON object at root, got {type(board).__name__}",
        })
        board_dict: dict[str, Any] = {}
        shots: list[Any] = []
        chapters: list[Any] = []
    else:
        board_dict = board
        raw_shots = board_dict.get("shots") if "shots" in board_dict else board_dict.get("sections")
        if raw_shots is not None and not isinstance(raw_shots, list):
            errors.append({
                "scope": "root",
                "issue": "invalid_shots_type",
                "detail": f"Expected 'shots' to be a list, got {type(raw_shots).__name__}",
            })
            shots = []
        else:
            shots = raw_shots or []
            if not shots:
                errors.append({"scope": "root", "issue": "empty_shots", "detail": "Storyboard must contain a non-empty 'shots' array"})

        raw_chapters = board_dict.get("chapters")
        if raw_chapters is not None and not isinstance(raw_chapters, list):
            errors.append({
                "scope": "root",
                "issue": "invalid_chapters_type",
                "detail": f"Expected 'chapters' to be a list, got {type(raw_chapters).__name__}",
            })
            chapters = []
        else:
            chapters = raw_chapters or []

    dims = ALLOWED_STYLE_DIMENSIONS if allowed_style_dimensions is None else allowed_style_dimensions
    if board_dict:
        _validate_style_header(board_dict, errors, dims)

    chapter_ids = {str(c.get("id")) for c in chapters if isinstance(c, dict) and c.get("id")}
    dict_keys = load_dict_keys(args.pronunciation_dict, board_dict.get("pronunciationDict"))
    glossary_rules = _parse_glossary_rules(board_dict.get("glossary"))

    seen_shot_ids: set[str] = set()
    seen_shot_titles: dict[str, str] = {}
    duplicate_titles: list[str] = []
    duplicate_titles_set: set[str] = set()
    template_counts: dict[str, int] = {}
    narrative_role_counts: dict[str, int] = {}
    total_segments = 0
    total_units = 0.0
    polyphone_hits = 0
    glossary_warnings = 0

    checked_interactive_shots = 0
    explicit_focus_shots = 0
    sync_errors = 0
    unreferenced_item_warnings = 0
    av_sync_map: list[dict[str, Any]] = []

    pacing = _PacingTracker(warnings)

    for s_idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            errors.append({
                "scope": f"shot[{s_idx}]",
                "issue": "invalid_shot_type",
                "detail": f"Expected shot object, got {type(shot).__name__}",
            })
            continue
        raw_sid = shot.get("id")
        try:
            sid = pc.validate_shot_id(raw_sid)
        except ValueError as exc:
            sid = str(raw_sid or f"shot[{s_idx}]")
            errors.append({"scope": sid, "issue": "invalid_shot_id", "detail": str(exc)})
        if sid in seen_shot_ids:
            errors.append({"scope": sid, "issue": "duplicate_shot_id", "detail": f"Duplicate shot id '{sid}'"})
        seen_shot_ids.add(sid)

        raw_title = str(shot.get("title") or "").strip()
        if not raw_title:
            errors.append({"scope": sid, "issue": "missing_title", "detail": "Shot missing 'title'"})
        elif raw_title in seen_shot_titles:
            warnings.append({
                "scope": sid,
                "issue": "duplicate_shot_title",
                "detail": f"Duplicate shot title '{raw_title}' (already used in '{seen_shot_titles[raw_title]}')",
            })
            if raw_title not in duplicate_titles_set:
                duplicate_titles_set.add(raw_title)
                duplicate_titles.append(raw_title)
        else:
            seen_shot_titles[raw_title] = sid

        cid = str(shot.get("chapterId") or "")
        if chapter_ids and cid not in chapter_ids:
            errors.append({"scope": sid, "issue": "invalid_chapter_id", "detail": f"chapterId '{cid}' not found in chapters"})

        role_val = shot.get("narrativeRole")
        if role_val is not None:
            role_str = str(role_val)
            if role_str not in ALLOWED_NARRATIVE_ROLES:
                errors.append({
                    "scope": sid,
                    "issue": "invalid_narrative_role",
                    "detail": f"narrativeRole '{role_str}' not in {sorted(ALLOWED_NARRATIVE_ROLES)}",
                })
            else:
                narrative_role_counts[role_str] = narrative_role_counts.get(role_str, 0) + 1

        tpl_str = _validate_shot_template(shot, sid, args.require_templates, template_counts, errors)
        pacing.record(sid, tpl_str)

        segs = shot.get("segments") or []
        if not segs or not isinstance(segs, list):
            errors.append({"scope": sid, "issue": "empty_segments", "detail": "Shot must have non-empty 'segments'"})
            continue

        vbeats = shot.get("visualBeats")
        if isinstance(vbeats, list) and len(vbeats) != len(segs):
            warnings.append({"scope": sid, "issue": "visual_beats_count_mismatch", "detail": f"visualBeats({len(vbeats)}) != segments({len(segs)})"})

        s_cnt, s_units, s_poly, s_gloss = _validate_segments(
            sid, segs, args.max_seg_units, dict_keys, glossary_rules, errors, warnings
        )
        total_segments += s_cnt
        total_units += s_units
        polyphone_hits += s_poly
        glossary_warnings += s_gloss

        chk_d, exp_d, sync_err_d, unref_d, sync_entry = _validate_av_sync(
            shot, sid, tpl_str, segs, errors, warnings
        )
        checked_interactive_shots += chk_d
        explicit_focus_shots += exp_d
        sync_errors += sync_err_d
        unreferenced_item_warnings += unref_d
        if sync_entry is not None:
            av_sync_map.append(sync_entry)

    pacing.flush()

    has_opening_hook = bool(shots and isinstance(shots[0], dict) and str(shots[0].get("narrativeRole") or "") == "hook")
    if len(shots) >= 4 and not has_opening_hook:
        first_sid = str(shots[0].get("id") or "shot[0]") if isinstance(shots[0], dict) else "shot[0]"
        warnings.append({
            "scope": first_sid,
            "issue": "missing_opening_hook",
            "detail": "Opening shot should set narrativeRole='hook' to establish a 30s attention hook",
        })

    continuity_reviewed = bool(board_dict.get("continuityReviewed", False))
    if len(chapters) >= 2 and not continuity_reviewed:
        warnings.append({
            "scope": "global",
            "issue": "missing_continuity_review",
            "detail": f"Storyboard spans {len(chapters)} chapters without continuityReviewed=true; run Stage 2B Head Writer Continuity Pass before locking",
        })

    if args.require_templates and shots:
        custom_cnt = template_counts.get("custom", 0)
        custom_ratio = custom_cnt / len(shots)
        if custom_ratio > args.max_custom_ratio:
            warnings.append({
                "scope": "global",
                "issue": "high_custom_shot_ratio",
                "detail": f"custom shots {custom_cnt}/{len(shots)} ({custom_ratio*100:.1f}%) > {args.max_custom_ratio*100:.0f}% recommended cap",
            })

    est_dur_min = round((total_units / 4.5 + total_segments * 0.35 + len(shots) * 0.9) / 60.0, 2)
    passed = len(errors) == 0
    report = {
        "stage": "stage2_storyboard",
        "passed": passed,
        "input": str(path),
        "chapterCount": len(chapters),
        "shotCount": len(shots),
        "segmentCount": total_segments,
        "estimatedDurationMin": est_dur_min,
        "templateDistribution": template_counts,
        "unmappedPolyphoneWarnings": polyphone_hits,
        "continuitySummary": {
            "chapterCount": len(chapters),
            "continuityReviewed": continuity_reviewed,
            "glossaryWarnings": glossary_warnings,
            "duplicateTitles": duplicate_titles,
        },
        "pacingSummary": {
            "hasOpeningHook": has_opening_hook,
            "maxSameTemplateStreak": pacing.max_same_tpl_streak,
            "maxLowVariationStreak": pacing.max_low_var_streak,
            "narrativeRoleDistribution": narrative_role_counts,
            "monotonousStreakWarnings": pacing.monotonous_warnings,
            "cognitiveFatigueWarnings": pacing.fatigue_warnings,
        },
        "avSyncSummary": {
            "checkedInteractiveShots": checked_interactive_shots,
            "explicitFocusShots": explicit_focus_shots,
            "syncErrors": sync_errors,
            "unreferencedItemWarnings": unreferenced_item_warnings,
            "avSyncMap": av_sync_map,
        },
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
    write_report(report, Path(args.output))
    print(
        f"[stage_gate:storyboard] shots={len(shots)} segs={total_segments} est={est_dur_min}min "
        f"errors={len(errors)} warnings={len(warnings)} passed={passed}"
    )
    if not passed:
        sys.exit(1)
