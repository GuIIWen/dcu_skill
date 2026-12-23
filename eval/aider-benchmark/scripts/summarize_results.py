#!/usr/bin/env python3
"""汇总一个 aider benchmark 结果目录（只读，不需要容器，不需要 aider）。

用法:
  python3 summarize_results.py <结果目录> [--vs <另一个结果目录>] [--tsv out.tsv]

输出:
  - 总体: 习题数 / 第一次通过 / 两次内通过(含第一次) / 模型一个 token 都没返回的习题数 / 崩溃数
  - 分语言
  - 超时相关: aider 自己记的 num_error_outputs 之和
  - 需要人工留意的: 零 token 却"通过"的习题（多半是起始代码本来就能过）、崩溃的习题和最后一行异常
  - --vs: 两个目录逐题并排
口径与官方 `benchmark.py --stats` 一致: pass_rate_1 = 第一次尝试就通过, pass_rate_2 = 任意一次通过。
"""
import argparse
import collections
import csv
import glob
import json
import os
import re
import sys


def _opt_nonneg_int(d, key):
    if key not in d:
        return None
    v = d[key]
    return v if (type(v) is int and v >= 0) else None


def _opt_nonneg_num(d, key):
    if key not in d:
        return None
    v = d[key]
    return float(v) if (isinstance(v, (int, float)) and type(v) is not bool and v >= 0) else None


def load(d):
    rows = []
    for f in sorted(glob.glob(os.path.join(d, "*", "exercises", "practice", "*", ".aider.results.json"))):
        lang = os.path.relpath(f, d).split(os.sep)[0]
        name = os.path.basename(os.path.dirname(f))
        try:
            with open(f, encoding="utf-8") as fh:
                r = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            rows.append(dict(lang=lang, name=name, crash=f"corrupt/unreadable JSON: {exc}"))
            continue
        if not isinstance(r, dict) or "tests_outcomes" not in r:  # run_test 捕获异常时只写 exception
            last = ((r.get("exception") if isinstance(r, dict) else None) or "").strip().splitlines()
            rows.append(dict(lang=lang, name=name, crash=(last[-1] if last else "exception")))
            continue
        o = r["tests_outcomes"]
        if not isinstance(o, list) or any(type(x) is not bool for x in o):
            rows.append(dict(lang=lang, name=name, crash=f"invalid tests_outcomes (non-bool): {o!r}"))
            continue
        rows.append(dict(
            lang=lang,
            name=name,
            outcomes=o,
            p1=bool(o and o[0] is True),
            p2=any(x is True for x in o),
            dur=_opt_nonneg_num(r, "duration"),
            ctok=_opt_nonneg_int(r, "completion_tokens"),
            ptok=_opt_nonneg_int(r, "prompt_tokens"),
            err=r.get("num_error_outputs", 0) or 0,
            malformed=r.get("num_malformed_responses", 0) or 0,
        ))
    return rows


