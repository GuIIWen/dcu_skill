#!/usr/bin/env python3
"""Offline unit tests for dcu-serve-deploy safety primitives and isolated failure semantics; stdlib only."""
import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_DIR / "scripts"
CHECK_CARDS = SCRIPTS_DIR / "check_cards.sh"
VERIFY_RELEASE = SCRIPTS_DIR / "verify_release.sh"

FULL_ID_A = "a" * 64
FULL_ID_B = "b" * 64
FULL_ID_1 = "1111222233334444555566667777888899990000aaaabbbbccccddddeeeeffff"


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


def write_exec(path: Path, content: str):
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def make_mock_env(mock_bin: Path):
    env = dict(os.environ)
    sep = ";" if os.name == "nt" else ":"
    env["PATH"] = str(mock_bin) + sep + env.get("PATH", "")
    return env


def write_free_hysmi(mock_bin: Path, json_payload: str | None = None):
    payload = json_payload or '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"}}'
    write_exec(mock_bin / "hy-smi", textwrap.dedent(f"""\
        #!/usr/bin/env bash
        case "$*" in
          *"--showmeminfo vram --json"*)
            printf '%s\\n' '{payload}'
            ;;
          *"--showpids"*)
            echo "No KFD PIDs currently running"
            ;;
        esac
    """))


