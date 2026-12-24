#!/usr/bin/env python3
"""Offline tests for repo-level scripts/manage.py; stdlib only."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(SCRIPTS_DIR))
import manage  # noqa: E402


class ManageTests(unittest.TestCase):
    def test_discover_skills_finds_all_ten(self):
        skills = manage.discover_skills(REPO_ROOT)
        names = [s["name"] for s in skills]
        self.assertEqual(len(skills), 10)
        self.assertIn("node-setup", names)
        self.assertIn("dcu-serve-deploy", names)
        self.assertIn("sglang-pd-deploy", names)
        self.assertIn("prefix-cache-probe", names)
        self.assertIn("experiment-manifest", names)
        self.assertIn("regression-evidence", names)
        self.assertNotIn("claude-mem-observer-ops", names)
        # Every skill now has unit tests and a parsed metadata.version
        for s in skills:
            self.assertTrue(s["has_tests"], f"{s['name']} missing unit tests")
            self.assertTrue(s["fm"].get("version"), f"{s['name']} missing metadata.version")

    def test_profile_selection_and_unknown_skill_error(self):
        all_skills = manage.discover_skills(REPO_ROOT)
        infra = [s["name"] for s in manage.select_skills(all_skills, "infra", [])]
        methodology = [s["name"] for s in manage.select_skills(all_skills, "methodology", [])]
        benchmark = [s["name"] for s in manage.select_skills(all_skills, "benchmark", [])]
        self.assertEqual(set(infra), {"node-setup", "dcu-serve-deploy", "sglang-pd-deploy"})
        self.assertEqual(set(methodology), {
            "precision-triage", "prefix-cache-probe", "experiment-manifest", "regression-evidence", "token-ledger"
        })
        self.assertEqual(set(benchmark), {"aider-benchmark", "swe-bench-run"})
        # Three semantic tiers form an exact disjoint partition of all discovered skills
        self.assertEqual(len(infra) + len(methodology) + len(benchmark), len(all_skills))
        self.assertEqual(set(infra) | set(methodology) | set(benchmark), {s["name"] for s in all_skills})
        dcu = [s["name"] for s in manage.select_skills(all_skills, "dcu", [])]
        self.assertEqual(set(dcu), {"node-setup", "dcu-serve-deploy", "sglang-pd-deploy", "precision-triage"})
        ev = [s["name"] for s in manage.select_skills(all_skills, "eval", [])]
        self.assertEqual(len(ev), 6)
        with self.assertRaises(ValueError):
            manage.select_skills(all_skills, "all", ["does-not-exist"])

    def test_export_manifest_includes_digests_and_metadata(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "manifest.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = manage.main(["export-manifest", "--out", str(out_path)])
            self.assertEqual(rc, 0)
            data = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(data["skill_count"], 10)
            by_name = {s["name"]: s for s in data["skills"]}
            self.assertEqual(by_name["dcu-serve-deploy"]["tier"], "infra")
            self.assertTrue(by_name["dcu-serve-deploy"]["digest"].startswith("sha256:"))
            self.assertEqual(by_name["sglang-pd-deploy"]["tier"], "infra")
            self.assertEqual(by_name["sglang-pd-deploy"]["upstream_visibility"], "internal")
            self.assertEqual(by_name["experiment-manifest"]["tier"], "methodology")
            self.assertEqual(by_name["aider-benchmark"]["tier"], "benchmark")
            for s in data["skills"]:
                self.assertEqual(s["license"], "LicenseRef-MITNC-1.0", f"unexpected license for {s['name']}")

    def test_install_dry_run_and_legacy_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "skills"
            # Seed legacy files in target before upgrading
            legacy_pd = target / "sglang-pd-deploy"
            legacy_pd.mkdir(parents=True)
            (legacy_pd / "render.py").write_text("# old", encoding="utf-8")
            legacy_aider = target / "aider-benchmark" / "configs"
            legacy_aider.mkdir(parents=True)
            (legacy_aider / "think600.yml").write_text("old", encoding="utf-8")

            # Dry run must not remove legacy files or install new files
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_dry = manage.main([
                    "install", "--skill", "sglang-pd-deploy", "--skill", "aider-benchmark",
                    "--target", str(target), "--dry-run",
                ])
            self.assertEqual(rc_dry, 0)
            self.assertTrue((legacy_pd / "render.py").is_file())
            self.assertTrue(legacy_aider.is_dir())
            self.assertFalse((legacy_pd / "scripts" / "render.py").exists())

            # Real install copies new structure and cleans legacy paths
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc = manage.main([
                    "install", "--skill", "sglang-pd-deploy", "--skill", "aider-benchmark",
                    "--target", str(target),
                ])
            self.assertEqual(rc, 0)
            self.assertTrue((legacy_pd / "scripts" / "render.py").is_file())
            self.assertFalse((legacy_pd / "render.py").exists())
            self.assertTrue((target / "aider-benchmark" / "assets" / "model-settings.example.yml").is_file())
            self.assertFalse(legacy_aider.exists())
            self.assertFalse(any(p.name == "__pycache__" for p in target.rglob("*")))

    def test_check_repo_passes_cleanly(self):
        errors = manage.check_repo(REPO_ROOT)
        self.assertEqual(errors, [], "repo check errors:\n" + "\n".join(errors))
        for grp in ("deploy", "inference", "eval"):
            self.assertTrue((REPO_ROOT / grp / "README.md").is_file(), f"missing {grp}/README.md")

    def test_registry_mutation_matrix_rejected(self):
        import copy
        import json
        skills = manage.discover_skills(REPO_ROOT)
        base_reg, err = manage.load_registry(REPO_ROOT)
        self.assertIsNone(err)
        self.assertEqual(manage.validate_registry(base_reg, skills), [])

        mutations = [
            ("bool_schema", lambda r: r.__setitem__("schema_version", True)),
            ("bad_tier", lambda r: r["skills"][0].__setitem__("tier", "unknown")),
            ("tier_profile_mismatch", lambda r: r["skills"][0].__setitem__("tier", "benchmark")),
            ("bad_upstream_vis", lambda r: r["skills"][0].__setitem__("upstream_visibility", "secret")),
            ("blank_license", lambda r: r["skills"][0].__setitem__("license", "   ")),
            ("non_str_owner", lambda r: r["skills"][0].__setitem__("owner", 123)),
            ("missing_local_patch", lambda r: r["skills"][0].pop("local_patch")),
        ]
        for label, fn in mutations:
            with self.subTest(mutation=label):
                mut = copy.deepcopy(base_reg)
                fn(mut)
                errs = manage.validate_registry(mut, skills)
                self.assertTrue(errs, f"expected registry validation error for {label}")

    def test_leak_scanner_precision_and_recall(self):
        # Must NOT false-positive on partial/out-of-range numbers or RFC 5737 test nets
        clean = "version 10.2.3 and bogus 10.999.888.1 and test-net 198.51.100.1 and docs 2001:db8::1\n"
        self.assertEqual(manage._scan_leaks_in_text(clean, Path("sample.md")), [])

        # # leak-scan-ignore must NOT exempt non-test docs, and NEVER exempt high-confidence sk-/ghp_/AKIA keys
        self.assertTrue(
            manage._scan_leaks_in_text(
                "Authorization: Bearer REAL_LIVE_SECRET_KEY_12345  # leak-scan-ignore\n",
                Path("docs/foo.md"),
            ),
            "# leak-scan-ignore must not exempt arbitrary markdown docs",
        )
        fake_sk = "sk-" + "A1b2C3d4E5f6G7h8I9j0"
        self.assertTrue(
            manage._scan_leaks_in_text(
                f"{fake_sk}  # leak-scan-ignore\n",
                Path("scripts/tests/test_dummy.py"),
            ),
            "high-confidence credential prefix must never be exempted even in test files",
        )

        # Must catch RFC1918 IPv4, IPv6 ULA, internal domains, cluster aliases (case-insensitive), and Bearer creds
        samples = [
            "ip 10.2.3.4",  # leak-scan-ignore
            "ip 172.31.0.1",  # leak-scan-ignore
            "ip 192.168.2.3",  # leak-scan-ignore
            "ula fd12::1",  # leak-scan-ignore
            "host.corp.internal",  # leak-scan-ignore
            "node nmz12",  # leak-scan-ignore
            "node BW61",  # leak-scan-ignore
            "user SongJ",  # leak-scan-ignore
            "Authorization: Bearer EXAMPLE_TOKEN",  # leak-scan-ignore
        ]
        for text in samples:
            with self.subTest(sample=text):
                hits = manage._scan_leaks_in_text(text + "\n", Path("sample.md"))
                self.assertTrue(hits, f"expected leak hit for {text!r}")
                # Credential hit must be redacted (never echo secret value)
                if "EXAMPLE_TOKEN" in text:
                    self.assertNotIn("EXAMPLE_TOKEN", " ".join(hits))

    def test_markdown_link_checker_titles_refs_anchors_and_root_escape(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "target.md").write_text("# Valid Heading\n\nBody\n", encoding="utf-8", newline="\n")
            doc = root / "doc.md"
            doc.write_text(
                '# Top\n\n'
                '[ok-title](target.md "Some (Paren) Title")\n'
                '[ok-paren-title](target.md (Alt Title))\n'
                '[ok-anchor](target.md#valid-heading)\n'
                '[bad-anchor](#missing-heading)\n'
                '[bad-target-anchor](target.md#nope)\n'
                '[bad-ref][r1]\n'
                '[r1]\n'
                '[escape](../)\n\n'
                '[r1]: does-not-exist.md\n',
                encoding="utf-8", newline="\n",
            )
            errs = []
            manage._check_markdown_links(doc, root, errs, {})
            joined = "\n".join(errs)
            self.assertNotIn("target.md \"Some Title\"", joined)
            self.assertNotIn("valid-heading", joined)
            self.assertIn("#missing-heading", joined)
            self.assertIn("target.md#nope", joined)
            self.assertIn("does-not-exist.md", joined)
            self.assertIn("escapes repository root", joined)

    def test_install_rejects_overlapping_dest_and_export_manifest_includes_registry_sha(self):
        import json
        skills = manage.discover_skills(REPO_ROOT)
        sk = skills[0]
        # Refusing overlapping source/dest
        with self.assertRaises(ValueError):
            manage.install_skill(sk, sk["path"].parent, clean_legacy=False, dry_run=True)

        # Refusing symlink/junction destination even when mocked (works without Windows SeCreateSymbolicLinkPrivilege)
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "skills"
            target.mkdir()
            (target / sk["name"]).mkdir()
            orig_is_link = manage._is_link_or_junction
            try:
                manage._is_link_or_junction = lambda p: p == (target / sk["name"])
                with self.assertRaises(ValueError):
                    manage.install_skill(sk, target, clean_legacy=True, dry_run=False)
            finally:
                manage._is_link_or_junction = orig_is_link

        # export-manifest includes registry_sha256, license_sha256, and skill digest covers delivered LICENSE
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = manage.main(["export-manifest"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["registry_sha256"].startswith("sha256:"))
        self.assertTrue(data["license_sha256"].startswith("sha256:"))
        self.assertTrue(all(item.get("includes_license") is True for item in data["skills"]))
        # Standalone install delivers root LICENSE byte-identically and digest changes if LICENSE changes
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "skills"
            res_inst = manage.install_skill(sk, target, clean_legacy=True, dry_run=False, repo_root=REPO_ROOT)
            self.assertTrue(res_inst["includes_license"])
            inst_lic = target / sk["name"] / "LICENSE"
            self.assertTrue(inst_lic.is_file(), "installed standalone skill must include LICENSE")
            self.assertEqual(inst_lic.read_bytes(), (REPO_ROOT / "LICENSE").read_bytes())
            alt_lic = Path(td) / "ALT_LICENSE"
            alt_lic.write_text("Different License\n", encoding="utf-8", newline="\n")
            d1 = manage.compute_skill_digest(sk["path"], root_license=REPO_ROOT / "LICENSE")
            d2 = manage.compute_skill_digest(sk["path"], root_license=alt_lic)
            self.assertNotEqual(d1, d2)

            # Deleting Section 2 body while keeping Section 1's reference to 'Section 2' MUST fail check, install, and export
            fake_repo = Path(td) / "gutted_repo"
            fake_repo.mkdir()
            orig_lic_lines = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
            gutted = "\n".join(orig_lic_lines[:22] + orig_lic_lines[80:]) + "\n"
            self.assertIn("Section 2", gutted)  # Section 1 still references Section 2
            (fake_repo / "LICENSE").write_text(gutted, encoding="utf-8", newline="\n")
            _, _, lic_errs = manage._validate_root_license(fake_repo)
            self.assertTrue(lic_errs, "gutted Section 2 body must fail _validate_root_license")
            with self.assertRaises(ValueError):
                manage.install_skill(sk, Path(td) / "skills_gutted", clean_legacy=True, dry_run=True, repo_root=fake_repo)

    def test_list_profile_filter_and_all_skipped_suite_fails_by_default(self):
        # 1. list --profile infra shows only the 3 infra skills (both deploy skills + node-setup) and prints profile column
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = manage.main(["list", "--profile", "infra"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Showing 3/10 skills (profile=infra)", out)
        self.assertIn("dcu-serve-deploy", out)
        self.assertIn("sglang-pd-deploy", out)
        self.assertNotIn("aider-benchmark", out)

        # 2. All-skipped test suite MUST fail cmd_test unless --allow-all-skipped is set
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tdir = root / "scripts" / "tests"
            tdir.mkdir(parents=True)
            (tdir / "test_all_skip.py").write_text(
                "import unittest\nclass S(unittest.TestCase):\n"
                "    def test_one(self): self.skipTest('missing bash')\n",
                encoding="utf-8", newline="\n",
            )
            buf_f, err_f = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_f), contextlib.redirect_stderr(err_f):
                rc_fail = manage.main(["--repo-root", str(root), "test"])
            self.assertEqual(rc_fail, 1)
            self.assertIn("SKIPPED", buf_f.getvalue())

            buf_ok, err_ok = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_ok), contextlib.redirect_stderr(err_ok):
                rc_ok = manage.main(["--repo-root", str(root), "test", "--allow-all-skipped"])
            self.assertEqual(rc_ok, 0)
            self.assertIn("SKIPPED", buf_ok.getvalue())

    def test_card_parser_sync_detects_real_awk_drift_and_openai_yaml_boilerplate(self):
        # 1. _check_card_parser_sync passes on real repo and fails when AWK_PROCS diverges by a single rule
        errs_real = []
        manage._check_card_parser_sync(REPO_ROOT, errs_real)
        self.assertEqual(errs_real, [], errs_real)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cc_dst = root / "inference" / "dcu-serve-deploy" / "scripts" / "check_cards.sh"
            rp_dst = root / "inference" / "sglang-pd-deploy" / "scripts" / "render.py"
            cc_dst.parent.mkdir(parents=True)
            rp_dst.parent.mkdir(parents=True)
            cc_src = (REPO_ROOT / "inference" / "dcu-serve-deploy" / "scripts" / "check_cards.sh").read_text(encoding="utf-8")
            rp_src = (REPO_ROOT / "inference" / "sglang-pd-deploy" / "scripts" / "render.py").read_text(encoding="utf-8")
            cc_dst.write_text(cc_src, encoding="utf-8", newline="\n")
            rp_dst.write_text(rp_src.replace('print "P", $1, $2; n++; next', 'print "P", $1; n++; next', 1), encoding="utf-8", newline="\n")
            errs_drift = []
            manage._check_card_parser_sync(root, errs_drift)
            self.assertTrue(any("AWK_PROCS" in e for e in errs_drift), errs_drift)

        # 2. BAD_DESC_PREFIXES covers both transport boilerplate variants
        for bad_pref in ("通过用户提供的连接方式", "通过用户选择的连接方式"):
            self.assertTrue(any(f"{bad_pref}部署".startswith(p) for p in manage.BAD_DESC_PREFIXES))

    def test_validate_manifest_and_verdict_contract_parity(self):
        """Ensure validate_manifest.py and verdict.py agree on every invalid manifest mutation."""
        import importlib.util
        def _load(rel_path, mod_name):
            spec = importlib.util.spec_from_file_location(mod_name, REPO_ROOT / rel_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        vm = _load("eval/experiment-manifest/scripts/validate_manifest.py", "vm_parity")
        vd = _load("eval/regression-evidence/scripts/verdict.py", "vd_parity")

        def base():
            return {
                "schema_version": 1,
                "run_id": "cand-1",
                "mode": "observed",
                "question": "Compare 256K throughput",
                "baseline_run_id": "base-1",
                "candidate_run_id": "cand-1",
                "cache_mode": "cold",
                "metric_definition": {"primary_metric": "output_tok_s", "unit": "tok/s", "window": "steady_20_80"},
                "target_constraints": {
                    "purpose": "target",
                    "min_context_length": 262144,
                    "target_concurrency": 64,
                    "target_concurrency_scope": "per_role",
                },
                "time_range": {"start": "2026-12-20T10:00:00+08:00", "end": "2026-12-20T12:00:00+08:00"},
                "fields": {
                    "runtime.context_length": {
                        "requested": 262144, "observed": 262144, "status": "verified",
                        "evidence": [{"path": "s.log", "locator": "line:1", "timestamp": "2026-12-20T10:05:00+08:00"}],
                    },
                    "runtime.max_running_requests": {
                        "requested": 64, "observed": 64, "status": "verified",
                        "evidence": [{"path": "s.log", "locator": "line:2", "timestamp": "2026-12-20T10:05:00+08:00"}],
                    },
                },
                "observed_changes": [],
                "comparison_verdict": "suitable_for_target_comparison",
                "missing_evidence": [],
            }

        self.assertTrue(vm.validate_manifest(base())["valid"])
        self.assertEqual(vd.validate_manifest_contract(base(), require_suitable=True), [])

        mutations = [
            ("bool_schema", lambda m: m.__setitem__("schema_version", True)),
            ("missing_run_id", lambda m: m.pop("run_id")),
            ("missing_locator", lambda m: m["fields"]["runtime.context_length"]["evidence"][0].pop("locator")),
            ("str_min_ctx", lambda m: m["target_constraints"].__setitem__("min_context_length", "262144")),
            ("bad_kind", lambda m: m["fields"]["runtime.context_length"]["evidence"][0].__setitem__("kind", "bad")),
            ("bad_scope", lambda m: m["target_constraints"].__setitem__("target_concurrency_scope", [])),
            ("null_cache_mode", lambda m: m.__setitem__("cache_mode", None)),
            ("degraded_ctx", lambda m: m["fields"]["runtime.context_length"].__setitem__("observed", 65536)),
            ("nested_conc", lambda m: m["fields"]["runtime.max_running_requests"].__setitem__("observed", [[32, 32]])),
            ("bad_rule_bundle", lambda m: m.__setitem__("rule_bundle", {"version": "1", "sha256": "bad"})),
            ("post_run_ts", lambda m: m["fields"]["runtime.context_length"]["evidence"][0].__setitem__("timestamp", "2026-12-21T00:00:00+08:00")),
            ("empty_fields", lambda m: m.__setitem__("fields", {})),
            ("list_metric_alias", lambda m: m["metric_definition"].__setitem__("primary_metric", ["output_tok_s"])),
            ("null_primary_metric", lambda m: m["metric_definition"].__setitem__("primary_metric", None)),
            ("null_metric", lambda m: m["metric_definition"].__setitem__("metric", None)),
            ("null_name", lambda m: m["metric_definition"].__setitem__("name", None)),
        ]
        for label, fn in mutations:
            m = base()
            fn(m)
            r_vm = vm.validate_manifest(m)
            e_vd = vd.validate_manifest_contract(m, require_suitable=True)
            self.assertFalse(r_vm["valid"], f"validate_manifest must reject {label}")
            self.assertTrue(e_vd, f"verdict.validate_manifest_contract must also reject {label}")


if __name__ == "__main__":
    unittest.main()