def summary(rows, title, planned=None):
    ok = [r for r in rows if "crash" not in r]
    n = len(rows)
    print("== %s  (%d 个结果文件)" % (title, n))
    if not n:
        if planned:
            print("  planned_pass_rate_1 0.0%% (0/%d)   planned_pass_rate_2 0.0%% (0/%d)" % (len(planned), len(planned)))
            print(f"  缺失计划题 ({len(planned)}/{len(planned)}): " + ", ".join(planned))
        return
    p1 = sum(r["p1"] for r in ok)
    p2 = sum(r["p2"] for r in ok)
    zero = [r for r in ok if r["ctok"] == 0]
    unk_ctok = [r for r in ok if r["ctok"] is None]
    known_ctok = [r for r in ok if r["ctok"] is not None]
    known_dur = [r for r in ok if r["dur"] is not None]
    print("  completed_pass_rate_1 %.1f%% (%d/%d)   completed_pass_rate_2 %.1f%% (%d/%d)   崩溃 %d   零 token %d   未知 token %d   num_error_outputs 合计 %d"
          % (100 * p1 / n, p1, n, 100 * p2 / n, p2, n, n - len(ok), len(zero), len(unk_ctok), sum(r["err"] for r in ok)))
    if planned:
        n_plan = len(planned)
        planned_set = set(planned)
        ok_planned = [r for r in ok if f"{r['lang']}/{r['name']}" in planned_set]
        pp1 = sum(r["p1"] for r in ok_planned)
        pp2 = sum(r["p2"] for r in ok_planned)
        print("  planned_pass_rate_1 %.1f%% (%d/%d)   planned_pass_rate_2 %.1f%% (%d/%d)  [原计划全量分母]"
              % (100 * pp1 / n_plan, pp1, n_plan, 100 * pp2 / n_plan, pp2, n_plan))
        seen = {f"{r['lang']}/{r['name']}" for r in rows}
        missing = [t for t in planned if t not in seen]
        if missing:
            print(f"  缺失计划题 ({len(missing)}/{n_plan}): " + ", ".join(missing))
    if ok:
        avg_dur_s = ("%.0fs" % (sum(r["dur"] for r in known_dur) / len(known_dur))) if known_dur else "unknown"
        print("  平均耗时 %s   completion_tokens 已知合计 %d (已知 %d/%d, unknown_completion_tokens=%d)"
              % (avg_dur_s, sum(r["ctok"] for r in known_ctok), len(known_ctok), len(ok), len(unk_ctok)))
    by = collections.defaultdict(list)
    for r in rows:
        by[r["lang"]].append(r)
    print("  %-11s %4s %7s %7s %6s %6s" % ("语言", "题数", "一次过", "两次内", "零token", "未知tok"))
    for k in sorted(by):
        v = by[k]
        print("  %-11s %4d %7d %7d %6d %6d" % (
            k, len(v), sum(1 for r in v if r.get("p1")), sum(1 for r in v if r.get("p2")),
            sum(1 for r in v if r.get("ctok") == 0 and "crash" not in r),
            sum(1 for r in v if r.get("ctok") is None and "crash" not in r),
        ))
    sus = [r for r in zero if r["p2"]]
    if sus:
        print("  零 token 却通过（多半是起始代码本来就能过测试，不是模型的功劳）: " +
              ", ".join("%s/%s" % (r["lang"], r["name"]) for r in sus))
    for r in rows:
        if "crash" in r:
            print("  崩溃 %s/%s: %s" % (r["lang"], r["name"], r["crash"][:120]))


def _fmt_opt_int(v):
    return "" if v is None else str(v)


def _fmt_opt_dur(v):
    return "" if v is None else "%.0f" % v


def _tsv_cell(v):
    return re.sub(r"[\t\r\n]+", " ", str(v))


def _write_single_tsv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(["lang", "exercise", "outcomes", "duration_s", "completion_tokens", "prompt_tokens", "num_error_outputs", "malformed"])
        for r in rows:
            if "crash" in r:
                w.writerow([_tsv_cell(r["lang"]), _tsv_cell(r["name"]), _tsv_cell("CRASH: " + r["crash"][:100]), "", "", "", "", ""])
            else:
                w.writerow([
                    _tsv_cell(r["lang"]), _tsv_cell(r["name"]), json.dumps(r["outcomes"]),
                    _fmt_opt_dur(r["dur"]), _fmt_opt_int(r["ctok"]), _fmt_opt_int(r["ptok"]),
                    str(r["err"]), str(r["malformed"]),
                ])


