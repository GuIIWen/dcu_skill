#!/bin/bash
# 自动安装 docker CE，重试 5 次，接受网络波动。配置 data-root 和内网 registry。
# 幂等：已装且版本 ≥24 则跳过安装，只更新 daemon.json、重启并验证 data-root 和 insecure-registries。
# 用法：DATA_ROOT=<用户确认的路径> [REGISTRY="host:port ..."] bash scripts/install_docker.sh
# REGISTRY 由用户提供；省略或设为空字符串时不新增仓库（已有配置仍保留）。
# 可选 DOCKER_INSTALL_URL 覆盖 Docker 安装脚本地址（默认 https://get.docker.com）。
set -euo pipefail
export LC_ALL=C
DR=${DATA_ROOT:?set DATA_ROOT, e.g. /data0/docker (confirmed with user)}
while [ "$DR" != "/" ] && [ "${DR%/}" != "$DR" ]; do DR="${DR%/}"; done
if [ "$DR" = "/" ] || [ "${DR#/}" = "$DR" ]; then
  echo "ABORT: DATA_ROOT must be a non-root absolute path (got: ${DATA_ROOT})" >&2; exit 2
fi
if [ "${ALLOW_ROOT_DATA_ROOT:-0}" != 1 ]; then
  probe_dir="$DR"
  while [ ! -e "$probe_dir" ] && [ "$probe_dir" != "/" ]; do
    probe_dir=$(dirname "$probe_dir")
  done
  dr_mnt=$(df -P "$probe_dir" 2>/dev/null | awk 'NR==2{print $NF}') || dr_mnt=""
  if [ -z "$dr_mnt" ]; then
    echo "ABORT: failed to probe filesystem mountpoint for DATA_ROOT=$DR (set ALLOW_ROOT_DATA_ROOT=1 to override after manual check)" >&2; exit 2
  fi
  if [ "$dr_mnt" = "/" ]; then
    echo "ABORT: DATA_ROOT=$DR resolves to root filesystem '/'; mount a data disk first or set ALLOW_ROOT_DATA_ROOT=1 explicitly" >&2; exit 2
  fi
fi
DAEMON_JSON="${DAEMON_JSON_PATH:-/etc/docker/daemon.json}"
REG=${REGISTRY-}
INSTALL_URL="${DOCKER_INSTALL_URL:-https://get.docker.com}"
INSTALL_SHA256="${DOCKER_INSTALL_SHA256:-}"
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

# 幂等判定：docker 已存在且版本 ≥24
skip_install=""
if command -v docker >/dev/null 2>&1; then
  v=$(docker --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1 || true)
  if [ -n "$v" ] && awk -v ver="$v" 'BEGIN{exit !(ver+0>=24)}'; then
    echo "docker $v already installed, skipping install step"
    skip_install=1
  fi
fi

if [ -z "$skip_install" ]; then
  ok=""
  for i in 1 2 3 4 5; do
    rm -f "$TMP_DIR/get-docker.sh"
    if curl -fsSL "$INSTALL_URL" -o "$TMP_DIR/get-docker.sh" && [ -s "$TMP_DIR/get-docker.sh" ]; then ok=1; break; fi
    echo "download try $i failed"; sleep 3
  done
  [ -n "$ok" ] || { echo "DOWNLOAD FAILED: $INSTALL_URL unreachable" >&2; exit 10; }
  if [ -n "$INSTALL_SHA256" ]; then
    act_sha=$(sha256sum "$TMP_DIR/get-docker.sh" | awk '{print $1}')
    if [ "$act_sha" != "$INSTALL_SHA256" ]; then
      echo "ABORT: get-docker.sh sha256 mismatch (actual=$act_sha expect=$INSTALL_SHA256)" >&2; exit 10
    fi
  fi
  echo "script downloaded: $(wc -c < "$TMP_DIR/get-docker.sh") bytes"
  inst=""
  for i in 1 2 3 4 5; do
    if sudo bash "$TMP_DIR/get-docker.sh" >"$TMP_DIR/docker-install.log" 2>&1; then inst=$i; break; fi
    echo "install try $i failed: $(tail -1 "$TMP_DIR/docker-install.log")"; sleep 5
  done
  [ -n "$inst" ] || { echo "INSTALL FAILED after 5 tries. last lines:" >&2; tail -6 "$TMP_DIR/docker-install.log" >&2; exit 11; }
  echo "docker installed on try $inst: $(sudo docker --version)"
  sudo usermod -aG docker "${USER:-$(id -un)}"
