#!/usr/bin/env python3
"""Cross-platform installer, repository checker, and unified test runner for dcu_skill; stdlib only.

Usage:
  python scripts/manage.py list
  python scripts/manage.py install [--profile all|dcu|eval|generic] [--skill NAME ...] [--target DIR ...] [--dry-run]
  python scripts/manage.py check
  python scripts/manage.py test [--skill NAME ...]
"""
import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_GROUPS = ("deploy", "inference", "eval")

PROFILES = {
    "all": None,
    "dcu": ("node-setup", "sglang-pd-deploy", "precision-triage"),
    "eval": (
        "prefix-cache-probe",
        "aider-benchmark",
        "swe-bench-run",
        "experiment-manifest",
        "regression-evidence",
        "token-ledger",
    ),
    "generic": (
        "prefix-cache-probe",
        "precision-triage",
        "aider-benchmark",
        "swe-bench-run",
        "experiment-manifest",
        "regression-evidence",
        "token-ledger",
    ),
}

LEGACY_PATHS = {
    "sglang-pd-deploy": ("render.py", "deploy.example.toml", "deepep-config.json"),
    "node-setup": ("survey.sh", "setup_mount.sh", "install_docker.sh", "install_driver.sh"),
    "aider-benchmark": ("configs", "repro"),
}

TEXT_EXTENSIONS = {".py", ".sh", ".md", ".toml", ".json", ".yml", ".yaml"}
TEXT_FILENAMES = {".gitattributes"}
LEAK_TOKENS = ("songj", "airun_")


def parse_frontmatter(skill_md: Path) -> dict:
    text = skill_md.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}
    data = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.startswith((" ", "\t", "#")):
            continue
        k, sep, v = line.partition(":")
        if sep:
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def parse_openai_yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s{2}(display_name|short_description|default_prompt):\s*(.+?)\s*$", line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def discover_skills(repo_root: Path = REPO_ROOT) -> list:
    skills = []
    for group in SKILL_GROUPS:
        gdir = repo_root / group
        if not gdir.is_dir():
            continue
        for child in sorted(gdir.iterdir()):
            if child.is_dir() and (child / "SKILL.md").is_file():
                rel = f"{group}/{child.name}"
                fm = parse_frontmatter(child / "SKILL.md")
                oa = parse_openai_yaml(child / "agents" / "openai.yaml")
                tests_dir = child / "scripts" / "tests"
                skills.append({
                    "name": child.name,
                    "group": group,
                    "rel": rel,
                    "path": child,
                    "fm": fm,
                    "openai": oa,
                    "has_scripts": (child / "scripts").is_dir(),
                    "has_tests": tests_dir.is_dir() and any(tests_dir.glob("test_*.py")),
                    "tests_dir": tests_dir if tests_dir.is_dir() else None,
                })
    return skills


def select_skills(all_skills: list, profile: str, explicit_names: list) -> list:
    by_name = {s["name"]: s for s in all_skills}
    if explicit_names:
        unknown = [n for n in explicit_names if n not in by_name]
        if unknown:
            raise ValueError(f"unknown skill(s): {', '.join(unknown)}")
        return [by_name[n] for n in explicit_names]
    allowed = PROFILES.get(profile)
    if allowed is None:
        return list(all_skills)
    return [s for s in all_skills if s["name"] in allowed]


def cmd_list(args) -> int:
    skills = discover_skills(args.repo_root)
    print(f"{'SKILL':<22} {'PATH':<32} {'TESTS':<6} {'DISPLAY NAME'}")
    print("-" * 80)
    for s in skills:
        tflag = "yes" if s["has_tests"] else "no"
        dname = s["openai"].get("display_name", "-")
        print(f"{s['name']:<22} {s['rel']:<32} {tflag:<6} {dname}")
    print(f"\nTotal: {len(skills)} skills | profiles: {', '.join(PROFILES)}")
    return 0


def _ignore_pycache(_src, names):
    return [n for n in names if n == "__pycache__" or n.endswith(".pyc")]


