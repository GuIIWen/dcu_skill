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
import validate_manifest  # noqa: E402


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
            "router": {"url": "http://198.51.100.1:30000", "expected_workers": 2},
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
            self.assertEqual(m["fields"]["cache.router"]["requested"]["url"], "http://198.51.100.1:30000")
            self.assertIn("request.model_overrides", m["fields"])
            self.assertEqual(m["fields"]["runtime.parallelism"]["requested"]["dp"], {"decode": 8, "prefill": 1})
            self.assertEqual(m["fields"]["runtime.parallelism"]["requested"]["ep"], {"decode": 8})
            self.assertEqual(m["fields"]["runtime.parallelism"]["requested"]["context-length"], {"decode": 262144, "prefill": 262144})
            self.assertEqual(m["fields"]["runtime.context_length"]["requested"], {"decode": 262144, "prefill": 262144})
            self.assertEqual(m["fields"]["runtime.parallelism"]["requested"]["kv-cache-dtype"], {"decode": "fp8_e4m3", "prefill": "fp8_e4m3"})
            # Default deploy.example.toml now declares target/256K scenario
            self.assertEqual(m["target_constraints"]["purpose"], "target")
            self.assertEqual(m["target_constraints"]["min_context_length"], 262144)
            # Output from from_pd_plan must pass validate_manifest
            vres = validate_manifest.validate_manifest(m)
            self.assertTrue(vres["valid"], vres)

            # Legacy plan without explicit [scenario] must NOT be auto-certified as purpose="target"
            toml_legacy = Path(td) / "deploy_legacy.toml"
            out_legacy = Path(td) / "build_legacy"
            toml_legacy.write_text(test_render.make_deploy_toml(prefix="e2eleg", scenario_block=""), encoding="utf-8")
            self.assertEqual(render.main([str(toml_legacy), "-o", str(out_legacy)]), 0)
            m_leg_out = Path(td) / "manifest_leg.json"
            self.assertEqual(from_pd_plan.main(["--plan", str(out_legacy / "plan.json"), "--out", str(m_leg_out)]), 0)
            m_leg = json.loads(m_leg_out.read_text(encoding="utf-8"))
            self.assertIsNone(m_leg["target_constraints"]["purpose"])
            self.assertTrue(any("未声明 [scenario]" in x for x in m_leg["missing_evidence"]))

            # Cross-round mix with IDENTICAL prefix/topology/nodes but different context-length MUST fail (exit 2)
            toml_64k = Path(td) / "deploy_64k.toml"
            out_64k = Path(td) / "build_64k"
            toml_64k.write_text(
                test_render.make_deploy_toml(prefix="e2epd", scenario_block='[scenario]\npurpose = "smoke"\nmin_context_length = 262144').replace('"context-length" = 262144', '"context-length" = 65536'),
                encoding="utf-8",
            )
            self.assertEqual(render.main([str(toml_64k), "-o", str(out_64k)]), 0)
            rc_mix = from_pd_plan.main([
                "--plan", str(out_dir / "plan.json"),
                "--params", str(out_64k / "params.json"),
                "--out", str(Path(td) / "mixed.json"),
            ])
            self.assertEqual(rc_mix, 2)

    def test_from_dcu_serve_deploy_record_bridge(self):
        with tempfile.TemporaryDirectory() as td:
            rec_path = Path(td) / "deploy_record.json"
            rec_path.write_text(json.dumps({
                "schema_version": 1,
                "record_type": "dcu_serve_deploy",
                "run_id": "vllm-tp8-256k",
                "engine": "vllm",
                "purpose": "target",
                "min_context_length": 262144,
                "target_concurrency": 32,
                "target_concurrency_scope": "per_instance",
                "endpoint_url": "http://198.51.100.10:8000",
                "served_model_name": "DeepSeek-V4",
                "model_path": "/models/DeepSeek-V4",
                "context_length": 262144,
                "page_size": 64,
                "image_ref": "registry.example/vllm:dcu",
                "image_digest": "sha256:" + "a" * 64,
                "cards": [0, 1, 2, 3, 4, 5, 6, 7],
                "ports": [8000],
            }), encoding="utf-8")
            out_path = Path(td) / "manifest.json"
            rc = from_pd_plan.main(["--deploy-record", str(rec_path), "--out", str(out_path)])
            self.assertEqual(rc, 0)
            m = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(m["run_id"], "vllm-tp8-256k")
            self.assertEqual(m["target_constraints"]["purpose"], "target")
            self.assertEqual(m["target_constraints"]["min_context_length"], 262144)
            self.assertEqual(m["fields"]["runtime.context_length"]["requested"], 262144)
            self.assertEqual(m["fields"]["runtime.engine"]["requested"], "vllm")
            self.assertTrue(validate_manifest.validate_manifest(m)["valid"])

            # Literal "unknown" or non-int context_length in deploy_record.json rejected; explicit --params rejected
            bad_rec = Path(td) / "bad_record.json"
            bad_rec.write_text(json.dumps({
                "record_type": "dcu_serve_deploy", "run_id": "r1",
                "endpoint_url": "http://198.51.100.10:8000", "served_model_name": "m",
                "image_ref": "img:1", "context_length": "unknown",
            }), encoding="utf-8")
            self.assertEqual(from_pd_plan.main(["--deploy-record", str(bad_rec), "--out", str(Path(td) / "b.json")]), 2)
            dummy_params = Path(td) / "params.json"
            dummy_params.write_text("{}", encoding="utf-8")
            self.assertEqual(
                from_pd_plan.main(["--deploy-record", str(rec_path), "--params", str(dummy_params), "--out", str(Path(td) / "p.json")]),
                2,
            )
            # Declared 64K < target 256K emits explicit limitation notice
            low_rec = Path(td) / "low_record.json"
            low_rec.write_text(json.dumps({
                "record_type": "dcu_serve_deploy", "run_id": "r2", "purpose": "target",
                "min_context_length": 262144, "context_length": 65536,
                "endpoint_url": "http://198.51.100.10:8000", "served_model_name": "m", "image_ref": "img:1",
            }), encoding="utf-8")
            low_out = Path(td) / "low_m.json"
            self.assertEqual(from_pd_plan.main(["--deploy-record", str(low_rec), "--out", str(low_out)]), 0)
            low_m = json.loads(low_out.read_text(encoding="utf-8"))
            self.assertTrue(any("65536" in x and "262144" in x for x in low_m["limitations"]), low_m["limitations"])

    def test_from_pd_plan_preserves_scenario_scope_mismatch_and_per_member_args(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            plan = {
                "prefix": "dcu-multi",
                "deploy_dir": "/data0/deploy/dcu-multi",
                "served_model_name": "DeepSeek-V4-Flash",
                "image": {"ref": "registry.example/sglang:0.5.18"},
                "scenario": {
                    "purpose": "target",
                    "min_context_length": 262144,
                    "target_concurrency": 128,
                    "target_concurrency_scope": "per_role",
                    "allow_pd_mismatch": ["kv-cache-dtype"],
                },
                "instances": [
                    {
                        "name": "dcu-multi_prefill_1",
                        "role": "prefill",
                        "ranks": 8,
                        "port": 10015,
                        "members": [{"node": "n1", "target": "host-1", "cards": [0, 1, 2, 3, 4, 5, 6, 7]}],
                    },
                    {
                        "name": "dcu-multi_prefill_2",
                        "role": "prefill",
                        "ranks": 8,
                        "port": 10017,
                        "members": [{"node": "n2", "target": "host-2", "cards": [0, 1, 2, 3, 4, 5, 6, 7]}],
                    },
                ],
                "mooncake": {"enabled": False, "hicache_enabled": True, "expected_total": None, "ranks": 0, "ports": []},
                "router": {"url": "http://198.51.100.1:30000", "expected_workers": 2},
            }
            params = {
                "features": {"hicache": True, "mooncake": False, "mtp": False},
                "feature_policy": {"mtp": {"enabled": False}},
                "router": {"prefill_policy": "round_robin"},
                "resolved": {
                    "dcu-multi_prefill_1": {
                        "role": "prefill",
                        "node": "n1",
                        "args": {"model-path": "/model/m", "context-length": 262144, "page-size": 64},
                    },
                    "dcu-multi_prefill_2": {
                        "role": "prefill",
                        "node": "n2",
                        "args": {"model-path": "/model/m", "context-length": 131072, "page-size": 64},
                    },
                },
            }
            plan_path = td_path / "plan.json"
            params_path = td_path / "params.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            params_path.write_text(json.dumps(params), encoding="utf-8")
            out_path = td_path / "manifest.json"
            rc = from_pd_plan.main(["--plan", str(plan_path), "--out", str(out_path)])
            self.assertEqual(rc, 0)
            m = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(m["target_constraints"]["target_concurrency_scope"], "per_role")
            self.assertEqual(m["target_constraints"]["allow_pd_mismatch"], ["kv-cache-dtype"])
            # Per-member attribution preserved when two prefill instances differ
            self.assertEqual(
                m["fields"]["runtime.parallelism"]["requested"]["context-length"],
                {"prefill": {"dcu-multi_prefill_1": 262144, "dcu-multi_prefill_2": 131072}},
            )
            self.assertTrue(validate_manifest.validate_manifest(m)["valid"])

    def test_from_pd_plan_rejects_mismatched_params_nested_bad_types_and_target_without_min_ctx(self):
        with tempfile.TemporaryDirectory() as td:
            plan_path, _ = self._write_sample_plan(Path(td), with_params=True)
            # 1. CLI --purpose target without --min-context-length rejected
            rc_nomc = from_pd_plan.main(["--plan", str(plan_path), "--purpose", "target", "--out", str(Path(td) / "m1.json")])
            self.assertEqual(rc_nomc, 2)

            # 2. Mismatched params.json (different prefix/member names) rejected with exit 2
            bad_params = Path(td) / "other.params.json"
            bad_params.write_text(json.dumps({
                "resolved": {"other_prefill_1": {"role": "prefill", "args": {"context-length": 65536}}},
            }), encoding="utf-8")
            rc_mis = from_pd_plan.main(["--plan", str(plan_path), "--params", str(bad_params), "--out", str(Path(td) / "m2.json")])
            self.assertEqual(rc_mis, 2)

            # 3. Empty resolved={} rejected with exit 2
            empty_params = Path(td) / "empty.params.json"
            empty_params.write_text(json.dumps({"resolved": {}}), encoding="utf-8")
            rc_emp = from_pd_plan.main(["--plan", str(plan_path), "--params", str(empty_params), "--out", str(Path(td) / "m2b.json")])
            self.assertEqual(rc_emp, 2)

            # 4. Malformed nested & leaf types (router=[1], router.url=[1], instances=[None], allow_pd_mismatch=123) return clean exit 2
            for bad_obj in (
                {"prefix": "p", "served_model_name": "m", "router": [1], "image": {"ref": "x"}, "mooncake": {}, "instances": [{"name": "a", "role": "prefill", "members": [{}]}]},
                {"prefix": "p", "served_model_name": "m", "router": {"url": [1]}, "image": {"ref": "x"}, "mooncake": {}, "instances": [{"name": "a", "role": "prefill", "members": [{}]}]},
                {"prefix": "p", "served_model_name": "m", "router": {"url": "u"}, "image": {"ref": "x"}, "mooncake": {}, "instances": [None]},
                {"prefix": "p", "served_model_name": "m", "router": {"url": "u"}, "image": {"ref": "x"}, "mooncake": {}, "scenario": {"allow_pd_mismatch": 123}, "instances": [{"name": "a", "role": "prefill", "members": [{}]}]},
                {"prefix": "p", "served_model_name": "m", "router": {"url": "u"}, "image": {"ref": "x"}, "mooncake": {}, "scenario": {"target_concurrency_scope": "bad"}, "instances": [{"name": "a", "role": "prefill", "members": [{}]}]},
            ):
                bp = Path(td) / "bad_nested.json"
                bp.write_text(json.dumps(bad_obj), encoding="utf-8")
                rc_bn = from_pd_plan.main(["--plan", str(bp), "--no-auto-params", "--out", str(Path(td) / "m3.json")])
                self.assertEqual(rc_bn, 2)


class ValidateManifestTests(unittest.TestCase):
    def _base_manifest(self):
        return {
            "schema_version": 1,
            "run_id": "exp-256k-r1",
            "mode": "observed",
            "question": "对比 256K 场景下候选版本吞吐变化",
            "baseline_run_id": "base-256k-r1",
            "candidate_run_id": "exp-256k-r1",
            "intended_variables": ["runtime.image_ref"],
            "intended_changes": ["runtime.image_ref: v1 -> v2"],
            "observed_changes": [],
            "workload_hash": "sha256:abcd1234",
            "cache_mode": "cold",
            "metric_definition": {"primary_metric": "output_tok_s", "window": "steady_20_80", "unit": "tok/s"},
            "target_constraints": {"purpose": "target", "min_context_length": 262144, "target_concurrency": 64},
            "time_range": {
                "start": "2026-12-20T10:00:00+08:00",
                "end": "2026-12-20T12:00:00+08:00",
                "timezone": "Asia/Shanghai",
            },
            "fields": {
                "runtime.context_length": {
                    "requested": 262144,
                    "observed": 262144,
                    "status": "verified",
                    "evidence": [{
                        "path": "logs/server.log",
                        "locator": "line:42",
                        "timestamp": "2026-12-20T10:05:00+08:00",
                    }],
                },
                "runtime.max_running_requests": {
                    "requested": 64,
                    "observed": 64,
                    "status": "verified",
                    "evidence": [{
                        "path": "logs/server.log",
                        "locator": "line:43",
                        "timestamp": "2026-12-20T10:05:00+08:00",
                    }],
                },
            },
            "comparison_verdict": "suitable_for_target_comparison",
            "missing_evidence": [],
            "minimum_retest": [],
            "artifacts": [],
            "limitations": [],
        }

    def test_valid_manifest_passes(self):
        res = validate_manifest.validate_manifest(self._base_manifest(), require_question=True)
        self.assertTrue(res["valid"], res)
        self.assertEqual(res["errors"], [])

    def test_rejects_historical_backfill_timestamp(self):
        # 1. Single post-run timestamp rejected
        m = self._base_manifest()
        m["fields"]["runtime.context_length"]["evidence"][0]["timestamp"] = "2026-12-22T15:00:00+08:00"
        res = validate_manifest.validate_manifest(m)
        self.assertFalse(res["valid"])
        self.assertTrue(any("backfill" in e for e in res["errors"]), res["errors"])

        # 2. Mixed in-window + post-run timestamp MUST ALSO be rejected
        m_mix = self._base_manifest()
        m_mix["fields"]["runtime.context_length"]["evidence"].append({
            "path": "logs/later.log", "locator": "line:1", "timestamp": "2026-12-22T15:00:00+08:00",
        })
        self.assertFalse(validate_manifest.validate_manifest(m_mix)["valid"])

        # 3. Pre-run dynamic/non-input fields (runtime.*, cache.*, hardware.*) rejected even as frozen_input;
        #    only allowlisted immutable inputs (model.*, workload.*, request.*) may use kind='frozen_input'
        m_pre = self._base_manifest()
        m_pre["fields"]["runtime.context_length"]["evidence"][0]["timestamp"] = "2026-12-20T09:00:00+08:00"
        self.assertFalse(validate_manifest.validate_manifest(m_pre)["valid"])
        m_pre["fields"]["runtime.context_length"]["evidence"][0]["kind"] = "frozen_input"
        self.assertFalse(validate_manifest.validate_manifest(m_pre)["valid"])
        m_cache_frozen = self._base_manifest()
        m_cache_frozen["fields"]["cache.router"] = {
            "requested": "round_robin", "observed": "round_robin", "status": "verified",
            "evidence": [{"path": "old.log", "locator": "1", "kind": "frozen_input", "timestamp": "2020-01-01T00:00:00Z"}],
        }
        self.assertFalse(validate_manifest.validate_manifest(m_cache_frozen)["valid"])
        m_pre_ok = self._base_manifest()
        m_pre_ok["fields"]["workload.dataset_hash"] = {
            "requested": "sha256:abc",
            "observed": "sha256:abc",
            "status": "verified",
            "evidence": [{"path": "dataset.sha256", "locator": "line:1", "kind": "frozen_input", "timestamp": "2026-12-19T00:00:00+08:00"}],
        }
        self.assertTrue(validate_manifest.validate_manifest(m_pre_ok)["valid"])

        # 4. Strict ISO-8601 format (no 'X' separator, no naive timestamps); deleted time_range cannot be suitable
        m_naive = self._base_manifest()
        m_naive["time_range"]["end"] = "2026-12-20T12:00:00"
        self.assertFalse(validate_manifest.validate_manifest(m_naive)["valid"])

        m_xsep = self._base_manifest()
        m_xsep["fields"]["runtime.context_length"]["evidence"][0]["timestamp"] = "2026-12-20X10:05:00+08:00"
        self.assertFalse(validate_manifest.validate_manifest(m_xsep)["valid"])

        m_notr = self._base_manifest()
        del m_notr["time_range"]
        m_notr["fields"]["runtime.context_length"]["evidence"][0]["timestamp"] = None
        self.assertFalse(validate_manifest.validate_manifest(m_notr)["valid"])

        m_null_ts = self._base_manifest()
        m_null_ts["fields"]["runtime.context_length"]["evidence"][0]["timestamp"] = None
        self.assertFalse(validate_manifest.validate_manifest(m_null_ts)["valid"])

    def test_rejects_nested_unknown_state_contradictions_and_schema_edge_cases(self):
        # Nested literal " unknown " rejected
        m_nest = self._base_manifest()
        m_nest["fields"]["runtime.nested"] = {
            "requested": None,
            "observed": {"a": [" unknown "]},
            "status": "verified",
            "evidence": [{"path": "x.log", "locator": "1", "timestamp": "2026-12-20T10:10:00+08:00"}],
        }
        self.assertFalse(validate_manifest.validate_manifest(m_nest)["valid"])

        # status=unknown / declared with non-null observed rejected; not_applicable without note rejected
        for st, note in (("unknown", "ok"), ("declared", "ok"), ("not_applicable", "")):
            m_st = self._base_manifest()
            m_st["fields"]["runtime.context_length"]["status"] = st
            m_st["fields"]["runtime.context_length"]["note"] = note
            if st == "not_applicable":
                m_st["fields"]["runtime.context_length"]["observed"] = None
            res_st = validate_manifest.validate_manifest(m_st)
            self.assertFalse(res_st["valid"], f"expected invalid for status={st}")

        # schema_version=True (bool) and invalid rule_bundle rejected
        m_bool = self._base_manifest()
        m_bool["schema_version"] = True
        m_bool["rule_bundle"] = {"version": [], "sha256": "bad"}
        res_bool = validate_manifest.validate_manifest(m_bool)
        self.assertFalse(res_bool["valid"])
        joined = " | ".join(res_bool["errors"])
        self.assertIn("schema_version", joined)
        self.assertIn("rule_bundle.version", joined)
        self.assertIn("rule_bundle.sha256", joined)

        # Verified 64K (int, str, float) below 256K min_context_length, unknown ctx, planned+missing_evidence,
        # or empty metric_definition container cannot claim suitable_for_target_comparison
        for bad_ctx in (65536, "65536", 65536.0):
            m_bad = self._base_manifest()
            m_bad["fields"]["runtime.context_length"]["observed"] = bad_ctx
            res_b = validate_manifest.validate_manifest(m_bad)
            self.assertFalse(res_b["valid"], f"expected invalid for observed={bad_ctx!r}")

        m_unk_ctx = self._base_manifest()
        m_unk_ctx["fields"]["runtime.context_length"] = {"requested": 262144, "observed": None, "status": "unknown", "evidence": []}
        self.assertFalse(validate_manifest.validate_manifest(m_unk_ctx)["valid"])

        m_planned = self._base_manifest()
        m_planned["mode"] = "planned"
        m_planned["missing_evidence"] = ["missing live logs"]
        self.assertFalse(validate_manifest.validate_manifest(m_planned)["valid"])

        m_empty_md = self._base_manifest()
        m_empty_md["metric_definition"] = {"window": []}
        self.assertFalse(validate_manifest.validate_manifest(m_empty_md)["valid"])

        # purpose='smoke' cannot claim suitable_for_target_comparison
        m_smoke = self._base_manifest()
        m_smoke["target_constraints"]["purpose"] = "smoke"
        self.assertFalse(validate_manifest.validate_manifest(m_smoke)["valid"])

        # suitable_for_target_comparison requires distinct non-empty baseline/candidate IDs
        m_same = self._base_manifest()
        m_same["baseline_run_id"] = "same-id"
        m_same["candidate_run_id"] = "same-id"
        self.assertFalse(validate_manifest.validate_manifest(m_same)["valid"])

        # insufficient_evidence without missing_evidence, descriptive_only without reasons -> rejected
        m_insuff = self._base_manifest()
        m_insuff["comparison_verdict"] = "insufficient_evidence"
        m_insuff["missing_evidence"] = []
        self.assertFalse(validate_manifest.validate_manifest(m_insuff)["valid"])

        m_desc = self._base_manifest()
        m_desc["comparison_verdict"] = "descriptive_only"
        m_desc["missing_evidence"] = []
        m_desc["limitations"] = []
        m_desc["observed_changes"] = []
        self.assertFalse(validate_manifest.validate_manifest(m_desc)["valid"])

    def test_rejects_verified_without_observed_or_evidence_and_literal_unknown(self):
        m = self._base_manifest()
        m["fields"]["runtime.context_length"]["observed"] = None
        m["fields"]["runtime.context_length"]["evidence"] = []
        m["fields"]["runtime.freq"] = {
            "requested": "unknown",
            "observed": None,
            "status": "declared",
            "evidence": [{"path": "cfg.json", "locator": "freq", "timestamp": None}],
        }
        res = validate_manifest.validate_manifest(m)
        self.assertFalse(res["valid"])
        joined = " | ".join(res["errors"])
        self.assertIn("non-null observed", joined)
        self.assertIn("at least one evidence", joined)
        self.assertIn("literal 'unknown'", joined)

    def test_require_question_and_invalid_enums(self):
        m = self._base_manifest()
        m["question"] = "   "
        m["cache_mode"] = "hot"
        m["comparison_verdict"] = "better"
        res = validate_manifest.validate_manifest(m, require_question=True)
        self.assertFalse(res["valid"])
        joined = " | ".join(res["errors"])
        self.assertIn("question is empty", joined)
        self.assertIn("cache_mode", joined)
        self.assertIn("comparison_verdict", joined)

    def test_feynman_bypasses_mode_case_confounders_zero_verified_and_concurrency(self):
        # Bypass A: mode="PLANNED", observed_changes non-empty, cache_mode="unknown", 0 verified fields
        m_a = self._base_manifest()
        m_a["mode"] = "PLANNED"
        m_a["observed_changes"] = ["runtime.host: hostA -> hostB (unintended)"]
        m_a["cache_mode"] = "unknown"
        m_a["target_constraints"] = None
        m_a["fields"] = {
            "runtime.host": {"requested": None, "observed": None, "status": "unknown", "evidence": []},
        }
        res_a = validate_manifest.validate_manifest(m_a, require_question=True)
        self.assertFalse(res_a["valid"])
        joined_a = " | ".join(res_a["errors"])
        self.assertIn("mode", joined_a)
        self.assertIn("observed_changes", joined_a)
        self.assertIn("cache_mode", joined_a)
        self.assertIn("at least one status='verified'", joined_a)

        # Bypass B: target_concurrency=256 vs verified max-running-requests=1 AND omitted concurrency both fail
        m_b = self._base_manifest()
        m_b["target_constraints"]["target_concurrency"] = 256
        del m_b["fields"]["runtime.max_running_requests"]
        res_omit = validate_manifest.validate_manifest(m_b, require_question=True)
        self.assertFalse(res_omit["valid"], "omitting verified concurrency under target_concurrency must fail")
        self.assertTrue(any("requires verified runtime concurrency" in e for e in res_omit["errors"]), res_omit["errors"])

        m_b["fields"]["runtime.parallelism"] = {
            "requested": {"max-running-requests": 256},
            "observed": {"max-running-requests": 1},
            "status": "verified",
            "evidence": [{"path": "logs/server.log", "locator": "line:50", "timestamp": "2026-12-20T10:06:00+08:00"}],
        }
        res_b = validate_manifest.validate_manifest(m_b, require_question=True)
        self.assertFalse(res_b["valid"])
        self.assertTrue(any("target_concurrency=256" in e for e in res_b["errors"]), res_b["errors"])

        # Valid 2P2D per_role run (256+256=512 per role) MUST PASS under per_role and FAIL under per_instance
        m_2p2d = self._base_manifest()
        del m_2p2d["fields"]["runtime.max_running_requests"]
        m_2p2d["target_constraints"]["target_concurrency"] = 512
        m_2p2d["target_constraints"]["target_concurrency_scope"] = "per_role"
        m_2p2d["fields"]["runtime.parallelism"] = {
            "requested": {"max-running-requests": {"prefill": {"p1": 256, "p2": 256}, "decode": {"d1": 256, "d2": 256}}},
            "observed": {"max-running-requests": {"prefill": {"p1": 256, "p2": 256}, "decode": {"d1": 256, "d2": 256}}},
            "status": "verified",
            "evidence": [{"path": "logs/server.log", "locator": "line:50", "timestamp": "2026-12-20T10:06:00+08:00"}],
        }
        res_pr = validate_manifest.validate_manifest(m_2p2d, require_question=True)
        self.assertTrue(res_pr["valid"], f"valid 2P2D per_role run must pass: {res_pr}")
        m_2p2d["target_constraints"]["target_concurrency_scope"] = "per_instance"
        res_pi = validate_manifest.validate_manifest(m_2p2d, require_question=True)
        self.assertFalse(res_pi["valid"], "256/instance vs 512 per_instance must fail")

        # Verified fields without time_range produce explicit warning
        m_w = self._base_manifest()
        m_w["time_range"] = None
        m_w["comparison_verdict"] = None
        res_w = validate_manifest.validate_manifest(m_w)
        self.assertTrue(res_w["valid"], res_w)
        self.assertTrue(any("without bounded time_range" in w for w in res_w["warnings"]), res_w["warnings"])

        # GJ1-P1-06: suitable_for_target_comparison rejects null/omitted cache_mode,
        # and nested concurrency lists [[32, 32], [32, 32]] return structured error instead of TypeError
        m_null_cm = self._base_manifest()
        m_null_cm["cache_mode"] = None
        res_ncm = validate_manifest.validate_manifest(m_null_cm, require_question=True)
        self.assertFalse(res_ncm["valid"])
        self.assertTrue(any("cache_mode" in e for e in res_ncm["errors"]), res_ncm["errors"])

        m_del_cm = self._base_manifest()
        del m_del_cm["cache_mode"]
        res_dcm = validate_manifest.validate_manifest(m_del_cm, require_question=True)
        self.assertFalse(res_dcm["valid"])
        self.assertTrue(any("cache_mode" in e for e in res_dcm["errors"]), res_dcm["errors"])

        m_nested_conc = self._base_manifest()
        m_nested_conc["target_constraints"]["target_concurrency_scope"] = "per_role"
        m_nested_conc["fields"]["runtime.max_running_requests"]["observed"] = [[32, 32], [32, 32]]
        res_nest = validate_manifest.validate_manifest(m_nested_conc, require_question=True)
        self.assertFalse(res_nest["valid"])
        self.assertTrue(any("nested" in e or "concurrency" in e for e in res_nest["errors"]), res_nest["errors"])


if __name__ == "__main__":
    unittest.main()
