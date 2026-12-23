#!/usr/bin/env python3
"""Evaluate prepared evidence, never execute service operations."""
import argparse
from collections import Counter
from datetime import datetime
import json
import re
import sys
from pathlib import Path


VALID_SCOPES = ("offline", "live", "historical")
VALID_COMPARISON_TYPES = ("single_run", "cross_run")
VALID_COMPARABILITIES = (
    "suitable_for_target_comparison",
    "descriptive_only",
    "insufficient_evidence",
    "not_applicable",
)
CROSS_RUN_COMPARABILITIES = (
    "suitable_for_target_comparison",
    "descriptive_only",
    "insufficient_evidence",
)
BLOCKING_COMPARABILITIES = ("descriptive_only", "insufficient_evidence")
PLACEHOLDER_EVIDENCE = {"unknown", "tbd", "n/a", "na", "none", "todo", "?", "-"}


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def is_placeholder_evidence(value):
    return nonempty(value) and value.strip().lower() in PLACEHOLDER_EVIDENCE


def _validate_opt_str_list(case, key):
    if key not in case or case[key] is None:
        return None
    val = case[key]
    if not isinstance(val, list) or any(not nonempty(x) for x in val):
        raise ValueError(f"{key} must be a list of nonempty strings")
    return list(val)


def _has_effective_leaf(v):
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (int, float, bool)):
        return True
    if isinstance(v, list):
        return any(_has_effective_leaf(x) for x in v)
    if isinstance(v, dict):
        return bool(v) and all(nonempty(k) for k in v) and any(_has_effective_leaf(val) for val in v.values())
    return False


def _validate_metric_definition(md):
    if isinstance(md, dict):
        if not md:
            raise ValueError("metric_definition object must be non-empty")
        if any(not nonempty(k) for k in md.keys()):
            raise ValueError("metric_definition keys must be nonempty strings")
        if not _has_effective_leaf(md):
            raise ValueError("metric_definition object must contain at least one effective non-empty leaf value")
        seen_aliases = []
        for ak in ("primary_metric", "metric", "name"):
            if ak in md:
                if not nonempty(md[ak]):
                    raise ValueError(f"metric_definition.{ak} must be a non-empty string, got {md[ak]!r}")
                seen_aliases.append((ak, md[ak].strip().lower()))
        if len({v for _, v in seen_aliases}) > 1:
            raise ValueError(f"metric_definition has conflicting metric name aliases: {seen_aliases!r}")
        return dict(md)
    if nonempty(md):
        return md
    raise ValueError("metric_definition must be non-empty object, nonempty string, or null")


