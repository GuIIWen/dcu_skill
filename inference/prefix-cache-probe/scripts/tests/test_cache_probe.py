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
            fail = len(srv.requests) in srv.fail_on
        if fail:
            self.reply(500, {"error": "boom"})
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
    def serve(self, report_cached=True, fail_on=()):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeEngine)
        srv.lock, srv.requests, srv.seen = threading.Lock(), [], set()
        srv.report_cached, srv.fail_on = report_cached, set(fail_on)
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
        self.assertEqual(v(None, 256, 512, 256), "HIT")
        self.assertEqual(v(None, 1, 768, 256), "PARTIAL")
        self.assertEqual(v(None, 0, 768, 256), "MISS")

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