def install_skill(skill: dict, target_root: Path, *, clean_legacy: bool, dry_run: bool) -> dict:
    dest = target_root / skill["name"]
    cleaned = []
    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copytree(skill["path"], dest, dirs_exist_ok=True, ignore=_ignore_pycache)
    if clean_legacy:
        for rel_legacy in LEGACY_PATHS.get(skill["name"], ()):
            lp = dest / rel_legacy
            if lp.exists():
                cleaned.append(rel_legacy)
                if not dry_run:
                    if lp.is_dir():
                        shutil.rmtree(lp)
                    else:
                        lp.unlink()
    return {"skill": skill["name"], "dest": str(dest), "cleaned_legacy": cleaned}


def cmd_install(args) -> int:
    all_skills = discover_skills(args.repo_root)
    try:
        selected = select_skills(all_skills, args.profile, args.skill)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    targets = [Path(t).expanduser() for t in args.target] if args.target else [
        Path.home() / ".claude" / "skills",
        Path.home() / ".agents" / "skills",
    ]
    mode = "[dry-run] " if args.dry_run else ""
    for target in targets:
        print(f"{mode}Target: {target}")
        for s in selected:
            res = install_skill(s, target, clean_legacy=not args.no_clean_legacy, dry_run=args.dry_run)
            extra = f" (cleaned legacy: {', '.join(res['cleaned_legacy'])})" if res["cleaned_legacy"] else ""
            print(f"  - {res['skill']} -> {res['dest']}{extra}")
    return 0


def _strip_code_fences(md_text: str) -> str:
    return re.sub(r"```.*?```", "", md_text, flags=re.S)


def _check_markdown_links(md_path: Path, repo_root: Path, errors: list):
    text = _strip_code_fences(md_path.read_text(encoding="utf-8"))
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        link = target.strip()
        if not link or link.startswith(("http://", "https://", "mailto:", "#")):
            continue
        link_path = link.split("#", 1)[0]
        if not link_path:
            continue
        resolved = (md_path.parent / link_path).resolve()
        if not resolved.exists():
            errors.append(f"broken link in {md_path.relative_to(repo_root)}: ({target})")


def check_repo(repo_root: Path = REPO_ROOT) -> list:
    errors = []
    skills = discover_skills(repo_root)
    if not skills:
        errors.append("no skills discovered under deploy/, inference/, eval/")
        return errors

    readme = repo_root / "README.md"
    if not readme.is_file():
        errors.append("missing root README.md")
        readme_text = ""
    else:
        readme_text = readme.read_text(encoding="utf-8")
        _check_markdown_links(readme, repo_root, errors)

    for s in skills:
        rel = s["rel"]
        fm = s["fm"]
        if fm.get("name") != s["name"]:
            errors.append(f"{rel}/SKILL.md frontmatter name={fm.get('name')!r} != dir {s['name']!r}")
        if not fm.get("description"):
            errors.append(f"{rel}/SKILL.md missing description in frontmatter")
        oa_path = s["path"] / "agents" / "openai.yaml"
        if not oa_path.is_file():
            errors.append(f"{rel} missing agents/openai.yaml")
        else:
            for req_key in ("display_name", "short_description", "default_prompt"):
                if not s["openai"].get(req_key):
                    errors.append(f"{rel}/agents/openai.yaml missing {req_key}")
        if s["has_scripts"] and not s["has_tests"]:
            errors.append(f"{rel} has scripts/ but no scripts/tests/test_*.py")
        if readme_text:
            if f"({rel})" not in readme_text:
                errors.append(f"README.md missing table link for {rel}")
            if f"## {rel}" not in readme_text:
                errors.append(f"README.md missing detailed section '## {rel}'")
        _check_markdown_links(s["path"] / "SKILL.md", repo_root, errors)

    for p in sorted(repo_root.rglob("*")):
        if ".git" in p.parts or "__pycache__" in p.parts or not p.is_file():
            continue
        is_text = p.suffix.lower() in TEXT_EXTENSIONS or p.name in TEXT_FILENAMES
        if is_text:
            raw = p.read_bytes()
            if b"\r\n" in raw:
                errors.append(f"CRLF line ending found: {p.relative_to(repo_root)}")
        if p.suffix.lower() == ".py":
            try:
                ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            except SyntaxError as exc:
                errors.append(f"python syntax error in {p.relative_to(repo_root)}: {exc}")
        if is_text and "tests" not in p.parts and p.name != Path(__file__).name:
            text = p.read_text(encoding="utf-8")
            for tok in LEAK_TOKENS:
                if tok in text:
                    errors.append(f"leaked personal token {tok!r} in {p.relative_to(repo_root)}")
    return errors


