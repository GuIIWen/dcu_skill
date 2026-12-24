#!/usr/bin/env python3
"""Cross-platform installer, repository checker, and unified test runner for dcu_skill; stdlib only.

Usage:
  python scripts/manage.py list
  python scripts/manage.py install [--profile all|infra|methodology|benchmark|dcu|eval|generic] [--skill NAME ...] [--target DIR ...] [--dry-run]
  python scripts/manage.py check
  python scripts/manage.py export-manifest [--out PATH]
  python scripts/manage.py test [--skill NAME ...]
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_GROUPS = ("deploy", "inference", "eval")

PROFILES = {
    "all": None,
    "infra": (
        "node-setup",
        "dcu-serve-deploy",
        "sglang-pd-deploy",
    ),
    "methodology": (
        "precision-triage",
        "prefix-cache-probe",
        "experiment-manifest",
        "regression-evidence",
        "token-ledger",
    ),
    "benchmark": (
        "aider-benchmark",
        "swe-bench-run",
    ),
    "dcu": ("node-setup", "dcu-serve-deploy", "sglang-pd-deploy", "precision-triage"),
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

TEXT_EXTENSIONS = {".py", ".sh", ".md", ".toml", ".json", ".yml", ".yaml", ".txt", ".ini", ".cfg", ".conf", ".env"}
TEXT_FILENAMES = {".gitattributes", ".env", "LICENSE"}
# Constructed via join so scripts/manage.py itself can be scanned without blank exemption.
LEAK_TOKENS = ("song" + "j", "airun" + "_")
RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),  # leak-scan-ignore
    ipaddress.ip_network("172.16.0.0/12"),  # leak-scan-ignore
    ipaddress.ip_network("192.168.0.0/16"),  # leak-scan-ignore
)
IPV6_ULA_NET = ipaddress.ip_network("fc00::/7")  # leak-scan-ignore
IPV4_CANDIDATE_RE = re.compile(r"(?<![0-9.])\d{1,3}(?:\.\d{1,3}){3}(?![0-9.])")
IPV6_CANDIDATE_RE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])")
INTERNAL_DOMAIN_RE = re.compile(
    r"\b[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*\.(?:corp\.internal|internal|intranet|localdomain)\b",
    re.I,
)
INTERNAL_HOST_RE = re.compile(r"\b(?:bw\d{2,}|nmz\d+|wx_0\d+)\b", re.I)
CREDENTIAL_RES = (
    re.compile(r"authorization\s*:\s*bearer\s+(?!<)[A-Za-z0-9._~+/=-]{6,}", re.I),
    re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"),
)
HIGH_CONF_CRED_RE = CREDENTIAL_RES[1]
BAD_DESC_PREFIXES = ("通过用户提供的连接方式", "通过用户选择的连接方式")
VALID_TIERS = ("infra", "methodology", "benchmark")
VALID_VISIBILITIES = ("public", "internal")
VALID_VIS_POLICIES = ("public_sanitized", "internal")


def parse_frontmatter(skill_md: Path) -> dict:
    text = skill_md.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}
    data = {}
    in_metadata = False
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\t")):
            if in_metadata:
                k, sep, v = line.strip().partition(":")
                if sep and k.strip() == "version":
                    data["version"] = v.strip().strip('"').strip("'")
            continue
        in_metadata = False
        k, sep, v = line.partition(":")
        if sep:
            key = k.strip()
            val = v.strip().strip('"').strip("'")
            if key == "metadata" and not val:
                in_metadata = True
            else:
                data[key] = val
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


def compute_skill_digest(skill_dir: Path, root_license: Path | None = None) -> str:
    h = hashlib.sha256()
    entries: dict[str, Path] = {}
    for p in skill_dir.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith(".pyc"):
            entries[p.relative_to(skill_dir).as_posix()] = p
    if root_license is not None and "LICENSE" not in entries and root_license.is_file():
        entries["LICENSE"] = root_license
    for rel in sorted(entries):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(entries[rel].read_bytes())
        h.update(b"\0")
    return "sha256:" + h.hexdigest()


MITNC_1_0_SECTION2_SHA256 = "50f278c88ac08acfabff004c795c58701bb031246ab908c7f6a151572288d360"


def _validate_root_license(repo_root: Path) -> tuple[Path | None, str | None, list[str]]:
    """Shared root LICENSE integrity validator used by check, install, and export-manifest."""
    lic = repo_root / "LICENSE"
    if not lic.is_file() or _is_link_or_junction(lic):
        return None, None, [f"missing or symlinked root LICENSE: {lic}"]
    raw = lic.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    spdx = None
    for line in text.splitlines()[:10]:
        m = re.match(r"^\s*SPDX-License-Identifier:\s*(\S+)\s*$", line)
        if m:
            spdx = m.group(1)
            break
    errs: list[str] = []
    if not spdx:
        errs.append("root LICENSE missing SPDX-License-Identifier header")
    if spdx == "LicenseRef-MITNC-1.0":
        m2 = re.search(
            r"(?ms)^2\. NO CLAUDE EXCLUSION AND RESERVATION OF RIGHTS\..*?(?=^3\. DISCLAIMER\.)",
            text,
        )
        if not m2:
            errs.append(
                "root LICENSE with LicenseRef-MITNC-1.0 missing verbatim Section 2 body "
                "('2. NO CLAUDE EXCLUSION AND RESERVATION OF RIGHTS.' through '3. DISCLAIMER.')"
            )
        else:
            norm_s2 = re.sub(r"\s+", " ", m2.group(0).strip())
            s2_sha = hashlib.sha256(norm_s2.encode("utf-8")).hexdigest()
            if s2_sha != MITNC_1_0_SECTION2_SHA256:
                errs.append(
                    f"root LICENSE Section 2 body digest mismatch ({s2_sha[:16]} != {MITNC_1_0_SECTION2_SHA256[:16]}); "
                    "MITNC-1.0 Section 2 text must remain intact"
                )
    return lic, spdx, errs


def _resolve_root_license(repo_root: Path) -> Path:
    lic, _, errs = _validate_root_license(repo_root)
    if errs or lic is None:
        raise ValueError("; ".join(errs) if errs else f"invalid root LICENSE under {repo_root}")
    return lic


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def load_registry(repo_root: Path = REPO_ROOT) -> tuple[dict | None, str | None]:
    reg_path = repo_root / "registry.json"
    if not reg_path.is_file():
        return None, "missing root registry.json"
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return None, f"invalid registry.json: {exc}"
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        return None, "registry.json requires integer schema_version=1"
    if not isinstance(data.get("skills"), list):
        return None, "registry.json requires skills list"
    return data, None


def validate_registry(reg: dict | None, skills: list, reg_err: str | None = None) -> list[str]:
    """Strict registry.json schema & bidirectional tier/profile/version validator shared by check, list, and export."""
    if reg_err:
        return [reg_err]
    if not isinstance(reg, dict):
        return ["registry.json must be a JSON object"]
    errors: list[str] = []
    if type(reg.get("schema_version")) is not int or reg["schema_version"] != 1:
        errors.append(f"registry.json schema_version must be integer 1, got: {reg.get('schema_version')!r}")
    if not _nonempty_str(reg.get("repository")):
        errors.append("registry.json missing non-empty repository name")
    vis_pol = reg.get("visibility_policy")
    if vis_pol not in VALID_VIS_POLICIES:
        errors.append(f"registry.json visibility_policy must be one of {VALID_VIS_POLICIES}, got: {vis_pol!r}")
    if not isinstance(reg.get("skills"), list) or not reg["skills"]:
        errors.append("registry.json skills must be a non-empty list")
        return errors

    seen_names: set[str] = set()
    by_name = {s["name"]: s for s in skills}
    tier_sets = {t: set(PROFILES[t]) for t in VALID_TIERS}

    for idx, entry in enumerate(reg["skills"]):
        if not isinstance(entry, dict) or not _nonempty_str(entry.get("name")):
            errors.append(f"registry.json skills[{idx}] missing non-empty string name")
            continue
        name = entry["name"]
        if name in seen_names:
            errors.append(f"registry.json duplicate skill {name!r}")
            continue
        seen_names.add(name)
        if name not in by_name:
            errors.append(f"registry.json lists unknown skill {name!r}")
            continue
        sk = by_name[name]
        if entry.get("path") != sk["rel"]:
            errors.append(f"registry.json path mismatch for {name}: {entry.get('path')!r} != {sk['rel']!r}")
        tier = entry.get("tier")
        if tier not in VALID_TIERS:
            errors.append(f"registry.json invalid tier for {name}: {tier!r}")
        elif name not in tier_sets[tier]:
            errors.append(f"registry.json tier={tier!r} for {name} disagrees with PROFILES[{tier!r}]")
        vis = entry.get("visibility")
        if vis not in VALID_VISIBILITIES:
            errors.append(f"registry.json invalid visibility for {name}: {vis!r}")
        elif vis_pol == "public_sanitized" and vis != "public":
            errors.append(f"registry.json visibility={vis!r} not allowed in public_sanitized repo for {name}")
        up_vis = entry.get("upstream_visibility")
        if up_vis not in VALID_VISIBILITIES:
            errors.append(f"registry.json invalid upstream_visibility for {name}: {up_vis!r}")
        for req_field in ("license", "owner", "source", "version"):
            if not _nonempty_str(entry.get(req_field)):
                errors.append(f"registry.json {req_field} must be a non-empty string for {name}")
        if "local_patch" not in entry or not isinstance(entry["local_patch"], str):
            errors.append(f"registry.json local_patch must be a string for {name}")
        if sk["fm"].get("version") and entry.get("version") != sk["fm"].get("version"):
            errors.append(
                f"registry.json version mismatch for {name}: {entry.get('version')!r} != {sk['fm'].get('version')!r}"
            )
    for name in sorted(by_name):
        if name not in seen_names:
            errors.append(f"registry.json missing discovered skill {name!r}")
    return errors


def _is_link_or_junction(p: Path) -> bool:
    if p.is_symlink():
        return True
    isj = getattr(os.path, "isjunction", None)
    if callable(isj):
        try:
            if isj(p):
                return True
        except OSError:
            pass
    # Windows Python <3.12 fallback: detect NTFS junctions / reparse points via lstat file attributes
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag:
        try:
            st = os.lstat(p)
            if getattr(st, "st_file_attributes", 0) & reparse_flag:
                return True
        except OSError:
            pass
    return False


def _assert_no_ancestor_links(path: Path):
    """Reject any symlink or junction along path itself or any existing ancestor directory."""
    cur = path
    while True:
        if _is_link_or_junction(cur):
            raise ValueError(f"refusing symlink/junction in path: {cur}")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _assert_no_link_escape(path: Path, root: Path, *, check_root_self: bool = True) -> Path:
    """Verify neither root nor any path component under root is a symlink/junction, and resolved path stays inside root."""
    if check_root_self and _is_link_or_junction(root):
        raise ValueError(f"refusing symlink/junction target root: {root}")
    cur = root
    rel = path.relative_to(root)
    for part in rel.parts:
        cur = cur / part
        if _is_link_or_junction(cur):
            raise ValueError(f"refusing symlink/junction inside target boundary: {cur}")
    root_res = root.resolve()
    path_res = path.resolve()
    if path_res != root_res and root_res not in path_res.parents:
        raise ValueError(f"path escapes target boundary: {path_res} not under {root_res}")
    return path_res


def _assert_source_has_no_links(src_root: Path):
    if _is_link_or_junction(src_root):
        raise ValueError(f"refusing symlink/junction skill source: {src_root}")
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        dp = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in dirnames + filenames:
            if name.endswith(".pyc"):
                continue
            cand = dp / name
            if _is_link_or_junction(cand):
                raise ValueError(f"refusing symlink/junction inside skill source: {cand}")


def _profiles_for_skill(name: str) -> list[str]:
    return [p for p, members in PROFILES.items() if p != "all" and members is not None and name in members]


def cmd_list(args) -> int:
    skills = discover_skills(args.repo_root)
    reg, reg_err = load_registry(args.repo_root)
    reg_errors = validate_registry(reg, skills, reg_err)
    if reg_errors:
        print("error: invalid registry.json:", file=sys.stderr)
        for e in reg_errors:
            print(f"  - {e}", file=sys.stderr)
        return 2
    profile = getattr(args, "profile", "all") or "all"
    selected = select_skills(skills, profile, [])
    reg_by_name = {e["name"]: e for e in reg["skills"]}
    print(f"{'SKILL':<22} {'TIER':<12} {'VER':<7} {'PROFILES':<30} {'PATH':<30} {'DISPLAY NAME'}")
    print("-" * 124)
    for s in selected:
        dname = s["openai"].get("display_name", "-")
        tier = reg_by_name[s["name"]]["tier"]
        ver = s["fm"].get("version", "-")
        profs = ",".join(_profiles_for_skill(s["name"]))
        print(f"{s['name']:<22} {tier:<12} {ver:<7} {profs:<30} {s['rel']:<30} {dname}")
    print(f"\nShowing {len(selected)}/{len(skills)} skills (profile={profile}) | profiles: {', '.join(PROFILES)}")
    return 0


def cmd_export_manifest(args) -> int:
    skills = discover_skills(args.repo_root)
    reg, reg_err = load_registry(args.repo_root)
    reg_errors = validate_registry(reg, skills, reg_err)
    if reg_errors:
        print("error: invalid registry.json:", file=sys.stderr)
        for e in reg_errors:
            print(f"  - {e}", file=sys.stderr)
        return 2
    try:
        root_license = _resolve_root_license(args.repo_root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    reg_by_name = {e["name"]: e for e in reg["skills"]}
    reg_sha = "sha256:" + hashlib.sha256((args.repo_root / "registry.json").read_bytes()).hexdigest()
    lic_sha = "sha256:" + hashlib.sha256(root_license.read_bytes()).hexdigest()
    items = []
    for s in skills:
        try:
            _assert_source_has_no_links(s["path"])
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        entry = reg_by_name[s["name"]]
        items.append({
            "name": s["name"],
            "path": s["rel"],
            "tier": entry["tier"],
            "visibility": entry["visibility"],
            "upstream_visibility": entry["upstream_visibility"],
            "license": entry["license"],
            "owner": entry["owner"],
            "source": entry["source"],
            "version": s["fm"].get("version") or entry["version"],
            "local_patch": entry["local_patch"],
            "includes_license": True,
            "digest": compute_skill_digest(s["path"], root_license=root_license),
        })
    payload = {
        "schema_version": 1,
        "repository": reg["repository"],
        "registry_sha256": reg_sha,
        "license_sha256": lic_sha,
        "skill_count": len(items),
        "skills": items,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_path = Path(args.out)
        try:
            _assert_no_ancestor_links(out_path)
        except ValueError as exc:
            print(f"error: refusing to write export-manifest through symlink/junction: {exc}", file=sys.stderr)
            return 2
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, out_path)
        print(json.dumps({"skill_count": len(items), "out": str(out_path.resolve())}, ensure_ascii=False))
    else:
        print(text, end="")
    return 0


def _ignore_pycache(_src, names):
    return [n for n in names if n == "__pycache__" or n.endswith(".pyc")]


def _safe_copy_tree(src: Path, dst: Path, dest_root: Path):
    """Copy verified link-free source tree into dst, rejecting any existing symlink/junction at destination."""
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        dp = Path(dirpath)
        rel_dir = dp.relative_to(src)
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        target_dir = dst / rel_dir
        _assert_no_link_escape(target_dir, dest_root)
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in filenames:
            if fname.endswith(".pyc"):
                continue
            tf = target_dir / fname
            _assert_no_link_escape(tf, dest_root)
            shutil.copy2(dp / fname, tf, follow_symlinks=False)


def _safe_remove_legacy(lp: Path, dest_root: Path):
    """Safely remove a legacy file or directory only if every component stays inside dest_root with zero links."""
    _assert_no_link_escape(lp, dest_root)
    if lp.is_dir():
        for dirpath, dirnames, filenames in os.walk(lp, followlinks=False):
            dp = Path(dirpath)
            for name in dirnames + filenames:
                _assert_no_link_escape(dp / name, dest_root)
        shutil.rmtree(lp)
    else:
        lp.unlink()


def _prescan_dest_tree(src: Path, dst: Path, dest_root: Path):
    """Pre-verify every path to be touched inside dst contains zero symlinks/junctions BEFORE writing anything."""
    if dst.exists() or _is_link_or_junction(dst):
        _assert_no_link_escape(dst, dest_root)
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        dp = Path(dirpath)
        rel_dir = dp.relative_to(src)
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        target_dir = dst / rel_dir
        if target_dir.exists() or _is_link_or_junction(target_dir):
            _assert_no_link_escape(target_dir, dest_root)
        for fname in filenames:
            if fname.endswith(".pyc"):
                continue
            tf = target_dir / fname
            if tf.exists() or _is_link_or_junction(tf):
                _assert_no_link_escape(tf, dest_root)


def install_skill(skill: dict, target_root: Path, *, clean_legacy: bool, dry_run: bool,
                  repo_root: Path | None = None) -> dict:
    src_path = skill["path"]
    _assert_source_has_no_links(src_path)
    _assert_no_ancestor_links(target_root)
    resolved_repo_root = repo_root if repo_root is not None else (
        src_path.parents[1] if len(src_path.parents) >= 2 and (src_path.parents[1] / "LICENSE").is_file() else REPO_ROOT
    )
    root_license = _resolve_root_license(resolved_repo_root)
    local_lic = src_path / "LICENSE"
    if local_lic.is_file() and local_lic.read_bytes() != root_license.read_bytes():
        raise ValueError(f"per-skill LICENSE in {skill['name']} diverges from root LICENSE")
    dest = target_root / skill["name"]
    if dest.exists() or _is_link_or_junction(dest):
        _assert_no_link_escape(dest, target_root)
    src_res = src_path.resolve()
    root_res = target_root.resolve()
    dest_res = dest.resolve()
    if dest_res == src_res or src_res in dest_res.parents or dest_res in src_res.parents:
        raise ValueError(f"refusing overlapping source ({src_res}) and destination ({dest_res})")
    if root_res not in dest_res.parents:
        raise ValueError(f"destination escapes target root: {dest_res} not under {root_res}")

    # Pre-scan destination & legacy paths BEFORE any write (including in dry-run) so partial overwrites cannot occur
    if dest.exists():
        _prescan_dest_tree(src_path, dest, dest)
        dest_lic = dest / "LICENSE"
        if dest_lic.exists() or _is_link_or_junction(dest_lic):
            _assert_no_link_escape(dest_lic, dest)
    legacy_hits: list[tuple[str, Path]] = []
    if clean_legacy:
        for rel_legacy in LEGACY_PATHS.get(skill["name"], ()):
            lp = dest / rel_legacy
            if lp.exists() or _is_link_or_junction(lp):
                _assert_no_link_escape(lp, dest)
                if lp.is_dir():
                    for dirpath, dirnames, filenames in os.walk(lp, followlinks=False):
                        dp = Path(dirpath)
                        for name in dirnames + filenames:
                            _assert_no_link_escape(dp / name, dest)
                legacy_hits.append((rel_legacy, lp))

    if not dry_run:
        target_root.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix=f".{skill['name']}.stage.", dir=str(root_res)))
        try:
            staged_skill = stage_dir / skill["name"]
            shutil.copytree(src_path, staged_skill, ignore=_ignore_pycache, symlinks=False)
            if not (staged_skill / "LICENSE").exists():
                shutil.copy2(root_license, staged_skill / "LICENSE", follow_symlinks=False)
            dest.mkdir(parents=True, exist_ok=True)
            _safe_copy_tree(staged_skill, dest, dest)
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
        for _, lp in legacy_hits:
            if lp.exists():
                _safe_remove_legacy(lp, dest)
    return {
        "skill": skill["name"],
        "dest": str(dest),
        "includes_license": True,
        "cleaned_legacy": [r for r, _ in legacy_hits],
    }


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
    try:
        for target in targets:
            print(f"{mode}Target: {target}")
            for s in selected:
                res = install_skill(
                    s, target, clean_legacy=not args.no_clean_legacy,
                    dry_run=args.dry_run, repo_root=args.repo_root,
                )
                ver = s["fm"].get("version", "-")
                extra = f" (cleaned legacy: {', '.join(res['cleaned_legacy'])})" if res["cleaned_legacy"] else ""
                print(f"  - {res['skill']}@{ver} -> {res['dest']} (+ LICENSE){extra}")
        action = "Would install" if args.dry_run else "Installed"
        print(f"\n{action} {len(selected)} skill(s) across {len(targets)} target(s) (each bundle includes root LICENSE).")
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _strip_code_fences(md_text: str) -> str:
    return re.sub(r"```.*?```", "", md_text, flags=re.S)


def _strip_inline_code(md_text: str) -> str:
    return re.sub(r"`[^`\n]+`", "", md_text)


def _slugify_heading(text: str) -> str:
    # GitHub-compatible heading anchor slug (keeps ASCII letters/digits/CJK/hyphens/spaces -> '-')
    s = re.sub(r"`([^`]*)`", r"\1", text.strip())
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = s.lower()
    out = []
    for ch in s:
        if ch.isalnum() or ch in ("-", "_"):
            out.append(ch)
        elif ch.isspace():
            out.append("-")
    return "".join(out)


def _heading_anchors(md_path: Path, cache: dict[Path, set[str]]) -> set[str]:
    key = md_path.resolve()
    if key in cache:
        return cache[key]
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    text = _strip_code_fences(md_path.read_text(encoding="utf-8"))
    for line in text.splitlines():
        m = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if not m:
            continue
        base = _slugify_heading(m.group(1))
        if not base:
            continue
        n = counts.get(base, 0)
        slug = base if n == 0 else f"{base}-{n}"
        counts[base] = n + 1
        anchors.add(slug)
    cache[key] = anchors
    return anchors


def _parse_link_destination(raw_dest: str) -> str:
    s = raw_dest.strip()
    if not s:
        return ""
    if s.startswith("<"):
        end = s.find(">")
        if end != -1:
            return s[1:end].strip()
    # Strip optional title: target "title" or target 'title' or target (title)
    m = re.match(r'^(\S+)(?:\s+(?:"[^"]*"|\'[^\']*\'|\([^)]*\)))?\s*$', s)
    return m.group(1) if m else s


def _extract_inline_link_destinations(clean_text: str) -> list[str]:
    """Extract inline Markdown link destinations supporting balanced parens and quoted titles with parens."""
    dests: list[str] = []
    i = 0
    n = len(clean_text)
    while i < n:
        pos = clean_text.find("](", i)
        if pos == -1:
            break
        # Verify opening '[' exists on the same line (not image '![')
        lb = clean_text.rfind("[", max(0, clean_text.rfind("\n", 0, pos) + 1), pos)
        if lb == -1 or (lb > 0 and clean_text[lb - 1] == "!"):
            i = pos + 2
            continue
        j = pos + 2
        depth = 1
        quote = ""
        while j < n and clean_text[j] not in ("\r", "\n"):
            ch = clean_text[j]
            if quote:
                if ch == quote and clean_text[j - 1] != "\\":
                    quote = ""
            else:
                if ch in ('"', "'"):
                    quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        dests.append(_parse_link_destination(clean_text[pos + 2:j]))
                        j += 1
                        break
            j += 1
        i = j
    return dests


def _check_markdown_links(md_path: Path, repo_root: Path, errors: list, anchor_cache: dict[Path, set[str]]):
    raw_text = md_path.read_text(encoding="utf-8")
    no_fence = _strip_code_fences(raw_text)
    ref_defs: dict[str, str] = {}
    for m in re.finditer(r"^\s{0,3}\[([^\]]+)\]:\s*(\S[^\r\n]*)$", no_fence, re.M):
        ref_defs[m.group(1).strip().lower()] = _parse_link_destination(m.group(2))

    clean = _strip_inline_code(no_fence)
    targets: list[str] = _extract_inline_link_destinations(clean)
    # Full / collapsed reference links: [text][id] or [id][]
    for m in re.finditer(r"(?<!!)\[([^\]]+)\]\[([^\]]*)\]", clean):
        ref_id = (m.group(2) or m.group(1)).strip().lower()
        if ref_id in ref_defs:
            targets.append(ref_defs[ref_id])
    # Shortcut reference links: [id] (not followed by '(' or '[' or ':')
    if ref_defs:
        for m in re.finditer(r"(?<!!)(?<!\])\[([^\[\]\r\n]+)\](?![(\[:])", clean):
            ref_id = m.group(1).strip().lower()
            if ref_id in ref_defs:
                targets.append(ref_defs[ref_id])

    repo_res = repo_root.resolve()
    rel_md = md_path.relative_to(repo_root)
    for link in targets:
        if not link or link.startswith(("http://", "https://", "mailto:")):
            continue
        if link.startswith("#"):
            frag = unquote(link[1:]).strip().lower()
            if frag and frag not in _heading_anchors(md_path, anchor_cache):
                errors.append(f"broken anchor in {rel_md}: ({link})")
            continue
        path_part, _, frag = link.partition("#")
        path_part = unquote(path_part)
        if not path_part:
            continue
        resolved = (md_path.parent / path_part).resolve()
        if resolved != repo_res and repo_res not in resolved.parents:
            errors.append(f"link escapes repository root in {rel_md}: ({link})")
            continue
        if not resolved.exists():
            errors.append(f"broken link in {rel_md}: ({link})")
            continue
        if frag and resolved.is_file() and resolved.suffix.lower() == ".md":
            frag_norm = unquote(frag).strip().lower()
            if frag_norm and frag_norm not in _heading_anchors(resolved, anchor_cache):
                errors.append(f"broken anchor in {rel_md}: ({link})")


def _allows_leak_ignore(rel_path: Path) -> bool:
    rel_s = rel_path.as_posix().lstrip("./")
    if rel_s == "scripts/manage.py":
        return True
    parts = Path(rel_s).parts
    return (
        len(parts) >= 3
        and parts[-2] == "tests"
        and parts[-3] == "scripts"
        and parts[-1].startswith("test_")
        and parts[-1].endswith(".py")
    )


def _scan_leaks_in_text(text: str, rel_path: Path) -> list[str]:
    """Scan text line-by-line for personal tokens, private RFC1918/ULA IPs, internal hosts/domains, and credentials."""
    issues: list[str] = []
    allow_ignore = _allows_leak_ignore(rel_path)
    for lineno, line in enumerate(text.splitlines(), 1):
        # High-confidence real credential keys (sk-/ghp_/AKIA) are NEVER exemptable via # leak-scan-ignore
        if HIGH_CONF_CRED_RE.search(line):
            issues.append(f"high-confidence credential pattern matched in {rel_path}:{lineno} (redacted)")
            continue
        if allow_ignore and "# leak-scan-ignore" in line:
            continue
        low_line = line.lower()
        for tok in LEAK_TOKENS:
            if tok in low_line:
                issues.append(f"leaked personal token in {rel_path}:{lineno}")
                break
        for m in IPV4_CANDIDATE_RE.finditer(line):
            cand = m.group(0)
            try:
                ip = ipaddress.IPv4Address(cand)
            except ValueError:
                continue
            if any(ip in net for net in RFC1918_NETS):
                issues.append(f"private IPv4 in {rel_path}:{lineno} ({cand})")
                break
        for m in IPV6_CANDIDATE_RE.finditer(line):
            cand = m.group(0)
            if "::" not in cand and cand.count(":") < 3:
                continue
            try:
                ip6 = ipaddress.IPv6Address(cand)
            except ValueError:
                continue
            if ip6 in IPV6_ULA_NET:
                issues.append(f"private IPv6 ULA in {rel_path}:{lineno} ({cand})")
                break
        m_dom = INTERNAL_DOMAIN_RE.search(line)
        if m_dom:
            issues.append(f"internal domain in {rel_path}:{lineno} ({m_dom.group(0)})")
        m_host = INTERNAL_HOST_RE.search(line)
        if m_host:
            issues.append(f"internal host alias in {rel_path}:{lineno} ({m_host.group(0)})")
        for cre in CREDENTIAL_RES:
            if cre.search(line):
                issues.append(f"credential pattern matched in {rel_path}:{lineno} (redacted)")
                break
    return issues


def _extract_root_license_spdx(repo_root: Path) -> str | None:
    lic = repo_root / "LICENSE"
    if not lic.is_file():
        return None
    for line in lic.read_text(encoding="utf-8", errors="replace").splitlines()[:10]:
        m = re.match(r"^\s*SPDX-License-Identifier:\s*(\S+)\s*$", line)
        if m:
            return m.group(1)
    return None


def _extract_shell_var_block(text: str, var_name: str) -> str | None:
    m = re.search(rf"(?m)^{re.escape(var_name)}='\n(.*?)'[ \t]*$", text, re.S)
    if not m:
        return None
    return re.sub(r"\s+", " ", m.group(1).strip())


def _check_card_parser_sync(repo_root: Path, errors: list[str]) -> None:
    """Prevent silent drift between check_cards.sh and render.py's embedded CARDS_LIB via full block equivalence."""
    cc = repo_root / "inference" / "dcu-serve-deploy" / "scripts" / "check_cards.sh"
    rp = repo_root / "inference" / "sglang-pd-deploy" / "scripts" / "render.py"
    if not (cc.is_file() and rp.is_file()):
        return
    cc_text = cc.read_text(encoding="utf-8")
    rp_text = rp.read_text(encoding="utf-8")
    for label, marker in (
        ("LC_ALL=C", "export LC_ALL=C"),
        ("SUMMARY free=", "SUMMARY free=%d busy=%d unknown=%d"),
    ):
        if marker not in cc_text:
            errors.append(f"check_cards.sh missing synced card-parser marker ({label})")
        if marker not in rp_text:
            errors.append(f"render.py missing synced card-parser marker ({label})")
    for var_name in ("PY_PARSE_JSON", "AWK_TABLE", "AWK_USE", "AWK_PROCS", "AWK_PIDGPUS"):
        b_cc = _extract_shell_var_block(cc_text, var_name)
        b_rp = _extract_shell_var_block(rp_text, var_name)
        if b_cc is None:
            errors.append(f"check_cards.sh missing {var_name} block for sync check")
        elif b_rp is None:
            errors.append(f"render.py missing {var_name} block for sync check")
        elif b_cc != b_rp:
            errors.append(
                f"card parser drift detected: {var_name} in check_cards.sh diverges from render.py CARDS_LIB"
            )


