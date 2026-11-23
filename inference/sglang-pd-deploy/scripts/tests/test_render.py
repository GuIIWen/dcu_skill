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
        'ip       = "<节点1业务IP>"': 'ip       = "10.0.0.1"',
        'target   = "<目标节点2>"': 'target   = "host-2"',
        'ip       = "<节点2业务IP>"': 'ip       = "10.0.0.2"',
        'ref = "<镜像仓库>/sglang:<版本标签>"': 'ref = "registry.example/sglang:0.5.18"',
        'work_dir   = "/data/<部署目录>"': 'work_dir   = "/data0/deploy"',
        'model_root = "/data/<模型根目录>"': 'model_root = "/data0/models"',
        'dir = "<模型子目录>"': 'dir = "DeepSeek-V4-Flash"',
    }
    for old, new in replacements.items():
        assert old in text, f"template anchor missing: {old}"
        text = text.replace(old, new, 1)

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
            self.assertEqual(plan["served_model_name"], "DeepSeek-V4-Flash")
            self.assertEqual(plan["router"]["url"], "http://10.0.0.1:30000")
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
        extra_n3 = '[nodes.n3]\ntarget = "host-3"\nip = "10.0.0.3"'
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


if __name__ == "__main__":
    unittest.main()