def cmd_check(args) -> int:
    errors = check_repo(args.repo_root)
    skills = discover_skills(args.repo_root)
    if errors:
        print(f"CHECK FAILED ({len(errors)} issue(s)):", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    tested = sum(1 for s in skills if s["has_tests"])
    print(f"CHECK OK: {len(skills)} skills verified ({tested} with unit tests), 0 CRLF, 0 broken links, 0 leaks.")
    return 0


def cmd_test(args) -> int:
    all_skills = discover_skills(args.repo_root)
    try:
        selected = select_skills(all_skills, "all", args.skill)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    suites = []
    for s in selected:
        if s["has_tests"]:
            suites.append((s["rel"], s["path"], "scripts/tests"))
    if not args.skill and not args.skip_repo_tests:
        repo_tests = args.repo_root / "scripts" / "tests"
        if repo_tests.is_dir() and any(repo_tests.glob("test_*.py")):
            suites.append(("repo/scripts", args.repo_root, "scripts/tests"))

    if not suites:
        print("no test suites found", file=sys.stderr)
        return 2

    failures = 0
    results = []
    for label, cwd, test_rel in suites:
        t0 = time.time()
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", test_rel, "-v"],
            cwd=str(cwd),
            capture_output=not args.verbose,
            text=True,
            check=False,
        )
        dt = time.time() - t0
        ok = proc.returncode == 0
        if not ok:
            failures += 1
            if not args.verbose:
                print(f"=== FAILED: {label} ===", file=sys.stderr)
                if proc.stdout:
                    print(proc.stdout, file=sys.stderr)
                if proc.stderr:
                    print(proc.stderr, file=sys.stderr)
        results.append((label, "PASS" if ok else "FAIL", dt))

    print(f"\n{'SUITE':<32} {'STATUS':<8} {'TIME'}")
    print("-" * 52)
    for label, status, dt in results:
        print(f"{label:<32} {status:<8} {dt:.2f}s")
    print(f"\nSuites: {len(results) - failures}/{len(results)} passed.")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List all skills and profiles")
    p_list.set_defaults(func=cmd_list)

    p_inst = sub.add_parser("install", help="Install or upgrade skills cross-platform")
    p_inst.add_argument("--profile", choices=tuple(PROFILES.keys()), default="all",
                        help="Skill group profile (default: all)")
    p_inst.add_argument("--skill", action="append", default=[],
                        help="Install specific skill name(s) (repeatable; overrides --profile)")
    p_inst.add_argument("--target", action="append", default=[],
                        help="Target skill root dir (repeatable; defaults to ~/.claude/skills and ~/.agents/skills)")
    p_inst.add_argument("--no-clean-legacy", action="store_true",
                        help="Keep migrated legacy files in target skill directories")
    p_inst.add_argument("--dry-run", action="store_true", help="Preview installation without writing files")
    p_inst.set_defaults(func=cmd_install)

    p_chk = sub.add_parser("check", help="Validate skill metadata, README coverage, links, LF, and Python syntax")
    p_chk.set_defaults(func=cmd_check)

    p_tst = sub.add_parser("test", help="Run all offline unit test suites across the repository")
    p_tst.add_argument("--skill", action="append", default=[], help="Run tests only for specified skill(s)")
    p_tst.add_argument("--skip-repo-tests", action="store_true", help="Skip repo-level scripts/tests")
    p_tst.add_argument("-v", "--verbose", action="store_true", help="Stream unittest output live")
    p_tst.set_defaults(func=cmd_test)
    return ap


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
