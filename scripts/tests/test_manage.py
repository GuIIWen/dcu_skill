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
    def test_discover_skills_finds_all_nine(self):
        skills = manage.discover_skills(REPO_ROOT)
        names = [s["name"] for s in skills]
        self.assertEqual(len(skills), 9)
        self.assertIn("node-setup", names)
        self.assertIn("sglang-pd-deploy", names)
        self.assertIn("prefix-cache-probe", names)
        self.assertIn("experiment-manifest", names)
        self.assertIn("regression-evidence", names)
        self.assertNotIn("claude-mem-observer-ops", names)

    def test_profile_selection_and_unknown_skill_error(self):
        all_skills = manage.discover_skills(REPO_ROOT)
        dcu = [s["name"] for s in manage.select_skills(all_skills, "dcu", [])]
        self.assertEqual(set(dcu), {"node-setup", "sglang-pd-deploy", "precision-triage"})
        ev = [s["name"] for s in manage.select_skills(all_skills, "eval", [])]
        self.assertEqual(len(ev), 6)
        with self.assertRaises(ValueError):
            manage.select_skills(all_skills, "all", ["does-not-exist"])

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


if __name__ == "__main__":
    unittest.main()
