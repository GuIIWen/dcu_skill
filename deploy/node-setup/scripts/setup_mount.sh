#!/bin/bash
# 自动挂载新盘（ext4, GPT, 自动 fstab）。
# 拒绝碰有任何签名、分区、挂载、holders、系统盘或探测失败的盘。幂等：已挂载且 fstab 匹配则跳过。
# 用法：PAIRS="nvme0n1:/data0 nvme1n1:/data1" bash scripts/setup_mount.sh [--check-only]
# 盘名和挂载点取自 survey 并经用户确认；--check-only 仅执行安全校验不修改磁盘。
set -euo pipefail
set -f
export LC_ALL=C
FSTAB_PATH="${FSTAB_PATH:-/etc/fstab}"
SYS_BLOCK_ROOT="${SYS_BLOCK_ROOT:-/sys/block}"

CHECK_ONLY="${CHECK_ONLY:-0}"
for arg in "$@"; do
  case "$arg" in
    --check-only) CHECK_ONLY=1 ;;
    *) echo "ABORT: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

pairs="${PAIRS:?set PAIRS, e.g. PAIRS=\"nvme0n1:/data0 nvme1n1:/data1\"}"

partition_for() {
  case "$1" in
    /dev/nvme*|/dev/mmcblk*) printf '%sp1\n' "$1" ;;
    *) printf '%s1\n' "$1" ;;
  esac
}

normalize_mnt() {
  local m=$1
  while [[ $m != "/" && $m == */ ]]; do m="${m%/}"; done
  printf '%s' "$m"
}

