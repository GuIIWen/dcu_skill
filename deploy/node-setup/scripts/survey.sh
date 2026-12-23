#!/bin/bash
# 只读勘察：不改磁盘、不改配置、不装东西。输出 KEY=VALUE 行和 "## 小节"，供 node-setup skill 判断。
# 用法：经任意连接方式在节点上执行，如 ssh <host> 'bash -s' < scripts/survey.sh，或上传后 bash scripts/survey.sh。
export LC_ALL=C
SYS_BLOCK_ROOT="${SYS_BLOCK_ROOT:-/sys/block}"
. /etc/os-release 2>/dev/null
echo "OS=${PRETTY_NAME:-unknown}"
echo "KERNEL=$(uname -r)"
echo "USER=$(id -un) GROUPS=$(id -nG | tr ' ' ',')"
if sudo -n true 2>/dev/null; then echo "SUDO=nopasswd"; else echo "SUDO=no"; fi
echo "ROOT_SRC=$(findmnt -no SOURCE / 2>/dev/null || echo unknown)"
df_out=$(df -Ph / 2>/dev/null); df_rc=$?
if [ "$df_rc" -eq 0 ] && root_avail=$(printf '%s\n' "$df_out" | awk 'NR==2 && NF>=5 {print $4 " (use " $5 ")"}') && [ -n "$root_avail" ]; then
  echo "ROOT_AVAIL=$root_avail"
else
  echo "ROOT_AVAIL=UNKNOWN"
fi
echo "ULIMIT_MEMLOCK=$(ulimit -l 2>/dev/null || echo unknown) (current_shell_only)"

echo "## lsblk"
lsblk -o NAME,SIZE,TYPE,FSTYPE,PTTYPE,UUID,MOUNTPOINT,MODEL 2>&1

echo "## fstab (redacted)"
awk '!/^[[:space:]]*(#|$)/ { gsub(/password=[^,[:space:]]+/, "password=<REDACTED>"); gsub(/:\/\/[^\/:@[:space:]]+:[^\/@[:space:]]+@/, "://<REDACTED>@"); print }' /etc/fstab 2>/dev/null || echo "FSTAB=UNKNOWN"

echo "## mounts"
df -hT -x tmpfs -x devtmpfs -x squashfs -x overlay 2>/dev/null

echo "## blank disk detection"
# 空白盘 = 整盘无子分区、无文件系统、无分区表、未挂载、无 holders 且非根盘；任何探测失败（含根盘探测失败）一律记 UNKNOWN_DISK，绝不放行格式化。
root_probe_ok=1
root_probe_reason=""
root_src=$(findmnt -no SOURCE / 2>/dev/null); root_findmnt_rc=$?
root_ancestors=" "
if [ "$root_findmnt_rc" -ne 0 ] || [ -z "$root_src" ]; then
  root_probe_ok=0
  root_probe_reason="root_findmnt_failed(rc=$root_findmnt_rc)"
else
  root_ancestors=" $root_src "
  root_queue=("$root_src")
  q_idx=0
  while [ "$q_idx" -lt "${#root_queue[@]}" ] && [ "$q_idx" -lt 64 ]; do
    cur_r="${root_queue[$q_idx]}"
    q_idx=$((q_idx + 1))
    pk_out=$(lsblk -no PKNAME "$cur_r" 2>/dev/null); pk_rc=$?
    if [ "$pk_rc" -ne 0 ]; then
      root_probe_ok=0
      root_probe_reason="root_pkname_failed(rc=$pk_rc)"
      break
    fi
    while IFS= read -r pk_line; do
      pk_tok=$(printf '%s' "$pk_line" | awk 'NF{print $1; exit}')
      [ -z "$pk_tok" ] && continue
      next_r="/dev/$pk_tok"
      case "$root_ancestors" in
        *" $next_r "*) ;;
        *) root_ancestors="${root_ancestors}${next_r} "; root_queue+=("$next_r") ;;
      esac
    done <<< "$pk_out"
  done