def check_repo(repo_root: Path = REPO_ROOT) -> list:
    errors = []
    anchor_cache: dict[Path, set[str]] = {}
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

    group_readmes: dict[str, str] = {}
    active_groups = sorted({s["group"] for s in skills})
    for grp in active_groups:
        grp_rm = repo_root / grp / "README.md"
        if not grp_rm.is_file():
            errors.append(f"missing category README: {grp}/README.md")
            group_readmes[grp] = ""
        else:
            group_readmes[grp] = grp_rm.read_text(encoding="utf-8")
            if readme_text and f"({grp}/README.md)" not in readme_text:
                errors.append(f"README.md missing link to category doc ({grp}/README.md)")

    for s in skills:
        rel = s["rel"]
        fm = s["fm"]
        if fm.get("name") != s["name"]:
            errors.append(f"{rel}/SKILL.md frontmatter name={fm.get('name')!r} != dir {s['name']!r}")
        desc = fm.get("description", "")
        if not desc:
            errors.append(f"{rel}/SKILL.md missing description in frontmatter")
        elif any(desc.startswith(pref) for pref in BAD_DESC_PREFIXES):
            errors.append(f"{rel}/SKILL.md description starts with transport boilerplate that truncates discovery")
        if not fm.get("version"):
            errors.append(f"{rel}/SKILL.md missing metadata.version in frontmatter")
        oa_path = s["path"] / "agents" / "openai.yaml"
        if not oa_path.is_file():
            errors.append(f"{rel} missing agents/openai.yaml")
        else:
            for req_key in ("display_name", "short_description", "default_prompt"):
                if not s["openai"].get(req_key):
                    errors.append(f"{rel}/agents/openai.yaml missing {req_key}")
            sdesc = s["openai"].get("short_description", "")
            if any(sdesc.startswith(pref) for pref in BAD_DESC_PREFIXES):
                errors.append(
                    f"{rel}/agents/openai.yaml short_description starts with transport boilerplate that truncates discovery"
                )
        if s["has_scripts"] and not s["has_tests"]:
            errors.append(f"{rel} has scripts/ but no scripts/tests/test_*.py")
        if readme_text and f"({rel})" not in readme_text:
            errors.append(f"README.md missing table link for {rel}")
        grp_text = group_readmes.get(s["group"], "")
        if grp_text and f"## {rel}" not in grp_text:
            errors.append(f"{s['group']}/README.md missing detailed section '## {rel}'")

    # Validate ALL markdown files across the repository (including root/docs/skills)
    for md_file in sorted(repo_root.rglob("*.md")):
        if ".git" in md_file.parts or "__pycache__" in md_file.parts or not md_file.is_file():
            continue
        _check_markdown_links(md_file, repo_root, errors, anchor_cache)

    # Validate root registry.json with unified strict schema + root LICENSE presence & SPDX/body integrity
    reg, reg_err = load_registry(repo_root)
    reg_errs = validate_registry(reg, skills, reg_err)
    errors.extend(reg_errs)
    root_lic_path, root_spdx, lic_errs = _validate_root_license(repo_root)
    errors.extend(lic_errs)
    if root_lic_path is not None:
        root_lic_bytes = root_lic_path.read_bytes()
        for s in skills:
            sk_lic = s["path"] / "LICENSE"
            if sk_lic.is_file() and sk_lic.read_bytes() != root_lic_bytes:
                errors.append(f"{s['rel']}/LICENSE diverges from root LICENSE")
        if root_spdx and not reg_errs and isinstance(reg, dict):
            for entry in reg.get("skills") or []:
                if entry.get("license") != root_spdx:
                    errors.append(
                        f"registry.json license={entry.get('license')!r} for {entry.get('name')} "
                        f"differs from root LICENSE SPDX-License-Identifier={root_spdx!r}"
                    )
                if entry.get("visibility") == "public" and entry.get("upstream_visibility") == "internal":
                    if not _nonempty_str(entry.get("local_patch")):
                        errors.append(
                            f"registry.json {entry.get('name')}: public mirror of internal upstream requires non-empty local_patch/sync note"
                        )

    _check_card_parser_sync(repo_root, errors)

    for p in sorted(repo_root.rglob("*")):
        if ".git" in p.parts or "__pycache__" in p.parts or not p.is_file():
            continue
        is_text = p.suffix.lower() in TEXT_EXTENSIONS or p.name in TEXT_FILENAMES or p.name.startswith(".env.")
        if is_text:
            raw = p.read_bytes()
            if b"\r\n" in raw:
                errors.append(f"CRLF line ending found: {p.relative_to(repo_root)}")
        if p.suffix.lower() == ".py":
            try:
                ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            except SyntaxError as exc:
                errors.append(f"python syntax error in {p.relative_to(repo_root)}: {exc}")
        if is_text:
            text = p.read_text(encoding="utf-8", errors="replace")
            errors.extend(_scan_leaks_in_text(text, p.relative_to(repo_root)))
    return errors