def evaluate(case):
    raw_id = case.get("case_id") if isinstance(case, dict) else None
    cid = raw_id if nonempty(raw_id) else "<invalid-case-id>"
    extra = {}

    def result(status, reasons):
        out = dict(case_id=cid, status=status, reasons=reasons)
        out.update(extra)
        return out

    try:
        if not isinstance(case, dict) or not nonempty(case.get("case_id")):
            raise ValueError("case must be a JSON object with non-empty string 'case_id'")
        scope = case.get("scope")
        if scope not in VALID_SCOPES:
            raise ValueError(f"case={cid}: scope must be one of {VALID_SCOPES}, got {scope!r}")
        comp_type = case.get("comparison_type")
        if comp_type is not None:
            if comp_type not in VALID_COMPARISON_TYPES:
                raise ValueError(f"case={cid}: comparison_type must be one of {VALID_COMPARISON_TYPES} or null, got {comp_type!r}")
            extra["comparison_type"] = comp_type
        for skey in ("question", "baseline_run_id", "candidate_run_id"):
            if skey in case and case[skey] is not None:
                if not nonempty(case[skey]):
                    raise ValueError(f"case={cid}: {skey} must be nonempty string or null, got {case[skey]!r}")
                extra[skey] = case[skey]
        comp = case.get("comparability")
        if comp is not None:
            if comp not in VALID_COMPARABILITIES:
                raise ValueError(f"case={cid}: comparability must be one of {VALID_COMPARABILITIES} or null, got {comp!r}")
            extra["comparability"] = comp
        if "metric_definition" in case and case["metric_definition"] is not None:
            extra["metric_definition"] = _validate_metric_definition(case["metric_definition"])
        missing_ev = None
        for lkey in ("missing_evidence", "minimum_retest", "recommendations"):
            parsed_list = _validate_opt_str_list(case, lkey)
            if parsed_list is not None:
                extra[lkey] = parsed_list
                if lkey == "missing_evidence":
                    missing_ev = parsed_list

        baseline_id = extra.get("baseline_run_id")
        candidate_id = extra.get("candidate_run_id")
        if comp_type == "single_run" and (baseline_id is not None or comp in CROSS_RUN_COMPARABILITIES):
            raise ValueError(
                f"case={cid}: comparison_type='single_run' conflicts with baseline_run_id={baseline_id!r} or comparability={comp!r}"
            )
        is_cross_run = (
            comp_type == "cross_run"
            or baseline_id is not None
            or comp in CROSS_RUN_COMPARABILITIES
        )

        t = case.get("trigger")
        if not isinstance(t, dict):
            raise ValueError(f"case={cid}: trigger object required")
        if type(t.get("required")) is not int or t["required"] < 1:
            raise ValueError(f"case={cid}: trigger.required must be int >= 1, got {t.get('required')!r}")
        if type(t.get("observed")) is not int or t["observed"] < 0 or not nonempty(t.get("evidence")):
            raise ValueError(f"case={cid}: trigger.observed (int >= 0) and non-empty trigger.evidence required")
        if is_placeholder_evidence(t.get("evidence")):
            raise ValueError(f"case={cid}: trigger.evidence cannot be placeholder {t.get('evidence')!r}; provide real locator")
        signals, assertions = case.get("signals"), case.get("assertions")
        if not isinstance(signals, list) or not signals or not isinstance(assertions, list) or not assertions:
            raise ValueError(f"case={cid}: nonempty signals and assertions lists required")
        by_name = {}
        for sidx, signal in enumerate(signals):
            if not isinstance(signal, dict) or not nonempty(signal.get("name")):
                raise ValueError(f"case={cid}: signals[{sidx}] requires non-empty string 'name'")
            sname = signal["name"]
            if sname in by_name:
                raise ValueError(f"case={cid}: duplicate signal {sname!r}")
            if any(type(signal.get(k)) is not bool for k in ("available", "valid")):
                raise ValueError(
                    f"case={cid} signal={sname!r}: available and valid must be bool, got "
                    f"available={signal.get('available')!r} valid={signal.get('valid')!r}"
                )
            if not nonempty(signal.get("evidence")):
                raise ValueError(f"case={cid} signal={sname!r}: non-empty evidence required")
            if is_placeholder_evidence(signal.get("evidence")):
                raise ValueError(f"case={cid} signal={sname!r}: evidence cannot be placeholder {signal.get('evidence')!r}")
            by_name[sname] = signal
        seen = set()
        for aidx, assertion in enumerate(assertions):
            if not isinstance(assertion, dict) or not nonempty(assertion.get("name")):
                raise ValueError(f"case={cid}: assertions[{aidx}] requires non-empty string 'name'")
            aname = assertion["name"]
            if aname in seen:
                raise ValueError(f"case={cid}: duplicate assertion {aname!r}")
            seen.add(aname)
            if "passed" not in assertion or (assertion["passed"] is not None and type(assertion["passed"]) is not bool):
                raise ValueError(f"case={cid} assertion={aname!r}: passed must be bool or null, got {assertion.get('passed')!r}")
            if not nonempty(assertion.get("evidence")):
                raise ValueError(f"case={cid} assertion={aname!r}: non-empty evidence required")
            if is_placeholder_evidence(assertion.get("evidence")):
                raise ValueError(f"case={cid} assertion={aname!r}: evidence cannot be placeholder {assertion.get('evidence')!r}")
            deps = assertion.get("requires")
            if not isinstance(deps, list) or not deps:
                raise ValueError(f"case={cid} assertion={aname!r}: requires must be non-empty list of signal names")
            unknown_deps = [d for d in deps if not nonempty(d) or d not in by_name]
            if unknown_deps:
                raise ValueError(
                    f"case={cid} assertion={aname!r}: requires unknown signal(s) {unknown_deps!r} (known: {sorted(by_name)})"
                )
        if "execution_error" not in case:
            raise ValueError(f"case={cid}: execution_error field required (nonempty string or null)")
        error = case["execution_error"]
        if error is not None and not nonempty(error):
            raise ValueError(f"case={cid}: execution_error must be nonempty string or null, got {error!r}")
        reasons = []
        triggered = t["observed"] >= t["required"]
        if not triggered:
            reasons.append("insufficient effective triggers")
        if error:
            reasons.append("execution error: "+error)
        invalid = [name for name, s in by_name.items() if not s["available"] or not s["valid"]]
        reasons.extend("unavailable or invalid signal: "+n for n in invalid)
        if missing_ev:
            reasons.append("missing required evidence: " + "; ".join(missing_ev))
        if is_cross_run:
            if not baseline_id or not candidate_id:
                reasons.append("cross-run comparison requires both baseline_run_id and candidate_run_id")
            elif baseline_id.strip() == candidate_id.strip():
                reasons.append("cross-run comparison requires distinct baseline_run_id and candidate_run_id")
            if comp in BLOCKING_COMPARABILITIES:
                reasons.append("comparability blocks PASS: " + comp)
            elif comp != "suitable_for_target_comparison":
                reasons.append("cross-run comparison requires comparability='suitable_for_target_comparison'")
            if "metric_definition" not in extra:
                reasons.append("cross-run comparison requires non-empty metric_definition")
        proven_failures = [a["name"] for a in assertions if a["passed"] is False and
                           all(d not in invalid for d in a["requires"])]
        if triggered and proven_failures:
            return result("FAIL", ["failed assertion: "+n for n in proven_failures]+reasons)
        reasons.extend("unresolved assertion: "+a["name"] for a in assertions
                       if a["passed"] is None or a["passed"] is False)
        if reasons:
            return result("INCONCLUSIVE", reasons)
        return result("PASS", ["triggered; required evidence valid; assertions passed"])
    except (ValueError, TypeError, KeyError) as exc:
        extra.clear()
        invalid = result("INCONCLUSIVE", ["invalid input: "+str(exc)])
        invalid["input_error"] = True
        return invalid


