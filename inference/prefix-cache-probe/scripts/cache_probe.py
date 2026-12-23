#!/usr/bin/env python3
"""Prefix-cache behaviour probe for OpenAI-compatible endpoints; stdlib only.

Default is preview: prints the plan and sends nothing. Add --execute to send requests.
Each endpoint x case uses a fresh random prefix (name + timestamp), so it starts cold.
Ideal cached counts assume the engine reuses whole pages of an exactly repeated prefix."""
import argparse
import hashlib
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CASES = ("repeat", "append", "mid", "gen", "session")
VERDICTS = ("HIT", "PARTIAL", "MISS", "UNKNOWN", "INFO", "ERROR")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_endpoint(spec):
    name, sep, rest = spec.partition("=")
    parts = rest.split("|")
    if not sep or not name or len(parts) not in (2, 3) or not parts[0] or not parts[1]:
        raise argparse.ArgumentTypeError("expected NAME=URL|MODEL[|KEY_ENV]: " + spec)
    return dict(name=name, url=parts[0].rstrip("/"), model=parts[1], key_env=parts[2] if len(parts) == 3 else "")


def parse_plan_endpoint(spec):
    """Parse [NAME=]PLAN_OR_RECORD_JSON[|KEY_ENV] from sglang-pd-deploy plan.json or dcu-serve-deploy deploy_record.json."""
    head, pipe, key_env = spec.rpartition("|")
    if not pipe:
        head, key_env = spec, ""
    name, sep, rest = head.partition("=")
    if sep and "/" not in name and "\\" not in name:
        ep_name, plan_str = name.strip(), rest.strip()
    else:
        ep_name, plan_str = "", head.strip()
    if not plan_str:
        raise argparse.ArgumentTypeError("expected [NAME=]PLAN_OR_RECORD_JSON[|KEY_ENV]: " + spec)
    plan_path = Path(plan_str)
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise argparse.ArgumentTypeError(f"cannot read {plan_path}: {exc}") from exc
    if not isinstance(plan, dict):
        raise argparse.ArgumentTypeError(f"invalid JSON object: {plan_path}")

    # Support lightweight dcu-serve-deploy deploy_record.json directly
    if plan.get("record_type") == "dcu_serve_deploy":
        ep_url = plan.get("endpoint_url")
        model = plan.get("served_model_name")
        if not isinstance(ep_url, str) or not ep_url.strip() or not isinstance(model, str) or not model.strip():
            raise argparse.ArgumentTypeError(f"deploy_record.json missing endpoint_url or served_model_name: {plan_path}")
        base_url = ep_url.rstrip("/")
        if not base_url.endswith("/v1"):
            base_url += "/v1"
        ps = plan.get("page_size")
        detected_page = ps if (type(ps) is int and ps > 0) else None
        ep_name = ep_name or str(plan.get("run_id") or plan_path.stem)
        return dict(
            name=ep_name,
            url=base_url,
            model=model,
            key_env=key_env.strip(),
            plan_path=str(plan_path),
            detected_page=detected_page,
            detected_page_source="record" if detected_page is not None else None,
        )

    router_url = (plan.get("router") or {}).get("url")
    model = plan.get("served_model_name")
    if not router_url or not model:
        raise argparse.ArgumentTypeError(f"plan.json missing router.url or served_model_name: {plan_path}")
    ep_name = ep_name or str(plan.get("prefix") or plan_path.stem)
    detected_page = None
    sibling_params = plan_path.parent / "params.json"
    if sibling_params.is_file():
        try:
            params = json.loads(sibling_params.read_text(encoding="utf-8-sig"))
            stale = False
            exp_sha = plan.get("params_sha256")
            if isinstance(exp_sha, str) and exp_sha.strip():
                if _sha256_file(sibling_params).lower() != exp_sha.strip().lower():
                    print(f"WARN: ignoring sibling {sibling_params} (params_sha256 mismatch with {plan_path})", file=sys.stderr)
                    stale = True
            plan_rid = plan.get("render_id")
            if not stale and plan_rid is not None and params.get("render_id") != plan_rid:
                print(f"WARN: ignoring sibling {sibling_params} (render_id mismatch with {plan_path})", file=sys.stderr)
                stale = True
            if not stale:
                resolved = params.get("resolved")
                if isinstance(resolved, dict) and resolved:
                    member_pages = []
                    for mname, mval in sorted(resolved.items()):
                        if isinstance(mval, dict) and isinstance(mval.get("args"), dict) and "page-size" in mval["args"]:
                            member_pages.append((mname, mval["args"]["page-size"]))
                        else:
                            member_pages.append((mname, None))
                    valid_ints = [p for _, p in member_pages if type(p) is int and p > 0]
                    if len(valid_ints) == len(member_pages) and len(set(valid_ints)) == 1:
                        detected_page = valid_ints[0]
                    elif any(p is not None for _, p in member_pages):
                        detail = ", ".join(
                            f"{mn}={'missing' if pv is None else repr(pv)}" for mn, pv in member_pages
                        )
                        print(
                            f"WARN: ignoring incomplete/ambiguous/invalid page-size in {sibling_params} ({detail}); "
                            "all members must declare the same positive integer page-size",
                            file=sys.stderr,
                        )
        except (OSError, ValueError):
            pass
    return dict(
        name=ep_name,
        url=router_url.rstrip("/") + "/v1",
        model=model,
        key_env=key_env.strip(),
        plan_path=str(plan_path),
        detected_page=detected_page,
        detected_page_source="plan_params" if detected_page is not None else None,
    )


