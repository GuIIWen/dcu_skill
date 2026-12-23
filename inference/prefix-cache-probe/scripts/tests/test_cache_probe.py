"""Run with python -B -m unittest discover -s scripts/tests -v (stdlib only, local fake server)."""
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cache_probe  # noqa: E402

PAGE = 16


class FakeEngine(BaseHTTPRequestHandler):
    """Whitespace tokens; whole pages of a previously seen prefix are reported as cached."""

    def do_POST(self):
        srv = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with srv.lock:
            srv.requests.append((self.path, body))
            req_idx = len(srv.requests)
            fail = req_idx in srv.fail_on
            err200 = req_idx in getattr(srv, "error_200_on", set())
        if fail:
            self.reply(500, {"error": "boom"})
            return
        if err200:
            self.reply(200, {"error": {"message": "engine overloaded"}})
            return
        if self.path == "/v1/chat/completions":
            prompt = cache_probe.to_text(body["messages"])
        elif self.path == "/v1/completions":
            prompt = body["prompt"]
        else:
            self.reply(404, {"error": "no route"})
            return
        tokens = prompt.split()
        with srv.lock:
            cached = 0
            for end in range(PAGE, len(tokens) + 1, PAGE):
                key = tuple(tokens[:end])
                if key in srv.seen:
                    cached = end
                srv.seen.add(key)
        n = body["max_tokens"]
        text = " " + " ".join("g%d" % i for i in range(n)) if n > 1 else "x"
        usage = {"prompt_tokens": len(tokens), "completion_tokens": n}
        if srv.report_cached:
            usage["prompt_tokens_details"] = {"cached_tokens": cached}
        choice = {"text": text} if self.path == "/v1/completions" else {"message": {"role": "assistant",
                                                                                   "content": text}}
        self.reply(200, {"choices": [choice], "usage": usage})

    def reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ProbeTest(unittest.TestCase):
    def serve(self, report_cached=True, fail_on=(), error_200_on=()):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeEngine)
        srv.lock, srv.requests, srv.seen = threading.Lock(), [], set()
        srv.report_cached, srv.fail_on, srv.error_200_on = report_cached, set(fail_on), set(error_200_on)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def probe(self, srv, *extra):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "r.jsonl"
        argv = ["--endpoint", "fake=http://127.0.0.1:%d/v1|m" % srv.server_address[1],
                "--page", str(PAGE), "--prefix-words", "100", "--turns", "4", "--gen-tokens", "20",
                "--timeout", "10", "--out", str(out)] + list(extra)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cache_probe.main(argv)
        rows = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []
        return code, [r for r in rows if not r.get("summary")], {r["case"]: r for r in rows if r.get("summary")}, \
            stdout.getvalue()

    def test_preview_sends_nothing(self):
        srv = self.serve()
        code, rows, _, stdout = self.probe(srv)
        self.assertEqual(code, 0)
        self.assertEqual(srv.requests, [])
        plans = [json.loads(l) for l in stdout.splitlines()]
        self.assertEqual([p["case"] for p in plans], list(cache_probe.CASES))
        self.assertEqual(sum(p["requests"] for p in plans), 3 + 2 + 3 + 2 + 4)

    def test_cases_chat_and_completions(self):
        for api in ("chat", "completions"):
            with self.subTest(api=api):
                srv = self.serve()
                code, rows, summ, _ = self.probe(srv, "--api", api, "--execute")
                self.assertEqual(code, 0)
                self.assertTrue(all(p.endswith("/" + ("chat/completions" if api == "chat" else "completions"))
                                    for p, _ in srv.requests))
                self.assertEqual(summ["repeat"]["first_hit_at"], 2)
                self.assertEqual([r["verdict"] for r in rows if r["case"] == "append"], ["INFO", "HIT"])
                mid = [r for r in rows if r["case"] == "mid" and r["step"] > 1]
                self.assertTrue(all(r["ideal_approx"] and r["verdict"] == "HIT" for r in mid))
                gen = [r for r in rows if r["case"] == "gen"]
                self.assertEqual(gen[1]["ideal_cached"], (gen[0]["prompt_tokens"] + 20) // PAGE * PAGE)
                self.assertEqual(summ["session"]["counts"]["HIT"], 3)
                self.assertEqual(summ["session"]["cached_over_ideal"], 1.0)
                self.assertTrue(all(b["max_tokens"] == 1 and b["temperature"] == 0 and "ignore_eos" not in b
                                    for _, b in srv.requests if b["max_tokens"] == 1))
                self.assertFalse(any("ignore_eos" in b for _, b in srv.requests))

    def test_ignore_eos_only_when_asked(self):
        srv = self.serve()
        self.probe(srv, "--cases", "gen", "--ignore-eos", "--execute")
        self.assertEqual([b.get("ignore_eos") for _, b in srv.requests], [True, None])

    def test_missing_cached_is_unknown(self):
        srv = self.serve(report_cached=False)
        code, rows, summ, _ = self.probe(srv, "--cases", "repeat,append", "--execute")
        self.assertEqual(code, 0)
        self.assertTrue(all(r["cached_tokens"] is None and r["verdict"] == "UNKNOWN" for r in rows))
        self.assertEqual(summ["repeat"]["counts"]["MISS"], 0)
        self.assertIsNone(summ["repeat"]["first_hit_at"])

    def test_http_500_is_error_and_continues(self):
        srv = self.serve(fail_on={1})
        code, rows, summ, _ = self.probe(srv, "--cases", "repeat", "--execute")
        self.assertEqual(code, 1)
        self.assertEqual(len(srv.requests), 3)
        self.assertEqual(rows[0]["verdict"], "ERROR")
        self.assertIn("HTTP 500", rows[0]["error"])
        self.assertEqual(summ["repeat"]["counts"]["ERROR"], 1)

    def test_verdict_rules(self):
        v = cache_probe.verdict
        self.assertEqual(v(None, None, 256, 256), "UNKNOWN")
        self.assertEqual(v("x", None, 256, 256), "ERROR")
        self.assertEqual(v(None, 0, None, 256), "INFO")
        self.assertEqual(v(None, 0, 0, 256), "INFO")
        # Zero cached tokens MUST ALWAYS be MISS, and cached=1 when ideal==page MUST be PARTIAL (not HIT)
        self.assertEqual(v(None, 0, 256, 256), "MISS")
        self.assertEqual(v(None, 1, 256, 256), "PARTIAL")
        self.assertEqual(v(None, 256, 256, 256), "HIT")
        self.assertEqual(v(None, -1, 256, 256), "ERROR")
        self.assertEqual(v(None, True, 256, 256), "ERROR")
        # 50% miss (256 of 512) MUST be PARTIAL, NOT HIT; high hit (>=85% and within 1 page) is HIT
        self.assertEqual(v(None, 256, 512, 256), "PARTIAL")
        self.assertEqual(v(None, 1792, 2048, 256), "HIT")
        self.assertEqual(v(None, 1792, 2048, 256, case="repeat"), "PARTIAL")
        self.assertEqual(v(None, 2048, 2048, 256, case="repeat"), "HIT")
        self.assertEqual(v(None, 1, 768, 256), "PARTIAL")
        self.assertEqual(v(None, 0, 768, 256), "MISS")

    def test_feynman_and_jobs_probe_hardening(self):
        # 1. ERROR row with bogus cached_tokens=999999 MUST NOT poison session summary
        r = cache_probe.Runner(dict(name="e", url="", model="m", key_env=""), "session",
                               type("A", (), dict(api="chat", page=256))(), execute=True)
        r.rows = [
            dict(verdict="INFO", ideal_cached=None, cached_tokens=0),
            dict(verdict="ERROR", ideal_cached=1024, cached_tokens=999999),
            dict(verdict="MISS", ideal_cached=2048, cached_tokens=0),
        ]
        s = r.summary()
        self.assertEqual(s["sum_cached"], 0)
        self.assertEqual(s["sum_ideal"], 2048)
        self.assertEqual(s["cached_over_ideal"], 0.0)
        self.assertEqual(s["error_requests"], 1)

        # 2. --from-record supports dcu-serve-deploy deploy_record.json and warns when mixed with --endpoint
        with tempfile.TemporaryDirectory() as td:
            rec_p = Path(td) / "deploy_record.json"
            rec_p.write_text(json.dumps({
                "record_type": "dcu_serve_deploy",
                "run_id": "vllm-tp8",
                "endpoint_url": "http://127.0.0.1:9999",
                "served_model_name": "DeepSeek-V4",
                "page_size": 64,
            }), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = cache_probe.main(["--from-record", str(rec_p), "--cases", "repeat"])
            self.assertEqual(rc, 0)
            p0 = json.loads(stdout.getvalue().splitlines()[0])
            self.assertEqual((p0["endpoint"], p0["model"], p0["page"], p0["page_source"]),
                             ("vllm-tp8", "DeepSeek-V4", 64, "record"))

            # All-undetected page-size MUST still emit WARN and report page_source=default_fallback (GJ1-P1-04)
            plan_nopage = Path(td) / "plan_nopage.json"
            plan_nopage.write_text(json.dumps({
                "prefix": "pd_np", "served_model_name": "m",
                "router": {"url": "http://127.0.0.1:30000"},
            }), encoding="utf-8")
            stdout_np, stderr_np = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout_np), contextlib.redirect_stderr(stderr_np):
                rc_np = cache_probe.main(["--from-plan", str(plan_nopage), "--cases", "repeat"])
            self.assertEqual(rc_np, 0)
            p_np = json.loads(stdout_np.getvalue().splitlines()[0])
            self.assertEqual((p_np["page"], p_np["page_source"]), (256, "default_fallback"))
            self.assertIn("WARN: falling back to --page 256", stderr_np.getvalue())

            stdout2, stderr2 = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout2), contextlib.redirect_stderr(stderr2):
                rc2 = cache_probe.main(["--from-record", str(rec_p), "--endpoint", "b=http://127.0.0.1:8888/v1|m2", "--cases", "repeat"])
            self.assertEqual(rc2, 0)
            self.assertIn("WARN: falling back to --page 256", stderr2.getvalue())

            # 3. Stale sibling params.json (mismatched params_sha256) is ignored with WARN
            plan_p = Path(td) / "plan.json"
            params_p = Path(td) / "params.json"
            plan_p.write_text(json.dumps({
                "prefix": "pd1", "served_model_name": "m",
                "router": {"url": "http://127.0.0.1:30000"},
                "params_sha256": "0" * 64,
            }), encoding="utf-8")
            params_p.write_text(json.dumps({"resolved": {"pd1_p1": {"args": {"page-size": 64}}}}), encoding="utf-8")
            stdout3, stderr3 = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout3), contextlib.redirect_stderr(stderr3):
                rc3 = cache_probe.main(["--from-plan", str(plan_p), "--cases", "repeat"])
            self.assertEqual(rc3, 0)
            self.assertIn("params_sha256 mismatch", stderr3.getvalue())
            self.assertEqual(json.loads(stdout3.getvalue().splitlines()[0])["page"], 256)

            # 3b. Partial/conflicting/list-typed page-size across members MUST warn and fall back (never TypeError or silent adopt)
            for label, resolved_map, exp_page, exp_src in (
                ("all_match", {"p1": {"args": {"page-size": 64}}, "d1": {"args": {"page-size": 64}}}, 64, "plan_params"),
                ("all_missing", {"p1": {"args": {}}, "d1": {"args": {}}}, 256, "default_fallback"),
                ("partial_missing", {"p1": {"args": {"page-size": 64}}, "d1": {"args": {}}}, 256, "default_fallback"),
                ("conflict", {"p1": {"args": {"page-size": 64}}, "d1": {"args": {"page-size": 128}}}, 256, "default_fallback"),
                ("list_type", {"p1": {"args": {"page-size": [64]}}, "d1": {"args": {}}}, 256, "default_fallback"),
            ):
                pdir = Path(td) / f"ps_{label}"
                pdir.mkdir()
                (pdir / "plan.json").write_text(json.dumps({
                    "prefix": label, "served_model_name": "m",
                    "router": {"url": "http://127.0.0.1:30000"},
                }), encoding="utf-8")
                (pdir / "params.json").write_text(json.dumps({"resolved": resolved_map}), encoding="utf-8")
                so, se = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(so), contextlib.redirect_stderr(se):
                    rc_ps = cache_probe.main(["--from-plan", str(pdir / "plan.json"), "--cases", "repeat"])
                self.assertEqual(rc_ps, 0, f"{label}: {se.getvalue()}")
                row0 = json.loads(so.getvalue().splitlines()[0])
                self.assertEqual((row0["page"], row0["page_source"]), (exp_page, exp_src), label)
                if exp_src == "default_fallback":
                    self.assertIn("WARN:", se.getvalue(), label)

        # 4. Step 1 HTTP 500 in repeat recovers px on step 2 so step 3 evaluates HIT instead of INFO
        srv = self.serve(fail_on={1})
        code, rows, summ, _ = self.probe(srv, "--cases", "repeat", "--execute")
        self.assertEqual(code, 1)
        self.assertEqual([row["verdict"] for row in rows], ["ERROR", "INFO", "HIT"])

        # 5. GJ1-P1-05: string prompt_tokens='128' produces ERROR cleanly without crashing repeat step 2 with TypeError
        class StrUsageHandler(BaseHTTPRequestHandler):
            calls = 0
            def log_message(self, *args): return
            def do_POST(self):
                StrUsageHandler.calls += 1
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = {
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": "128", "completion_tokens": "4",
                              "prompt_tokens_details": {"cached_tokens": 0}},
                }
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        bad_srv = ThreadingHTTPServer(("127.0.0.1", 0), StrUsageHandler)
        t = threading.Thread(target=bad_srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{bad_srv.server_address[1]}/v1"
            stdout_u, stderr_u = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout_u), contextlib.redirect_stderr(stderr_u):
                rc_u = cache_probe.main([
                    "--endpoint", f"bad={url}|m", "--cases", "repeat", "--page", "64",
                    "--prefix-words", "50", "--execute",
                ])
            self.assertEqual(rc_u, 1)
            out_rows = [json.loads(l) for l in stdout_u.getvalue().splitlines()]
            step_rows = [r for r in out_rows if not r.get("summary")]
            sum_rows = [r for r in out_rows if r.get("summary")]
            self.assertEqual(len(step_rows), 3)
            self.assertTrue(all(r["verdict"] == "ERROR" and r["prompt_tokens"] is None for r in step_rows))
            self.assertEqual(len(sum_rows), 1)
            self.assertEqual(sum_rows[0]["counts"]["ERROR"], 3)

            # 5b. cached_tokens > prompt_tokens clears contradictory cached_tokens to None even when completion_tokens is also invalid
            orig_http = cache_probe.http_call
            try:
                for comp_val in (4, []):
                    cache_probe.http_call = lambda *a, _cv=comp_val, **kw: (
                        {"prompt_tokens": 512, "completion_tokens": _cv, "prompt_tokens_details": {"cached_tokens": 513}},
                        "ok", None, 0.01,
                    )
                    r_con = cache_probe.Runner(
                        dict(name="c", url="http://127.0.0.1:1/v1", model="m", key_env=""),
                        "repeat",
                        type("A", (), dict(api="chat", page=64, out_file=None))(),
                        execute=True,
                    )
                    with contextlib.redirect_stdout(io.StringIO()):
                        row_con = r_con.send(1, "hello")
                    self.assertEqual(row_con["verdict"], "ERROR", f"comp={comp_val!r}")
                    self.assertIsNone(row_con["cached_tokens"], f"comp={comp_val!r}")
                    self.assertIn("cached_tokens (513) > prompt_tokens (512)", row_con["error"])
            finally:
                cache_probe.http_call = orig_http
        finally:
            bad_srv.shutdown()
            bad_srv.server_close()

    def test_http_200_error_object_is_classified_as_error(self):
        srv = self.serve(error_200_on={1})
        code, rows, summ, _ = self.probe(srv, "--cases", "repeat", "--execute")
        self.assertEqual(code, 1)
        self.assertEqual(rows[0]["verdict"], "ERROR")
        self.assertIn("API error", rows[0]["error"])
        self.assertEqual(summ["repeat"]["counts"]["ERROR"], 1)

    def test_from_plan_reads_router_model_and_sibling_page_size(self):
        srv = self.serve()
        with tempfile.TemporaryDirectory() as td:
            plan_path = Path(td) / "plan.json"
            params_path = Path(td) / "params.json"
            plan_path.write_text(json.dumps({
                "prefix": "dcu1p1d",
                "served_model_name": "m-from-plan",
                "router": {"url": f"http://127.0.0.1:{srv.server_address[1]}"},
            }), encoding="utf-8")
            params_path.write_text(json.dumps({
                "resolved": {
                    "dcu1p1d_prefill_1": {"args": {"page-size": PAGE}},
                    "dcu1p1d_decode_1": {"args": {"page-size": PAGE}},
                },
            }), encoding="utf-8")

            # Preview auto-detects page from sibling params.json and uses prefix as default endpoint name
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cache_probe.main(["--from-plan", str(plan_path), "--cases", "repeat"])
            self.assertEqual(code, 0)
            plans = [json.loads(l) for l in stdout.getvalue().splitlines()]
            self.assertEqual(len(plans), 1)
            self.assertEqual(plans[0]["endpoint"], "dcu1p1d")
            self.assertEqual(plans[0]["model"], "m-from-plan")
            self.assertEqual(plans[0]["page"], PAGE)
            self.assertTrue(plans[0]["url"].endswith("/v1"))

            # Execute with explicit alias and explicit --page override
            out = Path(td) / "probe.jsonl"
            stdout2, stderr2 = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout2), contextlib.redirect_stderr(stderr2):
                code2 = cache_probe.main([
                    "--from-plan", f"dcu={plan_path}",
                    "--cases", "repeat", "--prefix-words", "100", "--out", str(out), "--execute",
                ])
            self.assertEqual(code2, 0)
            rows = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines()]
            summary = [r for r in rows if r.get("summary")][0]
            self.assertEqual(summary["endpoint"], "dcu")
            self.assertEqual(summary["first_hit_at"], 2)


if __name__ == "__main__":
    unittest.main()