class DcuServeDeployTests(unittest.TestCase):
    def test_scripts_exist_lf_and_bash_syntax(self):
        for sh in (CHECK_CARDS, VERIFY_RELEASE):
            self.assertTrue(sh.is_file(), f"missing {sh}")
            self.assertNotIn(b"\r\n", sh.read_bytes(), f"CRLF found in {sh.name}")
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        for sh in (CHECK_CARDS, VERIFY_RELEASE):
            res = subprocess.run([bash, "-n", str(sh)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"bash -n failed for {sh.name}: {res.stderr}")

    def test_check_cards_free_with_colleague_on_other_cards(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "hy-smi", textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmeminfo vram --json"*)
                    printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"512"},"card1":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"256"},"card4":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"50000"}}'
                    ;;
                  *"--showpids"*)
                    printf 'PID\\tPROCESS NAME\\n9999\\tcolleague_sglang\\n'
                    ;;
                  *"--showpidgpus"*)
                    printf 'PID 9999 is using 1 DRM device(s):\\n4\\n'
                    ;;
                esac
            """))
            res = subprocess.run(
                [bash, str(CHECK_CARDS), "--cards", "0,1", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("CARD 0 FREE", res.stdout)
            self.assertIn("CARD 1 FREE", res.stdout)

    def test_check_cards_real_rocm_hysmi_banners_and_fail_in_process_name(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "hy-smi", textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmeminfo vram --json"*)
                    printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"},"card4":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"40960"}}'
                    ;;
                  *"--showpids"*)
                    cat <<'OUT'
                ========================= ROCm System Management Interface =========================
                ================================= KFD Processes =================================
                KFD process information:
                PID     PROCESS NAME    GPU(s)  VRAM USED       SDMA USED       CU OCCUPANCY
                9999    failover_worker 1       52428800        0               UNKNOWN
                =============================== End of ROCm SMI Log ================================
                OUT
                    ;;
                  *"--showpidgpus"*)
                    cat <<'OUT'
                ========================= ROCm System Management Interface =========================
                ================================= KFD Processes =================================
                KFD process information:
                PID 9999 is using 1 DRM device(s):
                4
                =============================== End of ROCm SMI Log ================================
                OUT
                    ;;
                esac
            """))
            res = subprocess.run(
                [bash, str(CHECK_CARDS), "--cards", "0", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("CARD 0 FREE", res.stdout)
            self.assertIn("SUMMARY free=1 busy=0 unknown=0", res.stdout)

        # AWK_TABLE rejects non-percentage shifted column instead of misreading GPU% as VRAM%
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "hy-smi", textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmeminfo"*|*"--showmemuse"*)
                    exit 1
                    ;;
                  *"--showpids"*)
                    echo "No KFD PIDs currently running"
                    ;;
                  *)
                    printf 'GPU  Temp  Pwr  VRAM%%  GPU%%\\n0  45.0 C  120W  0%%  0%%\\n'
                    ;;
                esac
            """))
            res_t = subprocess.run(
                [bash, str(CHECK_CARDS), "--cards", "0", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_t.returncode, 2, res_t.stdout)
            self.assertIn("CARD 0 UNKNOWN", res_t.stdout)

    def test_check_cards_process_attribution_adversarial_cases(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        cases = [
            # Mixed permission error + valid no-process message -> UNKNOWN
            ("mixed_perm", "No permission to query processes\nNo KFD PIDs currently running", ""),
            # Header-prefixed permission error + valid no-process message -> UNKNOWN
            ("header_perm", "Process info: permission denied\nNo KFD PIDs currently running", ""),
            # Truncated PID-only line alongside mapped PID -> UNKNOWN
            ("truncated_pid", "PID\tPROCESS NAME\n777\tworker\n888", "PID 777 is using 1 DRM device(s):\n4"),
            # Leading-zero card id "04" -> UNKNOWN
            ("leading_zero_card", "PID\tPROCESS NAME\n777\tworker", "PID 777 is using 2 DRM device(s):\n4 04"),
            # Duplicate PID declaration overriding 2 with 1 -> UNKNOWN
            ("dup_decl", "PID\tPROCESS NAME\n777\tworker",
             "PID 777 is using 2 DRM device(s):\n4\nPID 777 is using 1 DRM device(s):\n4"),
            # Declared 1 but mapped 2 (strict equality violation) -> UNKNOWN
            ("over_mapped", "PID\tPROCESS NAME\n777\tworker", "PID 777 is using 1 DRM device(s):\n4 5"),
            # Extra PID in --showpidgpus not in --showpids with incomplete mapping -> UNKNOWN
            ("extra_unlisted_pid", "PID\tPROCESS NAME\n777\tworker",
             "PID 777 is using 1 DRM device(s):\n4\nPID 888 is using 2 DRM device(s):\n5"),
        ]
        for label, pids_out, pidgpus_out in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                mock_bin = Path(td) / "bin"
                mock_bin.mkdir()
                (Path(td) / "pids.txt").write_text(pids_out + "\n", encoding="utf-8", newline="\n")
                (Path(td) / "pidgpus.txt").write_text(pidgpus_out + "\n", encoding="utf-8", newline="\n")
                write_exec(mock_bin / "hy-smi", textwrap.dedent(f"""\
                    #!/usr/bin/env bash
                    case "$*" in
                      *"--showmeminfo vram --json"*)
                        printf '%s\\n' '{{"card0":{{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"100"}}}}'
                        ;;
                      *"--showpids"*)
                        cat "{(Path(td) / 'pids.txt').as_posix()}"
                        ;;
                      *"--showpidgpus"*)
                        cat "{(Path(td) / 'pidgpus.txt').as_posix()}"
                        ;;
                    esac
                """))
                res = subprocess.run(
                    [bash, str(CHECK_CARDS), "--cards", "0", "--hyhal-env", ""],
                    env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
                )
                self.assertEqual(res.returncode, 2, f"{label}: expected UNKNOWN (rc=2), got rc={res.returncode}\n{res.stdout}")
                self.assertIn("CARD 0 UNKNOWN", res.stdout)

    def test_check_cards_memory_json_and_memuse_adversarial_cases(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        # 1. Cross-object field leak, card1:null, card04:null, conflicting alias, duplicate card0 object, truncated JSON -> never FREE
        bad_jsons = [
            ("cross_object", '{"card0":{"VRAM Total Memory (MiB)":1000},"VRAM Total Used Memory (MiB)":0}', "0"),
            ("card_null", '{"card0":{"VRAM Total Memory (MiB)":1000,"VRAM Total Used Memory (MiB)":0},"card1":null}', "all"),
            ("card04_null", '{"card0":{"VRAM Total Memory (MiB)":1000,"VRAM Total Used Memory (MiB)":0},"card04":null}', "all"),
            ("alias_conflict", '{"card0":{"VRAM Total Memory (MiB)":1000,"VRAM Total Used Memory (MiB)":0},"GPU[0]":{"VRAM Total Memory (MiB)":1000,"VRAM Total Used Memory (MiB)":999}}', "0"),
            ("dup_card0_split", '{"card0":{"VRAM Total Memory (MiB)":1000},"card0":{"VRAM Total Used Memory (MiB)":0}}', "0"),
            ("truncated_json", '{"card0":{"VRAM Total Memory (MiB)":1000,"VRAM Total Used Memory (MiB)":0},"card1":', "all"),
            ("comma_num", '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"50,000"}}', "0"),
        ]
        # Verify BOTH default Python JSON path AND AWK fallback path (stubbing python3/python to fail version probe)
        for parser_mode in ("python", "awk_fallback"):
            for label, payload, cards_arg in bad_jsons:
                with self.subTest(mode=parser_mode, case=label), tempfile.TemporaryDirectory() as td:
                    mock_bin = Path(td) / "bin"
                    mock_bin.mkdir()
                    if parser_mode == "awk_fallback":
                        write_exec(mock_bin / "python3", "#!/usr/bin/env bash\nexit 127\n")
                        write_exec(mock_bin / "python", "#!/usr/bin/env bash\nexit 127\n")
                    (Path(td) / "mem.json").write_text(payload, encoding="utf-8", newline="\n")
                    write_exec(mock_bin / "hy-smi", textwrap.dedent(f"""\
                        #!/usr/bin/env bash
                        case "$*" in
                          *"--showmeminfo vram --json"*)
                            cat "{(Path(td) / 'mem.json').as_posix()}"
                            ;;
                          *"--showpids"*)
                            echo "No KFD PIDs currently running"
                            ;;
                        esac
                    """))
                    res = subprocess.run(
                        [bash, str(CHECK_CARDS), "--cards", cards_arg, "--hyhal-env", ""],
                        env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(res.returncode, 2, f"{parser_mode}/{label}: expected rc=2\n{res.stdout}")

        # 2. --showmemuse returning absolute "(GiB): 4" must NOT be mistaken for 4% FREE
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "hy-smi", textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmemuse"*)
                    echo "GPU[0] : GPU Memory Allocated (GiB): 4"
                    ;;
                  *"--showpids"*)
                    echo "No KFD PIDs currently running"
                    ;;
                  *)
                    exit 1
                    ;;
                esac
            """))
            res_u = subprocess.run(
                [bash, str(CHECK_CARDS), "--cards", "0", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_u.returncode, 2, res_u.stdout)
            self.assertIn("CARD 0 UNKNOWN", res_u.stdout)

        # 3. 5.004% VRAM > 5% threshold -> BUSY (raw ratio precision)
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_free_hysmi(mock_bin, '{"card0":{"VRAM Total Memory (MiB)":"100000","VRAM Total Used Memory (MiB)":"5004"}}')
            res_p = subprocess.run(
                [bash, str(CHECK_CARDS), "--cards", "0", "--busy-pct", "5", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_p.returncode, 1, res_p.stdout)
            self.assertIn("CARD 0 BUSY", res_p.stdout)

        # 4. Newline inside --cards rejected (no silent truncation)
        res_nl = subprocess.run(
            [bash, str(CHECK_CARDS), "--cards", "0\n1", "--hyhal-env", ""],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res_nl.returncode, 2)

    def test_verify_release_triple_assertion_and_isolated_single_faults(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        # 1. Ports-only, PGID-only, host-pids-only (no PGID/container exit), whitespace-only --no-ports-reason -> rc=2
        for bad_args in (
            ["--cards", "0"],
            ["--cards", "0", "--ports", "30000"],
            ["--cards", "0", "--host-pgids", "12345"],
            ["--cards", "0", "--host-pids", "12345", "--ports", "30000"],
            ["--cards", "0", "--host-pgids", "12345", "--no-ports-reason", "   "],
            ["--cards", "0", "--ports", "080", "--host-pgids", "12345"],
            ["--cards", "0", "--ports", "80\n81", "--host-pgids", "12345"],
            ["--cards", "0", "--container", "c", "--expect-container-id", FULL_ID_1,
             "--expect-started-at", "2026-12-22T20:00:00Z", "--ports", "30000"],
        ):
            r = subprocess.run(
                [bash, str(VERIFY_RELEASE), *bad_args, "--hyhal-env", ""],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(r.returncode, 2, f"expected rc=2 for {bad_args}, got {r.returncode}: {r.stdout}{r.stderr}")

        # 2. Isolated single fault: ONLY ss fails (docker exited OK, card FREE) -> cleanup_pending
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", f"#!/usr/bin/env bash\necho '{FULL_ID_1}|exited|2026-12-22T20:00:00Z'\n")
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\necho 'ss failed' >&2; exit 2\n")
            write_free_hysmi(mock_bin)
            r_ss = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_ss.returncode, 1, r_ss.stdout + r_ss.stderr)
            self.assertIn("STATE=cleanup_pending", r_ss.stdout)

        # 3. Isolated single fault: ONLY container paused (ss OK, card FREE) -> cleanup_pending
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", f"#!/usr/bin/env bash\necho '{FULL_ID_1}|paused|2026-12-22T20:00:00Z'\n")
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nexit 0\n")
            write_free_hysmi(mock_bin)
            r_paused = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_paused.returncode, 1, r_paused.stdout)
            self.assertIn("status=paused", r_paused.stdout)
            self.assertIn("STATE=cleanup_pending", r_paused.stdout)

        # 4. Isolated single fault: docker inspect timeout (rc=124) with misleading "No such container" -> cleanup_pending
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", "#!/usr/bin/env bash\necho 'Error: No such container: exp' >&2; exit 124\n")
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nexit 0\n")
            write_free_hysmi(mock_bin)
            r_to = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_to.returncode, 1, r_to.stdout)
            self.assertIn("timed out", r_to.stdout)
            self.assertIn("STATE=cleanup_pending", r_to.stdout)

        # 5. Isolated single fault: multi-line corrupted host pid file -> cleanup_pending (never glued into one number)
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nexit 0\n")
            write_free_hysmi(mock_bin)
            bad_pf = Path(td) / "bad.pid"
            bad_pf.write_text("123\n456\n", encoding="utf-8", newline="\n")
            r_ml = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--host-pid-file", str(bad_pf), "--ports", "30000", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_ml.returncode, 1, r_ml.stdout)
            self.assertIn("malformed or multi-line", r_ml.stdout)
            self.assertIn("STATE=cleanup_pending", r_ml.stdout)

        # 6. Full valid release with --no-ports-reason for non-HTTP worker + colleague on card 7 -> released
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", f"#!/usr/bin/env bash\necho '{FULL_ID_1}|exited|2026-12-22T20:00:00Z'\n")
            write_exec(mock_bin / "hy-smi", textwrap.dedent("""\
                #!/usr/bin/env bash
                case "$*" in
                  *"--showmeminfo vram --json"*)
                    printf '%s\\n' '{"card0":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"256"},"card7":{"VRAM Total Memory (MiB)":"65536","VRAM Total Used Memory (MiB)":"60000"}}'
                    ;;
                  *"--showpids"*)
                    printf 'PID\\tPROCESS NAME\\n7777\\tcolleague_vllm\\n'
                    ;;
                  *"--showpidgpus"*)
                    printf 'PID 7777 is using 1 DRM device(s):\\n7\\n'
                    ;;
                esac
            """))
            r_ok = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "worker_r1", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--no-ports-reason", "non-HTTP rank>0 worker", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertIn("STATE=released", r_ok.stdout)

            # check-cards-only returns STATE=cards_free (never STATE=released)
            r_co = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--mode", "check-cards-only", "--cards", "0", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_co.returncode, 0, r_co.stdout)
            self.assertIn("STATE=cards_free", r_co.stdout)

    def test_verify_release_r3_adversarial_docker_ss_proc_and_snapshot(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        # 1. Substring "No such container: exp-other" must NOT prove "exp" is absent
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", "#!/usr/bin/env bash\necho 'Error response from daemon: No such container: exp-other' >&2; exit 1\n")
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nexit 0\n")
            write_free_hysmi(mock_bin)
            r = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("STATE=cleanup_pending", r.stdout)

        # 2. ss outputs blank line 1 + LISTEN on line 2 -> FAIL / cleanup_pending
        with tempfile.TemporaryDirectory() as td:
            mock_bin = Path(td) / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", f"#!/usr/bin/env bash\necho '{FULL_ID_1}|exited|2026-12-22T20:00:00Z'\n")
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nprintf '\\nLISTEN 0 128 0.0.0.0:30000 0.0.0.0:*\\n'\n")
            write_free_hysmi(mock_bin)
            r = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=make_mock_env(mock_bin), capture_output=True, text=True, check=False,
            )
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("still listening", r.stdout)

        # 3. Controlled /proc/net/tcp{,6} fixtures: empty proc files -> UNKNOWN; valid header-only -> released; listening -> FAIL
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            mock_bin = td_path / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "docker", f"#!/usr/bin/env bash\necho '{FULL_ID_1}|exited|2026-12-22T20:00:00Z'\n")
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nexit 2\n")
            write_free_hysmi(mock_bin)
            p_tcp = td_path / "tcp"
            p_tcp6 = td_path / "tcp6"
            p_dis6 = td_path / "disable_ipv6"
            p_dis6.write_text("0\n", encoding="utf-8", newline="\n")
            # 3a. Empty proc files -> UNKNOWN / cleanup_pending
            p_tcp.write_text("", encoding="utf-8", newline="\n")
            p_tcp6.write_text("", encoding="utf-8", newline="\n")
            env = make_mock_env(mock_bin)
            env["PROC_NET_TCP"] = p_tcp.as_posix()
            env["PROC_NET_TCP6"] = p_tcp6.as_posix()
            env["PROC_DISABLE_IPV6"] = p_dis6.as_posix()
            r_emp = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_emp.returncode, 1, r_emp.stdout)
            self.assertIn("STATE=cleanup_pending", r_emp.stdout)
            # 3b. Valid kernel header with no matching LISTEN -> released
            hdr = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            p_tcp.write_text(hdr, encoding="utf-8", newline="\n")
            p_tcp6.write_text(hdr, encoding="utf-8", newline="\n")
            r_free = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--container", "exp", "--expect-container-id", FULL_ID_1,
                 "--expect-started-at", "2026-12-22T20:00:00Z", "--expect-container-exited",
                 "--ports", "30000", "--hyhal-env", ""],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_free.returncode, 0, r_free.stdout)
            self.assertIn("STATE=released", r_free.stdout)
            # 3c. Structured snapshot with START_TICKS=unknown rejected
            bad_snap = td_path / "bad.snapshot"
            bad_snap.write_text("PGID=121|START_TICKS=unknown|STARTED_AT=garbage\n", encoding="utf-8", newline="\n")
            r_snap = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0",
                 "--host-pid-file", str(bad_snap), "--ports", "30000", "--hyhal-env", ""],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_snap.returncode, 1, r_snap.stdout)
            self.assertIn("malformed or multi-line", r_snap.stdout)

    def test_verify_release_catches_live_non_setsid_pid_supports_busy_pct_and_locale(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available on this host")
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            mock_bin = td_path / "bin"
            mock_bin.mkdir()
            write_exec(mock_bin / "ss", "#!/usr/bin/env bash\nexit 0\n")
            write_free_hysmi(mock_bin)
            # Launch a live non-setsid child inside the same bash session and verify verify_release.sh FAILS
            pid_file = td_path / "child.pid"
            script = textwrap.dedent(f"""\
                export PATH="{mock_bin.as_posix()}:$PATH"
                sleep 30 &
                cpid=$!
                trap 'kill -9 "$cpid" 2>/dev/null || true' EXIT
                printf '%s\\n' "$cpid" > "{pid_file.as_posix()}"
                bash "{VERIFY_RELEASE.as_posix()}" --cards 0 --host-pid-file "{pid_file.as_posix()}" \\
                  --ports 30000 --busy-pct 5 --hyhal-env ""
                rc=$?
                kill -9 "$cpid" 2>/dev/null || true
                wait "$cpid" 2>/dev/null || true
                exit "$rc"
            """)
            if os.name == "nt":
                def to_p(x):
                    return "/" + x[0].lower() + x[2:] if len(x) >= 2 and x[1] == ":" else x
                script = (
                    script.replace(mock_bin.as_posix(), to_p(mock_bin.as_posix()))
                    .replace(pid_file.as_posix(), to_p(pid_file.as_posix()))
                    .replace(VERIFY_RELEASE.as_posix(), to_p(VERIFY_RELEASE.as_posix()))
                )
            r_live = subprocess.run([bash, "-c", script], capture_output=True, text=True, check=False)
            self.assertEqual(r_live.returncode, 1, f"live non-setsid PID must FAIL release:\n{r_live.stdout}{r_live.stderr}")
            self.assertIn("STATE=cleanup_pending", r_live.stdout)
            self.assertNotIn("STATE=released", r_live.stdout)

            # Non-English LC_ALL in caller env must still work because script forces LC_ALL=C internally
            env_zh = make_mock_env(mock_bin)
            env_zh["LC_ALL"] = "zh_CN.UTF-8"
            dead_pf = td_path / "dead.pid"
            dead_pf.write_text("999991\n", encoding="utf-8", newline="\n")
            r_zh = subprocess.run(
                [bash, str(VERIFY_RELEASE), "--cards", "0", "--host-pid-file", str(dead_pf),
                 "--ports", "30000", "--busy-pct", "5", "--hyhal-env", ""],
                env=env_zh, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_zh.returncode, 0, r_zh.stdout + r_zh.stderr)
            self.assertIn("STATE=released", r_zh.stdout)

            # Feynman F2-P0-01: under set -f, reused leader PID + live orphan worker in same pgrp MUST FAIL (never STATE=released)
            fake_proc = td_path / "fake_proc"
            (fake_proc / "12345").mkdir(parents=True)
            (fake_proc / "12399").mkdir(parents=True)
            # Leader PID 12345 reused with starttime=999999 != snap 50000
            (fake_proc / "12345" / "stat").write_text(
                "12345 (other_app) S 1 12345 12345 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 999999 0\n",
                encoding="utf-8", newline="\n",
            )
            # Live orphan worker 12399 still in pgrp=12345 with starttime=50050 >= snap 50000
            (fake_proc / "12399" / "stat").write_text(
                "12399 (gpu_orphan) S 1 12345 12345 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 50050 0\n",
                encoding="utf-8", newline="\n",
            )
            snap_f = td_path / "orphan.snap"
            snap_f.write_text("PGID=12345|START_TICKS=50000|STARTED_AT=2026-12-22T20:00:00Z\n", encoding="utf-8", newline="\n")
            def _p(p: Path) -> str:
                s = p.as_posix()
                return "/" + s[0].lower() + s[2:] if (os.name == "nt" and len(s) >= 2 and s[1] == ":") else s
            orphan_driver = textwrap.dedent(f"""\
                export PATH="{_p(mock_bin)}:$PATH"
                export PROC_ROOT="{_p(fake_proc)}"
                kill() {{
                  if [[ $1 == "-0" && ( $3 == "-12345" || $3 == "12345" ) ]]; then return 0; fi
                  builtin kill "$@"
                }}
                export -f kill
                bash "{_p(VERIFY_RELEASE)}" --cards 0 --host-pid-file "{_p(snap_f)}" --ports 30000 --busy-pct 5 --hyhal-env ""
            """)
            r_orph = subprocess.run([bash, "-c", orphan_driver], capture_output=True, text=True, check=False)
            self.assertEqual(r_orph.returncode, 1, f"live orphan under reused leader MUST FAIL:\n{r_orph.stdout}{r_orph.stderr}")
            self.assertIn("STATE=cleanup_pending", r_orph.stdout)
            self.assertNotIn("STATE=released", r_orph.stdout)


if __name__ == "__main__":
    unittest.main()
