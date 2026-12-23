#!/usr/bin/env python3
"""Offline unit tests for sglang-pd-deploy render.py; stdlib only."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_DIR / "scripts"
EXAMPLE_TOML = SKILL_DIR / "assets" / "deploy.example.toml"

sys.path.insert(0, str(SCRIPTS_DIR))
import render  # noqa: E402


def find_bash():
    bash = shutil.which("bash")
    if bash:
        return bash
    git = shutil.which("git")
    if git:
        candidate = Path(git).resolve().parents[1] / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def make_deploy_toml(
    *,
    prefix="testpd",
    scenario_block=None,
    features_block=None,
    topology_block=None,
    explicit_block=None,
    extra_nodes="",
    extra_tail="",
):
    text = EXAMPLE_TOML.read_text(encoding="utf-8")
    replacements = {
        'prefix = "dsv4flash"': f'prefix = "{prefix}"',
        'target   = "<目标节点1>"': 'target   = "host-1"',
        'ip       = "<节点1业务IP>"': 'ip       = "198.51.100.1"',
        'target   = "<目标节点2>"': 'target   = "host-2"',
        'ip       = "<节点2业务IP>"': 'ip       = "198.51.100.2"',
        'ref = "<镜像仓库>/sglang:<版本标签>"': 'ref = "registry.example/sglang:0.5.18"',
        'work_dir   = "/data/<部署目录>"': 'work_dir   = "/data0/deploy"',
        'model_root = "/data/<模型根目录>"': 'model_root = "/data0/models"',
        'dir = "<模型子目录>"': 'dir = "DeepSeek-V4-Flash"',
    }
    for old, new in replacements.items():
        assert old in text, f"template anchor missing: {old}"
        text = text.replace(old, new, 1)

    if scenario_block is not None:
        old_scen = (
            "[scenario]\n"
            'purpose            = "target"\n'
            "min_context_length = 262144"
        )
        assert old_scen in text
        text = text.replace(old_scen, scenario_block, 1)

    if features_block is not None:
        old_feat = (
            "[features]\n"
            "hicache = true\n"
            "mooncake = true   # L3 Store；仅 hicache 和 mooncake 同时为 true 时启用；不控制 PD Transfer Engine\n"
            "mtp     = true"
        )
        assert old_feat in text
        text = text.replace(old_feat, features_block, 1)

    old_top = (
        "[topology]\n"
        "prefill        = 1          # prefill 实例数\n"
        "decode         = 1          # decode 实例数\n"
        "prefill_cards  = 8          # 每个 prefill 实例的卡数，默认 8\n"
        "decode_cards   = 8\n"
        "cards_per_node = 8          # 每台节点可用卡数，默认 8\n"
        'nodes          = ["n1", "n2"]   # 参与部署的节点（按顺序分配）；省略 = [nodes] 全部，按定义顺序'
    )
    assert old_top in text
    if explicit_block is not None:
        text = text.replace(old_top, explicit_block, 1)
    elif topology_block is not None:
        text = text.replace(old_top, topology_block, 1)

    if extra_nodes:
        assert "\n[network]\n" in text
        text = text.replace("\n[network]\n", "\n" + extra_nodes + "\n\n[network]\n", 1)
    if extra_tail:
        text = text + "\n" + extra_tail + "\n"
    return text


class RenderTests(unittest.TestCase):
    def _render_toml(self, td, toml_text, params_obj=None):
        toml_path = Path(td) / "deploy.toml"
        out_dir = Path(td) / "out"
        toml_path.write_text(toml_text, encoding="utf-8")
        argv = [str(toml_path), "-o", str(out_dir)]
        if params_obj is not None:
            params_path = Path(td) / "deploy.params.json"
            params_path.write_text(json.dumps(params_obj, ensure_ascii=False, indent=2), encoding="utf-8")
            argv += ["--params", str(params_path)]
        rc = render.main(argv)
        return rc, out_dir

    def test_default_1p1d_render_outputs_and_shell_syntax(self):
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, make_deploy_toml())
            self.assertEqual(rc, 0)

            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            params = json.loads((out / "params.json").read_text(encoding="utf-8"))

            self.assertEqual(plan["prefix"], "testpd")
            self.assertEqual(plan["scenario"]["purpose"], "target")
            self.assertEqual(plan["scenario"]["min_context_length"], 262144)
            self.assertEqual(plan["served_model_name"], "DeepSeek-V4-Flash")
            self.assertEqual(plan["router"]["url"], "http://198.51.100.1:30000")
            self.assertTrue(plan["mooncake"]["enabled"])
            self.assertTrue(plan["mooncake"]["hicache_enabled"])
            self.assertEqual(plan["stop_order"], ["router", "testpd_decode_1", "testpd_prefill_1", "mooncake"])
            self.assertTrue((out / "scripts" / "mooncake_master.sh").is_file())
            self.assertTrue((out / "deepep-config.json").is_file())

            p1_resolved = params["resolved"]["testpd_prefill_1"]
            self.assertEqual(p1_resolved["args"]["tp-size"], 8)
            self.assertEqual(p1_resolved["args"]["disaggregation-transfer-backend"], "mooncake")
            self.assertIn("MOONCAKE_MASTER", p1_resolved["env"])
            self.assertIn("speculative-draft-model-path", p1_resolved["args"])
            self.assertIn("dsv4_reasoning_effort_profile", p1_resolved["args"]["json-model-override-args"])

            # All generated scripts must be LF and pass bash -n when bash is available
            sh_files = sorted(out.rglob("*.sh"))
            for sh in sh_files:
                self.assertNotIn(b"\r\n", sh.read_bytes(), f"CRLF in {sh.name}")
            bash = find_bash()
            if bash and sh_files:
                res = subprocess.run(
                    [bash, "-c", 'for f in "$@"; do bash -n "$f" || exit 1; done', "_"]
                    + [str(p) for p in sh_files],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(res.returncode, 0, f"bash -n failed: {res.stderr}")

    def test_3p1d_4card_packing_on_two_nodes(self):
        top = (
            "[topology]\n"
            "prefill = 3\n"
            "decode = 1\n"
            "prefill_cards = 4\n"
            "decode_cards = 4\n"
            "cards_per_node = 8\n"
            'nodes = ["n1", "n2"]'
        )
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, make_deploy_toml(topology_block=top))
            self.assertEqual(rc, 0)
            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(len(plan["instances"]), 4)
            placement = [(i["name"], i["members"][0]["node"], i["members"][0]["cards"]) for i in plan["instances"]]
            self.assertEqual(placement, [
                ("testpd_prefill_1", "n1", [0, 1, 2, 3]),
                ("testpd_prefill_2", "n1", [4, 5, 6, 7]),
                ("testpd_prefill_3", "n2", [0, 1, 2, 3]),
                ("testpd_decode_1", "n2", [4, 5, 6, 7]),
            ])
            # 4 cards/instance is the validated scenario -> no scenario warning
            plan_md = (out / "plan.md").read_text(encoding="utf-8")
            self.assertNotIn("调优参数未在该场景验证过", plan_md)

    def test_mooncake_store_off_keeps_cpu_hicache_and_removes_old_launcher(self):
        with tempfile.TemporaryDirectory() as td:
            # First render with mooncake=true so mooncake_master.sh exists
            rc1, out = self._render_toml(td, make_deploy_toml())
            self.assertEqual(rc1, 0)
            self.assertTrue((out / "scripts" / "mooncake_master.sh").is_file())

            # Rerender into same out dir with hicache=true, mooncake=false
            feat = "[features]\nhicache = true\nmooncake = false\nmtp = true"
            rc2, out = self._render_toml(td, make_deploy_toml(features_block=feat))
            self.assertEqual(rc2, 0)
            self.assertFalse((out / "scripts" / "mooncake_master.sh").exists())

            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            params = json.loads((out / "params.json").read_text(encoding="utf-8"))
            self.assertFalse(plan["mooncake"]["enabled"])
            self.assertTrue(plan["mooncake"]["hicache_enabled"])
            self.assertIsNone(plan["mooncake"]["launch_cmd"])
            self.assertNotIn("mooncake", plan["stop_order"])

            p1 = params["resolved"]["testpd_prefill_1"]
            self.assertTrue(p1["args"]["enable-hierarchical-cache"])
            self.assertEqual(p1["args"]["disaggregation-transfer-backend"], "mooncake")
            self.assertNotIn("hicache-storage-backend", p1["args"])
            self.assertNotIn("hicache-storage-prefetch-policy", p1["args"])
            for k in ("MOONCAKE_LOCAL_HOSTNAME", "MOONCAKE_TE_META_DATA_SERVER",
                      "MOONCAKE_MASTER", "MOONCAKE_GLOBAL_SEGMENT_SIZE"):
                self.assertNotIn(k, p1["env"])

    def test_hicache_off_and_mtp_off_strip_all_owned_keys(self):
        feat = "[features]\nhicache = false\nmooncake = true\nmtp = false"
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, make_deploy_toml(features_block=feat))
            self.assertEqual(rc, 0)
            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            params = json.loads((out / "params.json").read_text(encoding="utf-8"))

            # hicache=false forces mooncake store off even when mooncake=true was requested
            self.assertFalse(plan["mooncake"]["enabled"])
            self.assertFalse(plan["mooncake"]["hicache_enabled"])
            self.assertFalse(params["feature_policy"]["mooncake"]["enabled"])

            p1 = params["resolved"]["testpd_prefill_1"]
            self.assertNotIn("enable-hierarchical-cache", p1["args"])
            # TBO is decoupled from HiCache and stays preserved when hicache=false
            self.assertTrue(p1["args"].get("enable-two-batch-overlap"))
            self.assertNotIn("speculative-algorithm", p1["args"])
            self.assertNotIn("speculative-draft-model-path", p1["args"])
            self.assertNotIn("SGLANG_DSPARK_FAST_KERNEL", p1["env"])
            self.assertNotIn("SGLANG_RAGGED_VERIFY_MODE", p1["env"])
            # Preserved common configs
            self.assertEqual(p1["args"]["disaggregation-transfer-backend"], "mooncake")
            self.assertIn("SGLANG_DEEPEP_NUM_MAX_DISPATCH_TOKENS_PER_RANK", p1["env"])
            self.assertIn("json-model-override-args", p1["args"])

    def test_params_json_override_and_feature_policy_enforcement(self):
        with tempfile.TemporaryDirectory() as td:
            rc1, out = self._render_toml(td, make_deploy_toml())
            self.assertEqual(rc1, 0)
            params = json.loads((out / "params.json").read_text(encoding="utf-8"))
            params["features"]["mtp"] = False
            params["args"]["prefill"]["mem-fraction-static"] = 0.72
            # Attempt to sneak a disabled MTP arg back via instance override -> must be stripped
            params["instances"]["testpd_prefill_1"]["args"]["speculative-algorithm"] = "DSPARK"
            # Read-only resolved edits must be ignored
            params["resolved"]["testpd_prefill_1"]["args"]["tp-size"] = 999

            rc2, out2 = self._render_toml(td, make_deploy_toml(), params_obj=params)
            self.assertEqual(rc2, 0)
            params2 = json.loads((out2 / "params.json").read_text(encoding="utf-8"))
            p1 = params2["resolved"]["testpd_prefill_1"]
            self.assertEqual(p1["args"]["mem-fraction-static"], 0.72)
            self.assertEqual(p1["args"]["tp-size"], 8)
            self.assertNotIn("speculative-algorithm", p1["args"])
            self.assertNotIn("speculative-draft-model-path", p1["args"])

    def test_rejects_cross_node_topology_and_explicit_nodes(self):
        top_cross = (
            "[topology]\n"
            "prefill = 1\n"
            "decode = 1\n"
            "prefill_cards = 16\n"
            "decode_cards = 8\n"
            "cards_per_node = 8\n"
            'nodes = ["n1", "n2", "n3"]'
        )
        extra_n3 = '[nodes.n3]\ntarget = "host-3"\nip = "198.51.100.3"'
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "cross.toml"
            toml_path.write_text(make_deploy_toml(topology_block=top_cross, extra_nodes=extra_n3), encoding="utf-8")
            _, errors, _ = render.load(toml_path)
            self.assertTrue(any("仅支持单机实例" in e for e in errors), f"expected single-node error, got: {errors}")

        explicit_cross = (
            '[[prefill]]\nnodes = ["n1", "n2"]\ncards = [0, 1, 2, 3, 4, 5, 6, 7]\n\n'
            '[[decode]]\nnode = "n3"\ncards = [0, 1, 2, 3, 4, 5, 6, 7]'
        )
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "cross_explicit.toml"
            toml_path.write_text(
                make_deploy_toml(explicit_block=explicit_cross, extra_nodes=extra_n3),
                encoding="utf-8",
            )
            _, errors, _ = render.load(toml_path)
            self.assertTrue(any("暂不支持跨节点" in e for e in errors), f"expected cross-node error, got: {errors}")

    def test_validation_rejects_card_overlap_port_collision_and_derived_keys(self):
        # Overlapping cards + port collision on same node
        explicit_bad = (
            '[[prefill]]\nnode = "n1"\ncards = [0, 1, 2, 3]\nport = 30000\n\n'
            '[[decode]]\nnode = "n1"\ncards = [3, 4, 5, 6]\nport = 30000'
        )
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "bad.toml"
            toml_path.write_text(make_deploy_toml(explicit_block=explicit_bad), encoding="utf-8")
            _, errors, _ = render.load(toml_path)
            self.assertTrue(any("卡" in e for e in errors), errors)
            self.assertTrue(any("端口" in e for e in errors), errors)

        # Derived env key manually specified
        bad_derived = make_deploy_toml().replace(
            'NCCL_MIN_NCHANNELS = "16"',
            'NCCL_MIN_NCHANNELS = "16"\nHIP_VISIBLE_DEVICES = "0,1"',
            1,
        )
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "bad_derived.toml"
            toml_path.write_text(bad_derived, encoding="utf-8")
            _, errors, _ = render.load(toml_path)
            self.assertTrue(any("HIP_VISIBLE_DEVICES" in e for e in errors), errors)

    def test_mooncake_off_preserves_non_mooncake_l3_backend(self):
        feat = "[features]\nhicache = true\nmooncake = false\nmtp = true"
        toml_text = make_deploy_toml(features_block=feat).replace(
            '"hicache-storage-backend" = "mooncake"',
            '"hicache-storage-backend" = "file"',
            1,
        )
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, toml_text)
            self.assertEqual(rc, 0)
            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            params = json.loads((out / "params.json").read_text(encoding="utf-8"))
            self.assertFalse(plan["mooncake"]["enabled"])
            self.assertTrue(plan["mooncake"]["hicache_enabled"])
            p1 = params["resolved"]["testpd_prefill_1"]
            self.assertEqual(p1["args"].get("hicache-storage-backend"), "file")
            self.assertEqual(p1["args"].get("hicache-storage-prefetch-policy"), "timeout")
            self.assertNotIn("MOONCAKE_MASTER", p1["env"])

    def test_tbo_without_cp_and_multi_prefill_write_back_warnings(self):
        # 3P1D default has round_robin + write_back -> should warn
        top = (
            "[topology]\n"
            "prefill = 3\n"
            "decode = 1\n"
            "prefill_cards = 4\n"
            "decode_cards = 4\n"
            "cards_per_node = 8\n"
            'nodes = ["n1", "n2"]'
        )
        toml_no_cp = make_deploy_toml(topology_block=top).replace(
            '"enable-prefill-cp" = true',
            '"enable-prefill-cp" = false',
            1,
        )
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "nocp.toml"
            toml_path.write_text(toml_no_cp, encoding="utf-8")
            _, errors, warnings = render.load(toml_path)
            self.assertEqual(errors, [])
            self.assertTrue(any("enable-two-batch-overlap" in w and "enable-prefill-cp" in w for w in warnings), warnings)
            self.assertTrue(any("CP 参数" in w for w in warnings), warnings)
            self.assertTrue(any("round_robin" in w and "write_back" in w for w in warnings), warnings)

    def test_decode_radix_and_offload_coupling_checks(self):
        # Decode radix + DSPARK without SGLANG_EXPERIMENTAL_DSV4_DECODE_RADIX_CACHE=1 -> hard error
        toml_bad_radix = make_deploy_toml().replace(
            '"disaggregation-transfer-backend" = "mooncake"\n',
            '"disaggregation-transfer-backend" = "mooncake"\n',
        )
        toml_bad_radix = toml_bad_radix + '\n"disaggregation-decode-enable-radix-cache" = true\n'
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad_radix.toml"
            p.write_text(toml_bad_radix, encoding="utf-8")
            _, errors, _ = render.load(p)
            self.assertTrue(any("SGLANG_EXPERIMENTAL_DSV4_DECODE_RADIX_CACHE=1" in e for e in errors), errors)

        # Adding SGLANG_EXPERIMENTAL_DSV4_DECODE_RADIX_CACHE=1 passes validation
        toml_ok_radix = toml_bad_radix.replace(
            'DEEPEP_ENABLE_LL_LAYERED_OPT = "1"',
            'DEEPEP_ENABLE_LL_LAYERED_OPT = "1"\nSGLANG_EXPERIMENTAL_DSV4_DECODE_RADIX_CACHE = "1"',
            1,
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok_radix.toml"
            p.write_text(toml_ok_radix, encoding="utf-8")
            _, errors, _ = render.load(p)
            self.assertEqual(errors, [])

        # Decode offload without hicache-storage-backend -> hard error
        toml_bad_offload = make_deploy_toml() + '\n"disaggregation-decode-enable-offload-kvcache" = true\n'
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad_offload.toml"
            p.write_text(toml_bad_offload, encoding="utf-8")
            _, errors, warnings = render.load(p)
            self.assertTrue(any("hicache-storage-backend" in e for e in errors), errors)
            self.assertTrue(any("Unsupported KV cache type" in w for w in warnings), warnings)

    def test_parallel_long_flags_and_short_long_conflict(self):
        # Conflicting dp vs dp-size on decode -> hard error
        toml_conflict = make_deploy_toml() + '\n"dp-size" = 4\n'
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "conflict.toml"
            p.write_text(toml_conflict, encoding="utf-8")
            _, errors, _ = render.load(p)
            self.assertTrue(any("dp" in e and "dp-size" in e for e in errors), errors)

    def test_scenario_min_context_length_gate_and_smoke_mode(self):
        # Target scenario requires 256K + target_concurrency 512; 64K and insufficient concurrency both hard-fail
        base_64k = make_deploy_toml(
            scenario_block='[scenario]\npurpose = "target"\nmin_context_length = 262144\ntarget_concurrency = 512',
        ).replace('"context-length" = 262144', '"context-length" = 65536')
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "target_64k.toml"
            p.write_text(base_64k, encoding="utf-8")
            _, errors, warnings = render.load(p)
            self.assertTrue(any("65536" in e and "262144" in e for e in errors), errors)
            self.assertTrue(any("max-running-requests" in e for e in errors), errors)
            self.assertTrue(any("cuda-graph-max-bs-decode" in w for w in warnings), warnings)

        # Smoke mode allows 64K but emits explicit degraded-smoke warnings
        toml_smoke = make_deploy_toml(
            scenario_block='[scenario]\npurpose = "smoke"\nmin_context_length = 262144',
        ).replace('"context-length" = 262144', '"context-length" = 65536')
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, toml_smoke)
            self.assertEqual(rc, 0)
            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["scenario"]["purpose"], "smoke")
            self.assertEqual(plan["scenario"]["min_context_length"], 262144)
            plan_md = (out / "plan.md").read_text(encoding="utf-8")
            self.assertIn("purpose=smoke", plan_md)

    def test_pd_context_mismatch_and_stop_verify_cmd(self):
        import base64
        import os
        import stat
        import textwrap

        # Prefill 64K vs Decode 256K under undeclared scenario -> mismatch warning
        toml_mismatch = make_deploy_toml(scenario_block="").replace('"context-length" = 262144', '"context-length" = 65536', 1)
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, toml_mismatch)
            self.assertEqual(rc, 0)
            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["scenario"]["purpose"], "undeclared")
            self.assertTrue(all("stop_verify_cmd" in nd for nd in plan["nodes"]))
            self.assertTrue(all("record_owner_cmd" in c and "ownership_check_cmd" in c for c in plan["containers"]))
            self.assertTrue(all(i["members"][0]["log_capacity_cmd"] for i in plan["instances"]))
            plan_md = (out / "plan.md").read_text(encoding="utf-8")
            self.assertIn("context-length 不一致", plan_md)
            self.assertIn("log_capacity_cmd", plan_md)
            self.assertIn("stop_verify_cmd", plan_md)

            # Under explicit purpose="target", P/D mismatch without allow_pd_mismatch is a hard error
            toml_target_mis = make_deploy_toml().replace('"context-length" = 262144', '"context-length" = 524288', 1)
            p_mis = Path(td) / "target_mis.toml"
            p_mis.write_text(toml_target_mis, encoding="utf-8")
            _, errs_mis, _ = render.load(p_mis)
            self.assertTrue(any("context-length 不一致" in e for e in errs_mis), errs_mis)

            # Adding allow_pd_mismatch = ["context-length"] turns it into an explicit warning
            toml_target_allow = make_deploy_toml(
                scenario_block='[scenario]\npurpose = "target"\nmin_context_length = 262144\nallow_pd_mismatch = ["context-length"]',
            ).replace('"context-length" = 262144', '"context-length" = 524288', 1)
            p_allow = Path(td) / "target_allow.toml"
            p_allow.write_text(toml_target_allow, encoding="utf-8")
            _, errs_allow, warns_allow = render.load(p_allow)
            self.assertEqual(errs_allow, [], errs_allow)
            self.assertTrue(any("context-length 不一致" in w for w in warns_allow), warns_allow)

            # Decode and ACTUALLY EXECUTE generated stop_verify_cmd with ISOLATED single-fault injections
            bash = find_bash()
            if bash:
                import shlex
                cmd = plan["nodes"][0]["stop_verify_cmd"]
                b64 = shlex.split(cmd)[-1].split()[1]
                script_text = base64.b64decode(b64).decode("utf-8")
                full_id = "1" * 64
                owner_path = Path(td) / "testpd_prefill_1.owner"
                owner_path.write_text(f"{full_id}|2026-12-22T20:00:00Z\n", encoding="utf-8", newline="\n")
                script_local = script_text.replace(
                    "/data0/deploy/testpd/run/testpd_prefill_1.owner", owner_path.as_posix()
                )
                sp = Path(td) / "stop_verify.sh"
                sp.write_text(script_local, encoding="utf-8", newline="\n")
                res_syn = subprocess.run([bash, "-n", str(sp)], capture_output=True, text=True, check=False)
                self.assertEqual(res_syn.returncode, 0, res_syn.stderr)

                free_hysmi = textwrap.dedent("""\
                    #!/usr/bin/env bash
                    case "$*" in
                      *"--showmeminfo vram --json"*)
                        printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card1":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card2":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card3":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card4":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card5":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card6":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card7":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"}}'
                        ;;
                      *"--showpids"*)
                        echo "No KFD PIDs currently running"
                        ;;
                    esac
                """)

                # Isolated fault A: ONLY docker inspect fails (owner valid, ss OK, cards FREE) -> cleanup_pending
                bin_a = Path(td) / "bin_docker_fail"
                bin_a.mkdir()
                for name, body in (
                    ("docker", "#!/usr/bin/env bash\necho 'permission denied' >&2; exit 1\n"),
                    ("ss", "#!/usr/bin/env bash\nexit 0\n"),
                    ("hy-smi", free_hysmi),
                ):
                    f = bin_a / name
                    f.write_text(body, encoding="utf-8", newline="\n")
                    f.chmod(f.stat().st_mode | stat.S_IEXEC)
                env_a = dict(os.environ)
                env_a["PATH"] = str(bin_a) + (";" if os.name == "nt" else ":") + env_a.get("PATH", "")
                res_a = subprocess.run([bash, str(sp)], env=env_a, capture_output=True, text=True, check=False)
                self.assertEqual(res_a.returncode, 1, res_a.stdout + res_a.stderr)
                self.assertIn("STATE=cleanup_pending", res_a.stdout)
                self.assertIn("docker inspect failed", res_a.stdout)

                # Isolated fault B: ONLY ss fails + empty controlled /proc/net/tcp{,6} -> cleanup_pending
                bin_b = Path(td) / "bin_ss_fail"
                bin_b.mkdir()
                for name, body in (
                    ("docker", f"#!/usr/bin/env bash\necho '{full_id}|exited|2026-12-22T20:00:00Z'\n"),
                    ("ss", "#!/usr/bin/env bash\necho 'ss failed' >&2; exit 2\n"),
                    ("hy-smi", free_hysmi),
                ):
                    f = bin_b / name
                    f.write_text(body, encoding="utf-8", newline="\n")
                    f.chmod(f.stat().st_mode | stat.S_IEXEC)
                p_tcp = Path(td) / "tcp_empty"
                p_tcp6 = Path(td) / "tcp6_empty"
                p_dis6 = Path(td) / "dis6"
                p_tcp.write_text("", encoding="utf-8", newline="\n")
                p_tcp6.write_text("", encoding="utf-8", newline="\n")
                p_dis6.write_text("0\n", encoding="utf-8", newline="\n")
                env_b = dict(os.environ)
                env_b["PATH"] = str(bin_b) + (";" if os.name == "nt" else ":") + env_b.get("PATH", "")
                env_b["PROC_NET_TCP"] = p_tcp.as_posix()
                env_b["PROC_NET_TCP6"] = p_tcp6.as_posix()
                env_b["PROC_DISABLE_IPV6"] = p_dis6.as_posix()
                res_b = subprocess.run([bash, str(sp)], env=env_b, capture_output=True, text=True, check=False)
                self.assertEqual(res_b.returncode, 1, res_b.stdout + res_b.stderr)
                self.assertIn("STATE=cleanup_pending", res_b.stdout)
                self.assertIn("empty or malformed", res_b.stdout)

                # Isolated fault C: multi-line corrupted owner file (valid line 1 + garbage line 2) -> rejected
                owner_path.write_text(f"{full_id}|2026-12-22T20:00:00Z\ncorrupt-second-line\n", encoding="utf-8", newline="\n")
                bin_c = Path(td) / "bin_ok"
                bin_c.mkdir()
                for name, body in (
                    ("docker", f"#!/usr/bin/env bash\necho '{full_id}|exited|2026-12-22T20:00:00Z'\n"),
                    ("ss", "#!/usr/bin/env bash\nexit 0\n"),
                    ("hy-smi", free_hysmi),
                ):
                    f = bin_c / name
                    f.write_text(body, encoding="utf-8", newline="\n")
                    f.chmod(f.stat().st_mode | stat.S_IEXEC)
                env_c = dict(os.environ)
                env_c["PATH"] = str(bin_c) + (";" if os.name == "nt" else ":") + env_c.get("PATH", "")
                res_c = subprocess.run([bash, str(sp)], env=env_c, capture_output=True, text=True, check=False)
                self.assertEqual(res_c.returncode, 1, res_c.stdout)
                self.assertIn("malformed or multi-line owner record", res_c.stdout)

    def test_security_injection_traversal_duplicate_host_and_type_hardening(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. prefix=".." rejected
            p1 = Path(td) / "dotdot.toml"
            p1.write_text(make_deploy_toml(prefix=".."), encoding="utf-8")
            _, errs, _ = render.load(p1)
            self.assertTrue(any("deploy.prefix" in e for e in errs), errs)

            # 2. node alias with "../node" or newline rejected
            p2 = Path(td) / "bad_alias.toml"
            p2.write_text(
                make_deploy_toml(extra_nodes='[nodes."../evil"]\ntarget = "host-3"\nip = "198.51.100.3"'),
                encoding="utf-8",
            )
            _, errs2, _ = render.load(p2)
            self.assertTrue(any("节点别名非法" in e for e in errs2), errs2)

            # 3. duplicate physical host target/ip rejected
            p3 = Path(td) / "dup_host.toml"
            dup_toml = make_deploy_toml().replace('target   = "host-2"', 'target   = "host-1"').replace('ip       = "198.51.100.2"', 'ip       = "198.51.100.1"')
            p3.write_text(dup_toml, encoding="utf-8")
            _, errs3, _ = render.load(p3)
            self.assertTrue(any("重复指向同一 target" in e for e in errs3), errs3)
            self.assertTrue(any("重复使用同一业务 IP" in e for e in errs3), errs3)

            # 4. list argument injecting extra CLI flag --context-length rejected
            rc0, out0 = self._render_toml(td, make_deploy_toml())
            self.assertEqual(rc0, 0)
            params = json.loads((out0 / "params.json").read_text(encoding="utf-8"))
            params["instances"]["testpd_prefill_1"]["args"]["cuda-graph-bs"] = [1, 2, "--context-length", 65536]
            params_path = Path(td) / "inject.params.json"
            params_path.write_text(json.dumps(params), encoding="utf-8")
            p_base = Path(td) / "base_target.toml"
            p_base.write_text(make_deploy_toml(), encoding="utf-8")
            _, errs4, _ = render.load(p_base, params_path)
            self.assertTrue(any("额外 CLI 选项" in e for e in errs4), errs4)

            # 5. explicit purpose="target" without min_context_length rejected
            p5 = Path(td) / "no_min_ctx.toml"
            p5.write_text(make_deploy_toml(scenario_block='[scenario]\npurpose = "target"'), encoding="utf-8")
            _, errs5, _ = render.load(p5)
            self.assertTrue(any("min_context_length" in e for e in errs5), errs5)

            # 6. non-ASCII superscript digit "²" and list kv-cache-dtype produce clean errors, never crash
            p6 = Path(td) / "bad_types.toml"
            bad_types = (
                make_deploy_toml()
                .replace('"context-length" = 262144', '"context-length" = "²"', 1)
                .replace('"kv-cache-dtype" = "fp8_e4m3"', '"kv-cache-dtype" = ["auto"]', 1)
            )
            p6.write_text(bad_types, encoding="utf-8")
            _, errs6, _ = render.load(p6)
            self.assertTrue(any("context-length" in e for e in errs6), errs6)
            self.assertTrue(any("kv-cache-dtype" in e for e in errs6), errs6)

            # 7. Scalar arg injecting extra CLI flag (--disable-cuda-graph="--context-length=65536") rejected
            p7 = Path(td) / "scalar_inject.toml"
            p7.write_text(
                make_deploy_toml().replace('"disable-cuda-graph" = true', '"disable-cuda-graph" = "--context-length=65536"', 1),
                encoding="utf-8",
            )
            _, errs7, _ = render.load(p7)
            self.assertTrue(any("disable-cuda-graph" in e for e in errs7), errs7)

            # 8. Scoped IPv6 with space, invalid GID, huge target_concurrency, bogus allow_pd_mismatch rejected
            p8 = Path(td) / "bad_net_gid.toml"
            bad_ng = (
                make_deploy_toml(
                    scenario_block='[scenario]\npurpose = "target"\nmin_context_length = 262144\ntarget_concurrency = 999999999999\nallow_pd_mismatch = ["bogus"]',
                )
                .replace('ip       = "198.51.100.1"', 'ip       = "fe80::1%zone name"', 1)
                .replace('ROCSHMEM_IB_GID_INDEX = "0"', 'ROCSHMEM_IB_GID_INDEX = "x y"', 1)
            )
            p8.write_text(bad_ng, encoding="utf-8")
            _, errs8, _ = render.load(p8)
            self.assertTrue(any("scope(%)" in e for e in errs8), errs8)
            self.assertTrue(any("ROCSHMEM_IB_GID_INDEX" in e for e in errs8), errs8)
            self.assertTrue(any("target_concurrency" in e for e in errs8), errs8)
            self.assertTrue(any("allow_pd_mismatch" in e for e in errs8), errs8)

            # 9. Round 3 hardening: log-level="-h", kv-cache-dtype=true, router --port override,
            # model.dir="../outside", work_dir shell expansion all rejected
            p9 = Path(td) / "r3_hardening.toml"
            r3_bad = (
                make_deploy_toml()
                .replace('work_dir   = "/data0/deploy"', 'work_dir   = "/data0/$(id)"', 1)
                .replace('dir = "DeepSeek-V4-Flash"', 'dir = "../outside"', 1)
                .replace('"kv-cache-dtype" = "fp8_e4m3"', '"kv-cache-dtype" = true\n"log-level" = "-h"', 1)
                .replace('prefill_policy = "round_robin"\nextra_args     = []',
                         'prefill_policy = "round_robin"\nextra_args     = ["--port", "9999"]', 1)
            )
            p9.write_text(r3_bad, encoding="utf-8")
            _, errs9, _ = render.load(p9)
            joined9 = " | ".join(errs9)
            self.assertIn("Shell 展开", joined9)
            self.assertIn("model.dir", joined9)
            self.assertIn("kv-cache-dtype", joined9)
            self.assertIn("log-level", joined9)
            self.assertIn("router.extra_args", joined9)

    def test_isolated_owner_missing_capacity_none_and_cards_exit_code(self):
        import base64
        import os
        import shlex
        import stat
        import textwrap

        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._render_toml(td, make_deploy_toml())
            self.assertEqual(rc, 0)
            plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
            params = json.loads((out / "params.json").read_text(encoding="utf-8"))
            self.assertTrue(plan["render_id"])
            self.assertEqual(plan["render_id"], params["render_id"])
            self.assertEqual(len(plan["params_sha256"]), 64)

            # 1. stop_verify_cmd MUST NOT return STATE=released when owner file is missing
            stop_script_text = base64.b64decode(shlex.split(plan["nodes"][0]["stop_verify_cmd"])[-1].split()[1]).decode("utf-8")
            sp = Path(td) / "stop_verify.sh"
            sp.write_text(stop_script_text, encoding="utf-8", newline="\n")
            mock_bin = Path(td) / "mock_bin"
            mock_bin.mkdir()
            full_id = "1" * 64
            for name, body in (
                ("docker", f"#!/usr/bin/env bash\necho '{full_id}|exited|2026-12-22T20:00:00Z'\n"),
                ("ss", "#!/usr/bin/env bash\nexit 0\n"),
                ("hy-smi", textwrap.dedent("""\
                    #!/usr/bin/env bash
                    case "$*" in
                      *"--showmeminfo vram --json"*)
                        printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card1":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card2":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card3":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card4":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card5":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card6":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card7":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"}}'
                        ;;
                      *"--showpids"*)
                        echo "No KFD PIDs currently running"
                        ;;
                    esac
                """)),
            ):
                f = mock_bin / name
                f.write_text(body, encoding="utf-8", newline="\n")
                f.chmod(f.stat().st_mode | stat.S_IEXEC)
            env = dict(os.environ)
            env["PATH"] = str(mock_bin) + (";" if os.name == "nt" else ":") + env.get("PATH", "")
            r_no_owner = subprocess.run([bash, str(sp)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(r_no_owner.returncode, 1, r_no_owner.stdout + r_no_owner.stderr)
            self.assertIn("missing owner record", r_no_owner.stdout)
            self.assertIn("STATE=cleanup_pending", r_no_owner.stdout)

            # 2. cards_check_cmd exits 1 on BUSY and 2 on UNKNOWN
            cards_text = base64.b64decode(shlex.split(plan["nodes"][0]["cards_check_cmd"])[-1].split()[1]).decode("utf-8")
            cp = Path(td) / "cards.sh"
            cp.write_text(cards_text, encoding="utf-8", newline="\n")
            busy_bin = Path(td) / "busy_bin"
            busy_bin.mkdir()
            hf = busy_bin / "hy-smi"
            hf.write_text(textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmeminfo vram --json"*)
                    printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"50000"}}'
                    ;;
                  *"--showpids"*)
                    echo "No KFD PIDs currently running"
                    ;;
                esac
            """), encoding="utf-8", newline="\n")
            hf.chmod(hf.stat().st_mode | stat.S_IEXEC)
            env_b = dict(os.environ)
            env_b["PATH"] = str(busy_bin) + (";" if os.name == "nt" else ":") + env_b.get("PATH", "")
            r_busy = subprocess.run([bash, str(cp)], env=env_b, capture_output=True, text=True, check=False)
            self.assertEqual(r_busy.returncode, 1, r_busy.stdout + r_busy.stderr)

            # 3. preflight_cmd exits non-zero when FAIL > 0
            pf_text = base64.b64decode(shlex.split(plan["nodes"][0]["preflight_cmd"])[-1].split()[1]).decode("utf-8")
            pfp = Path(td) / "preflight.sh"
            pfp.write_text(pf_text, encoding="utf-8", newline="\n")
            r_pf = subprocess.run([bash, str(pfp)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(r_pf.returncode, 1, r_pf.stdout + r_pf.stderr)

            # 4. log_capacity_cmd rejects =None, single-line ServerArgs, multiline ServerArgs, and non-ctx model_config
            cap_cmd = plan["instances"][0]["members"][0]["log_capacity_cmd"]
            inner = shlex.split(cap_cmd)[-1]
            fake_log = Path(td) / "server.log"
            inner_local = inner.replace("/data0/deploy/testpd/logs/testpd_prefill_1.log", fake_log.as_posix())
            for bad_line in (
                "ServerArgs(context_length=None, max_total_num_tokens=None)\n",
                "ServerArgs(context_length=262144, max_total_num_tokens=524288)\n",
                "ServerArgs(\n  context_length=262144,\n  max_total_num_tokens=524288\n)\n",
                "model_config loaded in 3s\nKV Cache is allocated. #tokens: 524288\n",
            ):
                fake_log.write_text(bad_line, encoding="utf-8", newline="\n")
                r_bad = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
                self.assertEqual(r_bad.returncode, 2, f"must reject {bad_line!r}: {r_bad.stdout}")
                self.assertIn("CAPACITY_STATUS=INCONCLUSIVE", r_bad.stdout)

            # Real runtime numeric context_len (including spaced `=`) + KV Cache line containing fp8_e4m3 digits passes with rc=0
            fake_log.write_text(
                "model_config context_len = 262144\nKV Cache is allocated (fp8_e4m3). #tokens: 524288\nhicache_attached=True\n",
                encoding="utf-8", newline="\n",
            )
            r_ok = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertIn("CAPACITY_STATUS=EXTRACTED", r_ok.stdout)
            self.assertIn("observed_kv_tokens=524288", r_ok.stdout)

            # Truncated 64K context or tiny KV cache under target min_context_length=262144 MUST fail (rc=1)
            fake_log.write_text(
                "model_config context_len=65536\nKV Cache is allocated. #tokens: 8192\n",
                encoding="utf-8", newline="\n",
            )
            r_trunc = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
            self.assertEqual(r_trunc.returncode, 1, r_trunc.stdout + r_trunc.stderr)
            self.assertIn("CAPACITY_STATUS=FAIL_THRESHOLD", r_trunc.stdout)

            # GJ1-P0-02: later max_total_num_tokens ceiling MUST NOT overwrite actual KV allocation;
            # valid comma-grouped thousands (262,144) parsed cleanly; malformed (262,14) or conflicting markers -> INCONCLUSIVE (rc=2)
            fake_log.write_text(
                "model_config context_len=262144\nKV Cache is allocated. #tokens: 65536\nmax_total_num_tokens=262144\n",
                encoding="utf-8", newline="\n",
            )
            r_override = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
            self.assertEqual(r_override.returncode, 1, r_override.stdout + r_override.stderr)
            self.assertIn("CAPACITY_STATUS=FAIL_THRESHOLD", r_override.stdout)
            self.assertIn("observed_kv_tokens=65536", r_override.stdout)
            self.assertIn("kv_source=actual_alloc", r_override.stdout)

            fake_log.write_text(
                "model_config context_len=262,144\nKV Cache is allocated. #tokens: 262,144\n",
                encoding="utf-8", newline="\n",
            )
            r_comma = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
            self.assertEqual(r_comma.returncode, 0, r_comma.stdout + r_comma.stderr)
            self.assertIn("CAPACITY_STATUS=EXTRACTED", r_comma.stdout)
            self.assertIn("observed_kv_tokens=262144", r_comma.stdout)

            fake_log.write_text(
                "model_config context_len=262144\nKV Cache is allocated. #tokens: 262,14\n",
                encoding="utf-8", newline="\n",
            )
            r_badnum = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
            self.assertEqual(r_badnum.returncode, 2, r_badnum.stdout + r_badnum.stderr)
            self.assertIn("CAPACITY_STATUS=INCONCLUSIVE", r_badnum.stdout)

            fake_log.write_text(
                "model_config context_len=262144\nKV Cache is allocated. #tokens: 65536\nKV Cache is allocated. #tokens: 524288\n",
                encoding="utf-8", newline="\n",
            )
            r_conf = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
            self.assertEqual(r_conf.returncode, 2, r_conf.stdout + r_conf.stderr)
            self.assertIn("CAPACITY_STATUS=INCONCLUSIVE", r_conf.stdout)
            self.assertIn("conflicting_kv_alloc_markers", r_conf.stdout)

            # GJ1-P0-02 R2: field-separator commas, malformed actual alloc + ceiling, zero alloc + ceiling,
            # mixed valid + malformed actual alloc, and config_cap-only under target min_ctx
            for lbl, body, exp_rc, exp_tok in (
                ("field_comma_fail", "context_len=262144\nKV Cache is allocated. #tokens: 65536, dtype=fp8\nmax_total_num_tokens=262144\n", 1, "observed_kv_tokens=65536"),
                ("field_comma_ksize", "context_len=262144\nKV Cache is allocated. #tokens: 65536, K size: 1.2 GB, V size: 1.2 GB\nmax_total_num_tokens=262144\n", 1, "observed_kv_tokens=65536"),
                ("thousands_plus_field_comma", "context_len=262144\nKV Cache is allocated. #tokens: 262,144, dtype=fp8\nmax_total_num_tokens=262144\n", 0, "observed_kv_tokens=262144"),
                ("malformed_actual_plus_cap", "context_len=262144\nKV Cache is allocated. #tokens: 262,14\nmax_total_num_tokens=262144\n", 2, "malformed_actual_kv_marker"),
                ("zero_actual_plus_cap", "context_len=262144\nKV Cache is allocated. #tokens: 0\nmax_total_num_tokens=262144\n", 2, "malformed_actual_kv_marker"),
                ("valid_then_malformed_actual", "context_len=262144\nKV Cache is allocated. #tokens: 262144\nKV Cache is allocated. #tokens: 262,14\n", 2, "malformed_actual_kv_marker"),
                ("cap_only_under_target", "context_len=262144\nmax_total_num_tokens=262144\n", 2, "only_config_cap_without_actual_kv_alloc"),
                ("negative_gpu_kv", "context_len=262144\nGPU KV cache size: -262144 tokens\n", 2, "malformed_actual_kv_marker"),
                ("na_tokens_same_line_cap", "context_len=262144\nKV Cache is allocated. #tokens N/A, max_total_num_tokens=262144\n", 2, "malformed_actual_kv_marker"),
                ("valid_gpu_kv_size", "context_len=262144\nGPU KV cache size: 524,288 tokens\n", 0, "observed_kv_tokens=524288"),
            ):
                fake_log.write_text(body, encoding="utf-8", newline="\n")
                rr = subprocess.run([bash, "-c", inner_local], capture_output=True, text=True, check=False)
                self.assertEqual(rr.returncode, exp_rc, f"{lbl}: rc={rr.returncode} out={rr.stdout} err={rr.stderr}")
                self.assertIn(exp_tok, rr.stdout, f"{lbl}: {rr.stdout}")

            # R3-P1-02: render.py rejects list/string/bool/non-positive page-size inside existing [args.prefill] with explicit message
            base_toml = make_deploy_toml()
            self.assertIn("[args.prefill]\n", base_toml)
            for bad_ps, exp_msg in (
                ("[64]", "--page-size 必须是正整数"),
                ('"64"', "--page-size 必须是正整数"),
                ("true", "--page-size 是值参数"),
                ("0", "--page-size 必须是正整数"),
                ("-1", "--page-size 必须是正整数"),
            ):
                t_bad = base_toml.replace("[args.prefill]\n", f"[args.prefill]\npage-size = {bad_ps}\n", 1)
                cfg_p = Path(td) / f"ps_{abs(hash(bad_ps))}.toml"
                cfg_p.write_text(t_bad, encoding="utf-8", newline="\n")
                res_ps = subprocess.run(
                    [sys.executable, "-B", str(SCRIPTS_DIR / "render.py"), str(cfg_p), "-o", str(Path(td) / f"ps_out_{abs(hash(bad_ps))}")],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                )
                self.assertNotEqual(res_ps.returncode, 0, f"must reject page-size={bad_ps}")
                self.assertIn(exp_msg, res_ps.stdout + res_ps.stderr, f"page-size={bad_ps}")

            # Producer -> consumer parity: valid integer page-size=64 renders cleanly and cache_probe detects 64 -> PARTIAL (not HIT)
            t_ps64 = base_toml.replace("[args.prefill]\n", "[args.prefill]\npage-size = 64\n", 1).replace(
                "[args.decode]\n", "[args.decode]\npage-size = 64\n", 1
            )
            ps64_td = Path(td) / "ps64_run"
            ps64_td.mkdir()
            rc_ps64, out_ps64 = self._render_toml(str(ps64_td), t_ps64)
            self.assertEqual(rc_ps64, 0)
            import importlib.util
            cp_path = SKILL_DIR.parent / "prefix-cache-probe" / "scripts" / "cache_probe.py"
            if cp_path.is_file():
                spec_cp = importlib.util.spec_from_file_location("cp_e2e", cp_path)
                cp_mod = importlib.util.module_from_spec(spec_cp)
                spec_cp.loader.exec_module(cp_mod)
                ep_info = cp_mod.parse_plan_endpoint(str(out_ps64 / "plan.json"))
                self.assertEqual(ep_info["detected_page"], 64)
                self.assertEqual(cp_mod.verdict(None, 256, 448, ep_info["detected_page"], case="repeat"), "PARTIAL")

            def _posix(p: Path) -> str:
                s = p.as_posix()
                if os.name == "nt" and len(s) >= 2 and s[1] == ":":
                    return "/" + s[0].lower() + s[2:]
                return s

            # 5. flush_cache_check_cmd requires workers_flushed == expected_workers (rejects {"status":"ok"} without count)
            flush_inner = shlex.split(plan["router"]["flush_cache_check_cmd"])[-1]
            for bad_body in (
                "not-json", "{}", '{"ok":false}', '{"success":false}', '{"status":"ok"}',
                '{"workers_flushed":1}', '{"error":"not supported"}', '{"message":"not implemented"}',
            ):
                fb_bin = Path(td) / f"fb_{abs(hash(bad_body))}"
                fb_bin.mkdir()
                write_curl = fb_bin / "curl"
                write_curl.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n200' '{bad_body}'\n", encoding="utf-8", newline="\n")
                write_curl.chmod(write_curl.stat().st_mode | stat.S_IEXEC)
                rf = subprocess.run(
                    [bash, "-c", f'export PATH="{_posix(fb_bin)}:$PATH"; {flush_inner}'],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(rf.returncode, 0, f"flush must reject {bad_body!r}: {rf.stdout}")
                self.assertNotIn("000 failed=http_status", rf.stdout, "mock curl must run instead of real network curl")

            # Valid workers_flushed == 2 passes
            ok_fb = Path(td) / "fb_ok"
            ok_fb.mkdir()
            write_curl_ok = ok_fb / "curl"
            write_curl_ok.write_text('#!/usr/bin/env bash\nprintf \'{"workers_flushed":2}\\n200\'\n', encoding="utf-8", newline="\n")
            write_curl_ok.chmod(write_curl_ok.stat().st_mode | stat.S_IEXEC)
            rf_ok = subprocess.run(
                [bash, "-c", f'export PATH="{_posix(ok_fb)}:$PATH"; {flush_inner}'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rf_ok.returncode, 0, rf_ok.stdout + rf_ok.stderr)
            self.assertIn("200 ok", rf_ok.stdout)

            # 5a. workers_check_cmd rejects substring port match, unhealthy_workers lists, string false, starting, and unhealthy status
            wc_inner = shlex.split(plan["router"]["workers_check_cmd"])[-1]
            for label, body, expect_ok in (
                ("substring_port", '{"workers":["http://198.51.100.1:100150","http://198.51.100.2:100160"]}', False),
                ("unhealthy_workers_list", '{"workers":[],"unhealthy_workers":["http://198.51.100.1:10015","http://198.51.100.2:10016"]}', False),
                ("string_false_health", '{"workers":[{"url":"http://198.51.100.1:10015","is_healthy":"false"},{"url":"http://198.51.100.2:10016","is_healthy":true}]}', False),
                ("starting_status", '{"workers":[{"url":"http://198.51.100.1:10015","status":"starting"},{"url":"http://198.51.100.2:10016","status":"healthy"}]}', False),
                ("unhealthy_worker", '{"workers":[{"url":"http://198.51.100.1:10015","status":"unhealthy"},{"url":"http://198.51.100.2:10016","status":"healthy"}]}', False),
                ("exact_healthy", '{"workers":[{"url":"http://198.51.100.1:10015","status":"healthy"},{"url":"http://198.51.100.2:10016","status":"healthy"}]}', True),
            ):
                wb = Path(td) / f"wc_{label}"
                wb.mkdir()
                wc_curl = wb / "curl"
                wc_curl.write_text(f"#!/usr/bin/env bash\nprintf '%s' '{body}'\n", encoding="utf-8", newline="\n")
                wc_curl.chmod(wc_curl.stat().st_mode | stat.S_IEXEC)
                rw = subprocess.run(
                    [bash, "-c", f'export PATH="{_posix(wb)}:$PATH"; {wc_inner}'],
                    capture_output=True, text=True, check=False,
                )
                if expect_ok:
                    self.assertEqual(rw.returncode, 0, f"{label}: {rw.stdout}{rw.stderr}")
                    self.assertIn("registered", rw.stdout)
                else:
                    self.assertNotEqual(rw.returncode, 0, f"{label} must fail: {rw.stdout}")

            # 5c. cards_check_cmd accepts real rocm-smi/hy-smi banners and emits SUMMARY free= busy= unknown=
            rocm_bin = Path(td) / "rocm_banner_bin"
            rocm_bin.mkdir()
            rhf = rocm_bin / "hy-smi"
            rhf.write_text(textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmeminfo vram --json"*)
                    printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card1":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card2":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card3":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card4":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card5":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card6":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card7":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"}}'
                    ;;
                  *"--showpids"*)
                    cat <<'OUT'
                ========================= ROCm System Management Interface =========================
                ================================= KFD Processes =================================
                KFD process information:
                PID     PROCESS NAME    GPU(s)  VRAM USED       SDMA USED       CU OCCUPANCY
                9999    failover_worker 1       52428800        0               UNKNOWN
                =============================== End of ROCm SMI Log ================================
                OUT
                    ;;
                  *"--showpidgpus"*)
                    cat <<'OUT'
                ========================= ROCm System Management Interface =========================
                ================================= KFD Processes =================================
                KFD process information:
                PID 9999 is using 1 DRM device(s):
                8
                =============================== End of ROCm SMI Log ================================
                OUT
                    ;;
                esac
            """), encoding="utf-8", newline="\n")
            rhf.chmod(rhf.stat().st_mode | stat.S_IEXEC)
            env_rb = dict(os.environ)
            env_rb["PATH"] = str(rocm_bin) + (";" if os.name == "nt" else ":") + env_rb.get("PATH", "")
            r_rb = subprocess.run([bash, str(cp)], env=env_rb, capture_output=True, text=True, check=False)
            self.assertEqual(r_rb.returncode, 0, r_rb.stdout + r_rb.stderr)
            self.assertIn("SUMMARY free=8 busy=0 unknown=0", r_rb.stdout)

            # 5b. final_curl_validate_cmd embedded Python snippet MUST compile & execute cleanly under python -O,
            # and reject empty string, whitespace-only string, and non-text objects (GJ1-P1-08)
            val_inner = shlex.split(plan["final_curl_validate_cmd"])[-1]
            py_code = shlex.split(val_inner)[-1]
            for good_payload in (
                '{"choices":[{"message":{"content":"hi"}}]}',
                '{"choices":[{"message":{"content":"","reasoning_content":"thinking"}}]}',
            ):
                r_vok = subprocess.run(
                    [sys.executable, "-O", "-c", py_code],
                    input=good_payload,
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(r_vok.returncode, 0, f"{good_payload}: {r_vok.stderr}")
                self.assertIn("response_ok", r_vok.stdout)
            for bad_payload in (
                '{"choices":[{"message":{"content":""}}]}',
                '{"choices":[{"message":{"content":"   \\n\\t  "}}]}',
                '{"choices":[{"message":{"content":{"unexpected":1}}}]}',
                '{"choices":[{"message":{"reasoning_content":["not-str"]}}]}',
                'not-json',
            ):
                r_vbad = subprocess.run(
                    [sys.executable, "-O", "-c", py_code],
                    input=bad_payload,
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(r_vbad.returncode, 0, f"must reject {bad_payload!r}: {r_vbad.stdout}")

            # 6. stop.sh rejects missing .pgid.snapshot and START_TICKS=unknown
            stop_sh = out / "scripts" / "stop.sh"
            dd_local = Path(td) / "dd_stop"
            (dd_local / "run").mkdir(parents=True)
            stop_local = Path(td) / "stop_local.sh"
            stop_local.write_text(
                stop_sh.read_text(encoding="utf-8").replace("/data0/deploy/testpd", dd_local.as_posix()),
                encoding="utf-8", newline="\n",
            )
            (dd_local / "run" / "comp.pid").write_text("12345\n", encoding="utf-8", newline="\n")
            r_nosnap = subprocess.run([bash, str(stop_local), "comp"], capture_output=True, text=True, check=False)
            self.assertNotEqual(r_nosnap.returncode, 0, r_nosnap.stdout + r_nosnap.stderr)
            (dd_local / "run" / "comp.pgid.snapshot").write_text(
                "PGID=12345|START_TICKS=unknown|STARTED_AT=garbage\n", encoding="utf-8", newline="\n"
            )
            r_badsnap = subprocess.run([bash, str(stop_local), "comp"], capture_output=True, text=True, check=False)
            self.assertNotEqual(r_badsnap.returncode, 0, r_badsnap.stdout + r_badsnap.stderr)

            # 7. stop.sh handles dead leader (/proc/$PGID/stat missing) + live orphan member in pgrp==PGID
            fake_proc = Path(td) / "fake_proc"
            (fake_proc / "1").mkdir(parents=True)
            (fake_proc / "1" / "stat").write_text("1 (init) S 0 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 10\n", encoding="utf-8", newline="\n")
            (fake_proc / "5555").mkdir(parents=True)
            # Linux /proc/<pid>/stat: 3=state($1) 4=ppid($2) 5=pgrp($3)=4444 ... 21=itrealvalue($19)=0 22=starttime($20)=250 >= SNAP_TICKS=200
            (fake_proc / "5555" / "stat").write_text(
                "5555 (python3) S 1 4444 4444 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 250 0\n",
                encoding="utf-8", newline="\n",
            )
            (dd_local / "run" / "orphan.pid").write_text("4444\n", encoding="utf-8", newline="\n")
            (dd_local / "run" / "orphan.pgid.snapshot").write_text(
                "PGID=4444|START_TICKS=200|STARTED_AT=2026-12-22T20:00:00Z\n",
                encoding="utf-8", newline="\n",
            )
            # Wrap stop_local with a bash function overriding builtin kill to simulate live pgrp -4444 exiting on SIGTERM
            state_f = Path(td) / "orphan_killed"
            driver = textwrap.dedent(f"""\
                export PROC_ROOT="{_posix(fake_proc)}"
                STATE="{_posix(state_f)}"
                kill() {{
                  if [[ $1 == "-0" ]]; then
                    if [[ -f "$STATE" ]]; then echo "bash: kill: (-4444) - No such process" >&2; return 1; fi
                    return 0
                  fi
                  if [[ $1 == "-TERM" && $3 == "-4444" ]]; then
                    touch "$STATE"
                    return 0
                  fi
                  return 0
                }}
                export -f kill
                source "{_posix(stop_local)}" orphan
            """)
            r_orph = subprocess.run([bash, "-c", driver], capture_output=True, text=True, check=False)
            self.assertEqual(r_orph.returncode, 0, r_orph.stdout + r_orph.stderr)
            self.assertTrue(state_f.exists(), "stop.sh must send SIGTERM to orphaned GPU worker group when leader died")
            self.assertIn("orphan stopped", r_orph.stdout)


if __name__ == "__main__":
    unittest.main()
