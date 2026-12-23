#!/usr/bin/env python3
"""Tool-agnostic schema and temporal self-consistency validator for manifest v1 JSON; stdlib only.

Validates pure manifest contract invariants without coupling to any external collector or benchmark runner:
  - strict schema_version == 1 (excludes bool) and required structure
  - status/value consistency (verified requires observed+evidence; unknown/declared/not_applicable forbid observed;
    not_applicable requires nonempty note)
  - recursive rejection of literal "unknown" sentinel strings at any nesting depth
  - strict timezone-aware ISO-8601 timestamps and per-evidence time-window anti-backfill enforcement
  - target_constraints vs verified context_length and comparison_verdict cross-consistency
  - strict rule_bundle version + 64-hex sha256 validation

Exit codes: 0 = valid, 1 = contract violation(s), 2 = I/O or JSON parse error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

VALID_STATUSES = ("verified", "declared", "unknown", "not_applicable")
VALID_MODES = ("planned", "observed", "reconstructed")
VALID_CACHE_MODES = ("cold", "warm", "mixed", "unknown")
VALID_VERDICTS = ("suitable_for_target_comparison", "descriptive_only", "insufficient_evidence")
VALID_PURPOSES = ("target", "smoke")
VALID_CONCURRENCY_SCOPES = ("per_role", "per_instance")
VALID_EVIDENCE_KINDS = ("runtime", "frozen_input")
FROZEN_INPUT_ALLOWED_PREFIXES = ("model.", "workload.", "request.")
SHA256_RE = re.compile(r"^(?:sha256:)?[0-9a-fA-F]{64}$")
ISO_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$")


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _is_int(v) -> bool:
    return type(v) is int


def _has_effective_leaf(v) -> bool:
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (int, float, bool)):
        return True
    if isinstance(v, list):
        return any(_has_effective_leaf(x) for x in v)
    if isinstance(v, dict):
        return bool(v) and all(_nonempty_str(k) for k in v) and any(_has_effective_leaf(val) for val in v.values())
    return False


def _parse_aware_iso_dt(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"timestamp must be ISO-8601 string with explicit timezone offset or null, got: {value!r}")
    text = value.strip()
    if not ISO_DT_RE.fullmatch(text):
        raise ValueError(
            f"timestamp must match strict ISO-8601 with explicit timezone offset (YYYY-MM-DDTHH:MM:SS+HH:MM or Z), got: {value!r}"
        )
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"timestamp must include explicit timezone offset (e.g. +08:00 or Z), got naive: {value!r}")
    return dt


def _find_unknown_sentinel(v, path: str) -> str | None:
    if isinstance(v, str):
        if v.strip().lower() == "unknown":
            return path
        return None
    if isinstance(v, list):
        for idx, item in enumerate(v):
            hit = _find_unknown_sentinel(item, f"{path}[{idx}]")
            if hit is not None:
                return hit
        return None
    if isinstance(v, dict):
        for k, item in v.items():
            hit = _find_unknown_sentinel(item, f"{path}.{k}")
            if hit is not None:
                return hit
    return None


def _inspect_observed_ctx(val, path: str) -> tuple[list[int], list[str]]:
    """Extract positive integer context_length values and report any non-integer/non-positive leaf."""
    if _is_int(val):
        if val <= 0:
            return [], [f"{path}: context_length must be positive integer, got {val!r}"]
        return [val], []
    if isinstance(val, dict):
        if not val:
            return [], [f"{path}: context_length mapping must not be empty"]
        ints, errs = [], []
        for k, v in val.items():
            i2, e2 = _inspect_observed_ctx(v, f"{path}.{k}")
            ints.extend(i2)
            errs.extend(e2)
        return ints, errs
    if isinstance(val, list):
        if not val:
            return [], [f"{path}: context_length list must not be empty"]
        ints, errs = [], []
        for idx, v in enumerate(val):
            i2, e2 = _inspect_observed_ctx(v, f"{path}[{idx}]")
            ints.extend(i2)
            errs.extend(e2)
        return ints, errs
    return [], [f"{path}: verified context_length must be a positive integer (or mapping of positive integers), got {val!r}"]


def _inspect_observed_conc(val, path: str) -> tuple[list[int], list[str]]:
    """Validate observed concurrency shape strictly (int, flat list[int], or role->int/flat list/instance->int)."""
    if _is_int(val):
        if val <= 0:
            return [], [f"{path}: concurrency must be positive integer, got {val!r}"]
        return [val], []
    if isinstance(val, list):
        if not val:
            return [], [f"{path}: concurrency list must not be empty"]
        ints, errs = [], []
        for idx, v in enumerate(val):
            if _is_int(v):
                if v <= 0:
                    errs.append(f"{path}[{idx}]: concurrency must be positive integer, got {v!r}")
                else:
                    ints.append(v)
            else:
                errs.append(
                    f"{path}[{idx}]: ambiguous nested/non-integer concurrency value {v!r}; "
                    "use positive int, flat list of ints, or role->instance mapping"
                )
        return ints, errs
    if isinstance(val, dict):
        if not val:
            return [], [f"{path}: concurrency mapping must not be empty"]
        ints, errs = [], []
        for k, v in val.items():
            if not _nonempty_str(k):
                errs.append(f"{path}: concurrency mapping keys must be non-empty strings")
                continue
            sub_path = f"{path}.{k}"
            if _is_int(v):
                if v <= 0:
                    errs.append(f"{sub_path}: concurrency must be positive integer, got {v!r}")
                else:
                    ints.append(v)
            elif isinstance(v, list):
                i2, e2 = _inspect_observed_conc(v, sub_path)
                ints.extend(i2)
                errs.extend(e2)
            elif isinstance(v, dict):
                if not v:
                    errs.append(f"{sub_path}: instance concurrency mapping must not be empty")
                else:
                    for ik, iv in v.items():
                        if not _nonempty_str(ik):
                            errs.append(f"{sub_path}: instance keys must be non-empty strings")
                        elif _is_int(iv) and iv > 0:
                            ints.append(iv)
                        else:
                            errs.append(
                                f"{sub_path}.{ik}: instance concurrency must be positive integer, got {iv!r}"
                            )
            else:
                errs.append(
                    f"{sub_path}: concurrency value must be positive int, flat list of ints, or instance->int mapping, got {v!r}"
                )
        return ints, errs
    return [], [f"{path}: verified concurrency must be positive int, flat list of ints, or role->instance mapping, got {val!r}"]


def _evaluate_concurrency_effective(obs_objs: list, scope: str) -> list[int]:
    """Compute effective concurrency values honoring target_concurrency_scope ('per_role' sums instances per role)."""
    eff: list[int] = []
    for val in obs_objs:
        if _is_int(val):
            eff.append(val)
        elif isinstance(val, list) and all(_is_int(x) for x in val):
            if scope == "per_role":
                eff.append(sum(val))
            else:
                eff.extend(val)
        elif isinstance(val, dict):
            for k, v in val.items():
                if _is_int(v):
                    eff.append(v)
                elif isinstance(v, list) and all(_is_int(x) for x in v) and v:
                    eff.append(sum(v) if scope == "per_role" else min(v))
                elif isinstance(v, dict) and v and all(_is_int(x) for x in v.values()):
                    leaves = list(v.values())
                    eff.append(sum(leaves) if scope == "per_role" else min(leaves))
    return eff


def validate_manifest(data: dict, *, require_question: bool = False) -> dict:
    errors = []
    warnings = []

    if not isinstance(data, dict):
        return {"valid": False, "errors": ["manifest root must be a JSON object"], "warnings": []}

    sv = data.get("schema_version")
    if not _is_int(sv) or sv != 1:
        errors.append(f"schema_version must be integer 1, got: {sv!r}")
    if not _nonempty_str(data.get("run_id")):
        errors.append("run_id must be a non-empty string")

    mode = data.get("mode")
    if mode is not None and mode not in VALID_MODES:
        errors.append(f"mode must be one of {VALID_MODES} (lowercase), got: {mode!r}")

    q = data.get("question")
    if q is not None and not isinstance(q, str):
        errors.append("question must be a string")
    elif not _nonempty_str(q):
        msg = "question is empty; formal experiments should state the target question explicitly"
        if require_question:
            errors.append(msg)
        else:
            warnings.append(msg)

    for opt_id in ("baseline_run_id", "candidate_run_id", "workload_hash"):
        if opt_id in data and data[opt_id] is not None and not _nonempty_str(data[opt_id]):
            errors.append(f"{opt_id} must be a non-empty string or null")

    if "cache_mode" in data and data["cache_mode"] is not None:
        if data["cache_mode"] not in VALID_CACHE_MODES:
            errors.append(f"cache_mode must be one of {VALID_CACHE_MODES}, got: {data['cache_mode']!r}")

    verdict = data.get("comparison_verdict")
    if verdict is not None and verdict not in VALID_VERDICTS:
        errors.append(f"comparison_verdict must be one of {VALID_VERDICTS}, got: {verdict!r}")

    for list_key in ("intended_variables", "intended_changes", "observed_changes",
                     "missing_evidence", "minimum_retest", "limitations"):
        if list_key in data and data[list_key] is not None:
            if not isinstance(data[list_key], list) or not all(_nonempty_str(x) for x in data[list_key]):
                errors.append(f"{list_key} must be a list of non-empty strings")

    if "metric_definition" in data and data["metric_definition"] is not None:
        md = data["metric_definition"]
        if not isinstance(md, dict) or not _has_effective_leaf(md):
            errors.append("metric_definition must be a non-empty object containing at least one effective non-empty value")
        else:
            seen_aliases = []
            for ak in ("primary_metric", "metric", "name"):
                if ak in md:
                    if not _nonempty_str(md[ak]):
                        errors.append(f"metric_definition.{ak} must be a non-empty string, got {md[ak]!r}")
                    else:
                        seen_aliases.append((ak, md[ak].strip().lower()))
            if len({v for _, v in seen_aliases}) > 1:
                errors.append(f"metric_definition has conflicting metric name aliases: {seen_aliases!r}")

    tc_purpose = None
    tc_min_ctx = None
    tc_target_conc = None
    tc_conc_scope = "per_role"
    if "target_constraints" in data and data["target_constraints"] is not None:
        tc = data["target_constraints"]
        if not isinstance(tc, dict):
            errors.append("target_constraints must be an object or null")
        else:
            tc_purpose = tc.get("purpose")
            if tc_purpose is not None and tc_purpose not in VALID_PURPOSES:
                errors.append(f"target_constraints.purpose must be one of {VALID_PURPOSES}, got: {tc_purpose!r}")
            for int_key in ("min_context_length", "target_concurrency"):
                val = tc.get(int_key)
                if val is not None and (not _is_int(val) or val <= 0):
                    errors.append(f"target_constraints.{int_key} must be a positive integer or null")
            raw_scope = tc.get("target_concurrency_scope")
            if raw_scope is not None:
                if raw_scope not in VALID_CONCURRENCY_SCOPES:
                    errors.append(
                        f"target_constraints.target_concurrency_scope must be one of {VALID_CONCURRENCY_SCOPES} or null, got: {raw_scope!r}"
                    )
                else:
                    tc_conc_scope = raw_scope
            tc_min_ctx = tc.get("min_context_length") if _is_int(tc.get("min_context_length")) else None
            tc_target_conc = tc.get("target_concurrency") if _is_int(tc.get("target_concurrency")) else None
            if tc_purpose == "target" and tc_min_ctx is None:
                errors.append("target_constraints.purpose='target' requires a positive integer min_context_length")

    if "rule_bundle" in data and data["rule_bundle"] is not None:
        rb = data["rule_bundle"]
        if not isinstance(rb, dict):
            errors.append("rule_bundle must be an object or null")
        else:
            rv, rs = rb.get("version"), rb.get("sha256")
            if rv is None and rs is None:
                pass  # explicitly unused
            else:
                if not _nonempty_str(rv):
                    errors.append("rule_bundle.version must be a non-empty string when rule_bundle is used")
                if not isinstance(rs, str) or not SHA256_RE.fullmatch(rs.strip()):
                    errors.append("rule_bundle.sha256 must be a 64-char hex digest (optional 'sha256:' prefix)")

    # Parse time_range (require explicit timezone offset on non-null timestamps)
    tr_start = None
    tr_end = None
    tr = data.get("time_range")
    if tr is not None:
        if not isinstance(tr, dict):
            errors.append("time_range must be an object or null")
        else:
            try:
                tr_start = _parse_aware_iso_dt(tr.get("start"))
            except ValueError as exc:
                errors.append(f"time_range.start invalid: {exc}")
            try:
                tr_end = _parse_aware_iso_dt(tr.get("end"))
            except ValueError as exc:
                errors.append(f"time_range.end invalid: {exc}")
            if tr_start and tr_end and tr_end < tr_start:
                errors.append("time_range.end must not precede time_range.start")

    has_window = tr_start is not None or tr_end is not None
    verified_fields_count = 0
    verified_ctx_vals: list[int] = []
    verified_conc_objs: list = []

    fields = data.get("fields")
    if not isinstance(fields, dict) or not fields:
        errors.append("fields must be a non-empty object")
    else:
        for fname, entry in fields.items():
            if not _nonempty_str(fname) or not isinstance(entry, dict):
                errors.append(f"field {fname!r} must map to an object")
                continue
            status = entry.get("status")
            if status not in VALID_STATUSES:
                errors.append(f"field {fname}: invalid status {status!r}")
                continue
            req_val = entry.get("requested")
            obs_val = entry.get("observed")
            hit_req = _find_unknown_sentinel(req_val, f"{fname}.requested")
            if hit_req is not None:
                errors.append(f"field {hit_req}: do not put literal 'unknown' in requested; use null + status='unknown'")
            hit_obs = _find_unknown_sentinel(obs_val, f"{fname}.observed")
            if hit_obs is not None:
                errors.append(f"field {hit_obs}: do not put literal 'unknown' in observed; use null + status='unknown'")

            ev_list = entry.get("evidence")
            if not isinstance(ev_list, list):
                errors.append(f"field {fname}: evidence must be a list")
                ev_list = []

            parsed_evs = []
            for idx, ev in enumerate(ev_list):
                if not isinstance(ev, dict) or not _nonempty_str(ev.get("path")) or not _nonempty_str(ev.get("locator")):
                    errors.append(f"field {fname}.evidence[{idx}]: requires non-empty path and locator")
                    continue
                kind = ev.get("kind", "runtime")
                if kind not in VALID_EVIDENCE_KINDS:
                    errors.append(f"field {fname}.evidence[{idx}]: kind must be one of {VALID_EVIDENCE_KINDS}, got {kind!r}")
                    continue
                ts = None
                if ev.get("timestamp") is not None:
                    try:
                        ts = _parse_aware_iso_dt(ev["timestamp"])
                    except ValueError as exc:
                        errors.append(f"field {fname}.evidence[{idx}]: {exc}")
                        continue
                parsed_evs.append((idx, kind, ts))

            if status == "verified":
                verified_fields_count += 1
                if obs_val is None:
                    errors.append(f"field {fname}: status='verified' requires non-null observed value")
                if not ev_list:
                    errors.append(f"field {fname}: status='verified' requires at least one evidence item")
                allows_frozen = fname.startswith(FROZEN_INPUT_ALLOWED_PREFIXES)
                for idx, kind, ts in parsed_evs:
                    if not allows_frozen and kind == "frozen_input":
                        errors.append(
                            f"field {fname}.evidence[{idx}]: only immutable input fields ({', '.join(FROZEN_INPUT_ALLOWED_PREFIXES)}) "
                            "may use kind='frozen_input'; dynamic/environment fields must use kind='runtime'"
                        )
                if has_window and parsed_evs:
                    valid_in_window = 0
                    valid_runtime_in_window = 0
                    for idx, kind, ts in parsed_evs:
                        if ts is None:
                            continue
                        if tr_end is not None and ts > tr_end:
                            errors.append(
                                f"field {fname}.evidence[{idx}]: timestamp is after time_range.end; "
                                "post-run snapshot must not backfill historical run as verified"
                            )
                            continue
                        if tr_start is not None and kind == "runtime" and ts < tr_start:
                            errors.append(
                                f"field {fname}.evidence[{idx}]: runtime evidence timestamp precedes time_range.start; "
                                "use kind='frozen_input' only for immutable non-runtime inputs (model/workload/request)"
                            )
                            continue
                        if not allows_frozen and kind == "frozen_input":
                            continue
                        valid_in_window += 1
                        if kind == "runtime":
                            valid_runtime_in_window += 1
                    if valid_in_window == 0 or (not allows_frozen and valid_runtime_in_window == 0):
                        errors.append(
                            f"field {fname}: status='verified' under bounded time_range requires at least one "
                            "timestamped runtime evidence item valid for the run window"
                        )
                if fname == "runtime.context_length":
                    c_ints, c_errs = _inspect_observed_ctx(obs_val, f"{fname}.observed")
                    verified_ctx_vals.extend(c_ints)
                    errors.extend(c_errs)
                elif fname in ("runtime.max_running_requests", "runtime.concurrency", "runtime.target_concurrency"):
                    c_ints, c_errs = _inspect_observed_conc(obs_val, f"{fname}.observed")
                    if c_ints and not c_errs:
                        verified_conc_objs.append(obs_val)
                    errors.extend(c_errs)
                elif fname == "runtime.parallelism" and isinstance(obs_val, dict):
                    if "context-length" in obs_val:
                        c_ints, c_errs = _inspect_observed_ctx(obs_val["context-length"], f"{fname}.observed.context-length")
                        verified_ctx_vals.extend(c_ints)
                        errors.extend(c_errs)
                    if "max-running-requests" in obs_val:
                        c_ints, c_errs = _inspect_observed_conc(
                            obs_val["max-running-requests"], f"{fname}.observed.max-running-requests"
                        )
                        if c_ints and not c_errs:
                            verified_conc_objs.append(obs_val["max-running-requests"])
                        errors.extend(c_errs)
            elif status == "declared":
                if obs_val is not None:
                    errors.append(f"field {fname}: status='declared' must not carry non-null observed value (use 'verified')")
                if not ev_list:
                    warnings.append(f"field {fname}: status='declared' has no evidence locator")
            elif status == "unknown":
                if obs_val is not None:
                    errors.append(f"field {fname}: status='unknown' must have observed=null")
            elif status == "not_applicable":
                if obs_val is not None:
                    errors.append(f"field {fname}: status='not_applicable' must have observed=null")
                if not _nonempty_str(entry.get("note")):
                    errors.append(f"field {fname}: status='not_applicable' requires a non-empty note explaining why")

    if verified_fields_count > 0 and not has_window:
        warnings.append("verified fields present without bounded time_range; temporal anti-backfill cannot be checked")

    me = data.get("missing_evidence") if isinstance(data.get("missing_evidence"), list) else []
    lim = data.get("limitations") if isinstance(data.get("limitations"), list) else []
    obs_ch = data.get("observed_changes") if isinstance(data.get("observed_changes"), list) else []

    # Positive preconditions for formal comparison_verdict='suitable_for_target_comparison'
    if tc_purpose == "smoke" and verdict == "suitable_for_target_comparison":
        errors.append("comparison_verdict='suitable_for_target_comparison' is forbidden when target_constraints.purpose='smoke'")

    if verdict == "suitable_for_target_comparison":
        if mode not in ("observed", "reconstructed"):
            errors.append(
                f"comparison_verdict='suitable_for_target_comparison' requires mode in ('observed', 'reconstructed'), got: {mode!r}"
            )
        if verified_fields_count == 0:
            errors.append("comparison_verdict='suitable_for_target_comparison' requires at least one status='verified' field")
        if obs_ch:
            errors.append(
                "comparison_verdict='suitable_for_target_comparison' cannot coexist with non-empty observed_changes "
                "(unintended confounders must downgrade verdict to 'descriptive_only')"
            )
        if data.get("cache_mode") not in ("cold", "warm", "mixed"):
            errors.append(
                "comparison_verdict='suitable_for_target_comparison' requires explicit cache_mode in "
                f"('cold', 'warm', 'mixed'), got: {data.get('cache_mode')!r}"
            )
        if me:
            errors.append("comparison_verdict='suitable_for_target_comparison' cannot coexist with non-empty missing_evidence")
        if tr_start is None or tr_end is None:
            errors.append("comparison_verdict='suitable_for_target_comparison' requires a complete bounded time_range (both start and end)")
        if not isinstance(data.get("metric_definition"), dict) or not _has_effective_leaf(data.get("metric_definition")):
            errors.append("comparison_verdict='suitable_for_target_comparison' requires a non-empty metric_definition")
        b_id = data.get("baseline_run_id")
        c_id = data.get("candidate_run_id")
        if not _nonempty_str(b_id) or not _nonempty_str(c_id):
            errors.append("comparison_verdict='suitable_for_target_comparison' requires both baseline_run_id and candidate_run_id")
        elif b_id.strip() == c_id.strip():
            errors.append("comparison_verdict='suitable_for_target_comparison' requires distinct baseline_run_id and candidate_run_id")
        if (tc_purpose == "target" or tc_min_ctx is not None) and not verified_ctx_vals:
            errors.append(
                "comparison_verdict='suitable_for_target_comparison' under target_constraints requires verified positive-integer runtime context_length"
            )
        if tc_target_conc is not None:
            eff_conc = _evaluate_concurrency_effective(verified_conc_objs, tc_conc_scope)
            if not eff_conc:
                errors.append(
                    f"comparison_verdict='suitable_for_target_comparison' under target_concurrency={tc_target_conc} "
                    "requires verified runtime concurrency (e.g. runtime.max_running_requests or runtime.parallelism.max-running-requests)"
                )
            else:
                below_conc = [v for v in eff_conc if v < tc_target_conc]
                if below_conc:
                    errors.append(
                        f"comparison_verdict='suitable_for_target_comparison' contradicts verified concurrency={below_conc} "
                        f"(scope={tc_conc_scope}) < target_constraints.target_concurrency={tc_target_conc}"
                    )

    if tc_target_conc is not None and verified_conc_objs:
        eff_conc = _evaluate_concurrency_effective(verified_conc_objs, tc_conc_scope)
        below_conc = [v for v in eff_conc if v < tc_target_conc]
        if below_conc and tc_purpose == "target":
            errors.append(
                f"verified concurrency={below_conc} (scope={tc_conc_scope}) does not meet "
                f"target_constraints.target_concurrency={tc_target_conc} (mark purpose='smoke' if degraded)"
            )

    if tc_min_ctx is not None and verified_ctx_vals:
        below = [v for v in verified_ctx_vals if v < tc_min_ctx]
        if below:
            if verdict == "suitable_for_target_comparison":
                errors.append(
                    f"comparison_verdict='suitable_for_target_comparison' contradicts verified context_length={below} "
                    f"< target_constraints.min_context_length={tc_min_ctx}"
                )
            if tc_purpose == "target":
                errors.append(
                    f"verified context_length={below} does not meet target_constraints.min_context_length={tc_min_ctx} "
                    "(mark purpose='smoke' if degraded)"
                )

    if verdict == "insufficient_evidence" and not me:
        errors.append("comparison_verdict='insufficient_evidence' requires non-empty missing_evidence explaining what is missing")
    elif verdict == "descriptive_only" and not (me or lim or obs_ch):
        errors.append(
            "comparison_verdict='descriptive_only' requires non-empty limitations, observed_changes, or missing_evidence"
        )

    return {"valid": not errors, "errors": errors, "warnings": warnings}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("manifest", type=Path, help="Path to manifest v1 JSON file")
    ap.add_argument("--require-question", action="store_true",
                    help="Treat empty or missing question as a validation error")
    args = ap.parse_args(argv)

    try:
        raw = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print(f"manifest error: {exc}", file=sys.stderr)
        return 2

    res = validate_manifest(raw, require_question=args.require_question)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
