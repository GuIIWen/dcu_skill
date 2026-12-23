#!/usr/bin/env python3
"""Single streaming chat/completions request with progress logging; stdlib only.

NOTE: Sends a live HTTP streaming request by default; pass --preview first to inspect the resolved payload without sending.
Exit codes: 0 = stream completed normally, 1 = HTTP/SSE/stream error, 2 = invalid CLI/input/env.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("request_file", type=Path, help="Input JSON request payload (must contain messages)")
    ap.add_argument("url", help="Full chat completions endpoint URL, e.g. http://<host>:<port>/v1/chat/completions")
    ap.add_argument("out_prefix", help="Output file prefix for .req.json / .progress.tsv / .reasoning.txt / .content.txt / .summary.json")
    ap.add_argument("--model", default=None, help="Model name to send (overrides request_file.model; required if missing)")
    ap.add_argument("--timeout", type=int, default=600, help="Client timeout in seconds (default: 600)")
    ap.add_argument("--reasoning-effort", default=None, help="Optional reasoning_effort field (e.g. low/high/max)")
    ap.add_argument("--thinking", choices=("keep", "true", "false"), default="keep",
                    help="Control chat_template_kwargs.thinking: keep input as-is (default), or force true/false")
    ap.add_argument("--temperature", type=float, default=None, help="Optional temperature override")
    ap.add_argument("--extra-body", default=None, help="Optional JSON object merged into request top level")
    ap.add_argument("--keep-max-tokens", action="store_true", help="Keep max_tokens from request_file (default drops it)")
    ap.add_argument("--api-key-env", default="", help="Env var name holding Bearer API key (never pass secret on CLI)")
    ap.add_argument("--sample-interval", type=float, default=15.0, help="Progress log interval in seconds (default: 15)")
    ap.add_argument("--preview", action="store_true", help="Print resolved request plan without sending HTTP request")
    return ap.parse_args(argv)


def build_request(args):
    req = json.loads(args.request_file.read_text(encoding="utf-8"))
    if not isinstance(req, dict):
        raise ValueError("request_file must contain a JSON object")
    if args.model:
        req["model"] = args.model
    model = req.get("model")
    if not isinstance(model, str) or not model.strip() or model.strip().startswith("<"):
        raise ValueError("model is required: pass --model or set a concrete model in request_file")
    if args.thinking != "keep":
        ctk = req.get("chat_template_kwargs")
        if not isinstance(ctk, dict):
            ctk = {}
        ctk["thinking"] = args.thinking == "true"
        req["chat_template_kwargs"] = ctk
    if args.reasoning_effort is not None:
        req["reasoning_effort"] = args.reasoning_effort
    if args.temperature is not None:
        req["temperature"] = args.temperature
    if args.extra_body:
        extra = json.loads(args.extra_body)
        if not isinstance(extra, dict):
            raise ValueError("--extra-body must be a JSON object")
        req.update(extra)
    req["stream"] = True
    req["stream_options"] = {"include_usage": True}
    if not args.keep_max_tokens:
        req.pop("max_tokens", None)
    return req


def main(argv=None):
    args = parse_args(argv)
    try:
        req = build_request(args)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.preview:
        preview = {
            "url": args.url,
            "model": req["model"],
            "messages": len(req.get("messages") or []),
            "timeout_s": args.timeout,
            "api_key_env": args.api_key_env or None,
            "api_key_present": bool(os.environ.get(args.api_key_env)) if args.api_key_env else False,
            "request_keys": sorted(req.keys()),
            "temperature": req.get("temperature"),
            "reasoning_effort": req.get("reasoning_effort"),
            "chat_template_kwargs": req.get("chat_template_kwargs"),
        }
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0

    out_prefix = Path(args.out_prefix)
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    req_path = Path(str(out_prefix) + ".req.json")
    prog_path = Path(str(out_prefix) + ".progress.tsv")
    reason_path = Path(str(out_prefix) + ".reasoning.txt")
    content_path = Path(str(out_prefix) + ".content.txt")
    summary_path = Path(str(out_prefix) + ".summary.json")

    req_path.write_text(json.dumps(req, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    headers = {"Content-Type": "application/json"}
    if args.api_key_env:
        token = os.environ.get(args.api_key_env, "")
        if not token:
            print(f"error: env var {args.api_key_env} is empty or unset", file=sys.stderr)
            return 2
        headers["Authorization"] = "Bearer " + token

    st = {"chunks": 0, "rchars": 0, "cchars": 0, "first": None}
    stop_event = threading.Event()
    t0 = time.time()
    finish = None
    usage = None
    err = None
    saw_done = False

    with (
        prog_path.open("w", encoding="utf-8", newline="\n") as prog,
        reason_path.open("w", encoding="utf-8", newline="\n") as reason,
        content_path.open("w", encoding="utf-8", newline="\n") as content,
    ):
        prog.write("t_s\tchunks\treasoning_chars\tcontent_chars\n")
        prog.flush()

        def sampler():
            interval = max(0.05, args.sample_interval)
            while not stop_event.wait(interval):
                prog.write("%.0f\t%d\t%d\t%d\n" % (time.time() - t0, st["chunks"], st["rchars"], st["cchars"]))
                prog.flush()

        t = threading.Thread(target=sampler, daemon=True)
        t.start()
        try:
            http_req = urllib.request.Request(args.url, json.dumps(req).encode("utf-8"), headers)
            with urllib.request.urlopen(http_req, timeout=args.timeout) as resp:
                non_sse_lines = []
                for raw in resp:
                    if time.time() - t0 > args.timeout:
                        err = f"client timeout {args.timeout}s"
                        break
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    if not line.startswith("data:"):
                        if not line.startswith(":"):
                            non_sse_lines.append(line)
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        saw_done = True
                        break
                    payload = json.loads(data)
                    if not isinstance(payload, dict):
                        err = "SSE payload is not a JSON object"
                        break
                    if payload.get("error"):
                        err = "SSE error: " + json.dumps(payload["error"], ensure_ascii=False)[:200]
                        break
                    usage = payload.get("usage") or usage
                    for ch in payload.get("choices") or ():
                        if not isinstance(ch, dict):
                            continue
                        dl = ch.get("delta") or {}
                        rc = dl.get("reasoning_content")
                        if rc:
                            if st["first"] is None:
                                st["first"] = round(time.time() - t0, 3)
                            st["rchars"] += len(rc)
                            reason.write(rc)
                            reason.flush()
                        cc = dl.get("content")
                        if cc:
                            if st["first"] is None:
                                st["first"] = round(time.time() - t0, 3)
                            st["cchars"] += len(cc)
                            content.write(cc)
                            content.flush()
                        finish = ch.get("finish_reason") or finish
                    st["chunks"] += 1
                if err is None and st["chunks"] == 0 and non_sse_lines:
                    raw_body = "\n".join(non_sse_lines)
                    try:
                        obj = json.loads(raw_body)
                        if isinstance(obj, dict) and obj.get("error"):
                            err = "API error: " + json.dumps(obj["error"], ensure_ascii=False)[:200]
                        else:
                            err = "unexpected non-SSE response body"
                    except ValueError:
                        err = f"unexpected non-SSE response: {raw_body[:160]}"
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:200]
            err = f"HTTP {exc.code}: {body}"
        except Exception as exc:
            err = repr(exc)
        finally:
            stop_event.set()
            t.join(timeout=1.0)
            el = time.time() - t0
            prog.write("%.0f\t%d\t%d\t%d\t(end)\n" % (el, st["chunks"], st["rchars"], st["cchars"]))
            prog.flush()

    if err is None:
        if st["chunks"] == 0:
            err = "empty response stream (0 chunks)"
        elif not saw_done and finish is None:
            err = "truncated stream (missing [DONE] and finish_reason)"
        elif st["rchars"] == 0 and st["cchars"] == 0:
            err = "empty assistant output (0 reasoning and 0 content chars)"

    summary = {
        "model": req["model"],
        "finish_reason": finish,
        "saw_done": saw_done,
        "error": err,
        "elapsed_s": round(el, 1),
        "first_chunk_s": st["first"],
        "chunks": st["chunks"],
        "reasoning_chars": st["rchars"],
        "content_chars": st["cchars"],
        "usage": usage,
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())