def _write_vs_tsv(path, ia, ib):
    all_keys = sorted(set(ia) | set(ib))
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(["lang", "exercise", "membership", "a_outcomes", "a_pass2", "a_ctok", "b_outcomes", "b_pass2", "b_ctok", "delta"])
        for k in all_keys:
            ra, rb = ia.get(k), ib.get(k)
            if ra is not None and rb is not None:
                mem = "both"
                ap2, bp2 = bool(ra.get("p2")), bool(rb.get("p2"))
                delta = "both_pass" if (ap2 and bp2) else ("a_only_pass" if ap2 else ("b_only_pass" if bp2 else "both_fail"))
            elif ra is not None:
                mem, delta = "only_a", "only_in_a"
            else:
                mem, delta = "only_b", "only_in_b"
            def fmt_side(r):
                if r is None:
                    return ("", "", "")
                if "crash" in r:
                    return (_tsv_cell("CRASH: " + r["crash"][:80]), "false", "")
                return (json.dumps(r["outcomes"]), "true" if r["p2"] else "false", _fmt_opt_int(r["ctok"]))
            ao, ap, ac = fmt_side(ra)
            bo, bp, bc = fmt_side(rb)
            w.writerow([_tsv_cell(k[0]), _tsv_cell(k[1]), mem, ao, ap, ac, bo, bp, bc, delta])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--vs")
    ap.add_argument("--tsv")
    ap.add_argument("--expected-tasks", help="Optional newline-delimited planned task list (lang/exercise) to report planned-denominator pass rate & missing tasks")
    a = ap.parse_args(argv)
    if not os.path.isdir(a.dir):
        print(f"ERROR: result directory does not exist or is not a directory: {a.dir}", file=sys.stderr)
        return 2
    if a.vs and not os.path.isdir(a.vs):
        print(f"ERROR: --vs result directory does not exist or is not a directory: {a.vs}", file=sys.stderr)
        return 2
    planned = None
    if a.expected_tasks:
        with open(a.expected_tasks, encoding="utf-8-sig") as ef:
            planned = sorted({line.strip() for line in ef if line.strip() and not line.strip().startswith("#")})
    A = load(a.dir)
    if not A and not planned:
        print(
            f"ERROR: no */exercises/practice/*/.aider.results.json found under {a.dir} "
            "(empty directory or wrong directory level; pass --expected-tasks if tracking an unstarted planned run)",
            file=sys.stderr,
        )
        return 2
    summary(A, os.path.basename(os.path.normpath(a.dir)), planned=planned)
    if a.vs:
        B = load(a.vs)
        if not B and not planned:
            print(
                f"ERROR: no */exercises/practice/*/.aider.results.json found under --vs {a.vs} "
                "(empty directory or wrong directory level)",
                file=sys.stderr,
            )
            return 2
        summary(B, os.path.basename(os.path.normpath(a.vs)), planned=planned)
        ia = {(r["lang"], r["name"]): r for r in A}
        ib = {(r["lang"], r["name"]): r for r in B}
        if a.tsv:
            _write_vs_tsv(a.tsv, ia, ib)
        keys = sorted(set(ia) & set(ib))
        only_a = sorted(set(ia) - set(ib))
        only_b = sorted(set(ib) - set(ia))
        print("== 逐题对照 (%d 题共有, 仅 A=%d, 仅 B=%d)" % (len(keys), len(only_a), len(only_b)))
        if keys:
            a_p2 = sum(1 for k in keys if ia[k].get("p2"))
            b_p2 = sum(1 for k in keys if ib[k].get("p2"))
            both_p2 = sum(1 for k in keys if ia[k].get("p2") and ib[k].get("p2"))
            only_a_p2 = sum(1 for k in keys if ia[k].get("p2") and not ib[k].get("p2"))
            only_b_p2 = sum(1 for k in keys if not ia[k].get("p2") and ib[k].get("p2"))
            print("  共同题集配对通过率 (N=%d): A %.1f%% (%d) vs B %.1f%% (%d) | 双方过=%d 仅A过=%d 仅B过=%d"
                  % (len(keys), 100 * a_p2 / len(keys), a_p2, 100 * b_p2 / len(keys), b_p2, both_p2, only_a_p2, only_b_p2))
        if only_a:
            print("  仅在 A 中: " + ", ".join(f"{k[0]}/{k[1]}" for k in only_a))
        if only_b:
            print("  仅在 B 中: " + ", ".join(f"{k[0]}/{k[1]}" for k in only_b))
        print("  %-30s | %-16s %6s %6s %3s | %-16s %6s %6s %3s" % (
            "题", "A 结果", "耗时", "ctok", "err", "B 结果", "耗时", "ctok", "err"
        ))
        for k in keys:
            def cell(r):
                if "crash" in r:
                    return ("CRASH", "-", "-", 0)
                return (
                    json.dumps(r["outcomes"]),
                    "-" if r["dur"] is None else "%.0f" % r["dur"],
                    "-" if r["ctok"] is None else str(r["ctok"]),
                    r["err"],
                )
            x, y = cell(ia[k]), cell(ib[k])
            print("  %-30s | %-16s %6s %6s %3d | %-16s %6s %6s %3d" % (
                k[0] + "/" + k[1], x[0], x[1], x[2], x[3], y[0], y[1], y[2], y[3]
            ))
    elif a.tsv:
        _write_single_tsv(a.tsv, A)
    return 0


if __name__ == "__main__":
    sys.exit(main())
