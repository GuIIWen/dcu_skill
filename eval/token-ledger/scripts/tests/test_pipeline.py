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

OLD_GAP_DECOMP = Path(r"D:\work\note\dsv4_effort_replay\gap_decomp.py")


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
                app=-2495, beyond=480, gap_page=0, gap_small=350, gap_big=18005, n_page=2, n_small=1, n_big=1,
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

    @unittest.skipUnless(OLD_GAP_DECOMP.exists(), "old gap_decomp.py not present")
    def test_matches_old_gap_decomp(self):
        job = make_job(self.dir)
        _, _, got = self.pipeline(job)
        p = subprocess.run([sys.executable, "-I", str(OLD_GAP_DECOMP), str(self.dir), "job1"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        old = json.loads(p.stdout)
        old["input_total"], old["cache_read"] = old.pop("total_in"), old.pop("cread")
        keys = [k for k in EXPECTED if not k.startswith("sessions_")]
        self.assertEqual({k: got[k] for k in keys}, {k: old[k] for k in keys})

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
        self.assertEqual((got["calls"], got["first"], got["gap_big"]), (2, 20005, 18005))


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
