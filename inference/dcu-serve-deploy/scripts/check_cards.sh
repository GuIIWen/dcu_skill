#!/usr/bin/env bash
# Read-only DCU/HCU card idleness check for specified card indexes.
# Never checks global kfd=0; processes completely mapped to other cards do not mark target cards BUSY.
# Usage: bash check_cards.sh --cards "0,1,2,3" [--busy-pct 5] [--hyhal-env /opt/hyhal/env.sh]
# Exit codes: 0 = all target cards FREE, 1 = any card BUSY, 2 = any card UNKNOWN (no BUSY) or invalid usage.
set -uo pipefail
set -f
export LC_ALL=C

CARDS_ARG="${CARDS:-}"
BUSY_PCT="${BUSY_PCT:-5}"
HYHAL_ENV="${HYHAL_ENV:-/opt/hyhal/env.sh}"
SEEN_CARDS=0
SEEN_BUSY_PCT=0
SEEN_HYHAL_ENV=0

usage() {
  cat <<'EOF'
Usage: bash check_cards.sh --cards <list|all> [--busy-pct <0-100>] [--hyhal-env <path>]
  --cards       Comma or space separated decimal card indexes (e.g. "0,1,2,3"), or "all"
  --busy-pct    VRAM percentage threshold above which a card is BUSY (default: 5)
  --hyhal-env   Env script to source if readable (default: /opt/hyhal/env.sh; pass "" to skip)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cards)
      [[ $# -ge 2 ]] || { echo "error: --cards requires a value" >&2; exit 2; }
      (( SEEN_CARDS == 0 )) || { echo "error: duplicate --cards option" >&2; exit 2; }
      SEEN_CARDS=1; CARDS_ARG="$2"; shift 2 ;;
    --busy-pct)
      [[ $# -ge 2 ]] || { echo "error: --busy-pct requires a value" >&2; exit 2; }
      (( SEEN_BUSY_PCT == 0 )) || { echo "error: duplicate --busy-pct option" >&2; exit 2; }
      SEEN_BUSY_PCT=1; BUSY_PCT="$2"; shift 2 ;;
    --hyhal-env)
      [[ $# -ge 2 ]] || { echo "error: --hyhal-env requires a value" >&2; exit 2; }
      (( SEEN_HYHAL_ENV == 0 )) || { echo "error: duplicate --hyhal-env option" >&2; exit 2; }
      SEEN_HYHAL_ENV=1; HYHAL_ENV="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "error: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z $CARDS_ARG ]]; then
  echo "error: --cards (or CARDS env) is required" >&2
  exit 2
fi
if [[ $CARDS_ARG == *$'\n'* || $CARDS_ARG == *$'\r'* || $CARDS_ARG == *$'\t'* ]]; then
  echo "error: --cards must be a single line without CR/LF/Tab" >&2
  exit 2
fi
if [[ $BUSY_PCT == *$'\n'* || $BUSY_PCT == *$'\r'* || $BUSY_PCT == *$'\t'* ]]; then
  echo "error: --busy-pct must not contain CR/LF/Tab" >&2
  exit 2
fi

if [[ ! $BUSY_PCT =~ ^([0-9]|[1-9][0-9]{0,2})(\.[0-9]+)?$ ]] || awk -v b="$BUSY_PCT" 'BEGIN { exit !(b + 0 < 0 || b + 0 > 100) }'; then
  echo "error: --busy-pct must be a decimal number in [0, 100] without leading zeros, got: $BUSY_PCT" >&2
  exit 2
fi

ALL_MODE=0
CARDS_ARR=()
if [[ $CARDS_ARG == "all" ]]; then
  ALL_MODE=1
else
  IFS=', ' read -r -a raw_tokens <<< "$CARDS_ARG"
  for tok in "${raw_tokens[@]}"; do
    [[ -z $tok ]] && continue
    if [[ ! $tok =~ ^([0-9]|[1-9][0-9]{0,5})$ ]]; then
      echo "error: invalid decimal card index (no leading zeros): $tok" >&2
      exit 2
    fi
    dup=0
    for existing in "${CARDS_ARR[@]}"; do
      [[ $existing == "$tok" ]] && dup=1
    done
    (( dup == 0 )) && CARDS_ARR+=("$tok")
  done
  if (( ${#CARDS_ARR[@]} == 0 )); then
    echo "error: --cards produced an empty card list" >&2
    exit 2
  fi
fi

if [[ -n $HYHAL_ENV && -r $HYHAL_ENV ]]; then
  # shellcheck disable=SC1090
  source "$HYHAL_ENV"
fi

have() { command -v "$1" >/dev/null 2>&1; }
to() {
  local t=$1
  shift
  if have timeout; then timeout "$t" "$@"; else "$@"; fi
}

PY_BIN=""
for _py in python3 python; do
  if have "$_py" && "$_py" -c 'import json, sys; sys.exit(0 if sys.version_info[0] >= 3 else 1)' >/dev/null 2>&1; then
    PY_BIN="$_py"
    break
  fi
done

# Strict Python JSON parser (preferred when Python is available): validates full JSON syntax,
# rejects duplicate keys, tracks every card key (including null/{} and leading-zero keys),
# rejects conflicting alias keys mapping to the same card ID (e.g. card0 + GPU[0]),
# never leaks fields across objects, and rejects formatted numbers such as "50,000".
PY_PARSE_JSON='
import json, re, sys
SCALE = {
    "b": 1, "bytes": 1,
    "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4,
    "kb": 1000, "mb": 1000**2, "gb": 1000**3, "tb": 1000**4,
}
DISP = {
    "b": "B", "bytes": "B",
    "kib": "KiB", "mib": "MiB", "gib": "GiB", "tib": "TiB",
    "kb": "KB", "mb": "MB", "gb": "GB", "tb": "TB",
}
CARD_RE = re.compile(r"^[A-Za-z]+\[?([0-9]+)\]?$")
NUM_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
UNIT_RE = re.compile(r"\(\s*(bytes|b|kib|mib|gib|tib|kb|mb|gb|tb)\s*\)", re.I)

dup_global = False

def no_dup_pairs(pairs):
    global dup_global
    d = {}
    for k, v in pairs:
        if k in d:
            dup_global = True
        d[k] = v
    return d

raw = sys.stdin.read()
try:
    obj = json.loads(raw, object_pairs_hook=no_dup_pairs)
except Exception:
    sys.exit(1)
if not isinstance(obj, dict):
    sys.exit(1)
if dup_global:
    print("X *")
    sys.exit(0)

seen_cards = {}
bad_cards = set()
bad_raw_keys = []

for k, v in obj.items():
    m = CARD_RE.match(str(k))
    if not m:
        continue
    raw_cid = m.group(1)
    if len(raw_cid) > 1 and raw_cid.startswith("0"):
        bad_raw_keys.append(raw_cid)
        bad_cards.add(str(int(raw_cid)))
        continue
    cid = raw_cid
    if cid in seen_cards:
        bad_cards.add(cid)
        continue
    seen_cards[cid] = v

for rk in bad_raw_keys:
    print(f"C {rk}")
    print(f"X {rk}")

for cid, v in seen_cards.items():
    print(f"C {cid}")
    if cid in bad_cards:
        print(f"X {cid}")
        continue
    if not isinstance(v, dict):
        continue
    tot_v = tot_u = used_v = used_u = None
    bad = False
    for fk, fv in v.items():
        lfk = str(fk).lower()
        um = UNIT_RE.search(lfk)
        u = um.group(1).lower() if um else ""
        if "vram total used memory" in lfk:
            if used_v is not None:
                bad = True
            used_v, used_u = fv, u
        elif "vram total memory" in lfk:
            if tot_v is not None:
                bad = True
            tot_v, tot_u = fv, u
    if bad:
        print(f"X {cid}")
        continue
    if tot_v is None or used_v is None:
        continue
    if isinstance(tot_v, bool) or isinstance(used_v, bool):
        continue
    ts = str(tot_v).strip()
    us = str(used_v).strip()
    if not (NUM_RE.match(ts) and NUM_RE.match(us)):
        continue
    if tot_u not in SCALE or used_u not in SCALE:
        continue
    tv = float(ts)
    uv = float(us)
    if tv <= 0 or uv < 0:
        continue
    ub = uv * SCALE[used_u]
    tb = tv * SCALE[tot_u]
    print(f"M {cid} {ub * 100.0 / tb:.2f} {ub:.17g} {tb:.17g} {us}{DISP[used_u]}/{ts}{DISP[tot_u]}")
'

# Fallback depth-aware AWK JSON parser (used only if python is absent).
# Tracks brace nesting depth so root fields never leak into card objects, rejects duplicate card objects
# and leading-zero card keys (e.g. card04), and rejects truncated JSON.
AWK_JSON='
BEGIN {
  scale["B"] = 1
  scale["KiB"] = 1024; scale["MiB"] = 1024^2; scale["GiB"] = 1024^3; scale["TiB"] = 1024^4
  scale["KB"] = 1000; scale["MB"] = 1000^2; scale["GB"] = 1000^3; scale["TB"] = 1000^4
  units["b"] = units["bytes"] = "B"
  units["kib"] = "KiB"; units["mib"] = "MiB"; units["gib"] = "GiB"; units["tib"] = "TiB"
  units["kb"] = "KB"; units["mb"] = "MB"; units["gb"] = "GB"; units["tb"] = "TB"
  buf = ""
}
{ buf = buf " " $0 }
function unit_of(k, u) {
  k = tolower(k)
  if (!match(k, /\([ \t]*(bytes|b|kib|mib|gib|tib|kb|mb|gb|tb)[ \t]*\)/)) return ""
  u = substr(k, RSTART, RLENGTH); gsub(/[() \t]/, "", u)
  return units[u]
}
function clean_val(v) {
  gsub(/^[ \t]+|[ \t]+$/, "", v)
  if (v ~ /^".*"$/) v = substr(v, 2, length(v) - 2)
  gsub(/^[ \t]+|[ \t]+$/, "", v)
  return v
}
END {
  s = buf
  gsub(/^[ \t]+|[ \t]+$/, "", s)
  if (substr(s, 1, 1) != "{" || substr(s, length(s), 1) != "}") exit 1
  depth = 0; cur = ""; i = 1; n = length(s)
  while (i <= n) {
    ch = substr(s, i, 1)
    if (ch == "{") { depth++; i++; continue }
    if (ch == "}") { depth--; if (depth < 0) exit 1; if (depth <= 1) cur = ""; i++; continue }
    if (ch ~ /[ \t,]/) { i++; continue }
    rest = substr(s, i)
    if (match(rest, /^"[^"]*"[ \t]*:[ \t]*([{]|"[^"]*"|[^],}"{ \t]+)/)) {
      pair = substr(rest, 1, RLENGTH)
      i += RLENGTH
      match(pair, /^"[^"]*"/)
      key = substr(pair, 2, RLENGTH - 2)
      val = substr(pair, RLENGTH + 1)
      sub(/^[ \t]*:[ \t]*/, "", val)
      if (depth == 1 && key ~ /^[A-Za-z]+\[?[0-9]+\]?$/) {
        raw_cid = key; gsub(/[^0-9]/, "", raw_cid)
        if (raw_cid ~ /^0[0-9]+$/) {
          seen_card[raw_cid] = 1
          bad_card[raw_cid] = 1
          norm_cid = (raw_cid + 0) ""
          bad_card[norm_cid] = 1
          if (val == "{") { depth++; cur = "" }
          else { cur = "" }
          continue
        }
        cid = raw_cid
        if (cid in seen_card) {
          bad_card[cid] = 1
          if (val == "{") { depth++; cur = "" }
          else { cur = "" }
          continue
        }
        seen_card[cid] = 1
        if (val == "{") { depth++; cur = cid }
        else { cur = "" }
        continue
      }
      if (val == "{") { depth++; cur = ""; continue }
      if (depth == 2 && cur != "") {
        lk = tolower(key); cv = clean_val(val)
        if (lk ~ /vram total used memory/) {
          if (cur in used) dup_field[cur] = 1
          used[cur] = cv; used_unit[cur] = unit_of(lk)
        } else if (lk ~ /vram total memory/) {
          if (cur in tot) dup_field[cur] = 1
          tot[cur] = cv; total_unit[cur] = unit_of(lk)
        }
      }
      continue
    }
    exit 1
  }
  if (depth != 0) exit 1
  for (c in seen_card) {
    printf "C %s\n", c
    if ((c in bad_card) || (c in dup_field)) {
      printf "X %s\n", c
      continue
    }
    if ((c in tot) && (c in used) &&
        tot[c] ~ /^[0-9]+(\.[0-9]+)?$/ && tot[c] + 0 > 0 &&
        used[c] ~ /^[0-9]+(\.[0-9]+)?$/ &&
        total_unit[c] in scale && used_unit[c] in scale) {
      ub = used[c] * scale[used_unit[c]]
      tb = tot[c] * scale[total_unit[c]]
      printf "M %s %.2f %.17g %.17g %s%s/%s%s\n", c, ub * 100 / tb, ub, tb, used[c], used_unit[c], tot[c], total_unit[c]
    }
  }
}'

AWK_TABLE='
!hdr && index($0, "VRAM%") {
  for (k = 1; k <= NF; k++) if ($k == "VRAM%") col = k
  if (col) hdr = NF
  next
}
hdr && $1 ~ /^([0-9]|[1-9][0-9]*)$/ {
  id = $1; seen[id]++
  if (seen[id] == 1 && NF == hdr && $col ~ /^[0-9]+(\.[0-9]+)?%$/) {
    v = $col; sub(/%$/, "", v)
    val[id] = v
  }
}
END {
  for (id in seen) {
    printf "C %s\n", id
    if (seen[id] > 1) { printf "X %s\n", id; continue }
    if ((id in val) && val[id] ~ /^[0-9]+(\.[0-9]+)?$/) printf "M %s %.2f %.17g 100 VRAM%% column\n", id, val[id] + 0, val[id] + 0
  }
}'

# Only accept explicit percentage memory lines; never mistake absolute "(GiB): 4" for 4%, reject duplicate card rows.
AWK_USE='
tolower($0) ~ /(memory use|memory allocated|vram%).*%|vram%/ &&
tolower($0) !~ /\([ \t]*(bytes|b|kib|mib|gib|tib|kb|mb|gb|tb)[ \t]*\)/ &&
match($0, /\[([0-9]|[1-9][0-9]*)\]/) {
  id = substr($0, RSTART + 1, RLENGTH - 2)
  seen[id]++
  if (seen[id] == 1) {
    v = $0; sub(/^.*:[ \t]*/, "", v); sub(/[ \t%]+$/, "", v)
    val[id] = v
  }
}
END {
  for (id in seen) {
    printf "C %s\n", id
    if (seen[id] > 1) { printf "X %s\n", id; continue }
    if (val[id] ~ /^[0-9]+(\.[0-9]+)?$/) printf "M %s %.2f %.17g 100 memuse\n", id, val[id] + 0, val[id] + 0
  }
}'

# Exhaustive line classification for --showpids: real rocm-smi/hy-smi banners and exact headers
# are explicitly allowlisted, valid PID data rows are classified before generic error keywords
# (so colleague process names like failover_worker do not poison healthy queries), and any
# error/permission line, unrecognized line, truncated PID row, or contradiction forces PROC_STATE=unknown.
AWK_PROCS='
{
  line = $0; gsub(/\r/, "", line)
  low = tolower(line)
}
line ~ /^[ \t]*$/ { next }
line ~ /^[ \t]*[=\-_+*#][=\-_+*#][=\-_+*#]+[ \t]*$/ { next }
low ~ /^[ \t]*=+[ \t]*((rocm|hy-?smi|dcu)[ \t]+)?(system management interface|kfd processes|end of[ \t]+((rocm|hy-?smi|dcu)[ \t]+)?smi[ \t]+log|end of[ \t]+hy-?smi[ \t]+log)[ \t]*=+[ \t]*$/ { next }
low ~ /^[ \t]*kfd[ \t]+process[ \t]+information:?[ \t]*$/ { next }
low ~ /^[ \t]*(=+[ \t]*)?(kfd[ \t]+)?(process|pid)s?[ \t]+(summary|info|information|list|running):?[ \t]*(=+[ \t]*)?$/ { next }
low ~ /^[ \t]*pid[ \t]+(process([ \t]+name)?|name|comm|cmd|vram|sdma)([ \t]+[a-z0-9_()\/%.-]+)*[ \t]*$/ { next }
low ~ /^[ \t]*no[ \t]+((kfd|active|running|gpu|dcu)[ \t]+)?(kfd[ \t]+)?(pids?|processes?)([ \t]+(currently[ \t]+)?(running|found))?[ \t.!]*$/ {
  none = 1; next
}
$1 ~ /^[1-9][0-9]*$/ && NF >= 2 && low !~ /(permission denied|access denied|not permitted)/ {
  print "P", $1, $2; n++; next
}
low ~ /(error|fail|denied|permission|unable|cannot|invalid|timeout|not found|unsupported|exception)/ {
  bad = 1; print "E", line; next
}
{
  bad = 1; print "E", line
}
END {
  if (bad || (none && n > 0)) print "S", "unknown"
  else print "S", (n > 0 ? "some" : (none ? "none" : "unknown"))
}'

# Exhaustive --showpidgpus parser: real rocm-smi/hy-smi banners and exact headers allowlisted,
# error tokens rejected, duplicate declarations for the same PID, leading-zero card IDs, and
# malformed lines rejected; attribution later enforces bidirectional PID equality and exact counts.
AWK_PIDGPUS='
{
  line = $0; gsub(/\r/, "", line)
  low = tolower(line)
}
line ~ /^[ \t]*$/ { on = 0; next }
line ~ /^[ \t]*[=\-_+*#][=\-_+*#][=\-_+*#]+[ \t]*$/ { on = 0; next }
low ~ /^[ \t]*=+[ \t]*((rocm|hy-?smi|dcu)[ \t]+)?(system management interface|kfd processes|kfd process gpus|end of[ \t]+((rocm|hy-?smi|dcu)[ \t]+)?smi[ \t]+log|end of[ \t]+hy-?smi[ \t]+log)[ \t]*=+[ \t]*$/ { on = 0; next }
low ~ /^[ \t]*kfd[ \t]+process[ \t]+information:?[ \t]*$/ { on = 0; next }
low ~ /(error|fail|denied|permission|unable|cannot|invalid|timeout|not found|unsupported|exception)/ {
  on = 0; print "E", "err:" line; next
}
low ~ /^[ \t]*(=+[ \t]*)?(kfd|gpu|dcu|drm)[ \t]+(process|pid|gpu)[ \t]+(summary|info|information|list|mapping|devices?|gpus?):?[ \t]*(=+[ \t]*)?$/ { on = 0; next }
low ~ /^[ \t]*pid[ \t]+[1-9][0-9]*[ \t]+is using[ \t]+[0-9]+[ \t]+(drm[ \t]+)?(devices?|gpus?|cards?|device\(s\))[: \t]*$/ {
  pid = $2; decl = $5
  if (seen_decl[pid]++) {
    print "E", "dup_decl:" pid
    on = 0
  } else {
    print "D", pid, decl
    on = 1
  }
  next
}
on && line ~ /^[ \t]*[0-9]+([ \t]+[0-9]+)*[ \t]*$/ {
  for (k = 1; k <= NF; k++) {
    tok = $k
    if (tok !~ /^([0-9]|[1-9][0-9]*)$/) {
      print "E", "bad_card:" pid ":" tok
    } else {
      print "A", tok, pid
    }
  }
  next
}
{
  on = 0
  print "E", "unparsed:" line
}'

MEMTXT=""
CARDSTXT=""
CONFLICTTXT=""
MEM_RAW=""
PROC_STATE=unknown
PROCTXT=""
ATTRTXT=""
PROC_RAW=""
FREE_N=0
BUSY_N=0
UNK_N=0

pick() { printf '%s\n' "$1" | awk -v t="$2" -v i="$3" '$1 == t && $2 == i { $1 = ""; $2 = ""; sub(/^ +/, ""); print; exit }'; }
snip() {
  printf '%s\n' "$1" | awk '{ gsub("\r", ""); gsub(/[ \t]+/, " ") }
    $0 !~ /^ ?$/ && n < 3 { s = s (n ? " | " : "") $0; n++ }
    END { print substr(s, 1, 240) }'
}
over_ratio() { awk -v num="$1" -v den="$2" -v thr="$3" 'BEGIN { exit !(num * 100 > den * thr) }'; }
card() { printf 'CARD %s %s %s\n' "$1" "$2" "$3"; }

need_mem() {
  if [[ $ALL_MODE == 1 ]]; then
    [[ -z $MEMTXT && -z $CARDSTXT ]]
    return
  fi
  local c
  for c in "${CARDS_ARR[@]}"; do
    [[ -n $(pick "$MEMTXT" M "$c") ]] || return 0
  done
  return 1
}

try_mem_json() {
  local out rc prc=1 found="" m_lines="" c_lines="" x_lines=""
  out=$(to 30 "$@" 2>&1 </dev/null)
  rc=$?
  if [[ $rc == 0 ]]; then
    if [[ -n $PY_BIN ]]; then
      found=$(printf '%s' "$out" | "$PY_BIN" -c "$PY_PARSE_JSON" 2>/dev/null)
      prc=$?
    else
      found=$(printf '%s\n' "$out" | awk "$AWK_JSON" 2>/dev/null)
      prc=$?
    fi
  fi
  if [[ $rc == 0 && $prc == 0 && -n $found ]]; then
    m_lines=$(printf '%s\n' "$found" | awk '$1 == "M"')
    c_lines=$(printf '%s\n' "$found" | awk '$1 == "C"')
    x_lines=$(printf '%s\n' "$found" | awk '$1 == "X"')
    [[ -n $m_lines ]] && MEMTXT="$MEMTXT$m_lines"$'\n'
    [[ -n $c_lines ]] && CARDSTXT="$CARDSTXT$c_lines"$'\n'
    [[ -n $x_lines ]] && CONFLICTTXT="$CONFLICTTXT$x_lines"$'\n'
  fi
  if [[ $rc != 0 || $prc != 0 || -z $m_lines || -n $x_lines ]]; then
    MEM_RAW="$MEM_RAW${MEM_RAW:+ ## }[$*: rc=$rc parse_rc=$prc] $(snip "$out")"
  fi
}

try_mem() {
  local prog=$1 out rc found="" m_lines="" c_lines="" x_lines=""
  shift
  out=$(to 30 "$@" 2>&1 </dev/null)
  rc=$?
  if [[ $rc == 0 ]]; then found=$(printf '%s\n' "$out" | awk "$prog" 2>/dev/null); fi
  if [[ -n $found ]]; then
    m_lines=$(printf '%s\n' "$found" | awk '$1 == "M"')
    c_lines=$(printf '%s\n' "$found" | awk '$1 == "C"')
    x_lines=$(printf '%s\n' "$found" | awk '$1 == "X"')
    [[ -n $m_lines ]] && MEMTXT="$MEMTXT$m_lines"$'\n'
    [[ -n $c_lines ]] && CARDSTXT="$CARDSTXT$c_lines"$'\n'
    [[ -n $x_lines ]] && CONFLICTTXT="$CONFLICTTXT$x_lines"$'\n'
  fi
  if [[ -z $m_lines || -n $x_lines ]]; then
    MEM_RAW="$MEM_RAW${MEM_RAW:+ ## }[$*: rc=$rc] $(snip "$out")"
  fi
}

collect_mem() {
  need_mem && try_mem_json "$1" --showmeminfo vram --json
  need_mem && try_mem "$AWK_TABLE" "$1"
  need_mem && try_mem "$AWK_USE" "$1" --showmemuse
}

collect_procs() {
  local out rc r="" st
  out=$(to 30 "$1" --showpids 2>&1 </dev/null)
  rc=$?
  if [[ $rc == 0 ]]; then r=$(printf '%s\n' "$out" | awk "$AWK_PROCS" 2>/dev/null); fi
  st=$(printf '%s\n' "$r" | awk '$1 == "S" { print $2; exit }')
  case $st in
    none|some) PROC_STATE=$st; PROCTXT=$r ;;
    *) PROC_RAW="$PROC_RAW${PROC_RAW:+ ## }[$1 --showpids: rc=$rc] $(snip "$out")" ;;
  esac
  if [[ $PROC_STATE == some ]]; then
    out=$(to 30 "$1" --showpidgpus 2>&1 </dev/null)
    rc=$?
    if [[ $rc == 0 ]]; then
      ATTRTXT=$(printf '%s\n' "$out" | awk "$AWK_PIDGPUS" 2>/dev/null)
    else
      ATTRTXT="E showpidgpus_rc:$rc"
    fi
  fi
}

main() {
  local c t m pct_disp num den mrest busy mnote pnote pp un n_un un_list procok why="" tools="" discovered=""
  for t in hy-smi rocm-smi; do
    have "$t" && tools="${tools:+$tools }$t"
  done
  if [[ -z $tools ]]; then
    why="neither hy-smi nor rocm-smi found in PATH"
  elif ! have awk; then
    why="awk not found, cannot parse hy-smi / rocm-smi output"
  fi
  if [[ -n $why ]]; then
    if [[ $ALL_MODE == 1 ]]; then
      card all UNKNOWN "$why"
      UNK_N=1
    else
      for c in "${CARDS_ARR[@]}"; do
        card "$c" UNKNOWN "$why"
        UNK_N=$((UNK_N+1))
      done
    fi
    return
  fi

  for t in $tools; do
    need_mem && collect_mem "$t"
    [[ $PROC_STATE == unknown ]] && collect_procs "$t"
  done

  if [[ $ALL_MODE == 1 ]]; then
    discovered=$(printf '%s\n%s\n' "$CARDSTXT" "$MEMTXT" | awk '($1 == "C" || $1 == "M") && !seen[$2]++ { print $2 }' | sort -n)
    if [[ -z $discovered ]]; then
      card all UNKNOWN "could not discover cards: ${MEM_RAW:0:400}"
      UNK_N=1
      return
    fi
    CARDS_ARR=()
    while IFS= read -r cid; do
      [[ -n $cid ]] && CARDS_ARR+=("$cid")
    done <<< "$discovered"
  fi

  n_un=0
  un_list=""
  if [[ $PROC_STATE == some ]]; then
    # Require zero parser errors, bidirectional PID agreement (--showpids <-> --showpidgpus),
    # and exact equality (unique mapped cards == declared count > 0) for every PID.
    un=$(printf '%s\n%s\n' "$PROCTXT" "$ATTRTXT" | awk '
      $1 == "E" { errs++; es = es (es ? "," : "") $2; next }
      $1 == "P" { p[$2] = $3; allp[$2] = 1; next }
      $1 == "D" { d[$2] = $3 + 0; allp[$2] = 1; next }
      $1 == "A" { allp[$3] = 1; if (!seen[$3 SUBSEP $2]++) cnt[$3]++; next }
      END {
        for (k in allp) {
          c = cnt[k] + 0
          dc = (k in d) ? d[k] : -1
          in_p = (k in p)
          if (!in_p || dc <= 0 || c != dc) {
            n++
            nm = in_p ? p[k] : "?extra_pid"
            s = s (s ? "," : "") k ":" nm "(" c "/" (dc >= 0 ? dc : "?") ")"
          }
        }
        if (errs > 0) {
          n += errs
          s = s (s ? "," : "") "parse_err(" es ")"
        }
        printf "%d %s\n", n + 0, s
      }')
    n_un=${un%% *}
    un_list=${un#* }
  fi

  for c in "${CARDS_ARR[@]}"; do
    busy=0
    procok=0
    has_conflict=0
    if printf '%s\n' "$CONFLICTTXT" | awk -v i="$c" '$1 == "X" && ($2 == i || $2 == "*") { found=1; exit } END { exit !found }'; then
      has_conflict=1
    fi
    m=$(pick "$MEMTXT" M "$c")
    if (( has_conflict == 1 )); then
      m=""
      mnote="mem=? conflicting or invalid card entries for card $c: ${MEM_RAW:0:300}"
    elif [[ -n $m ]]; then
      read -r pct_disp num den mrest <<< "$m"
      mnote="mem=${pct_disp}% (${mrest})"
      if over_ratio "$num" "$den" "$BUSY_PCT"; then
        busy=1
        mnote="$mnote > ${BUSY_PCT}%"
      else
        mnote="$mnote <= ${BUSY_PCT}%"
      fi
    else
      mnote="mem=? not parsed: ${MEM_RAW:0:400}"
    fi
    pp=""
    case $PROC_STATE in
      none)
        procok=1
        pnote="procs=none"
        ;;
      some)
        pp=$(printf '%s\n%s\n' "$PROCTXT" "$ATTRTXT" | awk -v i="$c" '
          $1 == "P" { nm[$2] = $3 }
          $1 == "A" && $2 == i && !seen[$3]++ { s = s (s ? "," : "") $3 ":" nm[$3] }
          END { print s }')
        if [[ -n $pp ]]; then
          busy=1
          pnote="procs=$pp"
        elif [[ $n_un == 0 ]]; then
          procok=1
          pnote="procs=none"
        else
          pnote="procs=? ($n_un attribution issue(s): ${un_list:0:120})"
        fi
        ;;
      *)
        pnote="procs=? not parsed: ${PROC_RAW:0:400}"
        ;;
    esac
    if [[ $busy == 1 ]]; then
      card "$c" BUSY "$mnote; $pnote"
      BUSY_N=$((BUSY_N+1))
    elif [[ -n $m && $procok == 1 ]]; then
      card "$c" FREE "$mnote; $pnote"
      FREE_N=$((FREE_N+1))
    else
      card "$c" UNKNOWN "$mnote; $pnote"
      UNK_N=$((UNK_N+1))
    fi
  done
}

main </dev/null
printf 'SUMMARY free=%d busy=%d unknown=%d\n' "$FREE_N" "$BUSY_N" "$UNK_N"
if (( BUSY_N > 0 )); then
  exit 1
elif (( UNK_N > 0 || FREE_N == 0 )); then
  exit 2
fi
exit 0