fi
lsblk_list=$(lsblk -dnpo NAME,TYPE 2>/dev/null); lsblk_list_rc=$?
if [ "$lsblk_list_rc" -eq 0 ]; then
  disks=$(printf '%s\n' "$lsblk_list" | awk '$2=="disk"{print $1}')
  for d in $disks; do
    kids_out=$(lsblk -nr "$d" 2>/dev/null); kids_rc=$?
    fs=$(lsblk -dno FSTYPE "$d" 2>/dev/null); fs_rc=$?
    pt=$(lsblk -dno PTTYPE "$d" 2>/dev/null); pt_rc=$?
    mp=$(lsblk -dno MOUNTPOINT "$d" 2>/dev/null); mp_rc=$?
    sz_raw=$(lsblk -dno SIZE "$d" 2>/dev/null); sz_rc=$?
    md_raw=$(lsblk -dno MODEL "$d" 2>/dev/null); md_rc=$?
    sz=$(printf '%s' "$sz_raw" | xargs 2>/dev/null || true)
    md=$(printf '%s' "$md_raw" | xargs 2>/dev/null || true)
    kids=$(printf '%s\n' "$kids_out" | awk 'NF{n++} END{print n+0}')
    holders=""
    holders_rc=0
    holders_missing=0
    base_d=$(basename "$d")
    if [ -d "$SYS_BLOCK_ROOT/$base_d/holders" ]; then
      holders=$(ls -A "$SYS_BLOCK_ROOT/$base_d/holders" 2>/dev/null); holders_rc=$?
    else
      holders_missing=1
    fi
    if [ "$kids_rc" -ne 0 ] || [ "$fs_rc" -ne 0 ] || [ "$pt_rc" -ne 0 ] || [ "$mp_rc" -ne 0 ] || [ "$sz_rc" -ne 0 ] || [ "$md_rc" -ne 0 ] || [ "$holders_rc" -ne 0 ] || [ "$kids" -lt 1 ] || [ -z "$sz" ]; then
      echo "UNKNOWN_DISK=$d reason=probe_failed(rc=$kids_rc/$fs_rc/$pt_rc/$mp_rc/$sz_rc/$md_rc/$holders_rc)"
    elif [ "$root_probe_ok" -eq 1 ] && case "$root_ancestors" in *" $d "*) true ;; *) false ;; esac; then
      echo "USED_DISK=$d size=$sz model=$md reason=root_disk"
    elif [ -n "$holders" ]; then
      echo "USED_DISK=$d size=$sz model=$md holders=$holders"
    elif [ "$kids" -eq 1 ] && [ -z "$fs" ] && [ -z "$pt" ] && [ -z "$mp" ]; then
      if [ "$holders_missing" -eq 1 ]; then
        echo "UNKNOWN_DISK=$d size=$sz model=$md reason=holders_dir_missing"
      elif [ "$root_probe_ok" -ne 1 ]; then
        echo "UNKNOWN_DISK=$d size=$sz model=$md reason=$root_probe_reason"
      else
        echo "BLANK_DISK=$d size=$sz model=$md"
      fi
    else
      echo "USED_DISK=$d size=$sz model=$md children=$((kids-1)) fstype=${fs:--} pttype=${pt:--}"
    fi
  done
else
  echo "UNKNOWN_DISK=all reason=lsblk_failed"
fi

echo "## docker"
if command -v docker >/dev/null 2>&1; then
  echo "DOCKER_BIN=$(docker --version 2>&1)"
  echo "DOCKER_ACTIVE=$(systemctl is-active docker 2>&1) ENABLED=$(systemctl is-enabled docker 2>&1)"
  echo "DOCKER_ROOT=$(sudo -n docker info -f '{{.DockerRootDir}}' 2>&1 | head -1)"
  echo "DOCKER_CONTAINERS=$(sudo -n docker ps -aq 2>/dev/null | wc -l) IMAGES=$(sudo -n docker images -q 2>/dev/null | wc -l)"
  echo "DAEMON_JSON_SUMMARY:"
  if [ -r /etc/docker/daemon.json ] && command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json; d=json.load(open("/etc/docker/daemon.json")); print(json.dumps({k:d.get(k) for k in ("data-root","storage-driver","features","insecure-registries") if k in d}, ensure_ascii=False))' 2>&1 || echo "DAEMON_JSON=parse_error"
  elif [ -e /etc/docker/daemon.json ]; then
    echo "DAEMON_JSON=present_unreadable_or_no_python3"
  else
    echo "DAEMON_JSON=absent"
  fi
  echo "DOCKER_GROUP_MEMBER=$(id -nG | tr ' ' '\n' | grep -cx docker)"
else
  echo "DOCKER_BIN=none"
fi
echo "DOCKER_APT_SRC=$(ls /etc/apt/sources.list.d 2>/dev/null | grep -i docker | tr '\n' ' ')"
if timeout 8 curl -fsSI -o /dev/null https://download.docker.com/linux/ubuntu/gpg 2>/dev/null; then
  echo "NET_DOCKER_COM=ok"; else echo "NET_DOCKER_COM=unreachable"; fi

echo "## driver (Hygon DCU)"
# 0b40 = Co-processor 类，1d94 = Hygon；不能只按厂商数，PCI bridge 等也是 1d94
echo "HCU_PCI_COUNT=$(lspci -d 1d94::0b40 2>/dev/null | wc -l)"
echo "HYHAL_DIR=$([ -d /opt/hyhal ] && echo yes || echo no)"
echo "HYCU_MODULE=$(lsmod | grep -c '^hycu')"
if [ -f /opt/hyhal/env.sh ]; then
  . /opt/hyhal/env.sh 2>/dev/null
  echo "HYSMI_CARDS=$(timeout 30 hy-smi 2>/dev/null | grep -cE '^[0-9]+ ')"
else
  echo "HYSMI_CARDS=n/a"
fi
echo "BUILD_TOOLS: cmake=$(command -v cmake >/dev/null && echo yes || echo no) plocate=$(command -v locate >/dev/null && echo yes || echo no) gcc=$(command -v gcc >/dev/null && echo yes || echo no)"
echo "HEADERS=$([ -d /lib/modules/$(uname -r)/build ] && echo yes || echo no)"
if [ -e /dev/kfd ]; then
  kfd_rw="no"
  [ -r /dev/kfd ] && [ -w /dev/kfd ] && kfd_rw="rw_ok"
  echo "DEV_KFD=$(ls -ld /dev/kfd | awk '{print $1,$3,$4}') current_user_access=$kfd_rw"
else
  echo "DEV_KFD=missing"
fi
if [ -d /dev/dri ]; then
  render_nodes=$(ls /dev/dri/renderD* 2>/dev/null | wc -l)
  render_rw=$(for r in /dev/dri/renderD*; do [ -r "$r" ] && [ -w "$r" ] && echo ok; done 2>/dev/null | wc -l)
  echo "DEV_DRI=$(ls -ld /dev/dri | awk '{print $1,$3,$4}') render_nodes=$render_nodes current_user_rw=$render_rw"
else
  echo "DEV_DRI=missing"
fi
