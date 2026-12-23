#!/usr/bin/env python3
"""Offline tests for aider-benchmark scripts, assets, and hygiene; stdlib only."""
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_DIR / "scripts"
ASSETS_DIR = SKILL_DIR / "assets"
REFS_DIR = SKILL_DIR / "references"

sys.path.insert(0, str(SCRIPTS_DIR))
import single_req  # noqa: E402
import summarize_results  # noqa: E402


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


class MockSSEHandler(http.server.BaseHTTPRequestHandler):
    received = []

    def log_message(self, format, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.__class__.received.append({"headers": dict(self.headers), "body": body})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "thinking... "}}]},
            {"choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 5}},
        ]
        for ch in chunks:
            self.wfile.write(("data: " + json.dumps(ch) + "\n\n").encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")


class AiderBenchmarkTests(unittest.TestCase):
    def test_package_layout_and_lf(self):
        expected = [
            SKILL_DIR / "SKILL.md",
            SKILL_DIR / "agents" / "openai.yaml",
            ASSETS_DIR / "model-settings.example.yml",
            ASSETS_DIR / "model-settings-temp1.example.yml",
            ASSETS_DIR / "repro-spiral-matrix-lint-fix.json",
            REFS_DIR / "params.md",
            REFS_DIR / "case-notes.md",
            SCRIPTS_DIR / "install_toolchains.sh",
            SCRIPTS_DIR / "run_container.sh",
            SCRIPTS_DIR / "single_req.py",
            SCRIPTS_DIR / "summarize_results.py",
        ]
        for p in expected:
            self.assertTrue(p.is_file(), f"missing file: {p}")
            self.assertNotIn(b"\r\n", p.read_bytes(), f"CRLF found in {p.relative_to(SKILL_DIR)}")

    def test_no_personal_or_hardcoded_model_coupling(self):
        forbidden_everywhere = ("songj", "airun_", "node-A", "node-B", "腾讯云", "docker.1ms.run")  # leak-scan-ignore
        for p in SKILL_DIR.rglob("*"):
            if not p.is_file() or p.name == Path(__file__).name:
                continue
            text = p.read_text(encoding="utf-8")
            for token in forbidden_everywhere:
                self.assertNotIn(token, text, f"forbidden token {token!r} in {p.relative_to(SKILL_DIR)}")

        # Hardcoded internal checkpoint ID must not exist in templates, repro fixture, scripts, SKILL.md, or generic params.md
        model_id = "DeepSeek-V4-Flash-0731-Channel-FP8-w8a8"
        for p in (
            SKILL_DIR / "SKILL.md",
            REFS_DIR / "params.md",
            ASSETS_DIR / "model-settings.example.yml",
            ASSETS_DIR / "model-settings-temp1.example.yml",
            ASSETS_DIR / "repro-spiral-matrix-lint-fix.json",
            SCRIPTS_DIR / "single_req.py",
        ):
            self.assertNotIn(model_id, p.read_text(encoding="utf-8"), f"hardcoded model in {p.name}")

        # Shell scripts must not hardcode regional mirrors as default
        tc = (SCRIPTS_DIR / "install_toolchains.sh").read_text(encoding="utf-8")
        self.assertIn('UBUNTU_MIRROR="${UBUNTU_MIRROR:-}"', tc)
        self.assertIn('GRADLE_ZIP_URL="${GRADLE_ZIP_URL:-${WRAPPER_URL}}"', tc)

    def test_shell_scripts_syntax_when_available(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        for name in ("install_toolchains.sh", "run_container.sh"):
            res = subprocess.run([bash, "-n", str(SCRIPTS_DIR / name)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"bash -n failed for {name}: {res.stderr}")

    def test_single_req_requires_model_and_supports_preview(self):
        repro = ASSETS_DIR / "repro-spiral-matrix-lint-fix.json"
        # Missing --model on model-less repro payload fails cleanly with exit code 2
        rc = single_req.main([str(repro), "http://127.0.0.1:9/v1/chat/completions", "out"])
        self.assertEqual(rc, 2)

        # --preview succeeds without touching network and does not inject chat_template_kwargs by default
        args = single_req.parse_args([
            str(repro), "http://127.0.0.1:9/v1/chat/completions", "out",
            "--model", "test-model", "--reasoning-effort", "max", "--preview",
        ])
        req = single_req.build_request(args)
        self.assertEqual(req["model"], "test-model")
        self.assertEqual(req["reasoning_effort"], "max")
        self.assertNotIn("chat_template_kwargs", req)
        self.assertTrue(req["stream"])

        # Explicit --thinking true sets chat_template_kwargs.thinking
        args2 = single_req.parse_args([
            str(repro), "http://127.0.0.1:9/v1/chat/completions", "out",
            "--model", "test-model", "--thinking", "true", "--temperature", "0.7",
        ])
        req2 = single_req.build_request(args2)
        self.assertEqual(req2["chat_template_kwargs"], {"thinking": True})
        self.assertEqual(req2["temperature"], 0.7)

    def test_single_req_live_mock_sse_and_auth_header(self):
        MockSSEHandler.received.clear()
        with socketserver.TCPServer(("127.0.0.1", 0), MockSSEHandler) as srv:
            port = srv.server_address[1]
            t = threading.Thread(target=srv.handle_request, daemon=True)
            t.start()
            with tempfile.TemporaryDirectory() as td:
                out_prefix = str(Path(td) / "run1")
                old_val = os.environ.get("TEST_AIDER_KEY")
                os.environ["TEST_AIDER_KEY"] = "secret-token-xyz"
                try:
                    rc = single_req.main([
                        str(ASSETS_DIR / "repro-spiral-matrix-lint-fix.json"),
                        f"http://127.0.0.1:{port}/v1/chat/completions",
                        out_prefix,
                        "--model", "demo-model",
                        "--thinking", "true",
                        "--api-key-env", "TEST_AIDER_KEY",
                        "--sample-interval", "0.1",
                    ])
                finally:
                    if old_val is None:
                        os.environ.pop("TEST_AIDER_KEY", None)
                    else:
                        os.environ["TEST_AIDER_KEY"] = old_val
                t.join(timeout=2.0)

                self.assertEqual(rc, 0)
                self.assertEqual(len(MockSSEHandler.received), 1)
                sent = MockSSEHandler.received[0]
                self.assertEqual(sent["headers"].get("Authorization"), "Bearer secret-token-xyz")
                self.assertEqual(sent["body"]["model"], "demo-model")
                self.assertEqual(sent["body"]["chat_template_kwargs"], {"thinking": True})

                # Secret must never leak into saved .req.json or .summary.json
                req_text = Path(out_prefix + ".req.json").read_text(encoding="utf-8")
                self.assertNotIn("secret-token-xyz", req_text)
                summary = json.loads(Path(out_prefix + ".summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["finish_reason"], "stop")
                self.assertEqual(summary["reasoning_chars"], len("thinking... "))
                self.assertEqual(summary["content_chars"], len("answer"))
                self.assertEqual(summary["usage"]["completion_tokens"], 5)
                self.assertEqual(Path(out_prefix + ".reasoning.txt").read_text(encoding="utf-8"), "thinking... ")
                self.assertEqual(Path(out_prefix + ".content.txt").read_text(encoding="utf-8"), "answer")

    def test_summarize_results_pass_zero_token_crash_and_tsv(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "runA"
            cases = {
                ("python", "alpha"): {
                    "tests_outcomes": [True],
                    "duration": 10.0,
                    "completion_tokens": 100,
                    "prompt_tokens": 500,
                    "num_error_outputs": 0,
                },
                ("python", "beta"): {
                    "tests_outcomes": [False, True],
                    "duration": 20.0,
                    "completion_tokens": 0,
                    "prompt_tokens": 0,
                    "num_error_outputs": 2,
                },
                ("java", "gamma"): {
                    "exception": "Traceback...\nRuntimeError: gradlew failed\n",
                },
            }
            for (lang, name), payload in cases.items():
                d = root / lang / "exercises" / "practice" / name
                d.mkdir(parents=True, exist_ok=True)
                (d / ".aider.results.json").write_text(json.dumps(payload), encoding="utf-8")

            rows = summarize_results.load(str(root))
            self.assertEqual(len(rows), 3)
            by_name = {r["name"]: r for r in rows}
            self.assertTrue(by_name["alpha"]["p1"])
            self.assertFalse(by_name["beta"]["p1"])
            self.assertTrue(by_name["beta"]["p2"])
            self.assertEqual(by_name["beta"]["ctok"], 0)
            self.assertEqual(by_name["gamma"]["crash"], "RuntimeError: gradlew failed")

            tsv = Path(td) / "out.tsv"
            rc = summarize_results.main([str(root), "--tsv", str(tsv)])
            self.assertEqual(rc, 0)
            lines = tsv.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 4)
            self.assertIn("CRASH: RuntimeError: gradlew failed", lines[1])

            # Non-bool tests_outcomes=["false"] MUST be classified as invalid/crash, NEVER passed
            bad_d = root / "python" / "exercises" / "practice" / "badbool"
            bad_d.mkdir(parents=True, exist_ok=True)
            (bad_d / ".aider.results.json").write_text(json.dumps({"tests_outcomes": ["false"]}), encoding="utf-8")
            rows2 = summarize_results.load(str(root))
            by_name2 = {r["name"]: r for r in rows2}
            self.assertIn("crash", by_name2["badbool"])
            self.assertNotIn("p1", by_name2["badbool"])

            # Truncated/corrupt JSON MUST be counted as crash rather than crashing summarize_results.py
            corrupt_d = root / "python" / "exercises" / "practice" / "corrupt"
            corrupt_d.mkdir(parents=True, exist_ok=True)
            (corrupt_d / ".aider.results.json").write_text("{half-written", encoding="utf-8")
            exp_tasks = Path(td) / "expected.txt"
            exp_tasks.write_text("\n".join([f"python/t{i}" for i in range(9)] + ["python/alpha"]) + "\n", encoding="utf-8")
            import contextlib, io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_exp = summarize_results.main([str(root), "--expected-tasks", str(exp_tasks)])
            self.assertEqual(rc_exp, 0)
            out_txt = buf.getvalue()
            self.assertIn("planned_pass_rate_1 10.0% (1/10)", out_txt)
            self.assertIn("corrupt/unreadable JSON", out_txt)

            # GJ1-P1-09: missing dir and empty dir without --expected-tasks return exit 2;
            # missing completion_tokens stays None (unknown_completion_tokens=1, NEVER counted as zero-token pass)
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                self.assertEqual(summarize_results.main([str(Path(td) / "no_such_dir")]), 2)
            empty_dir = Path(td) / "empty_dir"
            empty_dir.mkdir()
            with contextlib.redirect_stderr(err_buf):
                self.assertEqual(summarize_results.main([str(empty_dir)]), 2)

            unk_root = Path(td) / "run_unk"
            unk_d = unk_root / "python" / "exercises" / "practice" / "notok"
            unk_d.mkdir(parents=True)
            (unk_d / ".aider.results.json").write_text(json.dumps({"tests_outcomes": [True]}), encoding="utf-8")
            buf_unk = io.StringIO()
            with contextlib.redirect_stdout(buf_unk):
                self.assertEqual(summarize_results.main([str(unk_root)]), 0)
            unk_txt = buf_unk.getvalue()
            self.assertIn("零 token 0", unk_txt)
            self.assertIn("unknown_completion_tokens=1", unk_txt)
            self.assertNotIn("零 token 却通过", unk_txt)

            # GJ1-P2-03: --vs with --tsv writes true paired comparison TSV covering both A and B,
            # and tabs/newlines in exception text never corrupt column count
            vs_b = Path(td) / "runB"
            b_d = vs_b / "rust" / "exercises" / "practice" / "onlyb"
            b_d.mkdir(parents=True)
            (b_d / ".aider.results.json").write_text(
                json.dumps({"tests_outcomes": [True], "completion_tokens": 55}), encoding="utf-8"
            )
            tab_d = vs_b / "python" / "exercises" / "practice" / "tabcrash"
            tab_d.mkdir(parents=True)
            (tab_d / ".aider.results.json").write_text(
                json.dumps({"exception": "bad\tvalue\tmore"}), encoding="utf-8"
            )
            diff_tsv = Path(td) / "diff.tsv"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(summarize_results.main([str(unk_root), "--vs", str(vs_b), "--tsv", str(diff_tsv)]), 0)
            diff_lines = diff_tsv.read_text(encoding="utf-8").splitlines()
            self.assertTrue(diff_lines[0].startswith("lang\texercise\tmembership\t"))
            self.assertTrue(all(len(line.split("\t")) == 10 for line in diff_lines), diff_lines)
            self.assertTrue(any("notok\tonly_a\t" in l and "\tonly_in_a" in l for l in diff_lines))
            self.assertTrue(any("onlyb\tonly_b\t" in l and "\tonly_in_b" in l for l in diff_lines))

            # run_container.sh with RESULTS_DIR mounts BENCH_DIR at /benchmarks:ro and RESULTS_DIR at /results (live mock docker)
            rc_sh = (SCRIPTS_DIR / "run_container.sh").read_text(encoding="utf-8")
            self.assertIn('-v "${BENCH_DIR}:/benchmarks:ro" -v "${RESULTS_DIR}:/results"', rc_sh)
            self.assertNotIn("/benchmarks-ro", rc_sh)
            bash = find_bash()
            if bash:
                td_p = Path(td)
                fake_aider = td_p / "aider_repo"
                (fake_aider / "benchmark").mkdir(parents=True)
                fake_bench = td_p / "bench"
                (fake_bench / "polyglot-benchmark").mkdir(parents=True)
                fake_res = td_p / "results"
                mock_bin = td_p / "mock_bin"
                mock_bin.mkdir()
                docker_log = td_p / "docker_calls.log"
                def _p(p: Path) -> str:
                    s = p.as_posix()
                    return "/" + s[0].lower() + s[2:] if (os.name == "nt" and len(s) >= 2 and s[1] == ":") else s
                (mock_bin / "docker").write_text(
                    "#!/usr/bin/env bash\n"
                    f'printf "%s\\n" "$*" >> "{_p(docker_log)}"\n'
                    'case "$1" in\n'
                    '  image) exit 0 ;;\n'
                    '  ps) exit 0 ;;\n'
                    '  run) exit 0 ;;\n'
                    '  exec) echo "aider: /aider/aider/__init__.py"; exit 0 ;;\n'
                    'esac\nexit 0\n',
                    encoding="utf-8", newline="\n",
                )
                (mock_bin / "docker").chmod(0o755)
                cmd = (
                    f'export PATH="{_p(mock_bin)}:$PATH" '
                    f'AIDER_DIR="{_p(fake_aider)}" BENCH_DIR="{_p(fake_bench)}" '
                    f'RESULTS_DIR="{_p(fake_res)}" OPENAI_API_BASE="http://127.0.0.1:8000/v1"; '
                    f'bash "{_p(SCRIPTS_DIR / "run_container.sh")}"'
                )
                r_rc = subprocess.run([bash, "-c", cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
                self.assertEqual(r_rc.returncode, 0, r_rc.stdout + r_rc.stderr)
                calls = docker_log.read_text(encoding="utf-8")
                self.assertIn(":/benchmarks:ro", calls)
                self.assertIn(":/results", calls)
                self.assertIn("AIDER_BENCHMARK_DIR=/results", calls)

    def test_single_req_fails_on_sse_error_empty_and_truncated_streams(self):
        for mode, payload in (
            ("empty_stream", b""),
            ("sse_error", b'data: {"error":{"message":"rate limit"}}\n\n'),
            ("truncated_stream", b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'),
        ):
            class BadHandler(http.server.BaseHTTPRequestHandler):
                body = payload
                def log_message(self, *args): return
                def do_POST(self):
                    self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(self.body)

            with self.subTest(mode=mode), socketserver.TCPServer(("127.0.0.1", 0), BadHandler) as srv:
                port = srv.server_address[1]
                t = threading.Thread(target=srv.handle_request, daemon=True)
                t.start()
                with tempfile.TemporaryDirectory() as td:
                    out_p = str(Path(td) / mode)
                    rc = single_req.main([
                        str(ASSETS_DIR / "repro-spiral-matrix-lint-fix.json"),
                        f"http://127.0.0.1:{port}/v1/chat/completions",
                        out_p, "--model", "demo-model", "--sample-interval", "0.1",
                    ])
                    t.join(timeout=2.0)
                    self.assertEqual(rc, 1, f"{mode} must return exit 1")
                    summ = json.loads(Path(out_p + ".summary.json").read_text(encoding="utf-8"))
                    self.assertTrue(summ["error"], f"{mode} must record error in summary")


if __name__ == "__main__":
    unittest.main()
