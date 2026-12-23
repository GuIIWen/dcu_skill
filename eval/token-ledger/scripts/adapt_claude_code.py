#!/usr/bin/env python3
"""Adapt Claude Code session transcripts (*.jsonl) to ledger records v1; stdlib only."""
import argparse
from datetime import datetime, timezone
import json
import sys
from pathlib import Path


def records(path, rel, run_id, trial_id, trial_owner, global_trials=None):
    """Return (ledger records, unparsable lines, copied lines, conflict details) for one transcript.

    trial_owner maps (trial_id, message.id) -> (rel, seen_usage_sigs: set[str]) for intra-trial resume dedup.
    global_trials maps message.id -> (first_trial_id, first_rel) for cross-trial duplicate ID conflict reporting.
    Keeping the two scopes separate ensures a cross-trial duplicate ID in T1 never breaks intra-trial resume
    deduplication inside T2."""
    if global_trials is None:
        global_trials = {}
    subagent_file = "subagents" in Path(rel).parts[:-1]
    first = {}  # message.id -> (seq, context_reset)
    reset_pending = False
    bad = copies = 0
    conflicts = []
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
            usage = m.get("usage")
            usage_obj = usage if isinstance(usage, dict) else None
            usage_sig = json.dumps(usage_obj, sort_keys=True, ensure_ascii=False)
            tkey = (trial_id, m["id"])
            tprev = trial_owner.get(tkey)
            conflict_meta = None
            if tprev is not None:
                prev_rel, prev_sigs = tprev
                if prev_rel != rel:
                    if usage_sig in prev_sigs:
                        copies += 1
                        continue
                    conflict_meta = {
                        "kind": "same_trial_conflicting_usage",
                        "other_trial_id": trial_id,
                        "other_path": prev_rel,
                        "path": rel,
                        "locator": f"line:{lineno}",
                        "request_id": m["id"],
                    }
                    conflicts.append(conflict_meta)
                else:
                    # Same file may emit multiple cumulative streaming snapshots for one message.id
                    prev_sigs.add(usage_sig)
            else:
                trial_owner[tkey] = (rel, {usage_sig})
                gprev = global_trials.get(m["id"])
                if gprev is None:
                    global_trials[m["id"]] = (trial_id, rel)
                elif gprev[0] != trial_id:
                    conflict_meta = {
                        "kind": "cross_trial_duplicate_id",
                        "other_trial_id": gprev[0],
                        "other_path": gprev[1],
                        "path": rel,
                        "locator": f"line:{lineno}",
                        "request_id": m["id"],
                    }
                    conflicts.append(conflict_meta)
            if m["id"] not in first:
                first[m["id"]] = (len(first), reset_pending)
                reset_pending = False
            seq, reset = first[m["id"]]
            sid = o.get("sessionId")
            # subagent transcripts carry the parent sessionId; keep each file its own session
            session_id = Path(rel).stem if subagent_file or not isinstance(sid, str) or not sid else sid
            rec = dict(run_id=run_id, trial_id=trial_id, session_id=session_id, request_id=m["id"],
                       attempt_id="1", revision=lineno,
                       kind="subagent" if subagent_file or o.get("isSidechain") is True else "main",
                       status="success", format="anthropic",
                       usage=usage_obj,
                       source={"path": rel, "locator": "line:%d" % lineno},
                       seq=seq, context_reset=reset)
            if conflict_meta is not None:
                rec["conflict"] = conflict_meta
            out.append(rec)
    return out, bad, copies, conflicts


_MAX_UTC = datetime.max.replace(tzinfo=timezone.utc)


def _parse_ts_utc(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def span(path):
    """(has_missing_ts, first_utc, last_utc) in a transcript; dated originals sort before copies and undated files."""
    ts = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                t = json.loads(line).get("timestamp")
            except (ValueError, AttributeError):
                continue
            dt = _parse_ts_utc(t)
            if dt is not None:
                ts.append(dt)
    return (0, min(ts), max(ts)) if ts else (1, _MAX_UTC, _MAX_UTC)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--trial-id", help="Explicit trial_id for all transcripts under root (merges flat resumed files into one trial)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.run_id is not None and not args.run_id.strip():
        print("adapt error: --run-id must be a non-empty string", file=sys.stderr)
        return 2
    if args.trial_id is not None and not args.trial_id.strip():
        print("adapt error: --trial-id must be a non-empty string", file=sys.stderr)
        return 2
    explicit_run_id = args.run_id.strip() if args.run_id is not None else None
    explicit_trial_id = args.trial_id.strip() if args.trial_id is not None else None
    root = args.root.resolve()
    try:
        if root.is_file():
            files = [(root, root.name, explicit_trial_id or root.name)]
            run_id = explicit_run_id or root.parent.name
        elif root.is_dir():
            found = [p for p in sorted(root.rglob("*.jsonl")) if p.is_file()]
            flat_count = sum(1 for p in found if len(p.relative_to(root).parts) == 1)
            if not explicit_trial_id and flat_count > 1:
                print(
                    f"WARN: found {flat_count} flat .jsonl files directly under {root} without <trial_id>/ subdirectories; "
                    "each file will be assigned its own trial_id (cross-file resumed copies will be kept as conflicts instead of deduplicated). "
                    "Organize as <root>/<trial_id>/*.jsonl or pass --trial-id <id>.",
                    file=sys.stderr,
                )
            files = [(p, p.relative_to(root).as_posix(), explicit_trial_id or p.relative_to(root).parts[0])
                     for p in found]
            run_id = explicit_run_id or root.name
        else:
            raise OSError("not found: %s" % root)
        files.sort(key=lambda f: span(f[0]) + (f[1],))
        rows, bad, copies, conflicts, trial_owner, global_trials = [], 0, 0, [], {}, {}
        for path, rel, trial_id in files:
            r, b, c, cf = records(path, rel, run_id, trial_id, trial_owner, global_trials)
            rows += r
            bad += b
            copies += c
            conflicts += cf
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf-8")
    except OSError as exc:
        print("adapt error: "+str(exc), file=sys.stderr)
        return 2
    print("adapt_claude_code: %d files, %d records, %d unparsable lines skipped, %d copied lines skipped, %d conflicts"
          % (len(files), len(rows), bad, copies, len(conflicts)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
