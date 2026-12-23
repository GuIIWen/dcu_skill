#!/usr/bin/env bash
# Read-only container ownership and targeted DCU card release verifier.
# Never modifies containers/processes and NEVER relies on global kfd=0.
#
# Modes:
#   --mode check-ownership   Verify full 64-char container Id + StartedAt before stop/rm.
#   --mode check-cards-only  Verify ONLY assigned cards are FREE (emits STATE=cards_free, never STATE=released).
#   --mode verify-release    (default) Enforce triple assertion: (1) process/container exit,
#                            (2) port release (or explicit --no-ports-reason), (3) exact assigned card set FREE.
#
# Exit codes:
#   0 = ownership_ok / not_present / cards_free / released
#   1 = cleanup_pending (release incomplete or card/port/pid verification failed/unknown)
#   2 = invalid usage or unverifiable ownership check (e.g. docker unavailable)
#   3 = ownership_mismatch (container Id or StartedAt does not match registered owner; DO NOT stop/rm)
set -uo pipefail
set -f
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="verify-release"
CARDS_ARG=""
CONTAINER=""
EXPECT_ID=""
EXPECT_STARTED_AT=""
EXPECT_CONTAINER_EXITED=0
HOST_PIDS_ARG=""
HOST_PGIDS_ARG=""
HOST_PID_FILES=()
CONTAINER_PGIDS_ARG=""
CONTAINER_PID_FILES=()
PID_MATCH_MODE="pgid"
PORTS_ARG=""
NO_PORTS_REASON=""
MAX_MEM_PCT="5"
HYHAL_ENV="${HYHAL_ENV:-/opt/hyhal/env.sh}"

SEEN_MODE=0; SEEN_CARDS=0; SEEN_CONTAINER=0; SEEN_ID=0; SEEN_STARTED=0
SEEN_MAX_MEM=0; SEEN_HYHAL=0; SEEN_PID_MODE=0; SEEN_HOST_PIDS=0
SEEN_HOST_PGIDS=0; SEEN_CTR_PGIDS=0; SEEN_PORTS=0; SEEN_NO_PORTS=0

usage() {
  cat <<'EOF'
Usage:
  bash verify_release.sh --mode check-ownership --container <name> --expect-container-id <64-hex-id> --expect-started-at <ts>
  bash verify_release.sh --mode check-cards-only --cards <list> [--busy-pct <0-100>] [--hyhal-env <path>]
  bash verify_release.sh --mode verify-release --cards <list>
                         (--ports <p1,p2> | --no-ports-reason <reason>)
                         [--container <name> --expect-container-id <64-hex-id> --expect-started-at <ts>]
                         [--expect-container-exited] [--host-pgids <g1,g2>] [--host-pids <p1,p2>]
                         [--host-pid-file <path>] [--container-pgids <g1,g2>] [--container-pid-file <path>]
                         [--pid-match-mode pgid|pid] [--busy-pct <0-100>] [--hyhal-env <path>]
  Note: --max-mem-pct is accepted as a compatibility alias for --busy-pct.
EOF
}

