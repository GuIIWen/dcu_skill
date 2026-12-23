#!/bin/bash
# 后台安装海光 DCU 驱动 (.run)。装驱动要几分钟到十几分钟（含 VBIOS 烧录），所以用 nohup 放后台，立刻返回，之后轮询日志。
# 用法：RUN_FILE=/path/to/rock-<version>.run bash scripts/install_driver.sh
#   RUN_FILE  必填，驱动 .run 的绝对路径（来自用户给的文件，不猜）
#   WORK_DIR  可选，日志和中间脚本放哪，默认 .run 所在目录
# 幂等：同一个 .run 已有日志且含 EXIT_CODE_DRIVER=0 则不重复装；已有同名进程在跑则不重复起。
# 轮询：tail -n 3 <WORK_DIR>/install_drv.log ；完成标志是日志里出现 EXIT_CODE_DRIVER=<n>。
set -euo pipefail
export LC_ALL=C
RUN=${RUN_FILE:?set RUN_FILE to the absolute path of the driver .run}
[ -f "$RUN" ] || { echo "ABORT: $RUN not found" >&2; exit 1; }
RUN_SHA256=$(sha256sum "$RUN" | awk '{print $1}')
if [ -n "${EXPECTED_SHA256:-}" ] && [ "$RUN_SHA256" != "$EXPECTED_SHA256" ]; then
  echo "ABORT: RUN_FILE sha256 mismatch (actual=$RUN_SHA256 expect=$EXPECTED_SHA256)" >&2; exit 1
fi
WD=${WORK_DIR:-$(dirname "$RUN")}
LOG="$WD/install_drv.log"
STAMP="$WD/install_drv.done.sha256"

if [ -f "$STAMP" ] && [ "$(cat "$STAMP" 2>/dev/null)" = "$RUN_SHA256" ] && [ -f "$LOG" ] && grep -q '^EXIT_CODE_DRIVER=0$' "$LOG"; then
  echo "SKIP: driver package (sha256=$RUN_SHA256) already installed. Reboot may still be pending."; exit 0
fi
if pgrep -f '[i]nstall_drv_.*\.sh' >/dev/null 2>&1; then
  echo "SKIP: a driver install is already running"; exit 0
fi

chmod +x "$RUN"
umask 077
RUNNER=$(mktemp "$WD/install_drv_${RUN_SHA256:0:12}.XXXXXX.sh")
{
  printf '#!/usr/bin/env bash\nset -uo pipefail\nexport LC_ALL=C\n'
  printf 'cd %q || { echo "EXIT_CODE_DRIVER=2"; exit 2; }\n' "$WD"
  printf 'echo "RUN_SHA256=%s"\n' "$RUN_SHA256"
  printf 'sudo apt-get update || { echo "ABORT: apt-get update failed"; echo "EXIT_CODE_DRIVER=2"; exit 2; }\n'
  printf 'sudo DEBIAN_FRONTEND=noninteractive apt-get install -y cmake plocate || { echo "ABORT: apt-get install prereqs failed"; echo "EXIT_CODE_DRIVER=2"; exit 2; }\n'
  printf 'cmake --version || { echo "ABORT: cmake unavailable after install"; echo "EXIT_CODE_DRIVER=2"; exit 2; }\n'
  printf 'sudo %q -A\n' "$RUN"
  printf 'rc=$?\n'
  printf 'echo "EXIT_CODE_DRIVER=$rc"\n'
  printf 'if [ "$rc" -eq 0 ]; then printf "%%s\\n" %q > %q; fi\n' "$RUN_SHA256" "$STAMP"
  printf 'exit "$rc"\n'
} > "$RUNNER"
chmod 700 "$RUNNER"
nohup bash "$RUNNER" > "$LOG" 2>&1 &
sleep 2
echo "started pid $!, sha256=$RUN_SHA256, log: $LOG"