validate_pair() {
  local raw=$1 devname mnt cur
  if [[ $raw != *:* ]]; then
    echo "ABORT: invalid pair (expected <dev>:<mountpoint>): $raw" >&2; exit 2
  fi
  devname="${raw%%:*}"
  mnt=$(normalize_mnt "${raw#*:}")
  if [[ ! $devname =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ || $devname == *".."* ]]; then
    echo "ABORT: invalid device name: $devname" >&2; exit 2
  fi
  if [[ ! $mnt =~ ^/[A-Za-z0-9._/-]+$ || $mnt == *"//"* || "/$mnt/" == *"/./"* || "/$mnt/" == *"/../"* ]]; then
    echo "ABORT: unsafe mountpoint path (dots or empty segments not allowed): $mnt" >&2; exit 2
  fi
  case "$mnt" in
    /|/boot|/boot/*|/etc|/etc/*|/usr|/usr/*|/var|/var/*|/bin|/bin/*|/sbin|/sbin/*|/lib|/lib/*|/lib64|/lib64/*|/proc|/proc/*|/sys|/sys/*|/dev|/dev/*|/run|/run/*|/root|/root/*|/tmp|/tmp/*|/home|/home/*)
      echo "ABORT: refusing system directory mountpoint: $mnt" >&2; exit 2 ;;
  esac
  # Check mountpoint and all existing parent components for symlinks
  cur="$mnt"
  while [[ $cur != "/" && -n $cur ]]; do
    if [[ -L $cur ]]; then
      echo "ABORT: refusing symlink in mountpoint path: $cur" >&2; exit 2
    fi
    cur="${cur%/*}"
    [[ -z $cur ]] && cur="/"
  done
}

DEVS=()
MNTS=()
SEEN_DEVS=" "
SEEN_MNTS=" "
for p in $pairs; do
  validate_pair "$p"
  dev="/dev/${p%%:*}"
  mnt=$(normalize_mnt "${p#*:}")
  if [[ $SEEN_DEVS == *" $dev "* ]]; then
    echo "ABORT: duplicate device in PAIRS: $dev" >&2; exit 2
  fi
  if [[ $SEEN_MNTS == *" $mnt "* ]]; then
    echo "ABORT: duplicate mountpoint in PAIRS: $mnt" >&2; exit 2
  fi
  SEEN_DEVS="${SEEN_DEVS}${dev} "
  SEEN_MNTS="${SEEN_MNTS}${mnt} "
  DEVS+=("$dev")
  MNTS+=("$mnt")
done
if (( ${#DEVS[@]} == 0 )); then
  echo "ABORT: empty PAIRS" >&2; exit 2
fi

# 共用分区挂载探针（--check-only 与实盘均执行：拒绝矛盾输出与异常退出码）
already_done=1
for p in $pairs; do
  dev="/dev/${p%%:*}"; mnt=$(normalize_mnt "${p#*:}"); part=$(partition_for "$dev")
  mp_rc=0
  mp=$(findmnt -no TARGET "$part" 2>/dev/null) || mp_rc=$?
  mp_clean=$(printf '%s' "$mp" | tr -d ' \t\r\n')
  if (( mp_rc != 0 )) && [[ -n $mp_clean ]]; then
    echo "ABORT: findmnt returned contradictory output for $part (rc=$mp_rc, out=$mp)" >&2; exit 1
  fi
  if (( mp_rc != 0 && mp_rc != 1 )); then
    echo "ABORT: findmnt probe failed unexpectedly for $part (rc=$mp_rc)" >&2; exit 1
  fi
  if [[ $CHECK_ONLY == 1 ]]; then
    if (( mp_rc == 0 )) && [[ -n $mp_clean ]]; then
      echo "ABORT: partition $part is already mounted at $mp" >&2; exit 1
    fi
    continue
  fi
  if (( mp_rc != 0 )) || [[ $mp != "$mnt" ]]; then
    already_done=0
    continue
  fi
  uuid_rc=0
  part_uuid=$(sudo blkid -s UUID -o value "$part" 2>/dev/null) || uuid_rc=$?
  if (( uuid_rc != 0 )) || [[ -z $part_uuid ]] || [[ $part_uuid == *$'\n'* ]] || [[ $part_uuid =~ [[:space:]] ]]; then
    echo "ABORT: blkid UUID probe failed for mounted partition $part at $mnt (rc=$uuid_rc)" >&2; exit 1
  fi
  if [[ ! -r $FSTAB_PATH ]]; then
    already_done=0
    continue
  fi
  fstab_specs=$(awk -v t="$mnt" '!/^[[:space:]]*(#|$)/ && $2==t { print $1 }' "$FSTAB_PATH" 2>/dev/null || true)
  if [[ -z $fstab_specs ]]; then
    already_done=0
    continue
  fi
  matched_uuid=0
  while IFS= read -r spec; do
    [[ -z $spec ]] && continue
    if [[ $spec == "UUID=$part_uuid" ]]; then
      matched_uuid=1
    else
      echo "ABORT: fstab UUID mismatch for $mnt (actual=UUID=$part_uuid, fstab=$spec)" >&2; exit 1
    fi
  done <<< "$fstab_specs"
  if (( matched_uuid == 0 )); then already_done=0; fi
done
if [[ $CHECK_ONLY != 1 ]] && (( already_done == 1 )); then
  echo "SKIP: all disks already mounted and in fstab"
  lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT "${DEVS[@]}"
  exit 0
fi

# 无条件防覆盖挂载守卫（无论 --check-only 还是真实写盘均生效）
for p in $pairs; do
  mnt=$(normalize_mnt "${p#*:}")
  tg_rc=0
  tg_out=$(findmnt -no TARGET -- "$mnt" 2>/dev/null) || tg_rc=$?
  tg_clean=$(printf '%s' "$tg_out" | tr -d ' \t\r\n')
  if (( tg_rc == 0 )) || [[ -n $tg_clean ]]; then
    echo "ABORT: mountpoint $mnt is already mounted or findmnt returned mount output (rc=$tg_rc, out=$tg_out)" >&2; exit 1
  fi
  if (( tg_rc != 1 )); then
    echo "ABORT: findmnt probe failed unexpectedly for mountpoint $mnt (rc=$tg_rc)" >&2; exit 1
  fi
  if [[ -r $FSTAB_PATH ]] && awk -v t="$mnt" '!/^[[:space:]]*(#|$)/ && $2==t { found=1; exit } END { exit !found }' "$FSTAB_PATH"; then
    echo "ABORT: mountpoint $mnt already exists in $FSTAB_PATH" >&2; exit 1
  fi
  if [[ -e $mnt && ! -d $mnt ]]; then
    echo "ABORT: mountpoint path exists and is not a directory: $mnt" >&2; exit 1
  fi
  if [[ -d $mnt ]]; then
    existing_entries=$(ls -A "$mnt" 2>/dev/null) || { echo "ABORT: cannot inspect existing mountpoint directory: $mnt" >&2; exit 1; }
    if [[ -n $existing_entries ]]; then
      echo "ABORT: mountpoint directory $mnt already exists and is non-empty" >&2; exit 1
    fi
  fi
done

# 识别系统根盘（BFS 向上追溯全部物理整盘，覆盖 RAID-1 / 多 PV LVM；任何探测失败保守中止）
ROOT_SRC=$(findmnt -no SOURCE / 2>/dev/null) || { echo "ABORT: findmnt failed for /; refusing to format disks" >&2; exit 1; }
[[ -n $ROOT_SRC ]] || { echo "ABORT: empty root source from findmnt; refusing to format disks" >&2; exit 1; }
ROOT_ANCESTORS=" $ROOT_SRC "
ROOT_QUEUE=("$ROOT_SRC")
q_idx=0
while (( q_idx < ${#ROOT_QUEUE[@]} && q_idx < 64 )); do
  cur_root="${ROOT_QUEUE[$q_idx]}"
  q_idx=$((q_idx + 1))
  pk_out=$(lsblk -no PKNAME "$cur_root" 2>/dev/null) || { echo "ABORT: lsblk PKNAME probe failed for root $cur_root; refusing to format disks" >&2; exit 1; }
  while IFS= read -r pk_line; do
    pk_tok=$(printf '%s' "$pk_line" | awk 'NF{print $1; exit}')
    [[ -z $pk_tok ]] && continue
    next_root="/dev/$pk_tok"
    if [[ $ROOT_ANCESTORS != *" $next_root "* ]]; then
      ROOT_ANCESTORS="${ROOT_ANCESTORS}${next_root} "
      ROOT_QUEUE+=("$next_root")
    fi
  done <<< "$pk_out"
done

# 严格只读安全检查：任意探测失败、输出异常或非整盘空白盘立即 ABORT
for p in $pairs; do
  devname="${p%%:*}"
  d="/dev/$devname"
  dtype=$(lsblk -dnro TYPE "$d" 2>/dev/null) || { echo "ABORT: lsblk TYPE probe failed for $d" >&2; exit 1; }
  if [[ $dtype != "disk" ]]; then
    echo "ABORT: $d TYPE='$dtype' is not a whole disk" >&2; exit 1
  fi
  if [[ $ROOT_ANCESTORS == *" $d "* ]]; then
    echo "ABORT: $d is the system root disk (root chain:$ROOT_ANCESTORS)" >&2; exit 1
  fi
  holders_dir="$SYS_BLOCK_ROOT/$devname/holders"
  if [[ ! -d $holders_dir ]]; then
    echo "ABORT: holders directory unavailable for $d ($holders_dir); refusing to assume disk has no holders" >&2; exit 1
  fi
  holders=$(ls -A "$holders_dir" 2>/dev/null) || { echo "ABORT: cannot read $holders_dir" >&2; exit 1; }
  if [[ -n $holders ]]; then
    echo "ABORT: $d has active kernel holders ($holders)" >&2; exit 1
  fi
  wipe_out=$(sudo wipefs -n "$d" 2>&1) || { echo "ABORT: wipefs probe failed for $d: $wipe_out" >&2; exit 1; }
  if [[ -n $(printf '%s' "$wipe_out" | tr -d ' \t\r\n') ]]; then
    echo "ABORT: $d has existing filesystem/partition signatures: $wipe_out" >&2; exit 1
  fi
  blkid_rc=0
  blkid_out=$(sudo blkid "$d" 2>/dev/null) || blkid_rc=$?
  if (( blkid_rc == 0 )) || [[ -n $blkid_out ]]; then
    echo "ABORT: blkid detected existing tags on $d: $blkid_out" >&2; exit 1
  elif (( blkid_rc != 2 )); then
    echo "ABORT: blkid probe failed unexpectedly on $d (rc=$blkid_rc)" >&2; exit 1
  fi
  mp_out=$(lsblk -nro MOUNTPOINT "$d" 2>/dev/null) || { echo "ABORT: lsblk MOUNTPOINT probe failed for $d" >&2; exit 1; }
  if [[ -n $(printf '%s' "$mp_out" | tr -d ' \t\r\n') ]]; then
    echo "ABORT: $d or child is mounted: $mp_out" >&2; exit 1
  fi
  fspt_out=$(lsblk -dnro FSTYPE,PTTYPE "$d" 2>/dev/null) || { echo "ABORT: lsblk FSTYPE/PTTYPE probe failed for $d" >&2; exit 1; }
  if [[ -n $(printf '%s' "$fspt_out" | tr -d ' \t\r\n') ]]; then
    echo "ABORT: $d has FSTYPE/PTTYPE: $fspt_out" >&2; exit 1
  fi
  kids_out=$(lsblk -nr "$d" 2>/dev/null) || { echo "ABORT: lsblk tree probe failed for $d" >&2; exit 1; }
  kids_n=$(printf '%s\n' "$kids_out" | awk 'NF{n++} END{print n+0}')
  first_tok=$(printf '%s\n' "$kids_out" | awk 'NF{print $1; exit}')
  if (( kids_n != 1 )) || [[ $first_tok != "$devname" ]]; then
    echo "ABORT: $d is not a blank single-entry disk (rows=$kids_n first=$first_tok)" >&2; exit 1
  fi
done

if [[ $CHECK_ONLY == 1 ]]; then
  echo "GUARD_PASSED"
  exit 0
fi

sudo cp "$FSTAB_PATH" "${FSTAB_PATH}.bak.$(date +%Y%m%d%H%M%S)"
for p in $pairs; do
  dev="/dev/${p%%:*}"; mnt=$(normalize_mnt "${p#*:}"); part=$(partition_for "$dev")
  echo "=== $dev -> $mnt"
  sudo mkdir -p "$mnt"
  sudo parted -s "$dev" mklabel gpt
  sudo parted -s "$dev" mkpart primary ext4 0% 100%
  sudo partprobe "$dev"; sleep 2
  sudo mkfs.ext4 -q "$part"
  sudo mount "$part" "$mnt"
  uuid=$(sudo blkid -s UUID -o value "$part")
  [[ -n $uuid ]] || { echo "ABORT: failed to obtain UUID for $part" >&2; exit 1; }
  printf 'UUID=%s %s ext4 defaults,nofail 0 2\n' "$uuid" "$mnt" | sudo tee -a "$FSTAB_PATH" >/dev/null
  sudo chown root:root "$mnt"; sudo chmod 777 "$mnt"
done
sudo systemctl daemon-reload
echo "=== result"; lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT "${DEVS[@]}"; df -hT "${MNTS[@]}"
sudo findmnt --verify 2>&1 | tail -2
