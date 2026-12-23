#!/usr/bin/env python3
"""Offline tests for node-setup scripts and package hygiene; stdlib only."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_DIR / "scripts"
SHELL_SCRIPTS = ("survey.sh", "setup_mount.sh", "install_docker.sh", "install_driver.sh")


def extract_daemon_merge_snippet():
    text = (SCRIPTS_DIR / "install_docker.sh").read_text(encoding="utf-8")
    m = re.search(r"python3 - <<'PY'\n(.*?)\nPY", text, re.S)
    assert m, "embedded daemon.json merge snippet not found in install_docker.sh"
    return m.group(1)


def find_bash():
    bash = shutil.which("bash")
    if bash:
        return bash
    git = shutil.which("git")
    if git:
        candidate = Path(git).resolve().parents[1] / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


class NodeSetupTests(unittest.TestCase):
    def test_scripts_exist_and_use_lf(self):
        for name in SHELL_SCRIPTS:
            p = SCRIPTS_DIR / name
            self.assertTrue(p.is_file(), f"missing script: {p}")
            self.assertNotIn(b"\r\n", p.read_bytes(), f"CRLF found in {name}")

    def test_bash_syntax_when_available(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        for name in SHELL_SCRIPTS:
            res = subprocess.run([bash, "-n", str(SCRIPTS_DIR / name)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"bash -n failed for {name}: {res.stderr}")

    def test_survey_includes_runtime_readiness_probes_and_fails_closed(self):
        survey_text = (SCRIPTS_DIR / "survey.sh").read_text(encoding="utf-8")
        for key in ("ROOT_AVAIL=", "ULIMIT_MEMLOCK=", "DEV_KFD=", "DEV_DRI=", "UNKNOWN_DISK="):
            self.assertIn(key, survey_text, f"survey.sh missing runtime probe {key}")
        bash = find_bash()
        if not bash:
            return
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            # Disk listing succeeds, but subsequent lsblk detail queries fail -> MUST emit UNKNOWN_DISK, never BLANK_DISK
            (mock_bin / "lsblk").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $* == *'-dnpo NAME,TYPE'* ]]; then echo '/dev/fake disk'; exit 0; fi\n"
                "exit 1\n",
                encoding="utf-8", newline="\n",
            )
            (mock_bin / "df").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8", newline="\n")
            (mock_bin / "findmnt").write_text("#!/usr/bin/env bash\necho /dev/sda1\n", encoding="utf-8", newline="\n")
            for name in ("lsblk", "df", "findmnt"):
                p = mock_bin / name
                p.chmod(p.stat().st_mode | 0o111)
            # Prepend mock_bin inside bash so POSIX mock scripts override /usr/bin/df on Windows Git Bash too
            mock_posix = mock_bin.as_posix()
            if os.name == "nt" and len(mock_posix) >= 2 and mock_posix[1] == ":":
                mock_posix = "/" + mock_posix[0].lower() + mock_posix[2:]
            cmd = f'export PATH="{mock_posix}:$PATH"; bash "{(SCRIPTS_DIR / "survey.sh").as_posix()}"'
            res = subprocess.run([bash, "-c", cmd], capture_output=True, text=True, check=False)
            self.assertIn("ROOT_AVAIL=UNKNOWN", res.stdout)
            self.assertIn("UNKNOWN_DISK=/dev/fake", res.stdout)
            self.assertNotIn("BLANK_DISK=/dev/fake", res.stdout)

            # When top-level lsblk itself fails, MUST emit UNKNOWN_DISK=all
            (mock_bin / "lsblk").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8", newline="\n")
            res2 = subprocess.run([bash, "-c", cmd], capture_output=True, text=True, check=False)
            self.assertIn("UNKNOWN_DISK=all", res2.stdout)
            self.assertNotIn("BLANK_DISK=", res2.stdout)

            # When findmnt fails for /, candidate blank disks MUST be reported as UNKNOWN_DISK, never BLANK_DISK
            (mock_bin / "findmnt").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8", newline="\n")
            (mock_bin / "lsblk").write_text(
                "#!/usr/bin/env bash\n"
                "case \"$*\" in\n"
                "  *'-dnpo NAME,TYPE'*) echo '/dev/fakedisk disk'; exit 0 ;;\n"
                "  *'-nr'*) echo 'fakedisk 1T disk'; exit 0 ;;\n"
                "  *'-dno SIZE'*) echo '1T'; exit 0 ;;\n"
                "  *'-dno MODEL'*) echo 'NVMeTest'; exit 0 ;;\n"
                "  *) exit 0 ;;\n"
                "esac\n",
                encoding="utf-8", newline="\n",
            )
            ok_sys = Path(td) / "ok_sys_block"
            (ok_sys / "fakedisk" / "holders").mkdir(parents=True)
            ok_sys_posix = ok_sys.as_posix()
            if os.name == "nt" and len(ok_sys_posix) >= 2 and ok_sys_posix[1] == ":":
                ok_sys_posix = "/" + ok_sys_posix[0].lower() + ok_sys_posix[2:]
            cmd_rf = f'export PATH="{mock_posix}:$PATH" SYS_BLOCK_ROOT="{ok_sys_posix}"; bash "{(SCRIPTS_DIR / "survey.sh").as_posix()}"'
            res3 = subprocess.run([bash, "-c", cmd_rf], capture_output=True, text=True, check=False)
            self.assertIn("UNKNOWN_DISK=/dev/fakedisk", res3.stdout)
            self.assertIn("root_findmnt_failed", res3.stdout)
            self.assertNotIn("BLANK_DISK=/dev/fakedisk", res3.stdout)

            # When holders directory is missing, survey MUST emit UNKNOWN_DISK (never BLANK_DISK)
            (mock_bin / "findmnt").write_text("#!/usr/bin/env bash\necho /dev/sda1\n", encoding="utf-8", newline="\n")
            missing_sys = Path(td) / "empty_sys_block"
            missing_sys.mkdir()
            ms_posix = missing_sys.as_posix()
            if os.name == "nt" and len(ms_posix) >= 2 and ms_posix[1] == ":":
                ms_posix = "/" + ms_posix[0].lower() + ms_posix[2:]
            cmd_mh = f'export PATH="{mock_posix}:$PATH" SYS_BLOCK_ROOT="{ms_posix}"; bash "{(SCRIPTS_DIR / "survey.sh").as_posix()}"'
            res4 = subprocess.run([bash, "-c", cmd_mh], capture_output=True, text=True, check=False)
            self.assertIn("UNKNOWN_DISK=/dev/fakedisk", res4.stdout)
            self.assertIn("holders_dir_missing", res4.stdout)
            self.assertNotIn("BLANK_DISK=/dev/fakedisk", res4.stdout)

    def test_setup_mount_check_only_fault_injection(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")

        def run_guard(pairs, *, wipefs_rc=0, wipefs_out="", blkid_rc=2, blkid_out="",
                      findmnt_rc=0, findmnt_out="/dev/sda1", dtype="disk",
                      lsblk_mp_rc=0, lsblk_mp_out="", lsblk_tree_out="nvme0n1 100G disk",
                      mounted_targets=(), fstab_text="", check_only=True,
                      extra_pk_rules="", create_holders=True, holder_entries=(), ls_fail=False):
            with tempfile.TemporaryDirectory() as td:
                mock_bin = Path(td) / "bin"
                mock_bin.mkdir()
                sys_block = Path(td) / "sys_block"
                sys_block.mkdir()
                if create_holders:
                    for raw_p in pairs.split():
                        dev_n = raw_p.split(":", 1)[0]
                        if dev_n and "/" not in dev_n and ".." not in dev_n:
                            hdir = sys_block / dev_n / "holders"
                            hdir.mkdir(parents=True, exist_ok=True)
                            for he in holder_entries:
                                (hdir / he).write_text("", encoding="utf-8")
                fstab_file = Path(td) / "fstab"
                fstab_file.write_text(fstab_text, encoding="utf-8", newline="\n")
                parted_marker = Path(td) / "parted_ran"
                (mock_bin / "sudo").write_text('#!/usr/bin/env bash\nexec "$@"\n', encoding="utf-8", newline="\n")
                if ls_fail:
                    (mock_bin / "ls").write_text("#!/usr/bin/env bash\nexit 5\n", encoding="utf-8", newline="\n")
                (mock_bin / "parted").write_text(
                    f"#!/usr/bin/env bash\ntouch {json.dumps(parted_marker.as_posix())}\nexit 0\n",
                    encoding="utf-8", newline="\n",
                )
                (mock_bin / "wipefs").write_text(
                    f"#!/usr/bin/env bash\nprintf '%s' {json.dumps(wipefs_out)}\nexit {wipefs_rc}\n",
                    encoding="utf-8", newline="\n",
                )
                (mock_bin / "blkid").write_text(
                    f"#!/usr/bin/env bash\nprintf '%s' {json.dumps(blkid_out)}\nexit {blkid_rc}\n",
                    encoding="utf-8", newline="\n",
                )
                mt_cases = "\n".join(
                    f"  *'-- {t}'*) echo {json.dumps(t)}; exit 0 ;;" for t in mounted_targets
                )
                (mock_bin / "findmnt").write_text(
                    "#!/usr/bin/env bash\n"
                    f"if [[ $* == *' /' ]]; then printf '%s\\n' {json.dumps(findmnt_out)}; exit {findmnt_rc}; fi\n"
                    f"case \"$*\" in\n{mt_cases}\nesac\n"
                    "exit 1\n",
                    encoding="utf-8", newline="\n",
                )
                (mock_bin / "lsblk").write_text(
                    "#!/usr/bin/env bash\n"
                    f"case \"$*\" in\n"
                    f"{extra_pk_rules}"
                    f"  *'PKNAME'*'/dev/sda1'*) echo sda; exit 0 ;;\n"
                    f"  *'PKNAME'*'/dev/md0'*) printf 'sda2\\nsdb2\\n'; exit 0 ;;\n"
                    f"  *'PKNAME'*'/dev/sda2'*) echo sda; exit 0 ;;\n"
                    f"  *'PKNAME'*'/dev/sdb2'*) echo sdb; exit 0 ;;\n"
                    f"  *'PKNAME'*'/dev/mapper/vg0-root'*) echo nvme0n1p2; exit 0 ;;\n"
                    f"  *'PKNAME'*'/dev/nvme0n1p2'*) echo nvme0n1; exit 0 ;;\n"
                    f"  *'PKNAME'*) echo ''; exit 0 ;;\n"
                    f"  *'FSTYPE,PTTYPE'*) exit 0 ;;\n"
                    f"  *'MOUNTPOINT'*) printf '%s' {json.dumps(lsblk_mp_out)}; exit {lsblk_mp_rc} ;;\n"
                    f"  *'TYPE'*) echo {json.dumps(dtype)}; exit 0 ;;\n"
                    f"  *'-nr'*) printf '%s\\n' {json.dumps(lsblk_tree_out)}; exit 0 ;;\n"
                    f"esac\nexit 0\n",
                    encoding="utf-8", newline="\n",
                )
                for p in mock_bin.iterdir():
                    p.chmod(p.stat().st_mode | 0o111)
                env = dict(os.environ)
                env["PAIRS"] = pairs
                env["FSTAB_PATH"] = fstab_file.as_posix()
                def _to_posix(p: Path) -> str:
                    s = p.as_posix()
                    return "/" + s[0].lower() + s[2:] if (os.name == "nt" and len(s) >= 2 and s[1] == ":") else s
                env["SYS_BLOCK_ROOT"] = _to_posix(sys_block)
                flag = " --check-only" if check_only else ""
                cmd_sm = f'export PATH="{_to_posix(mock_bin)}:$PATH"; bash "{_to_posix(SCRIPTS_DIR / "setup_mount.sh")}"{flag}'
                res = subprocess.run([bash, "-c", cmd_sm], env=env, capture_output=True, text=True, check=False)
                return res, parted_marker.exists()

        # Clean blank disk passes check-only
        r_ok, _ = run_guard("nvme0n1:/data0")
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        self.assertIn("GUARD_PASSED", r_ok.stdout)

        # Single-fault injections: every single one MUST ABORT (rc != 0) and never print GUARD_PASSED
        for label, kw in (
            ("wipefs_fail", dict(wipefs_rc=1)),
            ("blkid_error", dict(blkid_rc=4)),
            ("blkid_signature", dict(blkid_rc=0, blkid_out="/dev/nvme0n1: TYPE=ext4")),
            ("findmnt_fail", dict(findmnt_rc=1, findmnt_out="")),
            ("root_disk", dict(findmnt_out="/dev/sda1", lsblk_tree_out="sda 100G disk")),
            ("raid1_secondary_root_disk", dict(findmnt_out="/dev/md0", lsblk_tree_out="sdb 100G disk")),
            ("lvm_root_disk", dict(findmnt_out="/dev/mapper/vg0-root")),
            ("non_disk_part", dict(dtype="part")),
            ("lsblk_mp_fail", dict(lsblk_mp_rc=1)),
            ("holders_dir_missing", dict(create_holders=False)),
            ("holders_probe_fail", dict(ls_fail=True)),
            ("holders_active", dict(holder_entries=("dm-0",))),
        ):
            pair = "sda:/data0" if label == "root_disk" else ("sdb:/data0" if label == "raid1_secondary_root_disk" else "nvme0n1:/data0")
            r, _ = run_guard(pair, **kw)
            self.assertNotEqual(r.returncode, 0, f"{label} must abort: {r.stdout}{r.stderr}")
            self.assertNotIn("GUARD_PASSED", r.stdout)

        # Missing holders dir in live mode MUST abort before parted
        r_mh_live, parted_mh = run_guard("nvme0n1:/data0", create_holders=False, check_only=False)
        self.assertNotEqual(r_mh_live.returncode, 0)
        self.assertFalse(parted_mh, "parted must NOT run when holders directory is missing")

        # Non-check-only mode MUST also abort BEFORE parted/mkfs when target mountpoint is already mounted or in fstab
        r_mnt, parted_ran = run_guard("nvme0n1:/data0", mounted_targets=("/data0",), check_only=False)
        self.assertNotEqual(r_mnt.returncode, 0, "live mode must abort on already-mounted target")
        self.assertFalse(parted_ran, "parted must NOT run when target mountpoint is already mounted")
        r_fs, parted_ran2 = run_guard(
            "nvme0n1:/data0",
            fstab_text="UUID=1111-2222 /data0 ext4 defaults,nofail 0 2\n",
            check_only=False,
        )
        self.assertNotEqual(r_fs.returncode, 0, "live mode must abort when target mountpoint already in fstab")
        self.assertFalse(parted_ran2, "parted must NOT run when target mountpoint is already in fstab")

        # Unsafe system mountpoints (incl. trailing slash, dot segments, /home) and duplicate normalized mountpoints rejected
        for bad_pair in (
            "nvme0n1:/etc", "nvme0n1:/./etc", "nvme0n1:/etc/.", "nvme0n1:/data0/..",
            "nvme0n1:/home", "nvme0n1:/home/user",
            "nvme0n1:/root/", "nvme0n1:/bin/", "nvme0n1:/tmp/",
            "nvme0n1:/data0 nvme1n1:/data0/",
        ):
            r_sys, _ = run_guard(bad_pair)
            self.assertNotEqual(r_sys.returncode, 0, f"must reject {bad_pair!r}")

        # Non-empty existing target directory MUST abort in both --check-only and live mode
        with tempfile.TemporaryDirectory() as ne_td:
            ne_dir = Path(ne_td) / "existing_data"
            ne_dir.mkdir()
            (ne_dir / "important.txt").write_text("do not shadow", encoding="utf-8")
            ne_posix = ne_dir.as_posix()
            if os.name == "nt" and len(ne_posix) >= 2 and ne_posix[1] == ":":
                ne_posix = "/" + ne_posix[0].lower() + ne_posix[2:]
            if not ne_posix.startswith(("/tmp/", "/var/", "/home/")):
                r_ne, parted_ne = run_guard(f"nvme0n1:{ne_posix}", check_only=True)
                self.assertNotEqual(r_ne.returncode, 0, "check-only must reject non-empty mount directory")
                self.assertIn("non-empty", r_ne.stderr)
                r_ne_live, parted_ne_live = run_guard(f"nvme0n1:{ne_posix}", check_only=False)
                self.assertNotEqual(r_ne_live.returncode, 0, "live mode must reject non-empty mount directory")
                self.assertFalse(parted_ne_live)

        # Idempotent skip MUST verify exact blkid UUID against fstab (abort on mismatch, skip on match)
        with tempfile.TemporaryDirectory() as id_td:
            mock_bin = Path(id_td) / "bin"
            mock_bin.mkdir()
            fstab_file = Path(id_td) / "fstab"
            (mock_bin / "sudo").write_text('#!/usr/bin/env bash\nexec "$@"\n', encoding="utf-8", newline="\n")
            (mock_bin / "findmnt").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $* == *'/dev/nvme0n1p1'* ]]; then echo '/data0'; exit 0; fi\n"
                "if [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\n"
                "exit 1\n",
                encoding="utf-8", newline="\n",
            )
            (mock_bin / "blkid").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $* == *'-s UUID -o value'* ]]; then echo 'ACTUAL-UUID-9999'; exit 0; fi\n"
                "exit 2\n",
                encoding="utf-8", newline="\n",
            )
            (mock_bin / "lsblk").write_text("#!/usr/bin/env bash\necho 'nvme0n1 1T ext4 /data0'\n", encoding="utf-8", newline="\n")
            for p in mock_bin.iterdir():
                p.chmod(p.stat().st_mode | 0o111)
            env_id = dict(os.environ)
            env_id["PATH"] = str(mock_bin) + (";" if os.name == "nt" else ":") + env_id.get("PATH", "")
            env_id["PAIRS"] = "nvme0n1:/data0"
            env_id["FSTAB_PATH"] = fstab_file.as_posix()

            fstab_file.write_text("UUID=OTHER-DISK-1111 /data0 ext4 defaults,nofail 0 2\n", encoding="utf-8", newline="\n")
            r_mismatch = subprocess.run([bash, str(SCRIPTS_DIR / "setup_mount.sh")], env=env_id, capture_output=True, text=True, check=False)
            self.assertNotEqual(r_mismatch.returncode, 0, "UUID mismatch in fstab must ABORT, never SKIP")
            self.assertIn("fstab UUID mismatch", r_mismatch.stderr)

            fstab_file.write_text("UUID=ACTUAL-UUID-9999 /data0 ext4 defaults,nofail 0 2\n", encoding="utf-8", newline="\n")
            r_match = subprocess.run([bash, str(SCRIPTS_DIR / "setup_mount.sh")], env=env_id, capture_output=True, text=True, check=False)
            self.assertEqual(r_match.returncode, 0, r_match.stdout + r_match.stderr)
            self.assertIn("SKIP: all disks already mounted and in fstab", r_match.stdout)

            # blkid printing matching UUID but exiting non-zero MUST ABORT (never SKIP)
            (mock_bin / "blkid").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $* == *'-s UUID -o value'* ]]; then echo 'ACTUAL-UUID-9999'; exit 1; fi\n"
                "exit 2\n",
                encoding="utf-8", newline="\n",
            )
            r_fail_uuid = subprocess.run([bash, str(SCRIPTS_DIR / "setup_mount.sh")], env=env_id, capture_output=True, text=True, check=False)
            self.assertNotEqual(r_fail_uuid.returncode, 0, "non-zero blkid exit must ABORT even if UUID text printed")
            self.assertIn("blkid UUID probe failed", r_fail_uuid.stderr)

            # R3-P0-01: contradictory findmnt (non-zero rc WITH mountpath stdout, or unexpected rc=5) MUST ABORT in BOTH --check-only & live mode
            for flabel, fbody, co in (
                ("part_rc5_with_out_live", "if [[ $* == *'/dev/nvme0n1p1'* ]]; then echo '/data0'; exit 5; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", False),
                ("part_rc1_with_out_live", "if [[ $* == *'/dev/nvme0n1p1'* ]]; then echo '/data0'; exit 1; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", False),
                ("part_rc5_with_out_check", "if [[ $* == *'/dev/nvme0n1p1'* ]]; then echo '/data0'; exit 5; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", True),
                ("part_rc1_with_out_check", "if [[ $* == *'/dev/nvme0n1p1'* ]]; then echo '/data0'; exit 1; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", True),
                ("part_rc5_empty_check", "if [[ $* == *'/dev/nvme0n1p1'* ]]; then exit 5; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", True),
                ("target_rc1_with_out", "if [[ $* == *'-- /data0'* ]]; then echo '/data0'; exit 1; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", True),
                ("target_rc5_empty", "if [[ $* == *'-- /data0'* ]]; then exit 5; fi\nif [[ $* == *' /' ]]; then echo '/dev/sda1'; exit 0; fi\nexit 1\n", True),
            ):
                with tempfile.TemporaryDirectory() as ft_td:
                    fb = Path(ft_td) / "bin"
                    fb.mkdir()
                    sb = Path(ft_td) / "sys_block"
                    (sb / "nvme0n1" / "holders").mkdir(parents=True)
                    pm = Path(ft_td) / "parted_ran"
                    (fb / "sudo").write_text('#!/usr/bin/env bash\nexec "$@"\n', encoding="utf-8", newline="\n")
                    (fb / "parted").write_text(f'#!/usr/bin/env bash\ntouch "{pm.as_posix()}"\nexit 0\n', encoding="utf-8", newline="\n")
                    (fb / "wipefs").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8", newline="\n")
                    (fb / "blkid").write_text("#!/usr/bin/env bash\nexit 2\n", encoding="utf-8", newline="\n")
                    (fb / "findmnt").write_text("#!/usr/bin/env bash\n" + fbody, encoding="utf-8", newline="\n")
                    (fb / "lsblk").write_text(
                        "#!/usr/bin/env bash\ncase \"$*\" in\n"
                        "  *'PKNAME'*'/dev/sda1'*) echo sda ;;\n"
                        "  *'TYPE'*) echo disk ;;\n"
                        "  *'-nr'*) echo 'nvme0n1 100G disk' ;;\n"
                        "esac\nexit 0\n",
                        encoding="utf-8", newline="\n",
                    )
                    for x in fb.iterdir():
                        x.chmod(x.stat().st_mode | 0o111)
                    def _tp(pp: Path) -> str:
                        s = pp.as_posix()
                        return "/" + s[0].lower() + s[2:] if (os.name == "nt" and len(s) >= 2 and s[1] == ":") else s
                    e2 = dict(os.environ, PAIRS="nvme0n1:/data0", FSTAB_PATH=(Path(ft_td) / "fstab").as_posix(), SYS_BLOCK_ROOT=_tp(sb))
                    (Path(ft_td) / "fstab").write_text("", encoding="utf-8", newline="\n")
                    flg = " --check-only" if co else ""
                    r_cf = subprocess.run(
                        [bash, "-c", f'export PATH="{_tp(fb)}:$PATH"; bash "{_tp(SCRIPTS_DIR / "setup_mount.sh")}"{flg}'],
                        env=e2, capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(r_cf.returncode, 0, f"{flabel} must ABORT: {r_cf.stdout}{r_cf.stderr}")
                    self.assertNotIn("GUARD_PASSED", r_cf.stdout, flabel)
                    self.assertFalse(pm.exists(), f"{flabel} must NOT reach parted")

    def test_install_docker_mount_guard_and_trailing_slash(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            # df returns '/' for DATA_ROOT -> must ABORT before touching docker/daemon.json
            (mock_bin / "df").write_text(
                "#!/usr/bin/env bash\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\necho '/dev/sda1 100 50 50 50% /'\n",
                encoding="utf-8", newline="\n",
            )
            (mock_bin / "df").chmod(0o755)
            mock_posix = mock_bin.as_posix()
            if os.name == "nt" and len(mock_posix) >= 2 and mock_posix[1] == ":":
                mock_posix = "/" + mock_posix[0].lower() + mock_posix[2:]
            cmd = f'export PATH="{mock_posix}:$PATH" DATA_ROOT="/data0/docker/"; bash "{(SCRIPTS_DIR / "install_docker.sh").as_posix()}"'
            res = subprocess.run([bash, "-c", cmd], capture_output=True, text=True, check=False)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("root filesystem '/'", res.stderr)

    def test_install_driver_aborts_before_run_when_apt_fails(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mock_bin = td_p / "bin"
            mock_bin.mkdir()
            run_marker = td_p / "driver_ran"
            fake_run = td_p / "rock-test.run"
            fake_run.write_text(f"#!/usr/bin/env bash\ntouch {json.dumps(run_marker.as_posix())}\nexit 0\n", encoding="utf-8", newline="\n")
            fake_run.chmod(0o755)
            (mock_bin / "sudo").write_text('#!/usr/bin/env bash\nexec "$@"\n', encoding="utf-8", newline="\n")
            (mock_bin / "apt-get").write_text("#!/usr/bin/env bash\nexit 100\n", encoding="utf-8", newline="\n")
            (mock_bin / "pgrep").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8", newline="\n")
            for p in mock_bin.iterdir():
                p.chmod(0o755)
            mock_posix = mock_bin.as_posix()
            wd_posix = td_p.as_posix()
            run_posix = fake_run.as_posix()
            if os.name == "nt":
                for name_val in (mock_posix, wd_posix, run_posix):
                    pass
                def to_p(x):
                    return "/" + x[0].lower() + x[2:] if len(x) >= 2 and x[1] == ":" else x
                mock_posix, wd_posix, run_posix = to_p(mock_posix), to_p(wd_posix), to_p(run_posix)
            cmd = f'export PATH="{mock_posix}:$PATH" RUN_FILE="{run_posix}" WORK_DIR="{wd_posix}"; bash "{(SCRIPTS_DIR / "install_driver.sh").as_posix()}"'
            res = subprocess.run([bash, "-c", cmd], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            log_text = (td_p / "install_drv.log").read_text(encoding="utf-8")
            self.assertIn("EXIT_CODE_DRIVER=2", log_text)
            self.assertFalse(run_marker.exists(), ".run -A must NOT execute when apt-get prereqs fail")

    def test_no_personal_or_cross_skill_coupling(self):
        forbidden = ("songj", "03/04", "腾讯云", "sglang-pd-deploy")  # leak-scan-ignore
        files = [SKILL_DIR / "SKILL.md", SKILL_DIR / "agents" / "openai.yaml"] + [
            SCRIPTS_DIR / n for n in SHELL_SCRIPTS
        ]
        for p in files:
            content = p.read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, content, f"forbidden token {token!r} found in {p.name}")

    def _run_merge(self, daemon_path, data_root, registry=""):
        snippet = extract_daemon_merge_snippet()
        env = dict(os.environ, DAEMON_JSON_PATH=str(daemon_path), DR=data_root, REG=registry)
        res = subprocess.run([sys.executable, "-c", snippet], env=env,
                             capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(daemon_path.read_text(encoding="utf-8"))

    def test_daemon_json_merge_fresh_without_registry(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            out = self._run_merge(p, "/data0/docker", "")
            self.assertEqual(out["data-root"], "/data0/docker")
            self.assertIs(out["features"]["containerd-snapshotter"], False)
            self.assertNotIn("insecure-registries", out)

    def test_daemon_json_merge_preserves_existing_keys_and_registries(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            p.write_text(json.dumps({
                "log-driver": "json-file",
                "insecure-registries": ["existing:5000"],
                "features": {"buildkit": True},
            }), encoding="utf-8")
            out = self._run_merge(p, "/data1/docker", "")
            self.assertEqual(out["data-root"], "/data1/docker")
            self.assertEqual(out["log-driver"], "json-file")
            self.assertEqual(out["insecure-registries"], ["existing:5000"])
            self.assertEqual(out["features"], {"buildkit": True, "containerd-snapshotter": False})

    def test_daemon_json_merge_sets_explicit_registries(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            p.write_text('{"log-driver": "local"}\n', encoding="utf-8")
            out = self._run_merge(p, "/data0/docker", "reg1:5000 reg2:5000")
            self.assertEqual(out["insecure-registries"], ["reg1:5000", "reg2:5000"])
            self.assertEqual(out["log-driver"], "local")

    def test_daemon_json_merge_rejects_corrupt_json_without_overwriting(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "daemon.json"
            p.write_text("{corrupt", encoding="utf-8")
            snippet = extract_daemon_merge_snippet()
            env = dict(os.environ, DAEMON_JSON_PATH=str(p), DR="/data0/docker", REG="")
            res = subprocess.run([sys.executable, "-c", snippet], env=env,
                                 capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 14, res.stderr)
            self.assertEqual(p.read_text(encoding="utf-8"), "{corrupt")


if __name__ == "__main__":
    unittest.main()