def suite(cases):
    if not isinstance(cases, list) or not cases:
        return dict(status="INCONCLUSIVE", cases=[], reasons=["empty or invalid suite"]), 2
    verdicts = [evaluate(c) for c in cases]
    invalid_count = sum(bool(v.get("input_error")) for v in verdicts)
    # Count duplicates over all raw valid case_ids (do not filter out a literal "<invalid-case-id>").
    raw_valid_ids = [
        c["case_id"] for c in cases
        if isinstance(c, dict) and nonempty(c.get("case_id"))
    ]
    id_counts = Counter(raw_valid_ids)
    dup_ids = sorted(cid for cid, cnt in id_counts.items() if cnt > 1)
    structural_reasons = []
    if invalid_count:
        structural_reasons.append("malformed cases; valid case failures remain in cases")
    if dup_ids:
        structural_reasons.append("duplicate case_id")
    if structural_reasons:
        out = dict(
            status="INCONCLUSIVE",
            cases=verdicts,
            invalid_case_count=invalid_count,
            reasons=structural_reasons,
        )
        if dup_ids:
            out["duplicate_case_ids"] = dup_ids
        return out, 2
    status = "FAIL" if any(v["status"] == "FAIL" for v in verdicts) else (
        "INCONCLUSIVE" if any(v["status"] == "INCONCLUSIVE" for v in verdicts) else "PASS")
    return dict(status=status, cases=verdicts, invalid_case_count=0), {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[status]


ISO_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
SHA256_RE = re.compile(r"^(?:sha256:)?[0-9a-fA-F]{64}$")
FROZEN_INPUT_ALLOWED_PREFIXES = ("model.", "workload.", "request.")
MANIFEST_VALID_MODES = ("planned", "observed", "reconstructed")
MANIFEST_VALID_CACHE_MODES = ("cold", "warm", "mixed", "unknown")
MANIFEST_VALID_VERDICTS = ("suitable_for_target_comparison", "descriptive_only", "insufficient_evidence")
MANIFEST_VALID_PURPOSES = ("target", "smoke")
MANIFEST_VALID_CONCURRENCY_SCOPES = ("per_role", "per_instance")
MANIFEST_VALID_STATUSES = ("verified", "declared", "unknown", "not_applicable")
MANIFEST_VALID_EVIDENCE_KINDS = ("runtime", "frozen_input")


def _is_int(v):
    return type(v) is int


def _parse_iso_aware(value):
    if not nonempty(value):
        return None
    s = value.strip()
    if not ISO_TS_RE.match(s):
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None and dt.utcoffset() is not None else None


def _find_unknown_sentinel(v, path):
    if isinstance(v, str):
        return path if v.strip().lower() == "unknown" else None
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


def _extract_manifest_ctx_ints(val, path):
    if _is_int(val):
        return ([val], []) if val > 0 else ([], [f"{path}: context_length must be positive integer"])
    if isinstance(val, dict) and val:
        ints, errs = [], []
        for k, v in val.items():
            i2, e2 = _extract_manifest_ctx_ints(v, f"{path}.{k}")
            ints.extend(i2)
            errs.extend(e2)
        return ints, errs
    if isinstance(val, list) and val:
        ints, errs = [], []
        for idx, v in enumerate(val):
            i2, e2 = _extract_manifest_ctx_ints(v, f"{path}[{idx}]")
            ints.extend(i2)
            errs.extend(e2)
        return ints, errs
    return [], [f"{path}: invalid verified context_length {val!r}"]


def _extract_manifest_conc_objs(val, path):
    if _is_int(val):
        return ([val], []) if val > 0 else ([], [f"{path}: concurrency must be positive integer"])
    if isinstance(val, list) and val:
        if all(_is_int(x) and x > 0 for x in val):
            return [val], []
        return [], [f"{path}: concurrency list must be flat positive integers"]
    if isinstance(val, dict) and val:
        errs = []
        for k, v in val.items():
            if not nonempty(k):
                errs.append(f"{path}: empty concurrency key")
            elif _is_int(v):
                if v <= 0:
                    errs.append(f"{path}.{k}: concurrency must be positive integer")
            elif isinstance(v, list):
                if not v or not all(_is_int(x) and x > 0 for x in v):
                    errs.append(f"{path}.{k}: concurrency list must be flat positive integers")
            elif isinstance(v, dict):
                if not v or not all(nonempty(ik) and _is_int(iv) and iv > 0 for ik, iv in v.items()):
                    errs.append(f"{path}.{k}: instance concurrency must map nonempty keys to positive ints")
            else:
                errs.append(f"{path}.{k}: invalid concurrency value {v!r}")
        return ([val], []) if not errs else ([], errs)
    return [], [f"{path}: invalid verified concurrency {val!r}"]


def _eval_manifest_conc_eff(objs, scope):
    eff = []
    for val in objs:
        if _is_int(val):
            eff.append(val)
        elif isinstance(val, list):
            eff.append(sum(val) if scope == "per_role" else min(val))
        elif isinstance(val, dict):
            for v in val.values():
                if _is_int(v):
                    eff.append(v)
                elif isinstance(v, list):
                    eff.append(sum(v) if scope == "per_role" else min(v))
                elif isinstance(v, dict):
                    leaves = list(v.values())
                    eff.append(sum(leaves) if scope == "per_role" else min(leaves))
    return eff


def validate_manifest_contract(m, mp="<manifest>", *, require_suitable=True):
    """Full pure-stdlib manifest v1 contract validator with strict parity to validate_manifest.py."""
    errs = []
    if not isinstance(m, dict):
        return [f"manifest {mp}: root must be a JSON object"]

    sv = m.get("schema_version")
    if not _is_int(sv) or sv != 1:
        errs.append(f"manifest {mp}: schema_version must be integer 1, got {sv!r}")
    if not nonempty(m.get("run_id")):
        errs.append(f"manifest {mp}: run_id must be a non-empty string")

    mode = m.get("mode")
    if mode is not None and mode not in MANIFEST_VALID_MODES:
        errs.append(f"manifest {mp}: mode must be one of {MANIFEST_VALID_MODES}, got {mode!r}")
    if mode == "planned":
        errs.append(f"manifest {mp}: mode='planned' (unverified plan) cannot substantiate PASS")

    q = m.get("question")
    if q is not None and not isinstance(q, str):
        errs.append(f"manifest {mp}: question must be a string")

    for opt_id in ("baseline_run_id", "candidate_run_id", "workload_hash"):
        if opt_id in m and m[opt_id] is not None and not nonempty(m[opt_id]):
            errs.append(f"manifest {mp}: {opt_id} must be a non-empty string or null")

    if "cache_mode" in m and m["cache_mode"] is not None:
        if m["cache_mode"] not in MANIFEST_VALID_CACHE_MODES:
            errs.append(f"manifest {mp}: cache_mode must be one of {MANIFEST_VALID_CACHE_MODES}, got {m['cache_mode']!r}")

    m_verdict = m.get("comparison_verdict")
    if m_verdict is not None and m_verdict not in MANIFEST_VALID_VERDICTS:
        errs.append(f"manifest {mp}: comparison_verdict must be one of {MANIFEST_VALID_VERDICTS}, got {m_verdict!r}")

    for list_key in ("intended_variables", "intended_changes", "observed_changes",
                     "missing_evidence", "minimum_retest", "limitations"):
        if list_key in m and m[list_key] is not None:
            if not isinstance(m[list_key], list) or any(not nonempty(x) for x in m[list_key]):
                errs.append(f"manifest {mp}: {list_key} must be a list of non-empty strings")

    if "metric_definition" in m and m["metric_definition"] is not None:
        md = m["metric_definition"]
        if not isinstance(md, dict) or not _has_effective_leaf(md):
            errs.append(f"manifest {mp}: metric_definition must be a non-empty object with effective leaf values")
        else:
            seen_aliases = []
            for ak in METRIC_NAME_KEYS:
                if ak in md:
                    if not nonempty(md[ak]):
                        errs.append(f"manifest {mp}: metric_definition.{ak} must be a non-empty string, got {md[ak]!r}")
                    else:
                        seen_aliases.append((ak, md[ak].strip().lower()))
            if len({v for _, v in seen_aliases}) > 1:
                errs.append(f"manifest {mp}: metric_definition has conflicting metric name aliases: {seen_aliases!r}")

    tc_purpose = None
    tc_min_ctx = None
    tc_conc = None
    tc_scope = "per_role"
    if "target_constraints" in m and m["target_constraints"] is not None:
        tc = m["target_constraints"]
        if not isinstance(tc, dict):
            errs.append(f"manifest {mp}: target_constraints must be an object or null")
        else:
            tc_purpose = tc.get("purpose")
            if tc_purpose is not None and tc_purpose not in MANIFEST_VALID_PURPOSES:
                errs.append(f"manifest {mp}: target_constraints.purpose must be one of {MANIFEST_VALID_PURPOSES}, got {tc_purpose!r}")
            if tc_purpose == "smoke":
                errs.append(f"manifest {mp}: target_constraints.purpose='smoke' blocks PASS")
            for int_key in ("min_context_length", "target_concurrency"):
                val = tc.get(int_key)
                if val is not None and (not _is_int(val) or val <= 0):
                    errs.append(f"manifest {mp}: target_constraints.{int_key} must be a positive integer or null, got {val!r}")
            raw_scope = tc.get("target_concurrency_scope")
            if raw_scope is not None:
                if raw_scope not in MANIFEST_VALID_CONCURRENCY_SCOPES:
                    errs.append(
                        f"manifest {mp}: target_constraints.target_concurrency_scope must be one of "
                        f"{MANIFEST_VALID_CONCURRENCY_SCOPES} or null, got {raw_scope!r}"
                    )
                else:
                    tc_scope = raw_scope
            tc_min_ctx = tc.get("min_context_length") if (_is_int(tc.get("min_context_length")) and tc.get("min_context_length") > 0) else None
            tc_conc = tc.get("target_concurrency") if (_is_int(tc.get("target_concurrency")) and tc.get("target_concurrency") > 0) else None
            if tc_purpose == "target" and tc_min_ctx is None:
                errs.append(f"manifest {mp}: target_constraints.purpose='target' requires positive integer min_context_length")

    if "rule_bundle" in m and m["rule_bundle"] is not None:
        rb = m["rule_bundle"]
        if not isinstance(rb, dict):
            errs.append(f"manifest {mp}: rule_bundle must be an object or null")
        else:
            rv, rs = rb.get("version"), rb.get("sha256")
            if rv is not None or rs is not None:
                if not nonempty(rv):
                    errs.append(f"manifest {mp}: rule_bundle.version must be a non-empty string")
                if not isinstance(rs, str) or not SHA256_RE.fullmatch(rs.strip()):
                    errs.append(f"manifest {mp}: rule_bundle.sha256 must be a 64-char hex digest")

    tr = m.get("time_range")
    tr_start = tr_end = None
    if tr is not None:
        if not isinstance(tr, dict):
            errs.append(f"manifest {mp}: time_range must be an object or null")
        else:
            if tr.get("start") is not None:
                tr_start = _parse_iso_aware(tr.get("start"))
                if tr_start is None:
                    errs.append(f"manifest {mp}: invalid time_range.start")
            if tr.get("end") is not None:
                tr_end = _parse_iso_aware(tr.get("end"))
                if tr_end is None:
                    errs.append(f"manifest {mp}: invalid time_range.end")
            if tr_start and tr_end and tr_end < tr_start:
                errs.append(f"manifest {mp}: time_range.end precedes time_range.start")
    has_window = tr_start is not None or tr_end is not None

    verified_count = 0
    verified_ctx = []
    verified_conc_objs = []
    fields = m.get("fields")
    if not isinstance(fields, dict) or not fields:
        errs.append(f"manifest {mp}: fields must be a non-empty object")
    else:
        for fname, entry in fields.items():
            if not nonempty(fname) or not isinstance(entry, dict):
                errs.append(f"manifest {mp}: field {fname!r} must map to an object")
                continue
            status = entry.get("status")
            if status not in MANIFEST_VALID_STATUSES:
                errs.append(f"manifest {mp}: field {fname} has invalid status {status!r}")
                continue
            req_val = entry.get("requested")
            obs_val = entry.get("observed")
            hit_req = _find_unknown_sentinel(req_val, f"{fname}.requested")
            if hit_req is not None:
                errs.append(f"manifest {mp}: field {hit_req} uses literal 'unknown' instead of null")
            hit_obs = _find_unknown_sentinel(obs_val, f"{fname}.observed")
            if hit_obs is not None:
                errs.append(f"manifest {mp}: field {hit_obs} uses literal 'unknown' instead of null")
            evs = entry.get("evidence")
            if not isinstance(evs, list):
                errs.append(f"manifest {mp}: field {fname}.evidence must be a list")
                evs = []
            parsed_evs = []
            for idx, ev in enumerate(evs):
                if not isinstance(ev, dict) or not nonempty(ev.get("path")) or not nonempty(ev.get("locator")):
                    errs.append(f"manifest {mp}: {fname}.evidence[{idx}] requires non-empty path and locator")
                    continue
                kind = ev.get("kind", "runtime")
                if kind not in MANIFEST_VALID_EVIDENCE_KINDS:
                    errs.append(f"manifest {mp}: {fname}.evidence[{idx}].kind must be one of {MANIFEST_VALID_EVIDENCE_KINDS}, got {kind!r}")
                    continue
                ts = None
                if ev.get("timestamp") is not None:
                    ts = _parse_iso_aware(ev.get("timestamp"))
                    if ts is None:
                        errs.append(f"manifest {mp}: {fname}.evidence[{idx}].timestamp invalid ISO-8601")
                        continue
                parsed_evs.append((idx, kind, ts))

            if status == "verified":
                verified_count += 1
                if obs_val is None:
                    errs.append(f"manifest {mp}: field {fname} status='verified' requires non-null observed")
                if not evs:
                    errs.append(f"manifest {mp}: field {fname} status='verified' requires non-empty evidence")
                allows_frozen = fname.startswith(FROZEN_INPUT_ALLOWED_PREFIXES)
                for idx, kind, ts in parsed_evs:
                    if not allows_frozen and kind == "frozen_input":
                        errs.append(f"manifest {mp}: {fname}.evidence[{idx}] forbids kind='frozen_input'")
                if has_window and parsed_evs:
                    valid_in_win = 0
                    valid_runtime_in_win = 0
                    for idx, kind, ts in parsed_evs:
                        if ts is None:
                            continue
                        if tr_end is not None and ts > tr_end:
                            errs.append(f"manifest {mp}: {fname}.evidence[{idx}] post-run backfill timestamp")
                            continue
                        if tr_start is not None and kind == "runtime" and ts < tr_start:
                            errs.append(f"manifest {mp}: {fname}.evidence[{idx}] pre-run runtime timestamp")
                            continue
                        if not allows_frozen and kind == "frozen_input":
                            continue
                        valid_in_win += 1
                        if kind == "runtime":
                            valid_runtime_in_win += 1
                    if valid_in_win == 0 or (not allows_frozen and valid_runtime_in_win == 0):
                        errs.append(f"manifest {mp}: {fname} has no valid in-window runtime evidence")
                if fname == "runtime.context_length":
                    ci, ce = _extract_manifest_ctx_ints(obs_val, f"manifest {mp}:{fname}")
                    verified_ctx.extend(ci)
                    errs.extend(ce)
                elif fname in ("runtime.max_running_requests", "runtime.concurrency", "runtime.target_concurrency"):
                    co, ce = _extract_manifest_conc_objs(obs_val, f"manifest {mp}:{fname}")
                    verified_conc_objs.extend(co)
                    errs.extend(ce)
                elif fname == "runtime.parallelism" and isinstance(obs_val, dict):
                    if "context-length" in obs_val:
                        ci, ce = _extract_manifest_ctx_ints(obs_val["context-length"], f"manifest {mp}:{fname}.context-length")
                        verified_ctx.extend(ci)
                        errs.extend(ce)
                    if "max-running-requests" in obs_val:
                        co, ce = _extract_manifest_conc_objs(obs_val["max-running-requests"], f"manifest {mp}:{fname}.max-running-requests")
                        verified_conc_objs.extend(co)
                        errs.extend(ce)
            elif status in ("declared", "unknown"):
                if obs_val is not None:
                    errs.append(f"manifest {mp}: field {fname} status={status!r} must have observed=null")
            elif status == "not_applicable":
                if obs_val is not None:
                    errs.append(f"manifest {mp}: field {fname} status='not_applicable' must have observed=null")
                if not nonempty(entry.get("note")):
                    errs.append(f"manifest {mp}: field {fname} status='not_applicable' requires non-empty note")

    me = m.get("missing_evidence") if isinstance(m.get("missing_evidence"), list) else []
    lim = m.get("limitations") if isinstance(m.get("limitations"), list) else []
    obs_ch = m.get("observed_changes") if isinstance(m.get("observed_changes"), list) else []
    if me:
        errs.append(f"manifest {mp}: non-empty missing_evidence ({len(me)} item(s))")

    if tc_min_ctx is not None and verified_ctx:
        below_ctx = [v for v in verified_ctx if v < tc_min_ctx]
        if below_ctx:
            errs.append(f"manifest {mp}: verified context_length={below_ctx} < target_constraints.min_context_length={tc_min_ctx}")
    if tc_conc is not None and verified_conc_objs:
        eff_c = _eval_manifest_conc_eff(verified_conc_objs, tc_scope)
        below_c = [v for v in eff_c if v < tc_conc]
        if below_c:
            errs.append(f"manifest {mp}: verified concurrency={below_c} (scope={tc_scope}) < target_concurrency={tc_conc}")

    effective_suitable = require_suitable or (m_verdict == "suitable_for_target_comparison")
    if effective_suitable:
        if require_suitable and m_verdict != "suitable_for_target_comparison":
            errs.append(
                f"manifest {mp}: requires comparison_verdict='suitable_for_target_comparison', got {m_verdict!r}"
            )
        if mode not in ("observed", "reconstructed"):
            errs.append(f"manifest {mp}: suitable_for_target_comparison requires mode in ('observed', 'reconstructed'), got {mode!r}")
        if verified_count == 0:
            errs.append(f"manifest {mp}: suitable_for_target_comparison requires >=1 verified field")
        if obs_ch:
            errs.append(f"manifest {mp}: non-empty observed_changes contradicts suitable_for_target_comparison")
        if m.get("cache_mode") not in ("cold", "warm", "mixed"):
            errs.append(f"manifest {mp}: suitable_for_target_comparison requires cache_mode in ('cold', 'warm', 'mixed'), got {m.get('cache_mode')!r}")
        if tr_start is None or tr_end is None:
            errs.append(f"manifest {mp}: suitable_for_target_comparison requires complete bounded time_range")
        if not isinstance(m.get("metric_definition"), dict) or not _has_effective_leaf(m.get("metric_definition")):
            errs.append(f"manifest {mp}: suitable_for_target_comparison requires non-empty metric_definition")
        mb, mc = m.get("baseline_run_id"), m.get("candidate_run_id")
        if not nonempty(mb) or not nonempty(mc) or mb.strip() == mc.strip():
            errs.append(f"manifest {mp}: suitable_for_target_comparison requires distinct baseline_run_id and candidate_run_id")
        if (tc_purpose == "target" or tc_min_ctx is not None) and not verified_ctx:
            errs.append(f"manifest {mp}: target_constraints requires verified positive-integer runtime context_length")
        if tc_conc is not None and not verified_conc_objs:
            errs.append(f"manifest {mp}: target_concurrency={tc_conc} requires verified runtime concurrency")
    if m_verdict == "insufficient_evidence" and not me:
        errs.append(f"manifest {mp}: comparison_verdict='insufficient_evidence' requires non-empty missing_evidence")
    elif m_verdict == "descriptive_only" and not (me or lim or obs_ch):
        errs.append(f"manifest {mp}: comparison_verdict='descriptive_only' requires limitations, observed_changes, or missing_evidence")
    return errs


def _norm_metric_val(v):
    return v.strip().lower() if isinstance(v, str) else v


METRIC_NAME_KEYS = ("primary_metric", "metric", "name")


def _extract_canonical_metric_name(md, label):
    """Extract canonical metric name across primary_metric/metric/name and detect non-string or conflicting aliases."""
    vals = []
    errs = []
    for k in METRIC_NAME_KEYS:
        if k in md:
            raw = md[k]
            if not nonempty(raw):
                errs.append(f"{label}.{k} must be a non-empty string, got {raw!r}")
                continue
            vals.append((k, raw, raw.strip().lower()))
    if errs:
        return None, errs
    if not vals:
        return None, []
    distinct = {n for _, _, n in vals}
    if len(distinct) > 1:
        desc = ", ".join(f"{k}={raw!r}" for k, raw, _ in vals)
        return None, [f"{label}: conflicting metric name aliases ({desc})"]
    return vals[0][1], []


def _metric_definition_conflicts(case_md, manifest_md, case_id, mp):
    if case_md is None or manifest_md is None:
        return []
    conflicts = []
    if isinstance(case_md, dict) and isinstance(manifest_md, dict):
        c_metric, c_errs = _extract_canonical_metric_name(case_md, f"case={case_id} metric_definition")
        m_metric, m_errs = _extract_canonical_metric_name(manifest_md, f"manifest {mp} metric_definition")
        conflicts.extend(c_errs)
        conflicts.extend(m_errs)
        if c_metric is not None and m_metric is not None and _norm_metric_val(c_metric) != _norm_metric_val(m_metric):
            conflicts.append(
                f"case={case_id}: metric_definition metric={c_metric!r} conflicts with manifest {mp} metric={m_metric!r}"
            )
        shared_keys = (set(case_md.keys()) & set(manifest_md.keys())) - set(METRIC_NAME_KEYS)
        for k in sorted(shared_keys):
            if _norm_metric_val(case_md[k]) != _norm_metric_val(manifest_md[k]):
                conflicts.append(
                    f"case={case_id}: metric_definition.{k}={case_md[k]!r} conflicts with manifest {mp} {k}={manifest_md[k]!r}"
                )
    elif isinstance(case_md, str) and isinstance(manifest_md, str):
        if _norm_metric_val(case_md) != _norm_metric_val(manifest_md):
            conflicts.append(
                f"case={case_id}: metric_definition={case_md!r} conflicts with manifest {mp} metric_definition={manifest_md!r}"
            )
    elif isinstance(case_md, str) and isinstance(manifest_md, dict):
        m_metric, m_errs = _extract_canonical_metric_name(manifest_md, f"manifest {mp} metric_definition")
        conflicts.extend(m_errs)
        if m_metric is None:
            if not m_errs:
                conflicts.append(
                    f"case={case_id}: string metric_definition={case_md!r} cannot be verified against manifest {mp} "
                    "metric_definition without primary_metric/metric/name"
                )
        elif _norm_metric_val(case_md) != _norm_metric_val(m_metric):
            conflicts.append(
                f"case={case_id}: metric_definition={case_md!r} conflicts with manifest {mp} metric={m_metric!r}"
            )
    elif isinstance(case_md, dict) and isinstance(manifest_md, str):
        c_metric, c_errs = _extract_canonical_metric_name(case_md, f"case={case_id} metric_definition")
        conflicts.extend(c_errs)
        if c_metric is None:
            if not c_errs:
                conflicts.append(
                    f"case={case_id}: object metric_definition without primary_metric/metric/name cannot match "
                    f"manifest {mp} metric_definition={manifest_md!r}"
                )
        elif _norm_metric_val(c_metric) != _norm_metric_val(manifest_md):
            conflicts.append(
                f"case={case_id}: metric_definition metric={c_metric!r} conflicts with manifest {mp} metric_definition={manifest_md!r}"
            )
    return conflicts


def apply_manifest_crosscheck(report, manifest_paths):
    """Optional cross-check against experiment-manifest v1 JSON(s) without hard-coupling.

    Never discards already-proven FAIL verdicts even when a manifest file is unreadable or malformed.
    """
    if not manifest_paths:
        return report
    mismatches = []
    load_errors = []
    manifests = []
    for mp in manifest_paths:
        mp_s = str(mp)
        try:
            m = json.loads(Path(mp).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            err = f"manifest {mp_s}: unreadable or invalid JSON ({exc})"
            load_errors.append(err)
            mismatches.append(err)
            continue
        if not isinstance(m, dict) or type(m.get("schema_version")) is not int or m.get("schema_version") != 1:
            err = f"manifest {mp_s}: expected manifest v1 JSON object with integer schema_version=1"
            load_errors.append(err)
            mismatches.append(err)
            continue
        manifests.append((mp_s, m))

    # Build exact indexes so multiple manifests for the same candidate (different baselines) never interfere
    by_pair = {}
    by_single = {}
    by_candidate_any = {}
    for mp, m in manifests:
        m_b = m.get("baseline_run_id") if nonempty(m.get("baseline_run_id")) else None
        m_c = m.get("candidate_run_id") if nonempty(m.get("candidate_run_id")) else None
        m_r = m.get("run_id") if nonempty(m.get("run_id")) else None
        if m_b and m_c:
            by_pair.setdefault((m_b, m_c), []).append((mp, m))
        for key in {k for k in (m_r, m_c) if k}:
            by_single.setdefault(key, []).append((mp, m))
            by_candidate_any.setdefault(key, []).append((mp, m))

    matched_manifests = set()
    for v in report.get("cases") or []:
        b_id, c_id = v.get("baseline_run_id"), v.get("candidate_run_id")
        comp = v.get("comparability")
        is_cross_run = (
            v.get("comparison_type") == "cross_run"
            or b_id is not None
            or comp in CROSS_RUN_COMPARABILITIES
        )
        case_mismatches = []
        if is_cross_run:
            matched = by_pair.get((b_id, c_id), []) if (b_id and c_id) else []
            if not matched:
                if v.get("status") == "PASS":
                    cand_hits = by_candidate_any.get(c_id, []) if c_id else []
                    if cand_hits:
                        other_bs = sorted({str(m.get("baseline_run_id")) for _, m in cand_hits})
                        for mp, _ in cand_hits:
                            matched_manifests.add(mp)
                        case_mismatches.append(
                            f"case={v['case_id']}: baseline_run_id={b_id!r} does not match any manifest for "
                            f"candidate_run_id={c_id!r} (found baseline_run_id={other_bs})"
                        )
                    else:
                        case_mismatches.append(
                            f"case={v['case_id']}: no matching manifest provided for cross_run pair "
                            f"(baseline_run_id={b_id!r}, candidate_run_id={c_id!r})"
                        )
            else:
                for mp, m in matched:
                    matched_manifests.add(mp)
                    if v.get("status") != "PASS":
                        continue
                    ev_errs = validate_manifest_contract(m, mp, require_suitable=True)
                    for e in ev_errs:
                        case_mismatches.append(f"case={v['case_id']}: {e}")
                    case_mismatches.extend(
                        _metric_definition_conflicts(v.get("metric_definition"), m.get("metric_definition"), v["case_id"], mp)
                    )
        else:
            matched = by_single.get(c_id, []) if c_id else []
            if not matched:
                if v.get("status") == "PASS":
                    case_mismatches.append(
                        f"case={v['case_id']}: no matching manifest provided for single_run candidate_run_id={c_id!r}"
                    )
            else:
                for mp, m in matched:
                    matched_manifests.add(mp)
                    if v.get("status") != "PASS":
                        continue
                    req_suitable = (comp == "suitable_for_target_comparison")
                    ev_errs = validate_manifest_contract(m, mp, require_suitable=req_suitable)
                    for e in ev_errs:
                        case_mismatches.append(f"case={v['case_id']}: {e}")
                    m_verdict = m.get("comparison_verdict")
                    if not req_suitable and m_verdict and comp and m_verdict != comp and comp != "not_applicable":
                        case_mismatches.append(
                            f"case={v['case_id']}: comparability={comp!r} conflicts with manifest {mp} comparison_verdict={m_verdict!r}"
                        )
                    case_mismatches.extend(
                        _metric_definition_conflicts(v.get("metric_definition"), m.get("metric_definition"), v["case_id"], mp)
                    )

        if load_errors and v.get("status") == "PASS" and not case_mismatches:
            case_mismatches.extend(f"case={v['case_id']}: {e}" for e in load_errors)

        if case_mismatches:
            v["status"] = "INCONCLUSIVE"
            v.setdefault("reasons", []).extend(case_mismatches)
            mismatches.extend(case_mismatches)

    for mp, _ in manifests:
        if mp not in matched_manifests:
            mismatches.append(
                f"unmatched manifest {mp}: did not match any case run_id / baseline_run_id / candidate_run_id"
            )

    if mismatches:
        report["manifest_mismatches"] = mismatches
        if report["status"] == "PASS":
            report["status"] = "INCONCLUSIVE"
            report.setdefault("reasons", []).extend(mismatches)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manifest", action="append", type=Path, default=[],
                        help="Optional experiment-manifest v1 JSON(s) to cross-check comparability and missing_evidence")
    args = parser.parse_args(argv)
    try:
        report, code = suite(json.loads(args.cases.read_text(encoding="utf-8-sig")))
        if args.manifest:
            report = apply_manifest_crosscheck(report, args.manifest)
            if report["status"] == "INCONCLUSIVE" and code == 0:
                code = 2
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        print(json.dumps({"status": report["status"], "out": str(args.out.resolve())}))
        return code
    except (ValueError, OSError) as exc:
        print("verdict error: "+str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
