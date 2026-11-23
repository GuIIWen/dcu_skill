#!/usr/bin/env python3
"""Split uncached input of ordered sessions in ledger requests.jsonl into prefix-gap causes; stdlib only.

Per adjacent call pair (P = previous input_total, T = this input_total, C = this cache_read):
uncached T-C = app (T-P) - beyond (C-P when C>P, reused previously generated tokens)
               + gap (max(0, P-C), split into <=page / <=small / bigger).
The first call of a session, or one with context_reset, counts as first (T-C)."""
import argparse
import json
import sys
from pathlib import Path

COUNTERS = ("calls", "pairs", "input_total", "cache_read", "uncached", "first", "app", "beyond",
            "gap_page", "gap_small", "gap_big", "n_page", "n_small", "n_big",
            "sessions_complete", "sessions_incomplete", "sessions_unordered")


def decompose(rows, kind="main", page=256, small=4096):
    """Return ({run_id: summary}, [big gap details])."""
    groups = {}
    for r in rows:
        if r.get("kind") == kind:
            groups.setdefault((r["run_id"], r["trial_id"], r["session_id"]), []).append(r)
    runs, details = {}, []
    for (run, trial, session) in sorted(groups):
        group = groups[(run, trial, session)]
        a = runs.setdefault(run, dict(dict.fromkeys(COUNTERS, 0), run_id=run, kind=kind, page=page, small=small))
        if any(r.get("seq") is None for r in group):
            a["sessions_unordered"] += 1
            continue
        if any(r.get("input_total") is None or r.get("cache_read") is None for r in group):
            a["sessions_incomplete"] += 1
            continue
        a["sessions_complete"] += 1
        prev = None
        for r in sorted(group, key=lambda r: r["seq"]):
            T, C = r["input_total"], r["cache_read"]
            a["calls"] += 1
            a["input_total"] += T
            a["cache_read"] += C
            if prev is None or r.get("context_reset"):
                a["first"] += T - C
            else:
                P = prev["input_total"]
                a["pairs"] += 1
                a["app"] += T - P
                if C > P:
                    a["beyond"] += C - P
                g = max(0, P - C)
                k = "page" if g <= page else "small" if g <= small else "big"
                a["gap_" + k] += g
                a["n_" + k] += 1
                if k == "big":
                    details.append(dict(run_id=run, trial_id=trial, session_id=session, seq=r["seq"],
                                        P=P, C=C, T=T, prev_output=prev.get("output"), shrink=T < P,
                                        source=r.get("usage_source")))
            prev = r
    for a in runs.values():
        a["uncached"] = a["input_total"] - a["cache_read"]
        assert a["uncached"] == a["first"] + a["app"] - a["beyond"] + a["gap_page"] + a["gap_small"] + a["gap_big"], a
    return runs, details


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("requests", type=Path, help="requests.jsonl written by ledger.py")
    parser.add_argument("--kind", default="main")
    parser.add_argument("--page", type=int, default=256, help="engine page/block size")
    parser.add_argument("--small", type=int, default=4096)
    parser.add_argument("--detail", type=Path, help="write one line per big gap")
    args = parser.parse_args()
    try:
        rows = [json.loads(line) for line in args.requests.read_text(encoding="utf-8-sig").splitlines()
                if line.strip()]
        runs, details = decompose(rows, args.kind, args.page, args.small)
        if args.detail:
            args.detail.write_text("".join(json.dumps(d, ensure_ascii=False)+"\n" for d in details),
                                   encoding="utf-8")
    except (ValueError, OSError, TypeError, KeyError) as exc:
        print("prefix_gap error: "+str(exc), file=sys.stderr)
        return 2
    for run in sorted(runs):
        print(json.dumps(runs[run], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
