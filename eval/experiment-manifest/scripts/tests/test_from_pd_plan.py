#!/usr/bin/env python3
"""Offline tests for experiment-manifest from_pd_plan.py bridge; stdlib only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[4]
PD_SCRIPTS = REPO_ROOT / "inference" / "sglang-pd-deploy" / "scripts"
PD_TESTS = PD_SCRIPTS / "tests"

sys.path.insert(0, str(SCRIPTS_DIR))
import from_pd_plan  # noqa: E402


class FromPdPlanTests(unittest.TestCase):
    def _write_sample_plan(self, td: Path, *, with_params=True):
        plan = {
            "prefix": "dcu-exp1",
            "deploy_dir": "/data0/deploy/dcu-exp1",
            "served_model_name": "DeepSeek-V4-Flash",
            "image": {"ref": "registry.example/sglang:0.5.18", "pull_policy": "if_not_present"},
            "instances": [
                {
                    "name": "dcu-exp1_prefill_1",
                    "role": "prefill",
                    "ranks": 8,
                    "port": 10015,
                    "members": [{"node": "n1", "target": "host-1", "cards": [0, 1, 2, 3, 4, 5, 6, 7]}],
                },
                {
                    "name": "dcu-exp1_decode_1",
                    "role": "decode",
                    "ranks": 8,
                    "port": 10016,
                    "members": [{"node": "n2", "target": "host-2", "cards": [0, 1, 2, 3, 4, 5, 6, 7]}],
                },
            ],
            "mooncake": {
                "enabled": False,
                "hicache_enabled": True,
                "expected_total": None,
                "ranks": 0,
                "ports": [],
            },
            "router": {"url": "http://10.0.0.1:30000", "expected_workers": 2},
        }
        plan_path = td / "plan.json"
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        params_path = None
        if with_params:
            params = {
                "features": {"hicache": True, "mooncake": False, "mtp": True},
                "feature_policy": {
                    "hicache": {"enabled": True},
                    "mooncake": {"enabled": False},
                    "mtp": {"enabled": True},
                },
                "router": {"prefill_policy": "round_robin"},
                "resolved": {
                    "dcu-exp1_prefill_1": {
                        "role": "prefill",
                        "args": {
                            "model-path": "/model/DeepSeek-V4-Flash/",
                            "tp-size": 8,
                            "page-size": 64,
                            "enable-hierarchical-cache": True,
                            "disaggregation-transfer-backend": "mooncake",
                            "speculative-algorithm": "DSPARK",
                            "speculative-num-draft-tokens": 6,
                            "json-model-override-args": '{"dsv4_reasoning_effort_profile":"official"}',
                        },
                    },
                    "dcu-exp1_decode_1": {
                        "role": "decode",
                        "args": {
                            "model-path": "/model/DeepSeek-V4-Flash/",
                            "tp-size": 8,
                            "dp-size": 8,
                            "page-size": 64,
                            "disaggregation-transfer-backend": "mooncake",
                            "speculative-algorithm": "DSPARK",
                            "speculative-num-draft-tokens": 6,
                        },
                    },
                },
            }
            params_path = td / "params.json"
            params_path.write_text(json.dumps(params, indent=2), encoding="utf-8")
        return plan_path, params_path

    def test_auto_loads_sibling_params_and_marks_all_fields_declared(self):
        with tempfile.TemporaryDirectory() as td:
            plan_path, _ = self._write_sample_plan(Path(td), with_params=True)
            out_path = Path(td) / "manifest.json"
            rc = from_pd_plan.main([
                "--plan", str(plan_path),
                "--question", "对比关闭 Mooncake Store 的影响",
                "--intended-variable", "cache.mooncake_store",
                "--out", str(out_path),
            ])
            self.assertEqual(rc, 0)
            m = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(m["schema_version"], 1)
            self.assertEqual(m["run_id"], "dcu-exp1")
            self.assertEqual(m["mode"], "planned")
            self.assertEqual(m["intended_variables"], ["cache.mooncake_store"])
            self.assertEqual(len(m["artifacts"]), 2)
            # Never claim verified from plan/params alone
            for name, entry in m["fields"].items():
                self.assertEqual(entry["status"], "declared", f"field {name} must be declared, not verified")
                self.assertIsNone(entry["observed"])
                self.assertTrue(entry["evidence"], f"field {name} missing evidence locator")
            self.assertEqual(m["fields"]["cache.engine_args"]["requested"]["page-size"], {"decode": 64, "prefill": 64})
            self.assertFalse(m["fields"]["cache.mooncake_store"]["requested"]["enabled"])
            self.assertTrue(m["fields"]["cache.mooncake_store"]["requested"]["hicache_enabled"])

    def test_plan_only_marks_missing_params_fields_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            plan_path, _ = self._write_sample_plan(Path(td), with_params=False)
            out_path = Path(td) / "manifest.json"
            rc = from_pd_plan.main(["--plan", str(plan_path), "--out", str(out_path)])
            self.assertEqual(rc, 0)
            m = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(len(m["artifacts"]), 1)
            self.assertEqual(m["fields"]["model.path"]["status"], "unknown")
            self.assertEqual(m["fields"]["runtime.parallelism"]["status"], "unknown")

    def test_invalid_plan_returns_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text('{"foo": "bar"}', encoding="utf-8")
            rc = from_pd_plan.main(["--plan", str(bad), "--out", str(Path(td) / "m.json")])
            self.assertEqual(rc, 2)

    def test_end_to_end_with_real_render_py_output(self):
        if not (PD_SCRIPTS / "render.py").is_file() or not (PD_TESTS / "test_render.py").is_file():
            self.skipTest("sglang-pd-deploy not present in standalone install")
        sys.path.insert(0, str(PD_SCRIPTS))
        sys.path.insert(0, str(PD_TESTS))
        import render  # noqa: E402
        import test_render  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "deploy.toml"
            out_dir = Path(td) / "build"
            toml_path.write_text(test_render.make_deploy_toml(prefix="e2epd"), encoding="utf-8")
            self.assertEqual(render.main([str(toml_path), "-o", str(out_dir)]), 0)

            manifest_out = Path(td) / "manifest.json"
            rc = from_pd_plan.main(["--plan", str(out_dir / "plan.json"), "--out", str(manifest_out)])
            self.assertEqual(rc, 0)
            m = json.loads(manifest_out.read_text(encoding="utf-8"))
            self.assertEqual(m["run_id"], "e2epd")
            self.assertEqual(m["fields"]["model.served_name"]["requested"], "DeepSeek-V4-Flash")
            self.assertEqual(m["fields"]["cache.router"]["requested"]["url"], "http://10.0.0.1:30000")
            self.assertIn("request.model_overrides", m["fields"])
            self.assertEqual(m["fields"]["runtime.parallelism"]["requested"]["dp"], {"decode": 8, "prefill": 1})
            self.assertEqual(m["fields"]["runtime.parallelism"]["requested"]["ep"], {"decode": 8})


if __name__ == "__main__":
    unittest.main()
