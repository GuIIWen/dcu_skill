#!/usr/bin/env python3
"""Offline unit tests for regression-evidence verdict.py; stdlib only."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
VERDICT_PY = SCRIPTS_DIR / "verdict.py"

sys.path.insert(0, str(SCRIPTS_DIR))
import verdict  # noqa: E402


def make_case(**overrides):
    case = {
        "case_id": "case-1",
        "scope": "offline",
        "trigger": {"required": 1, "observed": 2, "evidence": "events.jsonl:1-2"},
        "signals": [
            {"name": "sig-a", "available": True, "valid": True, "evidence": "metrics.json:a"},
        ],
        "assertions": [
            {"name": "assert-a", "passed": True, "evidence": "metrics.json:a", "requires": ["sig-a"]},
        ],
        "execution_error": None,
    }
    case.update(overrides)
    return case


class VerdictTests(unittest.TestCase):
    def test_valid_pass_case_and_suite(self):
        report, code = verdict.suite([make_case()])
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["invalid_case_count"], 0)
        self.assertEqual(report["cases"][0]["status"], "PASS")

    def test_proven_failure_beats_other_missing_signals_and_exec_error(self):
        c = make_case(
            signals=[
                {"name": "sig-ok", "available": True, "valid": True, "evidence": "m.json:ok"},
                {"name": "sig-bad", "available": False, "valid": False, "evidence": "m.json:bad"},
            ],
            assertions=[
                {"name": "must-hold", "passed": False, "evidence": "m.json:ok", "requires": ["sig-ok"]},
                {"name": "other", "passed": None, "evidence": "m.json:bad", "requires": ["sig-bad"]},
            ],
            execution_error="late timeout",
        )
        res = verdict.evaluate(c)
        self.assertEqual(res["status"], "FAIL")
        joined = " | ".join(res["reasons"])
        self.assertIn("failed assertion: must-hold", joined)
        self.assertIn("unavailable or invalid signal: sig-bad", joined)
        self.assertIn("execution error: late timeout", joined)

    def test_insufficient_trigger_turns_failed_assertion_into_inconclusive(self):
        c = make_case(
            trigger={"required": 2, "observed": 1, "evidence": "events.jsonl:1"},
            assertions=[
                {"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]},
            ],
        )
        res = verdict.evaluate(c)
        self.assertEqual(res["status"], "INCONCLUSIVE")
        self.assertIn("insufficient effective triggers", res["reasons"])

    def test_failed_assertion_with_invalid_dependency_is_inconclusive(self):
        c = make_case(
            signals=[{"name": "sig-a", "available": True, "valid": False, "evidence": "m.json:a"}],
            assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}],
        )
        res = verdict.evaluate(c)
        self.assertEqual(res["status"], "INCONCLUSIVE")
        self.assertTrue(any("unavailable or invalid signal: sig-a" in r for r in res["reasons"]))

    def test_null_assertion_is_inconclusive(self):
        c = make_case(
            assertions=[{"name": "a1", "passed": None, "evidence": "m.json:a", "requires": ["sig-a"]}],
        )
        report, code = verdict.suite([c])
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "INCONCLUSIVE")

    def test_suite_precedence_fail_over_inconclusive_over_pass(self):
        c_pass = make_case(case_id="c-pass")
        c_inc = make_case(case_id="c-inc", execution_error="collector crashed")
        c_fail = make_case(
            case_id="c-fail",
            assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}],
        )
        report, code = verdict.suite([c_pass, c_inc, c_fail])
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "FAIL")

    def test_malformed_case_forces_suite_inconclusive_but_keeps_valid_fail(self):
        c_fail = make_case(
            case_id="valid-fail",
            assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}],
        )
        # bool is rejected as int for trigger.required
        c_bad = make_case(
            case_id="bad-bool",
            trigger={"required": True, "observed": 1, "evidence": "e:1"},
        )
        report, code = verdict.suite([c_fail, c_bad])
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "INCONCLUSIVE")
        self.assertEqual(report["invalid_case_count"], 1)
        by_id = {c["case_id"]: c for c in report["cases"]}
        self.assertEqual(by_id["valid-fail"]["status"], "FAIL")
        self.assertTrue(by_id["bad-bool"]["input_error"])

    def test_validation_rejects_bad_contracts(self):
        bad_cases = [
            "not-a-dict",
            make_case(case_id=123),
            make_case(scope="staging"),
            make_case(trigger={"required": 0, "observed": 1, "evidence": "e:1"}),
            make_case(trigger={"required": 1, "observed": -1, "evidence": "e:1"}),
            make_case(signals=[]),
            make_case(signals=[
                {"name": "dup", "available": True, "valid": True, "evidence": "e:1"},
                {"name": "dup", "available": True, "valid": True, "evidence": "e:2"},
            ]),
            make_case(assertions=[
                {"name": "a1", "passed": True, "evidence": "e:1", "requires": ["unknown-sig"]},
            ]),
            make_case(execution_error="   "),
        ]
        for bad in bad_cases:
            res = verdict.evaluate(bad)
            self.assertEqual(res["status"], "INCONCLUSIVE", f"expected INCONCLUSIVE for {bad!r}")
            self.assertTrue(res.get("input_error"), f"expected input_error for {bad!r}")

    def test_duplicate_case_ids_and_empty_suite(self):
        report, code = verdict.suite([make_case(case_id="dup"), make_case(case_id="dup")])
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "INCONCLUSIVE")
        self.assertEqual(report["invalid_case_count"], 0)
        self.assertIn("duplicate case_id", report["reasons"])

        report_empty, code_empty = verdict.suite([])
        self.assertEqual(code_empty, 2)
        self.assertEqual(report_empty["status"], "INCONCLUSIVE")

    def test_cli_handles_utf8_bom_and_writes_output(self):
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "cases.json"
            out = Path(td) / "sub" / "verdict.json"
            inp.write_text("\ufeff" + json.dumps([make_case()]), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(VERDICT_PY), str(inp), "--out", str(out)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            stdout_obj = json.loads(proc.stdout)
            self.assertEqual(stdout_obj["status"], "PASS")
            written = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(written["status"], "PASS")

            # Malformed JSON returns exit 2
            bad_inp = Path(td) / "bad.json"
            bad_inp.write_text("{not-json", encoding="utf-8")
            proc2 = subprocess.run(
                [sys.executable, str(VERDICT_PY), str(bad_inp), "--out", str(out)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc2.returncode, 2)

    def test_comparability_blocks_false_pass_but_preserves_proven_fail(self):
        # Cross-host/mixed-frequency descriptive_only comparison cannot PASS
        c_desc = make_case(
            case_id="cross-host-perf",
            question="候选版本是否单因素提升吞吐",
            baseline_run_id="hostA-manual",
            candidate_run_id="hostB-auto",
            comparability="descriptive_only",
            missing_evidence=["同机同频对照结果"],
            minimum_retest=["在 hostA 固定频率策略下补跑 candidate"],
        )
        res = verdict.evaluate(c_desc)
        self.assertEqual(res["status"], "INCONCLUSIVE")
        self.assertIn("comparability blocks PASS: descriptive_only", res["reasons"])
        self.assertEqual(res["minimum_retest"], ["在 hostA 固定频率策略下补跑 candidate"])

        # Proven failure (e.g. cold cache contamination) still reports FAIL even under descriptive_only
        c_cold_fail = make_case(
            case_id="cold-cache-contaminated",
            question="冷缓存声明下是否零前缀命中",
            comparability="descriptive_only",
            signals=[{"name": "cached-tokens", "available": True, "valid": True, "evidence": "bench.jsonl:1-100"}],
            assertions=[{"name": "zero-prefix-hit", "passed": False, "evidence": "bench.jsonl:hit_rate=20.7%", "requires": ["cached-tokens"]}],
        )
        res_fail = verdict.evaluate(c_cold_fail)
        self.assertEqual(res_fail["status"], "FAIL")
        self.assertTrue(any("failed assertion: zero-prefix-hit" in r for r in res_fail["reasons"]))

    def test_target_scenario_gap_and_invalid_extended_fields(self):
        # 64K deployment against 256K target -> target-context signal invalid -> INCONCLUSIVE (never PASS)
        c_64k = make_case(
            case_id="target-256k-coverage",
            scope="live",
            question="256K 场景下新镜像部署是否满足容量要求",
            signals=[
                {"name": "health-200", "available": True, "valid": True, "evidence": "health.log:1"},
                {"name": "effective-context-256k", "available": True, "valid": False, "evidence": "server.log:context_len=65536"},
            ],
            assertions=[
                {"name": "service-healthy", "passed": True, "evidence": "health.log:1", "requires": ["health-200"]},
                {"name": "meets-256k-target", "passed": None, "evidence": "server.log:context_len=65536", "requires": ["effective-context-256k"]},
            ],
            minimum_retest=["以 context-length=262144 重新部署并核验 KV Cache #tokens"],
        )
        res_64k = verdict.evaluate(c_64k)
        self.assertEqual(res_64k["status"], "INCONCLUSIVE")
        self.assertTrue(any("effective-context-256k" in r for r in res_64k["reasons"]))

        # Invalid extended contract types must return input_error
        missing_exec_err = make_case()
        del missing_exec_err["execution_error"]
        for bad in (
            missing_exec_err,
            make_case(comparability="almost_comparable"),
            make_case(comparison_type="ab"),
            make_case(comparison_type="single_run", baseline_run_id="b1"),
            make_case(comparison_type="single_run", comparability="suitable_for_target_comparison"),
            make_case(question="  "),
            make_case(metric_definition={}),
            make_case(metric_definition={"window": "   "}),
            make_case(metric_definition={"window": []}),
            make_case(metric_definition={"x": {}}),
            make_case(missing_evidence="not-a-list"),
            make_case(minimum_retest=[""]),
            make_case(recommendations=[123]),
        ):
            r = verdict.evaluate(bad)
            self.assertEqual(r["status"], "INCONCLUSIVE")
            self.assertTrue(r.get("input_error"), f"expected input_error for {bad!r}")

    def test_cross_run_requires_explicit_suitable_comparability_and_distinct_ids(self):
        # All of these cross-run cases MUST NOT PASS (must be INCONCLUSIVE / exit 2)
        non_passing_cases = [
            make_case(baseline_run_id="base-1", candidate_run_id="cand-1"),  # missing comparability
            make_case(baseline_run_id="base-1", candidate_run_id="cand-1", comparability=None),
            make_case(baseline_run_id="base-1", candidate_run_id="cand-1", comparability="not_applicable"),
            make_case(baseline_run_id="base-1"),  # only baseline ID
            make_case(comparability="suitable_for_target_comparison"),  # missing both IDs
            make_case(baseline_run_id="same-1", candidate_run_id="same-1", comparability="suitable_for_target_comparison"),
            make_case(comparison_type="cross_run", candidate_run_id="cand-1", comparability="suitable_for_target_comparison"),
        ]
        for idx, c in enumerate(non_passing_cases):
            report, code = verdict.suite([c])
            self.assertEqual(code, 2, f"case #{idx} must exit 2, got {report}")
            self.assertEqual(report["status"], "INCONCLUSIVE", f"case #{idx} must be INCONCLUSIVE: {report}")

        # Distinct IDs + suitable_for_target_comparison -> PASS / 0
        c_ok = make_case(
            baseline_run_id="base-1",
            candidate_run_id="cand-1",
            comparability="suitable_for_target_comparison",
            metric_definition={"metric": "output_tok_s", "window": "steady_20_80"},
            recommendations=["consider warm-cache follow-up"],
        )
        rep_ok, code_ok = verdict.suite([c_ok])
        self.assertEqual(code_ok, 0)
        self.assertEqual(rep_ok["status"], "PASS")
        self.assertEqual(rep_ok["cases"][0]["metric_definition"], {"metric": "output_tok_s", "window": "steady_20_80"})
        self.assertEqual(rep_ok["cases"][0]["recommendations"], ["consider warm-cache follow-up"])

        # Single-run with candidate_run_id only + comparability=not_applicable remains backwards-compatible PASS / 0
        c_single = make_case(candidate_run_id="run-1", comparability="not_applicable")
        rep_s, code_s = verdict.suite([c_single])
        self.assertEqual(code_s, 0)
        self.assertEqual(rep_s["status"], "PASS")

    def test_blocking_missing_evidence_vs_proven_fail_and_compound_suite_errors(self):
        # Non-empty missing_evidence blocks PASS -> INCONCLUSIVE
        c_miss = make_case(missing_evidence=["required baseline metrics"])
        rep_m, code_m = verdict.suite([c_miss])
        self.assertEqual(code_m, 2)
        self.assertEqual(rep_m["status"], "INCONCLUSIVE")
        self.assertTrue(any("missing required evidence" in r for r in rep_m["cases"][0]["reasons"]))

        # Proven FAIL is preserved even with non-empty missing_evidence
        c_miss_fail = make_case(
            missing_evidence=["extra trace"],
            assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}],
        )
        rep_mf, code_mf = verdict.suite([c_miss_fail])
        self.assertEqual(code_mf, 1)
        self.assertEqual(rep_mf["status"], "FAIL")

        # Compound suite error: malformed case + duplicate case_id + valid FAIL reports BOTH structural reasons & preserves FAIL
        c_valid_fail = make_case(
            case_id="dup-id",
            assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}],
        )
        c_dup = make_case(case_id="dup-id")
        c_bad = make_case(case_id="bad-1", scope="invalid")
        rep_comp, code_comp = verdict.suite([c_valid_fail, c_dup, c_bad])
        self.assertEqual(code_comp, 2)
        self.assertEqual(rep_comp["status"], "INCONCLUSIVE")
        self.assertEqual(rep_comp["invalid_case_count"], 1)
        self.assertIn("malformed cases; valid case failures remain in cases", rep_comp["reasons"])
        self.assertIn("duplicate case_id", rep_comp["reasons"])
        self.assertEqual(rep_comp["duplicate_case_ids"], ["dup-id"])
        self.assertEqual(rep_comp["cases"][0]["status"], "FAIL")

        # Duplicate literal "<invalid-case-id>" on valid cases MUST still be caught as duplicate case_id
        rep_lit, code_lit = verdict.suite([
            make_case(case_id="<invalid-case-id>"),
            make_case(case_id="<invalid-case-id>"),
        ])
        self.assertEqual(code_lit, 2)
        self.assertEqual(rep_lit["status"], "INCONCLUSIVE")
        self.assertIn("duplicate case_id", rep_lit["reasons"])
        self.assertEqual(rep_lit["duplicate_case_ids"], ["<invalid-case-id>"])

    def test_placeholder_evidence_cross_run_metric_definition_and_manifest_crosscheck(self):
        # 1. Placeholder evidence ("unknown", "TBD", "N/A") rejected with actionable error context
        for bad_ev in ("unknown", "TBD", "N/A"):
            r1 = verdict.evaluate(make_case(trigger={"required": 1, "observed": 1, "evidence": bad_ev}))
            self.assertTrue(r1.get("input_error"), f"trigger placeholder {bad_ev!r} must fail")
            self.assertIn("case=case-1", r1["reasons"][0])
            r2 = verdict.evaluate(make_case(
                signals=[{"name": "sig-a", "available": True, "valid": True, "evidence": bad_ev}],
            ))
            self.assertTrue(r2.get("input_error"), f"signal placeholder {bad_ev!r} must fail")
            self.assertIn("signal='sig-a'", r2["reasons"][0])

        # 2. Cross-run PASS requires non-empty metric_definition
        c_nomd = make_case(
            baseline_run_id="base-1",
            candidate_run_id="cand-1",
            comparability="suitable_for_target_comparison",
        )
        rep_nm, code_nm = verdict.suite([c_nomd])
        self.assertEqual(code_nm, 2)
        self.assertEqual(rep_nm["status"], "INCONCLUSIVE")
        self.assertTrue(any("metric_definition" in r for r in rep_nm["cases"][0]["reasons"]))

        # 3. --manifest cross-check downgrades PASS to INCONCLUSIVE when manifest says descriptive_only
        with tempfile.TemporaryDirectory() as td:
            cases_p = Path(td) / "cases.json"
            man_p = Path(td) / "manifest.json"
            out_p = Path(td) / "verdict.json"
            cases_p.write_text(json.dumps([make_case(
                baseline_run_id="base-1",
                candidate_run_id="cand-1",
                comparability="suitable_for_target_comparison",
                metric_definition={"metric": "output_tok_s", "window": "steady_20_80"},
            )]), encoding="utf-8")
            man_p.write_text(json.dumps({
                "schema_version": 1,
                "run_id": "cand-1",
                "baseline_run_id": "base-1",
                "candidate_run_id": "cand-1",
                "comparison_verdict": "descriptive_only",
                "missing_evidence": ["host freq diff"],
            }), encoding="utf-8")
            rc = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
            self.assertEqual(rc, 2)
            out = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out["status"], "INCONCLUSIVE")
            self.assertEqual(out["cases"][0]["status"], "INCONCLUSIVE")
            self.assertTrue(out.get("manifest_mismatches"))

            # 3b. Unmatched --manifest (typo run_id) MUST NOT silently PASS
            man_unmatched = Path(td) / "unmatched.json"
            man_unmatched.write_text(json.dumps({
                "schema_version": 1, "run_id": "WRONG_ID", "comparison_verdict": "descriptive_only",
            }), encoding="utf-8")
            rc_u = verdict.main([str(cases_p), "--manifest", str(man_unmatched), "--out", str(out_p)])
            self.assertEqual(rc_u, 2)
            out_u = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_u["status"], "INCONCLUSIVE")
            self.assertTrue(any("unmatched manifest" in x for x in out_u["manifest_mismatches"]))

            # 3c. comparison_verdict=None in manifest blocks suitable_for_target_comparison PASS
            man_null = Path(td) / "null_verdict.json"
            man_null.write_text(json.dumps({
                "schema_version": 1, "run_id": "cand-1", "mode": "observed",
                "baseline_run_id": "base-1", "candidate_run_id": "cand-1",
                "comparison_verdict": None, "missing_evidence": [],
            }), encoding="utf-8")
            rc_n = verdict.main([str(cases_p), "--manifest", str(man_null), "--out", str(out_p)])
            self.assertEqual(rc_n, 2)
            out_n = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_n["cases"][0]["status"], "INCONCLUSIVE")

            # 3d. single_run case paired with planned/smoke/missing_evidence manifest is also blocked from PASS
            single_p = Path(td) / "single.json"
            single_p.write_text(json.dumps([make_case(candidate_run_id="smoke-1", comparability="not_applicable")]), encoding="utf-8")
            man_smoke = Path(td) / "smoke.json"
            man_smoke.write_text(json.dumps({
                "schema_version": 1, "run_id": "smoke-1", "mode": "planned",
                "target_constraints": {"purpose": "smoke"}, "missing_evidence": ["no live logs"],
            }), encoding="utf-8")
            rc_s = verdict.main([str(single_p), "--manifest", str(man_smoke), "--out", str(out_p)])
            self.assertEqual(rc_s, 2)
            out_s = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_s["status"], "INCONCLUSIVE")
            self.assertEqual(out_s["cases"][0]["status"], "INCONCLUSIVE")

    def test_manifest_crosscheck_blocks_degraded_context_wrong_baseline_and_metric_conflict(self):
        def make_valid_manifest():
            return {
                "schema_version": 1,
                "run_id": "cand-1",
                "mode": "observed",
                "question": "Compare 256K throughput",
                "baseline_run_id": "base-1",
                "candidate_run_id": "cand-1",
                "cache_mode": "cold",
                "metric_definition": {"metric": "output_tok_s", "unit": "tok/s", "window": "steady_20_80"},
                "target_constraints": {
                    "purpose": "target",
                    "min_context_length": 262144,
                    "target_concurrency": 64,
                    "degraded": False,
                },
                "time_range": {
                    "start": "2026-12-20T10:00:00+08:00",
                    "end": "2026-12-20T12:00:00+08:00",
                },
                "fields": {
                    "runtime.context_length": {
                        "requested": 262144,
                        "observed": 262144,
                        "status": "verified",
                        "evidence": [{"path": "logs/s.log", "locator": "line:10", "timestamp": "2026-12-20T10:05:00+08:00"}],
                    },
                    "runtime.max_running_requests": {
                        "requested": 64,
                        "observed": 64,
                        "status": "verified",
                        "evidence": [{"path": "logs/s.log", "locator": "line:11", "timestamp": "2026-12-20T10:05:00+08:00"}],
                    },
                },
                "observed_changes": [],
                "comparison_verdict": "suitable_for_target_comparison",
                "missing_evidence": [],
            }

        def make_cross_case(**overrides):
            base = dict(
                baseline_run_id="base-1",
                candidate_run_id="cand-1",
                comparability="suitable_for_target_comparison",
                metric_definition={"metric": "output_tok_s", "unit": "tok/s", "window": "steady_20_80"},
            )
            base.update(overrides)
            return make_case(**base)

        with tempfile.TemporaryDirectory() as td:
            cases_p = Path(td) / "cases.json"
            man_p = Path(td) / "manifest.json"
            out_p = Path(td) / "verdict.json"

            # 1. Valid 256K comparison -> PASS / 0
            cases_p.write_text(json.dumps([make_cross_case()]), encoding="utf-8")
            man_p.write_text(json.dumps(make_valid_manifest()), encoding="utf-8")
            rc_ok = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
            self.assertEqual(rc_ok, 0, out_p.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(out_p.read_text(encoding="utf-8"))["status"], "PASS")

            # 2. Degraded observed context 65536 vs target 262144 -> INCONCLUSIVE / 2 (even if manifest claims suitable)
            m_deg = make_valid_manifest()
            m_deg["fields"]["runtime.context_length"]["observed"] = 65536
            man_p.write_text(json.dumps(m_deg), encoding="utf-8")
            rc_deg = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
            self.assertEqual(rc_deg, 2)
            out_deg = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_deg["status"], "INCONCLUSIVE")
            self.assertEqual(out_deg["cases"][0]["status"], "INCONCLUSIVE")
            self.assertTrue(any("context_length" in r for r in out_deg["manifest_mismatches"]))

            # 3. Case has different baseline_run_id while candidate_run_id matches -> INCONCLUSIVE / 2
            cases_p.write_text(json.dumps([make_cross_case(baseline_run_id="base-OTHER")]), encoding="utf-8")
            man_p.write_text(json.dumps(make_valid_manifest()), encoding="utf-8")
            rc_base = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
            self.assertEqual(rc_base, 2)
            out_base = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_base["status"], "INCONCLUSIVE")
            self.assertEqual(out_base["cases"][0]["status"], "INCONCLUSIVE")
            self.assertTrue(any("baseline_run_id" in r for r in out_base["manifest_mismatches"]))

            # 4. Conflicting metric_definition (full-window latency vs steady-window throughput) -> INCONCLUSIVE / 2
            cases_p.write_text(json.dumps([make_cross_case(
                metric_definition={"metric": "ttft_ms", "unit": "ms", "window": "full_run"},
            )]), encoding="utf-8")
            rc_md = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
            self.assertEqual(rc_md, 2)
            out_md = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_md["status"], "INCONCLUSIVE")
            self.assertEqual(out_md["cases"][0]["status"], "INCONCLUSIVE")
            self.assertTrue(any("metric_definition" in r for r in out_md["manifest_mismatches"]))

            # 5. Proven FAIL stays FAIL / 1 even when paired with degraded, schema_version=2, or corrupt JSON manifest
            cases_p.write_text(json.dumps([make_cross_case(
                assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}],
            )]), encoding="utf-8")
            for bad_label, bad_text in (
                ("degraded", json.dumps(m_deg)),
                ("schema_v2", json.dumps(dict(make_valid_manifest(), schema_version=2))),
                ("corrupt_json", "{corrupt"),
            ):
                man_p.write_text(bad_text, encoding="utf-8")
                rc_fail = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
                self.assertEqual(rc_fail, 1, f"{bad_label} must preserve proven FAIL / 1")
                out_f = json.loads(out_p.read_text(encoding="utf-8"))
                self.assertEqual(out_f["status"], "FAIL")

            # 6. Round 2 Counterexample A: strict schema/field/target/evidence parity (all MUST block PASS)
            cases_p.write_text(json.dumps([make_cross_case()]), encoding="utf-8")
            muts = []
            m1 = make_valid_manifest(); del m1["fields"]["runtime.context_length"]["evidence"][0]["locator"]; muts.append(("missing_locator", m1))
            m2 = make_valid_manifest(); del m2["run_id"]; muts.append(("missing_run_id", m2))
            m3 = make_valid_manifest(); m3["schema_version"] = True; muts.append(("bool_schema", m3))
            m4 = make_valid_manifest(); m4["target_constraints"]["min_context_length"] = "262144"; m4["fields"]["runtime.context_length"]["observed"] = 65536; muts.append(("str_min_ctx", m4))
            m5 = make_valid_manifest(); m5["fields"]["runtime.context_length"]["evidence"][0]["kind"] = "bad"; m5["fields"]["runtime.context_length"]["evidence"][0]["timestamp"] = "2020-01-01T00:00:00+00:00"; muts.append(("bad_kind", m5))
            m6 = make_valid_manifest(); m6["target_constraints"]["target_concurrency_scope"] = []; muts.append(("bad_scope", m6))
            for label, mut in muts:
                man_p.write_text(json.dumps(mut), encoding="utf-8")
                rc_m = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
                self.assertEqual(rc_m, 2, f"{label} must return INCONCLUSIVE/2")
                self.assertEqual(json.loads(out_p.read_text(encoding="utf-8"))["status"], "INCONCLUSIVE", label)

            # 7. Round 2/3 Counterexample B & R3-P0-02/R3-P1-01:
            #    primary_metric vs metric conflict (both object AND string forms) MUST be rejected;
            #    non-scalar alias (e.g. primary_metric=["output_tok_s"]) returns structured error and preserves proven FAIL
            m_pm = make_valid_manifest()
            m_pm["metric_definition"] = {"primary_metric": "output_tok_s", "window": "steady_20_80", "unit": "tok/s"}
            man_p.write_text(json.dumps(m_pm), encoding="utf-8")
            for bad_case_md in (
                {"metric": "input_tok_s", "window": "steady_20_80", "unit": "tok/s"},
                "input_tok_s",
            ):
                cases_p.write_text(json.dumps([make_cross_case(metric_definition=bad_case_md)]), encoding="utf-8")
                self.assertEqual(verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)]), 2, str(bad_case_md))
                self.assertEqual(json.loads(out_p.read_text(encoding="utf-8"))["status"], "INCONCLUSIVE", str(bad_case_md))

            # Matching string metric_definition passes; non-scalar list alias in manifest does NOT crash with TypeError and preserves FAIL
            cases_p.write_text(json.dumps([make_cross_case(metric_definition="output_tok_s")]), encoding="utf-8")
            self.assertEqual(verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)]), 0)
            m_list_alias = make_valid_manifest()
            m_list_alias["metric_definition"] = {"primary_metric": ["output_tok_s"], "window": "steady_20_80", "unit": "tok/s"}
            man_p.write_text(json.dumps(m_list_alias), encoding="utf-8")
            cases_p.write_text(json.dumps([
                make_cross_case(case_id="c_fail", assertions=[{"name": "a1", "passed": False, "evidence": "m.json:a", "requires": ["sig-a"]}]),
                make_cross_case(case_id="c_pass"),
            ]), encoding="utf-8")
            rc_la = verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)])
            self.assertEqual(rc_la, 1, "proven FAIL must be preserved even when manifest has non-scalar primary_metric list")
            out_la = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_la["status"], "FAIL")
            self.assertEqual(out_la["cases"][1]["status"], "INCONCLUSIVE")

            # Explicit null metric aliases (primary_metric/metric/name: null) MUST be rejected in both manifest and case
            for ak in ("primary_metric", "metric", "name"):
                m_null_ak = make_valid_manifest()
                m_null_ak["metric_definition"] = {ak: None, "unit": "tok/s", "window": "steady_20_80"}
                man_p.write_text(json.dumps(m_null_ak), encoding="utf-8")
                cases_p.write_text(json.dumps([make_cross_case()]), encoding="utf-8")
                self.assertEqual(verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)]), 2, f"manifest {ak}=None")
                self.assertEqual(json.loads(out_p.read_text(encoding="utf-8"))["status"], "INCONCLUSIVE", f"manifest {ak}=None")
                r_c_null = verdict.evaluate(make_cross_case(metric_definition={ak: None, "unit": "tok/s"}))
                self.assertTrue(r_c_null.get("input_error"), f"case {ak}=None must fail")

            # 8. Round 2 Counterexample C: bidirectional multi-case & multi-manifest matching
            # 8a: 2 cross-run cases with only 1 manifest -> unmatched 2nd case MUST NOT PASS
            cases_p.write_text(json.dumps([
                make_cross_case(case_id="c1", baseline_run_id="base-1", candidate_run_id="cand-1"),
                make_cross_case(case_id="c2", baseline_run_id="base-1", candidate_run_id="cand-2"),
            ]), encoding="utf-8")
            man_p.write_text(json.dumps(make_valid_manifest()), encoding="utf-8")
            self.assertEqual(verdict.main([str(cases_p), "--manifest", str(man_p), "--out", str(out_p)]), 2)
            out_2c = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(out_2c["status"], "INCONCLUSIVE")
            self.assertEqual(out_2c["cases"][1]["status"], "INCONCLUSIVE")

            # 8b: same candidate compared against 2 baselines with both valid manifests -> PASS / 0 (no mutual interference)
            man2_p = Path(td) / "manifest2.json"
            m_b2 = make_valid_manifest()
            m_b2["baseline_run_id"] = "base-2"
            man2_p.write_text(json.dumps(m_b2), encoding="utf-8")
            cases_p.write_text(json.dumps([
                make_cross_case(case_id="c1", baseline_run_id="base-1", candidate_run_id="cand-1"),
                make_cross_case(case_id="c2", baseline_run_id="base-2", candidate_run_id="cand-1"),
            ]), encoding="utf-8")
            rc_2m = verdict.main([str(cases_p), "--manifest", str(man_p), "--manifest", str(man2_p), "--out", str(out_p)])
            self.assertEqual(rc_2m, 0, out_p.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(out_p.read_text(encoding="utf-8"))["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
