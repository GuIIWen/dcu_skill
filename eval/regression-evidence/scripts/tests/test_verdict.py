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


if __name__ == "__main__":
    unittest.main()