reject_ctrl() {
  local val=$1 label=$2
  if [[ $val == *$'\n'* || $val == *$'\r'* || $val == *$'\t'* ]]; then
    echo "error: $label must be single-line without CR/LF/Tab" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      [[ $# -ge 2 ]] || { echo "error: --mode requires a value" >&2; exit 2; }
      (( SEEN_MODE == 0 )) || { echo "error: duplicate --mode option" >&2; exit 2; }
      SEEN_MODE=1; MODE="$2"; shift 2 ;;
    --cards)
      [[ $# -ge 2 ]] || { echo "error: --cards requires a value" >&2; exit 2; }
      (( SEEN_CARDS == 0 )) || { echo "error: duplicate --cards option" >&2; exit 2; }
      SEEN_CARDS=1; CARDS_ARG="$2"; shift 2 ;;
    --container)
      [[ $# -ge 2 ]] || { echo "error: --container requires a value" >&2; exit 2; }
      (( SEEN_CONTAINER == 0 )) || { echo "error: duplicate --container option" >&2; exit 2; }
      SEEN_CONTAINER=1; CONTAINER="$2"; shift 2 ;;
    --expect-container-id)
      [[ $# -ge 2 ]] || { echo "error: --expect-container-id requires a value" >&2; exit 2; }
      (( SEEN_ID == 0 )) || { echo "error: duplicate --expect-container-id option" >&2; exit 2; }
      SEEN_ID=1; EXPECT_ID="$2"; shift 2 ;;
    --expect-started-at)
      [[ $# -ge 2 ]] || { echo "error: --expect-started-at requires a value" >&2; exit 2; }
      (( SEEN_STARTED == 0 )) || { echo "error: duplicate --expect-started-at option" >&2; exit 2; }
      SEEN_STARTED=1; EXPECT_STARTED_AT="$2"; shift 2 ;;
    --expect-container-exited)
      EXPECT_CONTAINER_EXITED=1; shift ;;
    --host-pids)
      [[ $# -ge 2 ]] || { echo "error: --host-pids requires a value" >&2; exit 2; }
      (( SEEN_HOST_PIDS == 0 )) || { echo "error: duplicate --host-pids option" >&2; exit 2; }
      SEEN_HOST_PIDS=1; HOST_PIDS_ARG="$2"; shift 2 ;;
    --host-pgids)
      [[ $# -ge 2 ]] || { echo "error: --host-pgids requires a value" >&2; exit 2; }
      (( SEEN_HOST_PGIDS == 0 )) || { echo "error: duplicate --host-pgids option" >&2; exit 2; }
      SEEN_HOST_PGIDS=1; HOST_PGIDS_ARG="$2"; shift 2 ;;
    --host-pid-file)
      [[ $# -ge 2 ]] || { echo "error: --host-pid-file requires a value" >&2; exit 2; }
      HOST_PID_FILES+=("$2"); shift 2 ;;
    --container-pgids)
      [[ $# -ge 2 ]] || { echo "error: --container-pgids requires a value" >&2; exit 2; }
      (( SEEN_CTR_PGIDS == 0 )) || { echo "error: duplicate --container-pgids option" >&2; exit 2; }
      SEEN_CTR_PGIDS=1; CONTAINER_PGIDS_ARG="$2"; shift 2 ;;
    --container-pid-file)
      [[ $# -ge 2 ]] || { echo "error: --container-pid-file requires a value" >&2; exit 2; }
      CONTAINER_PID_FILES+=("$2"); shift 2 ;;
    --pid-match-mode)
      [[ $# -ge 2 ]] || { echo "error: --pid-match-mode requires a value" >&2; exit 2; }
      (( SEEN_PID_MODE == 0 )) || { echo "error: duplicate --pid-match-mode option" >&2; exit 2; }
      SEEN_PID_MODE=1; PID_MATCH_MODE="$2"; shift 2 ;;
    --ports)
      [[ $# -ge 2 ]] || { echo "error: --ports requires a value" >&2; exit 2; }
      (( SEEN_PORTS == 0 )) || { echo "error: duplicate --ports option" >&2; exit 2; }
      SEEN_PORTS=1; PORTS_ARG="$2"; shift 2 ;;
    --no-ports-reason)
      [[ $# -ge 2 ]] || { echo "error: --no-ports-reason requires a value" >&2; exit 2; }
      (( SEEN_NO_PORTS == 0 )) || { echo "error: duplicate --no-ports-reason option" >&2; exit 2; }
      SEEN_NO_PORTS=1; NO_PORTS_REASON="$2"; shift 2 ;;
    --busy-pct|--max-mem-pct)
      [[ $# -ge 2 ]] || { echo "error: $1 requires a value" >&2; exit 2; }
      (( SEEN_MAX_MEM == 0 )) || { echo "error: duplicate --busy-pct/--max-mem-pct option" >&2; exit 2; }
      SEEN_MAX_MEM=1; MAX_MEM_PCT="$2"; shift 2 ;;
    --hyhal-env)
      [[ $# -ge 2 ]] || { echo "error: --hyhal-env requires a value" >&2; exit 2; }
      (( SEEN_HYHAL == 0 )) || { echo "error: duplicate --hyhal-env option" >&2; exit 2; }
      SEEN_HYHAL=1; HYHAL_ENV="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "error: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "$MODE" in
  check-ownership|check-cards-only|verify-release) ;;
  *) echo "error: --mode must be check-ownership, check-cards-only, or verify-release, got: $MODE" >&2; exit 2 ;;
esac

case "$PID_MATCH_MODE" in
  pgid|pid) ;;
  *) echo "error: --pid-match-mode must be pgid or pid, got: $PID_MATCH_MODE" >&2; exit 2 ;;
esac

reject_ctrl "$CARDS_ARG" "--cards"
reject_ctrl "$CONTAINER" "--container"
reject_ctrl "$EXPECT_ID" "--expect-container-id"
reject_ctrl "$EXPECT_STARTED_AT" "--expect-started-at"
reject_ctrl "$PORTS_ARG" "--ports"
reject_ctrl "$HOST_PIDS_ARG" "--host-pids"
reject_ctrl "$HOST_PGIDS_ARG" "--host-pgids"
reject_ctrl "$CONTAINER_PGIDS_ARG" "--container-pgids"
reject_ctrl "$MAX_MEM_PCT" "--max-mem-pct"
reject_ctrl "$NO_PORTS_REASON" "--no-ports-reason"

if [[ -n $EXPECT_ID ]]; then
  EXPECT_ID=$(printf '%s' "$EXPECT_ID" | tr 'A-F' 'a-f')
  if [[ ! $EXPECT_ID =~ ^[0-9a-f]{64}$ ]]; then
    echo "error: --expect-container-id must be a full 64-char hex container ID, got: $EXPECT_ID" >&2
    exit 2
  fi
fi

parse_decimal_list() {
  local raw=$1 kind=$2 min_v=$3 max_v=$4 maxlen=$5
  local -a tmp=()
  local tok dup ex
  PARSED_LIST=()
  reject_ctrl "$raw" "$kind"
  IFS=', ' read -r -a tmp <<< "$raw"
  for tok in "${tmp[@]}"; do
    [[ -z $tok ]] && continue
    if [[ ! $tok =~ ^([0-9]|[1-9][0-9]*)$ ]] || (( ${#tok} > maxlen )); then
      echo "error: invalid $kind (strict decimal without leading zeros): $tok" >&2
      exit 2
    fi
    if (( 10#$tok < min_v || 10#$tok > max_v )); then
      echo "error: $kind out of range [$min_v, $max_v]: $tok" >&2
      exit 2
    fi
    dup=0
    for ex in "${PARSED_LIST[@]}"; do
      [[ $ex == "$tok" ]] && dup=1
    done
    (( dup == 0 )) && PARSED_LIST+=("$tok")
  done
  if (( ${#PARSED_LIST[@]} == 0 )); then
    echo "error: $kind list is empty" >&2
    exit 2
  fi
}

CARDS_ARR=()
PORTS_ARR=()
HOST_PIDS_ARR=()
HOST_PGIDS_ARR=()
CTR_PGIDS_ARR=()

if [[ $MODE == "check-ownership" ]]; then
  if [[ -z $CONTAINER || -z $EXPECT_ID || -z $EXPECT_STARTED_AT ]]; then
    echo "error: --mode check-ownership requires --container, full 64-char --expect-container-id, and --expect-started-at" >&2
    exit 2
  fi
else
  if [[ -z $CARDS_ARG ]]; then
    echo "error: --mode $MODE requires --cards <assigned card list>" >&2
    exit 2
  fi
  if [[ $CARDS_ARG == "all" ]]; then
    echo "error: --cards must list this task's assigned cards, not 'all'" >&2
    exit 2
  fi
  parse_decimal_list "$CARDS_ARG" "card index" 0 999999 6
  CARDS_ARR=("${PARSED_LIST[@]}")

  if [[ $MODE == "verify-release" ]]; then
    if [[ (-n $EXPECT_ID || -n $EXPECT_STARTED_AT || $EXPECT_CONTAINER_EXITED == 1 || -n $CONTAINER_PGIDS_ARG || ${#CONTAINER_PID_FILES[@]} -gt 0) && -z $CONTAINER ]]; then
      echo "error: container options require --container" >&2
      exit 2
    fi
    if [[ -n $CONTAINER && (-z $EXPECT_ID || -z $EXPECT_STARTED_AT) ]]; then
      echo "error: when --container is specified in verify-release, both full 64-char --expect-container-id and --expect-started-at are required" >&2
      exit 2
    fi
    # Enforce triple assertion: (1) process-group or container exit evidence (--host-pids alone is supplemental),
    # (2) port release or non-blank --no-ports-reason, (3) assigned cards.
    has_proc_evidence=0
    [[ $EXPECT_CONTAINER_EXITED == 1 ]] && has_proc_evidence=1
    [[ -n $HOST_PGIDS_ARG ]] && has_proc_evidence=1
    [[ ${#HOST_PID_FILES[@]} -gt 0 && $PID_MATCH_MODE == "pgid" ]] && has_proc_evidence=1
    [[ -n $CONTAINER_PGIDS_ARG ]] && has_proc_evidence=1
    [[ ${#CONTAINER_PID_FILES[@]} -gt 0 && $PID_MATCH_MODE == "pgid" ]] && has_proc_evidence=1
    if (( has_proc_evidence == 0 )); then
      echo "error: --mode verify-release requires process-group or container exit evidence (--expect-container-exited, --host-pgids, --container-pgids, or pid-files with --pid-match-mode pgid; --host-pids alone is supplemental)" >&2
      exit 2
    fi
    trimmed_no_ports=$(printf '%s' "$NO_PORTS_REASON" | awk '{ gsub(/^[ \t]+|[ \t]+$/, ""); print }')
    if (( SEEN_NO_PORTS == 1 )) && [[ -z $trimmed_no_ports ]]; then
      echo "error: --no-ports-reason must be non-empty after trimming whitespace" >&2
      exit 2
    fi
    NO_PORTS_REASON="$trimmed_no_ports"
    if [[ -n $PORTS_ARG && -n $NO_PORTS_REASON ]]; then
      echo "error: specify either --ports or --no-ports-reason, not both" >&2
      exit 2
    fi
    if [[ -z $PORTS_ARG && -z $NO_PORTS_REASON ]]; then
      echo "error: --mode verify-release requires --ports <list> (or explicit --no-ports-reason <why> for non-HTTP workers)" >&2
      exit 2
    fi
    if [[ -n $CONTAINER && $EXPECT_CONTAINER_EXITED == 0 && -z $CONTAINER_PGIDS_ARG && ${#CONTAINER_PID_FILES[@]} -eq 0 ]]; then
      echo "error: when --container is passed without --expect-container-exited, also pass --container-pgids or --container-pid-file" >&2
      exit 2
    fi
  fi
fi

[[ -n $PORTS_ARG ]] && { parse_decimal_list "$PORTS_ARG" "port" 1 65535 5; PORTS_ARR=("${PARSED_LIST[@]}"); }
[[ -n $HOST_PIDS_ARG ]] && { parse_decimal_list "$HOST_PIDS_ARG" "host pid" 2 4194304 7; HOST_PIDS_ARR=("${PARSED_LIST[@]}"); }
[[ -n $HOST_PGIDS_ARG ]] && { parse_decimal_list "$HOST_PGIDS_ARG" "host pgid" 2 4194304 7; HOST_PGIDS_ARR=("${PARSED_LIST[@]}"); }
[[ -n $CONTAINER_PGIDS_ARG ]] && { parse_decimal_list "$CONTAINER_PGIDS_ARG" "container pgid" 2 4194304 7; CTR_PGIDS_ARR=("${PARSED_LIST[@]}"); }

OK_N=0
FAIL_N=0
UNK_N=0
OWNERSHIP_MISMATCH=0
CONTAINER_KNOWN=0
CONTAINER_PRESENT=0
CONTAINER_STATUS=""
VERIFIED_CTR_ID=""

emit() {
  local lvl=$1 item=$2
  shift 2
  case "$lvl" in
    OK) OK_N=$((OK_N+1)) ;;
    FAIL) FAIL_N=$((FAIL_N+1)) ;;
    UNKNOWN) UNK_N=$((UNK_N+1)) ;;
  esac
  printf 'CHECK %s %s %s\n' "$lvl" "$item" "$*"
}

have() { command -v "$1" >/dev/null 2>&1; }
to() {
  local t=$1
  shift
  if have timeout; then timeout "$t" "$@"; else "$@"; fi
}

is_exact_container_absent() {
  # Exact whole-line Docker "no such container/object" check; requires rc=1 and rejects
  # substring matches (e.g. "exp-other" when querying "exp") or mixed diagnostic output.
  local rc=$1 out=$2 target=$3 low_tgt
  [[ $rc == 1 ]] || return 1
  low_tgt=$(printf '%s' "$target" | tr 'A-Z' 'a-z')
  printf '%s\n' "$out" | awk -v tgt="$low_tgt" '
    {
      line = $0; gsub(/\r/, "", line)
      gsub(/^[ \t]+|[ \t]+$/, "", line)
      if (line == "" || line == "[]") next
      n++
      low = tolower(line)
      ok = (low == "no such container: " tgt ||
            low == "no such container: /" tgt ||
            low == "no such object: " tgt ||
            low == "error: no such container: " tgt ||
            low == "error: no such container: /" tgt ||
            low == "error: no such object: " tgt ||
            low == "error response from daemon: no such container: " tgt ||
            low == "error response from daemon: no such container: /" tgt)
      if (!ok) bad = 1
    }
    END { exit !(n == 1 && !bad) }
  '
}

inspect_container() {
  if ! have docker; then
    emit UNKNOWN "container:$CONTAINER" "docker command not found"
    return 2
  fi
  local out rc actual_id actual_status actual_started id_out id_rc
  out=$(to 20 docker container inspect -f '{{.Id}}|{{.State.Status}}|{{.State.StartedAt}}' "$CONTAINER" 2>&1 </dev/null)
  rc=$?
  if [[ $rc == 124 ]]; then
    emit UNKNOWN "container:$CONTAINER" "docker inspect timed out (rc=124)"
    return 2
  fi
  if [[ $rc != 0 ]]; then
    if is_exact_container_absent "$rc" "$out" "$CONTAINER"; then
      # Also verify by full 64-char container ID so a renamed container is never treated as absent.
      id_out=$(to 20 docker container inspect -f '{{.Id}}|{{.State.Status}}|{{.Name}}' "$EXPECT_ID" 2>&1 </dev/null)
      id_rc=$?
      if [[ $id_rc == 0 ]]; then
        emit FAIL "container:$CONTAINER" "name absent but registered container_id still exists (renamed?): ${id_out:0:160}"
        return 1
      elif [[ $id_rc == 124 ]] || ! is_exact_container_absent "$id_rc" "$id_out" "$EXPECT_ID"; then
        emit UNKNOWN "container:$CONTAINER" "cannot confirm registered id absent (rc=$id_rc): ${id_out:0:160}"
        return 2
      fi
      CONTAINER_KNOWN=1
      CONTAINER_PRESENT=0
      emit OK "container:$CONTAINER" "not present by name or registered id (confirmed absent by docker)"
      return 0
    fi
    emit UNKNOWN "container:$CONTAINER" "docker inspect failed (rc=$rc): ${out:0:200}"
    return 2
  fi
  CONTAINER_KNOWN=1
  CONTAINER_PRESENT=1
  IFS='|' read -r actual_id actual_status actual_started <<< "$out"
  actual_id=$(printf '%s' "$actual_id" | tr 'A-F' 'a-f')
  if [[ ! $actual_id =~ ^[0-9a-f]{64}$ || -z $actual_status || -z $actual_started ]]; then
    emit UNKNOWN "container:$CONTAINER" "unexpected docker inspect output: ${out:0:200}"
    return 2
  fi
  CONTAINER_STATUS="$actual_status"

  if [[ $actual_id != "$EXPECT_ID" ]]; then
    OWNERSHIP_MISMATCH=1
    emit FAIL "ownership:$CONTAINER" "container_id mismatch: actual=$actual_id expect=$EXPECT_ID"
    return 3
  fi
  if [[ $actual_started != "$EXPECT_STARTED_AT" ]]; then
    OWNERSHIP_MISMATCH=1
    emit FAIL "ownership:$CONTAINER" "StartedAt mismatch: actual=$actual_started expect=$EXPECT_STARTED_AT"
    return 3
  fi
  VERIFIED_CTR_ID="$actual_id"
  emit OK "ownership:$CONTAINER" "matched id=${actual_id:0:12} status=$actual_status started_at=$actual_started"
  return 0
}

read_strict_single_pid() {
  local pf=$1
  awk '
    { sub(/\r$/, ""); if ($0 ~ /^[ \t]*$/) next; n++; line=$0 }
    END {
      if (n != 1) { print "MULTI_OR_EMPTY"; exit 1 }
      if (line ~ /^PGID=[1-9][0-9]*\|START_TICKS=[0-9]+\|STARTED_AT=[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9][^|[:space:]]*$/) {
        p = line; sub(/^PGID=/, "", p); sub(/\|.*$/, "", p)
        t = line; sub(/^.*\|START_TICKS=/, "", t); sub(/\|.*$/, "", t)
        print p "|" t; exit 0
      }
      if (line ~ /^[1-9][0-9]*$/) { print line "|"; exit 0 }
      print "INVALID:" line; exit 1
    }
  ' "$pf" 2>/dev/null
}

read_proc_starttime() {
  local pid=$1 sf="${PROC_ROOT:-/proc}/$1/stat"
  [[ -r $sf ]] || return 1
  awk '{ sub(/^.*\) /, ""); if (NF >= 20 && $20 ~ /^[0-9]+$/) { print $20; exit 0 } exit 1 }' "$sf" 2>/dev/null
}

check_signal_exited() {
  local target=$1 label=$2 snap_ticks="${3:-}" err rc low_err cur_ticks
  err=$(kill -0 -- "$target" 2>&1)
  rc=$?
  if [[ $rc == 0 ]]; then
    if [[ -n $snap_ticks && $target != -* ]]; then
      if cur_ticks=$(read_proc_starttime "$target") && [[ $cur_ticks != "$snap_ticks" ]]; then
        emit OK "pid:$label" "target $target reused by newer process (snap=$snap_ticks cur=$cur_ticks); relying on port+card checks"
        return
      fi
    fi
    emit FAIL "pid:$label" "target $target is still alive"
    return
  fi
  low_err=$(printf '%s' "$err" | tr 'A-Z' 'a-z')
  if [[ $low_err == *"no such process"* ]]; then
    emit OK "pid:$label" "target $target exited (ESRCH)"
  else
    emit UNKNOWN "pid:$label" "cannot confirm exit for $target (rc=$rc): ${err:0:160}"
  fi
}

check_host_pid_val() {
  local pid=$1 label=$2 mode=$3 snap_ticks="${4:-}"
  local pg_err pg_rc p_err p_rc pg_low p_low cur_ticks
  if [[ ! $pid =~ ^[1-9][0-9]{0,6}$ ]] || (( 10#$pid <= 1 )); then
    emit UNKNOWN "pid:$label" "invalid pid value: $pid"
    return
  fi
  if [[ $mode == "pgid" ]]; then
    pg_err=$(kill -0 -- "-$pid" 2>&1); pg_rc=$?
    p_err=$(kill -0 -- "$pid" 2>&1); p_rc=$?
    if (( pg_rc == 0 || p_rc == 0 )); then
      if [[ -n $snap_ticks && $p_rc == 0 ]]; then
        if cur_ticks=$(read_proc_starttime "$pid") && [[ $cur_ticks != "$snap_ticks" ]]; then
          if (( pg_rc != 0 )); then
            emit OK "pid:$label" "pid $pid reused by newer process (snap=$snap_ticks cur=$cur_ticks); relying on port+card checks"
            return
          fi
          # Check if any OTHER process in pgrp $pid has starttime >= snap_ticks (immune to set -f)
          local has_orphan=0 sf st_pgrp st_ticks other_pid proc_root="${PROC_ROOT:-/proc}"
          if [[ -r "$proc_root/$pid/stat" ]]; then
            while IFS= read -r sf; do
              [[ -r $sf ]] || continue
              other_pid=${sf#"$proc_root"/}; other_pid=${other_pid%/stat}
              [[ $other_pid =~ ^[0-9]+$ ]] || continue
              [[ $other_pid == "$pid" ]] && continue
              read -r st_pgrp st_ticks < <(awk '{ sub(/^.*\) /, ""); if (NF >= 20) print $3, $20 }' "$sf" 2>/dev/null || true)
              if [[ $st_pgrp == "$pid" && $st_ticks =~ ^[0-9]+$ ]] && (( 10#$st_ticks >= 10#$snap_ticks )); then
                has_orphan=1; break
              fi
            done < <(find "$proc_root" -maxdepth 2 -name stat 2>/dev/null)
            if (( has_orphan == 0 )); then
              emit OK "pid:$label" "pgid/pid $pid reused by newer process (snap=$snap_ticks cur=$cur_ticks); relying on port+card checks"
              return
            fi
          fi
        fi
      fi
      if (( pg_rc == 0 )); then
        emit FAIL "pid:$label" "process group -$pid is still alive"
      else
        emit FAIL "pid:$label" "process $pid is still alive (not process-group leader; launch with setsid)"
      fi
      return
    fi
    pg_low=$(printf '%s' "$pg_err" | tr 'A-Z' 'a-z')
    p_low=$(printf '%s' "$p_err" | tr 'A-Z' 'a-z')
    if [[ $pg_low == *"no such process"* && $p_low == *"no such process"* ]]; then
      emit OK "pid:$label" "target -$pid and $pid exited (ESRCH)"
    else
      emit UNKNOWN "pid:$label" "cannot confirm exit for -$pid/$pid (rc=$pg_rc/$p_rc): ${pg_err:0:80} | ${p_err:0:80}"
    fi
  else
    check_signal_exited "$pid" "$label" "$snap_ticks"
  fi
}

check_container_pgid_in_ctr() {
  local pgid=$1 label=$2 mode=$3 out rc
  if [[ $CONTAINER_KNOWN == 0 ]]; then
    emit UNKNOWN "container_pid:$label" "container state unverifiable"
    return
  fi
  if [[ $CONTAINER_PRESENT == 0 ]]; then
    emit OK "container_pid:$label" "container absent"
    return
  fi
  case "$CONTAINER_STATUS" in
    exited|dead)
      emit OK "container_pid:$label" "container status=$CONTAINER_STATUS"
      return ;;
    running) ;;
    *)
      emit FAIL "container_pid:$label" "container status=$CONTAINER_STATUS (cannot confirm process exit)"
      return ;;
  esac
  out=$(to 20 docker exec "$VERIFIED_CTR_ID" bash -c '
    export LC_ALL=C
    p=$1; mode=$2
    if [[ ! $p =~ ^[1-9][0-9]{0,6}$ ]] || (( 10#$p <= 1 )); then echo "invalid:$p"; exit 2; fi
    if [[ $mode == "pgid" ]]; then
      e1=$(kill -0 -- "-$p" 2>&1); r1=$?
      e2=$(kill -0 -- "$p" 2>&1); r2=$?
      if (( r1 == 0 )); then echo "alive:-$p"; exit 1; fi
      if (( r2 == 0 )); then echo "alive:$p(non-pgid-leader)"; exit 1; fi
      l1=$(printf "%s" "$e1" | tr "A-Z" "a-z"); l2=$(printf "%s" "$e2" | tr "A-Z" "a-z")
      if [[ $l1 == *"no such process"* && $l2 == *"no such process"* ]]; then echo "exited:-$p"; exit 0; fi
      echo "unverifiable:-$p/$p:$e1|$e2"; exit 2
    else
      err=$(kill -0 -- "$p" 2>&1); rc=$?
      if (( rc == 0 )); then echo "alive:$p"; exit 1; fi
      low=$(printf "%s" "$err" | tr "A-Z" "a-z")
      if [[ $low == *"no such process"* ]]; then echo "exited:$p"; exit 0; fi
      echo "unverifiable:$p:$err"; exit 2
    fi
  ' _ "$pgid" "$mode" 2>&1 </dev/null)
  rc=$?
  case "$rc" in
    0) emit OK "container_pid:$label" "$out" ;;
    1) emit FAIL "container_pid:$label" "process still running ($out)" ;;
    *) emit UNKNOWN "container_pid:$label" "check failed (rc=$rc): ${out:0:200}" ;;
  esac
}

check_container_pid_file() {
  local pf=$1 out rc
  if [[ $CONTAINER_KNOWN == 0 ]]; then
    emit UNKNOWN "container_pid:$pf" "container state unverifiable"
    return
  fi
  if [[ $CONTAINER_PRESENT == 0 ]]; then
    emit OK "container_pid:$pf" "container absent"
    return
  fi
  case "$CONTAINER_STATUS" in
    exited|dead)
      emit OK "container_pid:$pf" "container status=$CONTAINER_STATUS"
      return ;;
    running) ;;
    *)
      emit FAIL "container_pid:$pf" "container status=$CONTAINER_STATUS (cannot confirm process exit)"
      return ;;
  esac
  out=$(to 20 docker exec "$VERIFIED_CTR_ID" bash -c '
    export LC_ALL=C
    pf=$1; mode=$2
    if [[ ! -f $pf ]]; then echo "missing_pid_file:$pf"; exit 2; fi
    parsed=$(awk "{ sub(/\r$/, \"\"); if (\$0 ~ /^[ \t]*$/) next; n++; line=\$0 } END { if (n!=1) exit 1; if (line ~ /^PGID=[1-9][0-9]*\|START_TICKS=[0-9]+\|STARTED_AT=[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9][^|[:space:]]*$/) { p=line; sub(/^PGID=/, \"\", p); sub(/\|.*$/, \"\", p); t=line; sub(/^.*\|START_TICKS=/, \"\", t); sub(/\|.*$/, \"\", t); print p \"|\" t; exit 0 } if (line ~ /^[1-9][0-9]*$/) { print line \"|\"; exit 0 } exit 1 }" "$pf" 2>/dev/null) || { echo "invalid_pid_file:$pf"; exit 2; }
    p=${parsed%%|*}; snap_ticks=${parsed#*|}
    if (( 10#$p <= 1 )); then echo "invalid:$p"; exit 2; fi
    read_st() { [ -r "/proc/$1/stat" ] && awk "{ sub(/^.*\\) /, \"\"); if (NF>=20 && \$20 ~ /^[0-9]+$/) { print \$20; exit 0 } exit 1 }" "/proc/$1/stat" 2>/dev/null; }
    if [[ $mode == "pgid" ]]; then
      e1=$(kill -0 -- "-$p" 2>&1); r1=$?
      e2=$(kill -0 -- "$p" 2>&1); r2=$?
      if (( r1 == 0 || r2 == 0 )); then
        if [[ -n $snap_ticks && $r2 == 0 ]]; then
          cur_t=$(read_st "$p" || true)
          if [[ -n $cur_t && $cur_t != "$snap_ticks" ]]; then
            has_o=0
            if (( r1 == 0 )); then
              while IFS= read -r sf; do
                [ -r "$sf" ] || continue
                op=${sf#/proc/}; op=${op%/stat}
                [[ $op =~ ^[0-9]+$ ]] || continue
                [ "$op" = "$p" ] && continue
                read -r sp st < <(awk "{ sub(/^.*\\) /, \"\"); if (NF>=20) print \$3, \$20 }" "$sf" 2>/dev/null || true)
                if [ "$sp" = "$p" ] && [[ $st =~ ^[0-9]+$ ]] && (( 10#$st >= 10#$snap_ticks )); then has_o=1; break; fi
              done < <(find /proc -maxdepth 2 -name stat 2>/dev/null)
            fi
            if (( has_o == 0 )); then echo "reused:$p(snap=$snap_ticks,cur=$cur_t)"; exit 0; fi
          fi
        fi
        if (( r1 == 0 )); then echo "alive:-$p"; exit 1; fi
        echo "alive:$p(non-pgid-leader)"; exit 1
      fi
      l1=$(printf "%s" "$e1" | tr "A-Z" "a-z"); l2=$(printf "%s" "$e2" | tr "A-Z" "a-z")
      if [[ $l1 == *"no such process"* && $l2 == *"no such process"* ]]; then echo "exited:-$p"; exit 0; fi
      echo "unverifiable:-$p/$p:$e1|$e2"; exit 2
    else
      err=$(kill -0 -- "$p" 2>&1); rc=$?
      if (( rc == 0 )); then
        if [[ -n $snap_ticks ]]; then
          cur_t=$(read_st "$p" || true)
          if [[ -n $cur_t && $cur_t != "$snap_ticks" ]]; then echo "reused:$p(snap=$snap_ticks,cur=$cur_t)"; exit 0; fi
        fi
        echo "alive:$p"; exit 1
      fi
      low=$(printf "%s" "$err" | tr "A-Z" "a-z")
      if [[ $low == *"no such process"* ]]; then echo "exited:$p"; exit 0; fi
      echo "unverifiable:$p:$err"; exit 2
    fi
  ' _ "$pf" "$PID_MATCH_MODE" 2>&1 </dev/null)
  rc=$?
  case "$rc" in
    0) emit OK "container_pid:$pf" "$out" ;;
    1) emit FAIL "container_pid:$pf" "process still running ($out)" ;;
    *) emit UNKNOWN "container_pid:$pf" "unverified (rc=$rc): ${out:0:200}" ;;
  esac
}

proc_port_check() {
  # Returns: 0 = verified free, 1 = listening (prints detail), 2 = unreadable/empty/malformed /proc/net/tcp{,6}
  local p=$1 hex f rc detail=""
  local tcp_path="${PROC_NET_TCP:-/proc/net/tcp}"
  local tcp6_path="${PROC_NET_TCP6:-/proc/net/tcp6}"
  local ipv6_dis_path="${PROC_DISABLE_IPV6:-/proc/sys/net/ipv6/conf/all/disable_ipv6}"
  local ipv6_disabled="0"
  [[ -r $ipv6_dis_path ]] && ipv6_disabled=$(cat "$ipv6_dis_path" 2>/dev/null || echo 0)
  if [[ ! -r $tcp_path ]]; then
    return 2
  fi
  if [[ $ipv6_disabled != "1" && ! -r $tcp6_path ]]; then
    return 2
  fi
  printf -v hex '%04X' "$((10#$p))"
  for f in "$tcp_path" "$tcp6_path"; do
    [[ $f == "$tcp6_path" && $ipv6_disabled == "1" ]] && continue
    detail=$(awk -v hex="$hex" -v fn="${f##*/}" '
      NR == 1 {
        sub(/\r$/, "")
        if ($0 !~ /^[ \t]*sl[ \t]+local_address[ \t]+rem_address[ \t]+st([ \t]|$)/) { bad = 1; exit 2 }
        hdr = 1; next
      }
      {
        sub(/\r$/, "")
        if ($0 ~ /^[ \t]*$/) next
        if (NF < 4 || $1 !~ /^[0-9]+:$/ || $2 !~ /^[0-9A-Fa-f]+:[0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]$/ || $4 !~ /^[0-9A-Fa-f][0-9A-Fa-f]$/) {
          bad = 1; exit 2
        }
        split($2, parts, ":")
        if (toupper($4) == "0A" && toupper(parts[2]) == hex) {
          printf "%s local=%s\n", fn, $2
          found = 1; exit 1
        }
      }
      END {
        if (found) exit 1
        if (bad || !hdr) exit 2
        exit 0
      }
    ' "$f" 2>/dev/null)
    rc=$?
    if [[ $rc == 1 ]]; then
      printf '%s\n' "$detail"
      return 1
    elif [[ $rc != 0 ]]; then
      return 2
    fi
  done
  return 0
}

check_port_released() {
  local p=$1 ss_out="" ss_rc=1 line="" prc=2
  if have ss; then
    ss_out=$(to 15 ss -ltnH "sport = :$p" 2>&1 </dev/null)
    ss_rc=$?
    if [[ $ss_rc == 0 ]]; then
      line=$(printf '%s\n' "$ss_out" | awk '{ sub(/\r$/, "") } !/^[ \t]*$/ { print; exit }')
      if [[ -n $line ]]; then
        emit FAIL "port:$p" "still listening: $line"
      else
        emit OK "port:$p" "released"
      fi
      return
    fi
  fi
  line=$(proc_port_check "$p")
  prc=$?
  case "$prc" in
    0) emit OK "port:$p" "released (/proc/net/tcp)" ;;
    1) emit FAIL "port:$p" "still listening: $line" ;;
    *)
      if have ss; then
        emit UNKNOWN "port:$p" "ss failed (rc=$ss_rc: ${ss_out:0:120}) and /proc/net/tcp{,6} incomplete/unreadable"
      else
        emit UNKNOWN "port:$p" "neither ss nor complete /proc/net/tcp{,6} available"
      fi ;;
  esac
}

if [[ -n $CONTAINER ]]; then
  inspect_container
  if [[ $OWNERSHIP_MISMATCH == 1 ]]; then
    printf 'SUMMARY ok=%d fail=%d unknown=%d\n' "$OK_N" "$FAIL_N" "$UNK_N"
    printf 'STATE=ownership_mismatch\n'
    exit 3
  fi
fi

if [[ $MODE == "check-ownership" ]]; then
  printf 'SUMMARY ok=%d fail=%d unknown=%d\n' "$OK_N" "$FAIL_N" "$UNK_N"
  if (( FAIL_N > 0 || UNK_N > 0 )); then
    printf 'STATE=unknown\n'
    exit 2
  elif [[ $CONTAINER_PRESENT == 0 ]]; then
    printf 'STATE=not_present\n'
    exit 0
  else
    printf 'STATE=ownership_ok\n'
    exit 0
  fi
fi

if [[ $MODE == "verify-release" ]]; then
  if [[ $EXPECT_CONTAINER_EXITED == 1 ]]; then
    if [[ $CONTAINER_KNOWN == 0 ]]; then
      emit UNKNOWN "container_state:$CONTAINER" "container state unverifiable"
    elif [[ $CONTAINER_PRESENT == 0 ]]; then
      emit OK "container_state:$CONTAINER" "container absent"
    else
      case "$CONTAINER_STATUS" in
        exited|dead) emit OK "container_state:$CONTAINER" "container status=$CONTAINER_STATUS" ;;
        "") ;;
        *) emit FAIL "container_state:$CONTAINER" "container status=$CONTAINER_STATUS (not exited)" ;;
      esac
    fi
  fi

  for p in "${HOST_PIDS_ARR[@]}"; do
    check_host_pid_val "$p" "host:$p" "pid"
  done
  for g in "${HOST_PGIDS_ARR[@]}"; do
    check_host_pid_val "$g" "host_pgid:$g" "pgid"
  done
  for pf in "${HOST_PID_FILES[@]}"; do
    if [[ ! -f $pf ]]; then
      emit UNKNOWN "pid_file:$pf" "pid file missing; retain snapshot or pass --host-pgids explicitly"
    else
      if p_rec=$(read_strict_single_pid "$pf"); then
        check_host_pid_val "${p_rec%%|*}" "$pf" "$PID_MATCH_MODE" "${p_rec#*|}"
      else
        emit UNKNOWN "pid_file:$pf" "malformed or multi-line pid file ($p_rec)"
      fi
    fi
  done
  for g in "${CTR_PGIDS_ARR[@]}"; do
    check_container_pgid_in_ctr "$g" "ctr_pgid:$g" "pgid"
  done
  for pf in "${CONTAINER_PID_FILES[@]}"; do
    check_container_pid_file "$pf"
  done
  if [[ -n $NO_PORTS_REASON ]]; then
    emit OK "ports:waived" "no listening ports declared: $NO_PORTS_REASON"
  else
    for p in "${PORTS_ARR[@]}"; do
      check_port_released "$p"
    done
  fi
fi

# Targeted card release check via explicit bash invocation; verify exact 1-to-1 card set equality.
cards_csv=$(IFS=,; printf '%s' "${CARDS_ARR[*]}")
card_out=$(bash "$SCRIPT_DIR/check_cards.sh" --cards "$cards_csv" --busy-pct "$MAX_MEM_PCT" --hyhal-env "$HYHAL_ENV" 2>&1)
card_rc=$?
seen_cards=""
while IFS= read -r line; do
  if [[ $line == CARD\ * ]]; then
    read -r _ cid cst cdetail <<< "$line"
    expected_match=0
    for exp_c in "${CARDS_ARR[@]}"; do
      [[ $exp_c == "$cid" ]] && expected_match=1
    done
    if (( expected_match == 0 )); then
      emit UNKNOWN "card:$cid" "unexpected card returned by check_cards.sh"
      continue
    fi
    if [[ $seen_cards == *" $cid "* ]]; then
      emit UNKNOWN "card:$cid" "duplicate CARD line returned by check_cards.sh"
      continue
    fi
    seen_cards="${seen_cards} ${cid} "
    case "$cst" in
      FREE) emit OK "card:$cid" "$cdetail" ;;
      BUSY) emit FAIL "card:$cid" "$cdetail" ;;
      *) emit UNKNOWN "card:$cid" "$cdetail" ;;
    esac
  fi
done <<< "$card_out"

for exp_c in "${CARDS_ARR[@]}"; do
  if [[ $seen_cards != *" $exp_c "* ]]; then
    emit UNKNOWN "card:$exp_c" "missing from check_cards.sh output (rc=$card_rc): ${card_out:0:160}"
  fi
done
if (( card_rc != 0 && FAIL_N == 0 && UNK_N == 0 )); then
  emit UNKNOWN "cards" "check_cards.sh exited rc=$card_rc without failing CARD line: ${card_out:0:160}"
fi

printf 'SUMMARY ok=%d fail=%d unknown=%d\n' "$OK_N" "$FAIL_N" "$UNK_N"
if (( FAIL_N > 0 || UNK_N > 0 )); then
  printf 'STATE=cleanup_pending\n'
  exit 1
fi
if [[ $MODE == "check-cards-only" ]]; then
  printf 'STATE=cards_free\n'
else
  printf 'STATE=released\n'
fi
exit 0
