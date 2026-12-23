#!/usr/bin/env python3
"""Preview or execute an exact Harbor task subset without shell interpolation."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from prepare_images import load_ids, selection_hash


SENSITIVE_AK_KEY_RE = re.compile(
    r"^(?:token|auth|pwd|cred|secret|key)$"
    r"|(?:^|[_.-])(?:api_?key|access_?key|secret_?key|private_?key|client_?secret|authorization|password|passwd|secret|credential|cookie|bearer|session_?id"
    r"|(?:access|auth|refresh|bearer|id|session|oauth|api|secret|security|csrf|xsrf|client|user|service)[_-]?token|token[_-]?(?:secret|key|auth|value))(?:$|[_.-])",
    re.I,
)
SENSITIVE_AK_VAL_RE = re.compile(
    r"(?:bearer\s+\S+|(?<![A-Za-z0-9_])(?:[A-Z0-9_-]*?(?:api[_-]?key|client[_-]?secret|password|passwd|secret|authorization)|(?:access|auth|refresh|bearer|id|session|oauth|api|secret|security)[_-]?token|token)\s*[:=]\s*['\"]?\S+|https?://[^/\s:@]+:[^/\s@]+@|sk-[A-Za-z0-9]{12,}|ghp_[A-Za-z0-9]{20,})",
    re.I,
)
QUOTED_SENSITIVE_KV_RE = re.compile(
    r"""['"]([^'"]+)['"]\s*[:=]\s*(?:['"]([^'"]*)['"]|([^,\s}\]]+))"""
)
SAFE_PREVIEW_SCALAR_KEYS = frozenset({
    "max_tokens", "max_output_tokens", "token_limit", "temperature", "top_p", "top_k",
    "seed", "timeout", "max_retries", "reasoning_effort", "author", "pwd_dir",
})
SAFE_PREVIEW_SCALAR_VAL_RE = re.compile(r"^[A-Za-z0-9._/+-]+$")


def _norm_key(key: str) -> str:
    s = key.strip()
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.lower()


def _is_sensitive_key(key: str) -> bool:
    nk = _norm_key(key)
    return bool(nk and SENSITIVE_AK_KEY_RE.search(nk))


def _contains_sensitive_json(obj) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _is_sensitive_key(k):
                return True
            if _contains_sensitive_json(v):
                return True
        return False
    if isinstance(obj, list):
        return any(_contains_sensitive_json(el) for el in obj)
    if isinstance(obj, str):
        s = obj.strip()
        if SENSITIVE_AK_VAL_RE.search(s):
            return True
        for m in QUOTED_SENSITIVE_KV_RE.finditer(s):
            if _is_sensitive_key(m.group(1)):
                return True
        if s.startswith(("{", "[")):
            try:
                nested = json.loads(s)
            except ValueError:
                return False
            if isinstance(nested, (dict, list)):
                return _contains_sensitive_json(nested)
    return False


def _ak_is_sensitive(key: str, value: str) -> bool:
    if _is_sensitive_key(key):
        return True
    s = value.strip()
    if SENSITIVE_AK_VAL_RE.search(s):
        return True
    for m in QUOTED_SENSITIVE_KV_RE.finditer(s):
        if _is_sensitive_key(m.group(1)):
            return True
    if s.startswith(("{", "[")):
        try:
            parsed = json.loads(s)
        except ValueError:
            parsed = None
        if parsed is not None and _contains_sensitive_json(parsed):
            return True
    return False


def _sanitize_preview_argv(command: list[str]) -> list[str]:
    """Redact all --ak values by default in preview, independent of sensitive-key detection,
    exposing only explicitly allowlisted plain scalar keys."""
    preview = list(command)
    i = 0
    while i < len(preview):
        if preview[i] == "--ak" and i + 1 < len(preview):
            k, sep, v = preview[i + 1].partition("=")
            if not sep:
                preview[i + 1] = "<REDACTED>"
            else:
                ks = k.strip()
                if ks.lower() in SAFE_PREVIEW_SCALAR_KEYS and SAFE_PREVIEW_SCALAR_VAL_RE.fullmatch(v) and "://" not in v:
                    preview[i + 1] = f"{ks}={v}"
                else:
                    preview[i + 1] = f"{ks}=<REDACTED>"
            i += 2
            continue
        i += 1
    return preview


def build_command(args: argparse.Namespace) -> tuple[list[str], dict]:
    repo = args.repo.resolve(strict=True)
    tasks = repo / "v2" / "tasks"
    ids = load_ids(tasks, args.ids)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.job):
        raise ValueError("Use a simple, unique job name")
    if args.concurrency < 1:
        raise ValueError("Concurrency must be positive")
    output = args.output.resolve()
    if (output / args.job).exists():
        raise ValueError("Job directory already exists; choose a new name or use Harbor's resume flow")
    command = [args.harbor_bin, "run", "-p", str(tasks)]
    for item in ids:
        command += ["-i", item]
    command += ["-e", args.environment, "-n", str(args.concurrency), "-a", args.agent]
    if args.model:
        command += ["-m", args.model]
    elif args.agent not in {"oracle", "nop"}:
        raise ValueError("A model is required for this agent")
    if args.base_url:
        url = urlsplit(args.base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("Base URL must be http(s), without credentials/query/fragment")
        command += ["--base-url", args.base_url]
    for host in args.allow_agent_host:
        if not host or re.search(r"[\s/]", host):
            raise ValueError("--allow-agent-host takes a host/IP, not a URL")
        command += ["--allow-agent-host", host]
    for item in args.ak:
        key, sep, value = item.partition("=")
        if not sep or not key or not value:
            raise ValueError("--ak must be key=value")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", key):
            raise ValueError("--ak key must be a clean identifier without whitespace")
        if _ak_is_sensitive(key, value):
            raise ValueError("Pass credentials via the selected integration's environment, not --ak")
        command += ["--ak", item]
    if args.mounts_json:
        mounts = json.loads(args.mounts_json)
        if not isinstance(mounts, list):
            raise ValueError("--mounts-json must contain a JSON list")
        for mount in mounts:
            if (not isinstance(mount, dict) or mount.get("type") != "bind"
                    or mount.get("read_only") is not True
                    or not isinstance(mount.get("source"), str)
                    or not isinstance(mount.get("target"), str)):
                raise ValueError("Helper supports read-only bind mounts with source and target")
        command += ["--mounts", json.dumps(mounts, separators=(",", ":"))]
    command += ["-o", str(output), "--job-name", args.job]
    preview_argv = _sanitize_preview_argv(command)
    summary = {"task_count": len(ids), "selection_sha256": selection_hash(ids),
               "job_directory": str(output / args.job), "cwd": str(repo),
               "argv": preview_argv, "execute": args.execute}
    return command, summary


def verify_flags(command: list[str], harbor: str, env: dict) -> None:
    result = subprocess.run([harbor, "run", "--help"], capture_output=True, text=True,
                            encoding="utf-8", timeout=45, env=env, check=True)
    help_text = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout + result.stderr)
    needed = set()
    index = 2
    while index < len(command):
        needed.add(command[index])
        index += 2
    missing = sorted(flag for flag in needed if not re.search(
        r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text))
    if missing:
        raise ValueError(f"Installed Harbor does not advertise flags {missing}; adapt to its help")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--ids", type=Path, required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--output", "--out", dest="output", type=Path, required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--model")
    parser.add_argument("--environment", default="docker")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--base-url")
    parser.add_argument("--allow-agent-host", action="append", default=[])
    parser.add_argument("--ak", action="append", default=[])
    parser.add_argument("--mounts-json")
    parser.add_argument("--harbor-bin", default="harbor")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    try:
        command, summary = build_command(args)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("Shell display (POSIX quoting):", shlex.join(summary["argv"]))
        if not args.execute:
            return 0
        env = dict(os.environ)
        tooling = str(args.repo.resolve() / "v2" / "tooling")
        env["PYTHONPATH"] = tooling + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        verify_flags(command, args.harbor_bin, env)
        args.output.resolve().mkdir(parents=True, exist_ok=True)
        return subprocess.run(command, cwd=args.repo.resolve(), env=env).returncode
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