fi

# Docker 29 全新安装默认启用 containerd 镜像存储；探测失败时保守中止，绝不跳过保护。
if command -v docker >/dev/null 2>&1 && [ "${FORCE_SWITCH:-0}" != 1 ]; then
  drv_status=$(sudo docker info -f '{{.DriverStatus}}' 2>&1) || {
    echo "ABORT: docker info failed ($drv_status); cannot safely verify containerd snapshotter state (set FORCE_SWITCH=1 only after manual check)" >&2
    exit 13
  }
  if printf '%s' "$drv_status" | grep -q containerd.snapshotter; then
    imgs=$(sudo docker images -q 2>&1) || {
      echo "ABORT: docker images failed ($imgs); cannot verify whether containerd store holds images" >&2
      exit 13
    }
    if [ -n "$imgs" ]; then
      echo "ABORT: containerd image store holds images; switching hides them. Remove/save them first, then rerun with FORCE_SWITCH=1" >&2
      sudo docker images --format '  {{.Repository}}:{{.Tag}} {{.Size}}'
      exit 12
    fi
  fi
fi

sudo mkdir -p "$(dirname "$DAEMON_JSON")"
[ -f "$DAEMON_JSON" ] && sudo cp "$DAEMON_JSON" "${DAEMON_JSON}.bak.$(date +%Y%m%d%H%M%S)"
# 合并写入：保留已有的其他键；遇到损坏的非合法 JSON 时拒绝覆盖（fail closed），采用原子替换写入。
sudo DR="$DR" REG="$REG" DAEMON_JSON_PATH="$DAEMON_JSON" python3 - <<'PY'
import json, os, sys
p = os.environ.get('DAEMON_JSON_PATH', '/etc/docker/daemon.json')
if os.path.exists(p):
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
    except ValueError as exc:
        print(f"ABORT: existing {p} is invalid JSON ({exc}); refusing to overwrite", file=sys.stderr)
        sys.exit(14)
    if not isinstance(d, dict):
        print(f"ABORT: existing {p} root is not a JSON object; refusing to overwrite", file=sys.stderr)
        sys.exit(14)
else:
    d = {}
d['data-root'] = os.environ['DR']
features = d.get('features')
if features is None:
    features = {}
elif not isinstance(features, dict):
    print(f"ABORT: existing {p} features field is not a JSON object; refusing to overwrite", file=sys.stderr)
    sys.exit(14)
features['containerd-snapshotter'] = False
d['features'] = features
regs = os.environ['REG'].split()
if regs:
    d['insecure-registries'] = regs
tmp = f"{p}.{os.getpid()}.tmp"
with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(d, f, indent=2)
    f.write('\n')
os.replace(tmp, p)
PY
sudo python3 -m json.tool "$DAEMON_JSON" >/dev/null && echo "daemon.json valid"
sudo systemctl daemon-reload
sudo systemctl restart docker
sudo systemctl enable docker >/dev/null 2>&1 || true
echo "=== verify"
sudo systemctl is-active docker
act_driver=$(sudo docker info -f '{{.Driver}}')
act_root=$(sudo docker info -f '{{.DockerRootDir}}')
echo "DockerRootDir=$act_root Driver=$act_driver"
if [ "$act_root" != "$DR" ]; then
  echo "ABORT: effective DockerRootDir ($act_root) != requested DATA_ROOT ($DR)" >&2; exit 15
fi
if [ "$act_driver" != "overlay2" ] && [ "${ALLOW_NON_OVERLAY2:-0}" != 1 ]; then
  echo "ABORT: storage driver is '$act_driver' (expected overlay2); images may NOT use data-root" >&2; exit 15
fi
ls -d "$DR" 2>&1 | head -1
df -h "$DR" 2>&1 | tail -1
