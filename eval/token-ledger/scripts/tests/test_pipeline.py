"""Run with python -B -m unittest discover -s scripts/tests -v (stdlib only, no network)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import ledger  # noqa: E402
import prefix_gap  # noqa: E402


def usage(inp, read, create, out=10):
    return {"input_tokens": inp, "cache_read_input_tokens": read, "cache_creation_input_tokens": create,
            "output_tokens": out}


def asst(mid, u, sid, **extra):
    return dict(type="assistant", sessionId=sid, message=dict(id=mid, model="m", usage=u), **extra)


COMPACT = {"type": "system", "subtype": "compact_boundary"}


def write_jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(l if isinstance(l, str) else json.dumps(l) + "\n" for l in lines), encoding="utf-8")


def make_job(jobs, m2_usage=None):
    """Two trials in the layout the old gap_decomp.py expects: <job>/<trial>/agent/sessions/projects/*/*.jsonl."""
    job = jobs / "job1"
    proj = job / "t1" / "agent" / "sessions" / "projects" / "p"
    write_jsonl(proj / "s1.jsonl", [
        {"type": "user", "sessionId": "s1", "message": {"role": "user", "content": "hi"}},
        asst("m1", usage(100, 0, 900, 1), "s1"),            # same message.id, earlier partial snapshot
        asst("m1", usage(100, 0, 900, 50), "s1"),           # T=1000 C=0 first
        asst("m2", m2_usage or usage(50, 1000, 200), "s1"),  # T=1250 P=1000 C=1000 gap 0 (page)
        {"type": "assistant", "sessionId": "s1", "message": {"id": "syn", "model": "<synthetic>",
                                                             "usage": usage(1, 0, 0)}},
        "{not json\n",
        asst("m3", usage(10, 900, 5000), "s1"),             # T=5910 P=1250 C=900 gap 350 (small)
        COMPACT,
        asst("m4", usage(20, 0, 3000), "s1"),               # context_reset: first 3020
        asst("m5", usage(10, 3500, 100), "s1"),             # T=3610 P=3020 C=3500 beyond 480
        asst("err", usage(1, 0, 0), "s1", isApiErrorMessage=True),
    ])
    write_jsonl(proj / "s1" / "subagents" / "agent-a.jsonl", [
        asst("m6", usage(7, 0, 700), "s1", isSidechain=True),
    ])
    write_jsonl(job / "t2" / "agent" / "sessions" / "projects" / "p" / "s2.jsonl", [
        asst("m7", usage(5, 0, 20000), "s2"),               # first 20005
        asst("m8", usage(10, 2000, 10000), "s2"),           # T=12010 P=20005 C=2000 gap 18005 (big, shrink)
    ])
    return job


EXPECTED = dict(calls=7, pairs=4, input_total=46805, cache_read=7400, uncached=39405, first=24025,
                app=5500, beyond=480, gap_page=0, gap_small=350, gap_big=10010, n_page=2, n_small=1, n_big=1,
                shrink_pairs=1, shrink_tokens=7995,
                sessions_complete=2, sessions_incomplete=0, sessions_unordered=0)


def run(*args):
    return subprocess.run([sys.executable, "-B"] + [str(a) for a in args], capture_output=True, text=True,
                          encoding="utf-8")


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def pipeline(self, job, *gap_args):
        records, out = self.dir / "records.jsonl", self.dir / "ledger"
        p = run(SCRIPTS / "adapt_claude_code.py", job, "--out", records)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("1 unparsable", p.stderr)
        p = run(SCRIPTS / "ledger.py", records, "--out", out)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run(SCRIPTS / "prefix_gap.py", out / "requests.jsonl", *gap_args)
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = [json.loads(l) for l in p.stdout.splitlines()]
        self.assertEqual(len(lines), 1)
        return records, out, lines[0]

    def test_adapter_records(self):
        job = make_job(self.dir)
        records, out, _ = self.pipeline(job)
        rows = [json.loads(l) for l in records.read_text(encoding="utf-8").splitlines()]
        ids = [r["request_id"] for r in rows]
        self.assertNotIn("syn", ids)
        self.assertNotIn("err", ids)
        self.assertEqual(ids.count("m1"), 2)
        self.assertEqual({r["run_id"] for r in rows}, {"job1"})
        self.assertEqual({r["trial_id"] for r in rows}, {"t1", "t2"})
        reqs = {r["request_id"]: r for r in map(json.loads, (out / "requests.jsonl").read_text(
            encoding="utf-8").splitlines())}
        self.assertEqual(reqs["m1"]["output"], 50)
        self.assertEqual([reqs[m]["seq"] for m in ("m1", "m2", "m3", "m4", "m5")], [0, 1, 2, 3, 4])
        self.assertEqual([m for m in reqs if reqs[m]["context_reset"]], ["m4"])
        self.assertEqual(reqs["m6"]["kind"], "subagent")
        self.assertEqual(reqs["m6"]["session_id"], "agent-a")
        self.assertEqual(reqs["m7"]["session_id"], "s2")
        self.assertTrue(reqs["m8"]["usage_source"]["path"].startswith("t2/agent/"))

    def test_prefix_gap_manual(self):
        job = make_job(self.dir)
        _, out, got = self.pipeline(job, "--detail", self.dir / "gaps.jsonl")
        self.assertEqual({k: got[k] for k in EXPECTED}, EXPECTED)
        self.assertEqual((got["page"], got["small"], got["kind"]), (256, 4096, "main"))
        gaps = [json.loads(l) for l in (self.dir / "gaps.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(gaps), 1)
        self.assertEqual({k: gaps[0][k] for k in ("trial_id", "seq", "P", "C", "T", "prev_output", "shrink")},
                         dict(trial_id="t2", seq=1, P=20005, C=2000, T=12010, prev_output=10, shrink=True))
        sub = run(SCRIPTS / "prefix_gap.py", out / "requests.jsonl", "--kind", "subagent")
        self.assertEqual(json.loads(sub.stdout)["calls"], 1)

    def test_cross_trial_same_id_conflict_is_preserved_not_silently_dropped(self):
        job = self.dir / "job_conflict"
        write_jsonl(job / "t1" / "s1.jsonl", [asst("dup-id", usage(100, 0, 500, 20), "s1")])
        write_jsonl(job / "t2" / "s2.jsonl", [asst("dup-id", usage(200, 100, 900, 30), "s2")])
        records = self.dir / "c_records.jsonl"
        p = run(SCRIPTS / "adapt_claude_code.py", job, "--out", records)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("1 conflicts", p.stderr)
        rows = [json.loads(l) for l in records.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["trial_id"] for r in rows}, {"t1", "t2"})
        self.assertTrue(any(r.get("conflict", {}).get("kind") == "cross_trial_duplicate_id" for r in rows))

    def test_prefix_gap_rejects_duplicate_seq_order_independently(self):
        r1 = dict(run_id="r1", trial_id="t1", session_id="s1", kind="main", seq=0,
                  input_total=6000, cache_read=0, output=10)
        r2 = dict(run_id="r1", trial_id="t1", session_id="s1", kind="main", seq=0,
                  input_total=1000, cache_read=1000, output=10)
        runs_a, _ = prefix_gap.decompose([r1, r2])
        runs_b, _ = prefix_gap.decompose([r2, r1])
        self.assertEqual(runs_a["r1"]["sessions_complete"], 0)
        self.assertEqual(runs_a["r1"]["sessions_unordered"], 1)
        self.assertEqual(runs_a["r1"]["gap_big"], 0)
        self.assertEqual(runs_a, runs_b)

    def test_resumed_session_copies_counted_once(self):
        job = make_job(self.dir)
        t1, t2, t3 = "2026-11-19T09:57:20.337Z", "2026-11-19T09:58:00.000Z", "2026-11-19T10:30:00.000Z"
        proj = job / "t3" / "agent" / "sessions" / "projects" / "p"
        write_jsonl(proj / "z_orig.jsonl", [asst("f1", usage(5, 0, 1000), "orig", timestamp=t1),
                                            asst("f2", usage(10, 1000, 300), "orig", timestamp=t2)])
        # resume copies history into a new file with a new sessionId; it sorts first by path, last by time
        write_jsonl(proj / "a_fork.jsonl", [asst("f1", usage(5, 0, 1000), "fork", timestamp=t1),
                                            asst("f2", usage(10, 1000, 300), "fork", timestamp=t2),
                                            asst("f3", usage(20, 0, 2000), "fork", timestamp=t3)])
        records, out, got = self.pipeline(job)
        rows = [json.loads(l) for l in records.read_text(encoding="utf-8").splitlines()]
        owners = {(r["request_id"], r["session_id"]) for r in rows if r["trial_id"] == "t3"}
        self.assertEqual(owners, {("f1", "orig"), ("f2", "orig"), ("f3", "fork")})
        reqs = [json.loads(l) for l in (out / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sum(r["request_id"].startswith("f") for r in reqs), 3)
        self.assertEqual(got["calls"], EXPECTED["calls"] + 3)
        self.assertEqual(got["input_total"], EXPECTED["input_total"] + 1005 + 1310 + 2020)

    def test_missing_cache_read_is_incomplete_not_zero(self):
        job = make_job(self.dir, m2_usage={"input_tokens": 50, "cache_creation_input_tokens": 200,
                                           "output_tokens": 10})
        _, out, got = self.pipeline(job)
        reqs = {r["request_id"]: r for r in map(json.loads, (out / "requests.jsonl").read_text(
            encoding="utf-8").splitlines())}
        self.assertIsNone(reqs["m2"]["cache_read"])
        self.assertEqual((got["sessions_complete"], got["sessions_incomplete"]), (1, 1))
        self.assertEqual((got["calls"], got["first"], got["gap_big"]), (2, 20005, 10010))

    def test_feynman_shrink_100pct_hit_and_multi_snapshot_resumed_copy_and_all_null_rev(self):
        # 1. Feynman F-P0-03: 100%-hit shrink (P=100000, T=1000, C=1000) -> gap_big=0, app=0, shrink_tokens=99000
        rows_shrink = [
            dict(run_id="r_sh", trial_id="t1", session_id="s1", kind="main", seq=0, input_total=100000, cache_read=0, output=10),
            dict(run_id="r_sh", trial_id="t1", session_id="s1", kind="main", seq=1, input_total=1000, cache_read=1000, output=10),
        ]
        runs_sh, det_sh = prefix_gap.decompose(rows_shrink)
        s = runs_sh["r_sh"]
        self.assertEqual((s["gap_big"], s["app"], s["uncached"], s["first"], s["shrink_pairs"], s["shrink_tokens"]),
                         (0, 0, 100000, 100000, 1, 99000))
        self.assertEqual(det_sh, [])

        # 2. Feynman F-P0-06a: Multi-snapshot streaming message copied into resumed transcript -> counted ONCE (0 conflicts)
        job_ms = self.dir / "job_multi_snap"
        t1, t2 = "2026-11-19T09:57:20+00:00", "2026-11-19T18:05:00+08:00"  # t2 is 10:05Z (after t1)
        proj = job_ms / "t1" / "p"
        write_jsonl(proj / "z_orig.jsonl", [
            asst("ms1", usage(100, 0, 900, 1), "orig", timestamp=t1),
            asst("ms1", usage(100, 0, 900, 50), "orig", timestamp=t1),
        ])
        write_jsonl(proj / "a_fork.jsonl", [
            asst("ms1", usage(100, 0, 900, 1), "fork", timestamp=t1),
            asst("ms1", usage(100, 0, 900, 50), "fork", timestamp=t1),
            asst("ms2", usage(20, 1000, 80, 10), "fork", timestamp=t2),
        ])
        # Also include an undated copy file; undated file must sort AFTER dated original
        write_jsonl(proj / "0_undated_copy.jsonl", [
            asst("ms1", usage(100, 0, 900, 50), "undated"),
        ])
        rec_p = self.dir / "ms_records.jsonl"
        out_p = self.dir / "ms_ledger"
        p_ad = run(SCRIPTS / "adapt_claude_code.py", job_ms, "--out", rec_p)
        self.assertEqual(p_ad.returncode, 0, p_ad.stderr)
        self.assertIn("0 conflicts", p_ad.stderr)
        p_lg = run(SCRIPTS / "ledger.py", rec_p, "--out", out_p)
        self.assertEqual(p_lg.returncode, 0, p_lg.stderr)
        summ = json.loads((out_p / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summ["unique_requests"], 2)
        self.assertEqual(summ["runs"]["job_multi_snap"]["metrics"]["input_total"]["complete_total"], 2100)

        # 3. Feynman F-P0-06b: Trailing all-null usage dict does NOT wipe valid earlier revision
        r0 = dict(run_id="r", trial_id="t", session_id="s", request_id="m1", attempt_id="1", revision=0,
                  kind="main", status="success", format="openai",
                  usage={"prompt_tokens": 100, "completion_tokens": 20},
                  source={"path": "x", "locator": "line:1"})
        r1 = dict(r0, revision=1, usage={"prompt_tokens": None, "completion_tokens": None},
                  source={"path": "x", "locator": "line:2"})
        reqs, _ = ledger.build([r0, r1])
        self.assertEqual((reqs[0]["input_total"], reqs[0]["output"], reqs[0]["usage_revision"]), (100, 20, 0))

        # 4. Jobs J-P1-05 & R2-P2-02: ledger validation & JSONL parse errors include precise location and details
        bad_row = dict(r0, kind="bogus")
        with self.assertRaises(ValueError) as ctx:
            ledger.build([bad_row])
        msg = str(ctx.exception)
        self.assertIn("record[1]", msg)
        self.assertIn("'bogus'", msg)
        self.assertIn("main", msg)

        bad_cached = dict(r0, usage={"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 20}})
        with self.assertRaises(ValueError) as ctx_c:
            ledger.validate(bad_cached, idx=7)
        self.assertIn("record[7]", str(ctx_c.exception))
        self.assertIn("cache_read (20) exceeds input_total (10)", str(ctx_c.exception))

        bad_jsonl = self.dir / "bad_line.jsonl"
        bad_jsonl.write_text(json.dumps(r0) + "\n{broken-json\n", encoding="utf-8")
        p_bad = run(SCRIPTS / "ledger.py", bad_jsonl, "--out", self.dir / "bad_out")
        self.assertEqual(p_bad.returncode, 2)
        self.assertIn("line 2", p_bad.stderr)

        # 5. GJ1-P1-10: flat .jsonl layout warns & reports conflict_requests in ledger summary,
        #    while --trial-id merges flat resumed transcripts cleanly with 0 conflicts
        flat_dir = self.dir / "flat_resumed"
        write_jsonl(flat_dir / "a.jsonl", [asst("same-m", usage(100, 0, 0, 10), "s1", timestamp=t1)])
        write_jsonl(flat_dir / "b.jsonl", [asst("same-m", usage(100, 0, 0, 10), "s2", timestamp=t2)])
        rec_flat = self.dir / "flat_rec.jsonl"
        out_flat = self.dir / "flat_ledger"
        p_fl = run(SCRIPTS / "adapt_claude_code.py", flat_dir, "--out", rec_flat)
        self.assertEqual(p_fl.returncode, 0, p_fl.stderr)
        self.assertIn("WARN: found 2 flat .jsonl files", p_fl.stderr)
        self.assertIn("1 conflicts", p_fl.stderr)
        p_flg = run(SCRIPTS / "ledger.py", rec_flat, "--out", out_flat)
        self.assertEqual(p_flg.returncode, 0, p_flg.stderr)
        flat_summ = json.loads((out_flat / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(flat_summ["conflict_requests"], 1)
        self.assertEqual(flat_summ["runs"]["flat_resumed"]["conflict_requests"], 1)

        rec_merged = self.dir / "merged_rec.jsonl"
        out_merged = self.dir / "merged_ledger"
        p_mg = run(SCRIPTS / "adapt_claude_code.py", flat_dir, "--trial-id", "t_merged", "--out", rec_merged)
        self.assertEqual(p_mg.returncode, 0, p_mg.stderr)
        self.assertIn("1 copied lines skipped, 0 conflicts", p_mg.stderr)
        p_mgl = run(SCRIPTS / "ledger.py", rec_merged, "--out", out_merged)
        self.assertEqual(p_mgl.returncode, 0, p_mgl.stderr)
        mg_summ = json.loads((out_merged / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(mg_summ["unique_requests"], 1)
        self.assertEqual(mg_summ["conflict_requests"], 0)
        self.assertEqual(mg_summ["runs"]["flat_resumed"]["metrics"]["input_total"]["complete_total"], 100)

        # 5b. GJ1-P1-10 R2: cross-trial duplicate ID (T1) MUST NOT break intra-trial resume dedup inside T2 (total=200),
        #     and blank --trial-id / --run-id MUST fail with exit 2
        combo_dir = self.dir / "combo_trials"
        write_jsonl(combo_dir / "T1" / "a.jsonl", [asst("shared-m", usage(100, 0, 0, 10), "s1", timestamp=t1)])
        write_jsonl(combo_dir / "T2" / "b.jsonl", [asst("shared-m", usage(100, 0, 0, 10), "s2", timestamp=t1)])
        write_jsonl(combo_dir / "T2" / "c.jsonl", [asst("shared-m", usage(100, 0, 0, 10), "s3", timestamp=t2)])
        rec_c = self.dir / "combo_rec.jsonl"
        out_c = self.dir / "combo_ledger"
        p_co = run(SCRIPTS / "adapt_claude_code.py", combo_dir, "--out", rec_c)
        self.assertEqual(p_co.returncode, 0, p_co.stderr)
        self.assertIn("1 copied lines skipped, 1 conflicts", p_co.stderr)
        p_col = run(SCRIPTS / "ledger.py", rec_c, "--out", out_c)
        self.assertEqual(p_col.returncode, 0, p_col.stderr)
        co_summ = json.loads((out_c / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(co_summ["unique_requests"], 2)
        self.assertEqual(co_summ["conflict_requests"], 1)
        self.assertEqual(co_summ["runs"]["combo_trials"]["metrics"]["input_total"]["complete_total"], 200)

        p_blank = run(SCRIPTS / "adapt_claude_code.py", combo_dir, "--trial-id", "   ", "--out", self.dir / "blank.jsonl")
        self.assertEqual(p_blank.returncode, 2)
        p_blank_r = run(SCRIPTS / "adapt_claude_code.py", combo_dir, "--run-id", " ", "--out", self.dir / "blank2.jsonl")
        self.assertEqual(p_blank_r.returncode, 2)


class LedgerOptionalFieldsTest(unittest.TestCase):
    def rec(self, rev, **extra):
        r = dict(run_id="r", trial_id="t", session_id="s", request_id="m", attempt_id="1", revision=rev,
                 kind="main", status="success", format="anthropic", usage=usage(1, 2, 3),
                 source={"path": "x", "locator": "line:%d" % rev})
        r.update(extra)
        return r

    def test_passthrough_and_absent(self):
        reqs, _ = ledger.build([self.rec(0, seq=3, context_reset=False), self.rec(1, seq=3, context_reset=False)])
        self.assertEqual((reqs[0]["seq"], reqs[0]["context_reset"]), (3, False))
        reqs, _ = ledger.build([self.rec(0)])
        self.assertNotIn("seq", reqs[0])
        self.assertNotIn("context_reset", reqs[0])

    def test_invalid(self):
        for bad in ([self.rec(0, seq=-1)], [self.rec(0, seq=True)], [self.rec(0, seq=None)],
                    [self.rec(0, context_reset=1)],
                    [self.rec(0, seq=1), self.rec(1, seq=2)],
                    [self.rec(0, seq=1), self.rec(1)],
                    [self.rec(0, context_reset=True), self.rec(1, context_reset=False)]):
            with self.assertRaises(ValueError):
                ledger.build(bad)

    def test_cli_exit_code(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.jsonl"
            p.write_text("".join(json.dumps(r) + "\n" for r in (self.rec(0, seq=1), self.rec(1, seq=2))),
                         encoding="utf-8")
            self.assertEqual(run(SCRIPTS / "ledger.py", p, "--out", Path(d) / "o").returncode, 2)


if __name__ == "__main__":
    unittest.main()
