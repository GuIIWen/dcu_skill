#!/usr/bin/env python3
"""Adapt Claude Code session transcripts (*.jsonl) to ledger records v1; stdlib only."""
import argparse
import json
import sys
from pathlib import Path


def records(path, rel, run_id, trial_id):
    """Return (ledger records, unparsable line count) for one transcript."""
    subagent_file = "subagents" in Path(rel).parts[:-1]
    first = {}  # message.id -> (seq, context_reset)
    reset_pending = False
    bad = 0
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if not isinstance(o, dict):
                bad += 1
                continue
            if o.get("type") == "system" and o.get("subtype") == "compact_boundary":
                reset_pending = True
                continue
            if o.get("type") != "assistant" or o.get("isApiErrorMessage"):
                continue
            m = o.get("message")
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
                bad += 1
                continue
            if m.get("model") == "<synthetic>":
                continue
            if m["id"] not in first:
                first[m["id"]] = (len(first), reset_pending)
                reset_pending = False
            seq, reset = first[m["id"]]
            sid = o.get("sessionId")
            # subagent transcripts carry the parent sessionId; keep each file its own session
            session_id = Path(rel).stem if subagent_file or not isinstance(sid, str) or not sid else sid
            usage = m.get("usage")
            out.append(dict(run_id=run_id, trial_id=trial_id, session_id=session_id, request_id=m["id"],
                            attempt_id="1", revision=lineno,
                            kind="subagent" if subagent_file or o.get("isSidechain") is True else "main",
                            status="success", format="anthropic",
                            usage=usage if isinstance(usage, dict) else None,
                            source={"path": rel, "locator": "line:%d" % lineno},
                            seq=seq, context_reset=reset))
    return out, bad


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if root.is_file():
            files = [(root, root.name, root.name)]
            run_id = args.run_id or root.parent.name
        elif root.is_dir():
            files = [(p, p.relative_to(root).as_posix(), p.relative_to(root).parts[0])
                     for p in sorted(root.rglob("*.jsonl")) if p.is_file()]
            run_id = args.run_id or root.name
        else:
            raise OSError("not found: %s" % root)
        rows, bad = [], 0
        for path, rel, trial_id in files:
            r, b = records(path, rel, run_id, trial_id)
            rows += r
            bad += b
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf-8")
    except OSError as exc:
        print("adapt error: "+str(exc), file=sys.stderr)
        return 2
    print("adapt_claude_code: %d files, %d records, %d unparsable lines skipped" % (len(files), len(rows), bad),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