def cmd_check(args) -> int:
    errors = check_repo(args.repo_root)
    skills = discover_skills(args.repo_root)
    if errors:
        print(f"CHECK FAILED ({len(errors)} issue(s)):", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    reg, _ = load_registry(args.repo_root)
    if isinstance(reg, dict):
        for entry in reg.get("skills") or []:
            if entry.get("visibility") == "public" and entry.get("upstream_visibility") == "internal":
                print(
                    f"NOTICE: {entry['name']} has visibility='public' with upstream_visibility='internal' "
                    f"(source={entry.get('source')}, license={entry.get('license')}); confirm upstream relicensing "
                    "authorization and sanitization before public release."
                )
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
    sub_env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    for label, cwd, test_rel in suites:
        t0 = time.time()
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", test_rel, "-v"],
            cwd=str(cwd),
            env=sub_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        dt = time.time() - t0
        if args.verbose:
            if proc.stdout:
                print(proc.stdout, end="")
            if proc.stderr:
                print(proc.stderr, end="", file=sys.stderr)
        combined = (proc.stderr or "") + "\n" + (proc.stdout or "")
        m_ran = re.search(r"Ran\s+(\d+)\s+tests?\s+in\b", combined)
        ran_n = int(m_ran.group(1)) if m_ran else 0
        m_skip = re.search(r"skipped=(\d+)", combined)
        skip_n = int(m_skip.group(1)) if m_skip else 0
        effective_ran = max(0, ran_n - skip_n)
        all_skipped = proc.returncode == 0 and ran_n > 0 and effective_ran == 0
        ok = proc.returncode == 0 and ran_n > 0 and (effective_ran > 0 or getattr(args, "allow_all_skipped", False))
        status_label = "SKIPPED" if all_skipped else ("PASS" if ok else "FAIL")
        if not ok:
            failures += 1
            if not args.verbose:
                print(
                    f"=== FAILED: {label} (rc={proc.returncode}, ran={ran_n}, skipped={skip_n}) ===",
                    file=sys.stderr,
                )
                if all_skipped:
                    print("  all tests were skipped (0 assertions executed); pass --allow-all-skipped to waive", file=sys.stderr)
                if proc.stdout:
                    print(proc.stdout, file=sys.stderr)
                if proc.stderr:
                    print(proc.stderr, file=sys.stderr)
        results.append((label, status_label, ran_n, skip_n, dt))

    print(f"\n{'SUITE':<32} {'STATUS':<8} {'TESTS':>6} {'SKIP':>5} {'TIME':>8}")
    print("-" * 64)
    for label, status, ran_n, skip_n, dt in results:
        ran_s = str(ran_n) if ran_n is not None else "-"
        print(f"{label:<32} {status:<8} {ran_s:>6} {skip_n:>5} {dt:>7.2f}s")
    print(f"\nSuites: {len(results) - failures}/{len(results)} passed.")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List all skills and profiles")
    p_list.add_argument("--profile", choices=tuple(PROFILES.keys()), default="all",
                        help="Filter listed skills by profile (default: all)")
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

    p_chk = sub.add_parser("check", help="Validate skill metadata, registry, README coverage, links, LF, and Python syntax")
    p_chk.set_defaults(func=cmd_check)

    p_exp = sub.add_parser("export-manifest", help="Export machine-readable skill registry with content SHA-256 digests")
    p_exp.add_argument("--out", type=Path, default=None, help="Optional output JSON path (defaults to stdout)")
    p_exp.set_defaults(func=cmd_export_manifest)

    p_tst = sub.add_parser("test", help="Run all offline unit test suites across the repository")
    p_tst.add_argument("--skill", action="append", default=[], help="Run tests only for specified skill(s)")
    p_tst.add_argument("--skip-repo-tests", action="store_true", help="Skip repo-level scripts/tests")
    p_tst.add_argument("--allow-all-skipped", action="store_true",
                       help="Do not fail suites where every test was skipped (0 executed assertions)")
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