def floor_page(n, page):
    return None if n is None else n // page * page


def verdict(error, cached, ideal, page, *, case=None):
    if error:
        return "ERROR"
    if cached is None:
        return "UNKNOWN"
    if type(cached) is not int or cached < 0:
        return "ERROR"
    if ideal is None or ideal <= 0:
        return "INFO"
    if cached == 0:
        return "MISS"
    if case == "repeat" or ideal <= page:
        return "HIT" if cached >= ideal else "PARTIAL"
    if cached >= ideal - page and (cached / ideal) >= 0.85:
        return "HIT"
    return "PARTIAL"


def to_text(messages):
    return "\n".join(m["role"] + ": " + m["content"] for m in messages)


def http_call(ep, api, content, max_tokens, args):
    """Return (usage dict or None, generated text, error string or None, latency)."""
    if api == "chat":
        body = dict(messages=[dict(role="user", content=content)] if isinstance(content, str) else content)
    else:
        body = dict(prompt=content if isinstance(content, str) else to_text(content))
    body.update(model=ep["model"], max_tokens=max_tokens, temperature=0)
    if max_tokens > 1 and args.ignore_eos:
        body["ignore_eos"] = True
    headers = {"Content-Type": "application/json"}
    key = os.environ.get(ep["key_env"], "") if ep["key_env"] else ""
    if key:
        headers["Authorization"] = "Bearer " + key
    path = "/chat/completions" if api == "chat" else "/completions"
    req = urllib.request.Request(ep["url"] + path, json.dumps(body).encode(), headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            o = json.loads(resp.read().decode("utf-8", "replace"))
        if not isinstance(o, dict):
            return None, "", "API error: non-object JSON response", time.time() - t0
        if o.get("error"):
            return None, "", ("API error: " + json.dumps(o["error"], ensure_ascii=False))[:200], time.time() - t0
        choices = o.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return None, "", "API error: missing choices in HTTP 200 response", time.time() - t0
        choice = choices[0]
        text = choice.get("text") if api == "completions" else (choice.get("message") or {}).get("content")
        return o.get("usage"), text or "", None, time.time() - t0
    except urllib.error.HTTPError as exc:
        err = "HTTP %d: %s" % (exc.code, exc.read().decode("utf-8", "replace")[:200])
    except (OSError, ValueError, AttributeError) as exc:
        err = (type(exc).__name__ + ": " + str(exc))[:200]
    return None, "", err, time.time() - t0


class Runner:
    def __init__(self, ep, case, args, execute):
        self.ep, self.case, self.args, self.execute = ep, case, args, execute
        tag = "%s-%s-%d" % (ep["name"], case, time.time() * 1000)
        self.rng = random.Random(tag)
        self.tag = "probe-" + tag
        self.rows = []
        self.prompt_words = 0

    def words(self, n):
        return " ".join(str(self.rng.randrange(10**5, 10**6)) for _ in range(n))

    def send(self, step, content, ideal=None, approx=False, max_tokens=1, note=None):
        text = content if isinstance(content, str) else to_text(content)
        self.prompt_words += len(text.split())
        if not self.execute:
            self.rows.append(None)
            return dict(prompt_tokens=None, completion_tokens=None, text="")
        usage, gen, err, latency = http_call(self.ep, self.args.api, content, max_tokens, self.args)
        usage = usage if isinstance(usage, dict) else {}
        details = usage.get("prompt_tokens_details")
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        if not err:
            for k, val in (("prompt_tokens", pt), ("cached_tokens", cached), ("completion_tokens", ct)):
                if val is not None and (type(val) is not int or val < 0):
                    err = f"invalid usage.{k}: {val!r}"
                    break
        # Check cross-field invariant independently so an earlier error (e.g. invalid completion_tokens) never leaves cached > prompt intact
        if type(pt) is int and pt >= 0 and type(cached) is int and cached >= 0 and cached > pt:
            rel_err = f"invalid usage: cached_tokens ({cached}) > prompt_tokens ({pt})"
            err = f"{err}; {rel_err}" if err else rel_err
            cached = None
        if err:
            # Never pass non-integer/negative counts into downstream floor_page() or arithmetic
            if type(pt) is not int or pt < 0:
                pt = None
            if type(cached) is not int or cached < 0:
                cached = None
            if type(ct) is not int or ct < 0:
                ct = None
        row = dict(endpoint=self.ep["name"], api=self.args.api, case=self.case, step=step,
                   prompt_tokens=pt, cached_tokens=cached,
                   completion_tokens=ct, ideal_cached=ideal, ideal_approx=approx,
                   verdict=verdict(err, cached, ideal, self.args.page, case=self.case),
                   latency_s=round(latency, 3), error=err)
        if note:
            row["note"] = note
        emit(row, self.args)
        self.rows.append(row)
        return dict(row, text=gen)

    def summary(self):
        counts = {v: sum(r["verdict"] == v for r in self.rows) for v in VERDICTS}
        out = dict(summary=True, endpoint=self.ep["name"], api=self.args.api, case=self.case,
                   requests=len(self.rows), error_requests=counts["ERROR"], counts=counts)
        if self.case == "repeat":
            out["first_hit_at"] = next((r["step"] for r in self.rows if r["verdict"] == "HIT"), None)
        if self.case == "session":
            known = [r for r in self.rows
                     if r["verdict"] != "ERROR" and r["ideal_cached"] and r["cached_tokens"] is not None]
            out["sum_cached"] = sum(r["cached_tokens"] for r in known)
            out["sum_ideal"] = sum(r["ideal_cached"] for r in known)
            out["cached_over_ideal"] = round(out["sum_cached"] / out["sum_ideal"], 4) if out["sum_ideal"] else None
        return out


def run_case(r):
    a, page = r.args, r.args.page
    n_new = max(1, a.prefix_words // 6)
    if r.case == "session":
        msgs = [dict(role="system", content=r.tag + " " + r.words(a.prefix_words))]
        prev = None
        for turn in range(1, a.turns + 1):
            msgs.append(dict(role="user", content=r.words(400)))
            res = r.send(turn, list(msgs), ideal=floor_page(prev, page) if turn > 1 else None)
            if res["prompt_tokens"] is not None:
                prev = res["prompt_tokens"]
            msgs.append(dict(role="assistant", content=r.words(200)))
        return
    x = (r.tag + " " + r.words(a.prefix_words)).split()
    text = " ".join(x)
    if r.case == "gen":
        first = r.send(1, text, max_tokens=a.gen_tokens)
        new = r.words(n_new)
        note = None
        if a.api == "chat" and not first["text"].strip() and (first["completion_tokens"] or 0) > 0:
            total = None
            note = "empty_content_likely_reasoning_only; use --api completions to probe generated token reuse"
        else:
            total = None if first["prompt_tokens"] is None or first["completion_tokens"] is None \
                else first["prompt_tokens"] + first["completion_tokens"]
        nxt = text + first["text"] + " " + new if a.api == "completions" else \
            [dict(role="user", content=text), dict(role="assistant", content=first["text"]),
             dict(role="user", content=new)]
        r.send(2, nxt, ideal=floor_page(total, page), note=note)
        return
    first = r.send(1, text)
    px = first["prompt_tokens"]
    if r.case == "repeat":
        for step in range(2, a.repeats + 1):
            res = r.send(step, text, ideal=floor_page(px, page))
            if px is None and res["prompt_tokens"] is not None:
                px = res["prompt_tokens"]
    elif r.case == "append":
        r.send(2, text + " " + r.words(n_new), ideal=floor_page(px, page))
    elif r.case == "mid":
        for step, frac in ((2, 0.8), (3, 0.4)):
            cut = int(len(x) * frac)
            ideal = None if px is None else floor_page(int(px * cut / len(x)), page)
            r.send(step, " ".join(x[:cut]) + " " + r.words(n_new), ideal=ideal, approx=True)


def emit(row, args):
    line = json.dumps(row, ensure_ascii=False)
    print(line, flush=True)
    if args.out_file:
        args.out_file.write(line + "\n")
        args.out_file.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", action="append", default=[], type=parse_endpoint,
                        help="NAME=URL|MODEL[|KEY_ENV]; URL is the /v1 root; KEY_ENV names an env var")
    parser.add_argument("--from-plan", "--from-record", dest="from_plan", action="append", default=[], type=parse_plan_endpoint,
                        help="[NAME=]PLAN_OR_RECORD_JSON[|KEY_ENV]; read sglang-pd-deploy plan.json or dcu-serve-deploy deploy_record.json")
    parser.add_argument("--api", choices=("chat", "completions"), default="chat")
    parser.add_argument("--cases", default=",".join(CASES))
    parser.add_argument("--prefix-words", type=int, default=1500)
    parser.add_argument("--page", type=int, default=None,
                        help="engine page/block size (default: auto-detected from sibling params.json when unambiguous, else 256)")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--turns", type=int, default=10)
    parser.add_argument("--gen-tokens", type=int, default=300)
    parser.add_argument("--ignore-eos", action="store_true", help="sglang/vLLM extension, only for gen")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--out")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    endpoints = list(args.endpoint) + list(args.from_plan)
    if not endpoints:
        parser.error("at least one --endpoint or --from-plan is required")
    if args.page is not None:
        page_source = "explicit"
    else:
        all_detected = [ep.get("detected_page") for ep in endpoints]
        non_null = {p for p in all_detected if p is not None}
        if all(p is not None for p in all_detected) and len(non_null) == 1:
            args.page = next(iter(non_null))
            sources = sorted({ep.get("detected_page_source") or "auto" for ep in endpoints})
            page_source = sources[0] if len(sources) == 1 else "auto:" + ",".join(sources)
        else:
            args.page = 256
            page_source = "default_fallback"
            per_ep = ", ".join(f"{ep['name']}={ep.get('detected_page')}" for ep in endpoints)
            reason = "mixed/missing" if non_null else "undetected"
            print(
                f"WARN: falling back to --page 256 ({reason} page-size across endpoints: {per_ep}); pass --page explicitly",
                file=sys.stderr,
            )
    args.page_source = page_source
    args.endpoint = endpoints
    cases = [c.strip() for c in args.cases.split(",") if c.strip()]
    bad = [c for c in cases if c not in CASES]
    if bad or not cases:
        parser.error("unknown cases: %s" % ",".join(bad))
    if min(args.prefix_words, args.page, args.repeats, args.turns, args.gen_tokens) < 1:
        parser.error("sizes and counts must be positive")
    args.out_file = None
    if not args.execute:
        total = 0
        for ep in args.endpoint:
            for case in cases:
                r = Runner(ep, case, args, execute=False)
                run_case(r)
                total += len(r.rows)
                print(json.dumps(dict(plan=True, endpoint=ep["name"], url=ep["url"], model=ep["model"],
                                      api=args.api, page=args.page, page_source=args.page_source,
                                      case=case, requests=len(r.rows),
                                      prompt_words_est=r.prompt_words, key_env=ep["key_env"] or None,
                                      key_set=bool(ep["key_env"] and os.environ.get(ep["key_env"]))),
                                 ensure_ascii=False))
        print("preview only: %d requests planned; add --execute to send" % total, file=sys.stderr)
        return 0
    errors = 0
    try:
        if args.out:
            args.out_file = open(args.out, "w", encoding="utf-8")
        summaries = []
        for ep in args.endpoint:
            for case in cases:
                r = Runner(ep, case, args, execute=True)
                run_case(r)
                errors += sum(row["verdict"] == "ERROR" for row in r.rows)
                summaries.append(r.summary())
        for s in summaries:
            emit(s, args)
    finally:
        if args.out_file:
            args.out_file.close()
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
