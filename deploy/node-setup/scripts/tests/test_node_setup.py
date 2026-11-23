#!/usr/bin/env python3
"""Offline tests for node-setup scripts and package hygiene; stdlib only."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_DIR / "scripts"
SHELL_SCRIPTS = ("survey.sh", "setup_mount.sh", "install_docker.sh", "install_driver.sh")


def extract_daemon_merge_snippet():
    text = (SCRIPTS_DIR / "install_docker.sh").read_text(encoding="utf-8")
    m = re.search(r"python3 - <<'PY'\n(.*?)\nPY", text, re.S)
    assert m, "embedded daemon.json merge snippet not found in install_docker.sh"
    return m.group(1)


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


class NodeSetupTests(unittest.TestCase):
    def test_scripts_exist_and_use_lf(self):
        for name in SHELL_SCRIPTS:
            p = SCRIPTS_DIR / name
            self.assertTrue(p.is_file(), f"missing script: {p}")
            self.assertNotIn(b"\r\n", p.read_bytes(), f"CRLF found in {name}")

    def test_bash_syntax_when_available(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        for name in SHELL_SCRIPTS:
            res = subprocess.run([bash, "-n", str(SCRIPTS_DIR / name)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"bash -n failed for {name}: {res.stderr}")

    def test_no_personal_or_cross_skill_coupling(self):
        forbidden = ("songj", "03/04", "腾讯云", "sglang-pd-deploy")
        files = [SKILL_DIR / "SKILL.md", SKILL_DIR / "agents" / "openai.yaml"] + [
            SCRIPTS_DIR / n for n in SHELL_SCRIPTS
        ]
        for p in files:
            content = p.read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, content, f"forbidden token {token!r} found in {p.name}")

    def _run_merge(self, daemon_path, data_root, registry=""):
        snippet = extract_daemon_merge_snippet()
        env = dict(os.environ, DAEMON_JSON_PATH=str(daemon_path), DR=data_root, REG=registry)
        res = subprocess.run([sys.executable, "-c", snippet], env=env,
                             capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(daemon_path.read_text(encoding="utf-8"))

    def test_daemon_json_merge_fresh_without_registry(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            out = self._run_merge(p, "/data0/docker", "")
            self.assertEqual(out["data-root"], "/data0/docker")
            self.assertIs(out["features"]["containerd-snapshotter"], False)
            self.assertNotIn("insecure-registries", out)

    def test_daemon_json_merge_preserves_existing_keys_and_registries(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            p.write_text(json.dumps({
                "log-driver": "json-file",
                "insecure-registries": ["existing:5000"],
                "features": {"buildkit": True},
            }), encoding="utf-8")
            out = self._run_merge(p, "/data1/docker", "")
            self.assertEqual(out["data-root"], "/data1/docker")
            self.assertEqual(out["log-driver"], "json-file")
            self.assertEqual(out["insecure-registries"], ["existing:5000"])
            self.assertEqual(out["features"], {"buildkit": True, "containerd-snapshotter": False})

    def test_daemon_json_merge_sets_explicit_registries(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            p.write_text('{"log-driver": "local"}\n', encoding="utf-8")
            out = self._run_merge(p, "/data0/docker", "reg1:5000 reg2:5000")
            self.assertEqual(out["insecure-registries"], ["reg1:5000", "reg2:5000"])
            self.assertEqual(out["log-driver"], "local")

    def test_daemon_json_merge_recovers_from_invalid_json(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            p.write_text("{corrupt", encoding="utf-8")
            out = self._run_merge(p, "/data0/docker", "")
            self.assertEqual(out["data-root"], "/data0/docker")
            self.assertIs(out["features"]["containerd-snapshotter"], False)


if __name__ == "__main__":
    unittest.main()
