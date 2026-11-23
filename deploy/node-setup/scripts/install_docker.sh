#!/bin/bash
# 自动安装 docker CE，重试 5 次，接受网络波动。配置 data-root 和内网 registry。
# 幂等：已装且版本 ≥24 则跳过安装，只更新 daemon.json、重启并验证 data-root 和 insecure-registries。
# 用法：DATA_ROOT=<用户确认的路径> [REGISTRY="host:port ..."] bash scripts/install_docker.sh
# REGISTRY 由用户提供；省略或设为空字符串时不新增仓库（已有配置仍保留）。
# 可选 DOCKER_INSTALL_URL 覆盖 Docker 安装脚本地址（默认 https://get.docker.com）。
set -e
DR=${DATA_ROOT:?set DATA_ROOT, e.g. /data0/docker (confirmed with user)}
REG=${REGISTRY-}
INSTALL_URL="${DOCKER_INSTALL_URL:-https://get.docker.com}"

# 幂等判定：docker 已存在且版本 ≥24
if command -v docker >/dev/null 2>&1; then
  v=$(docker --version 2>/dev/null | grep -oP '\d+\.\d+' | head -1)
  if [ -n "$v" ] && awk "BEGIN{exit !($v>=24)}"; then
    echo "docker $v already installed, skipping install step"
    skip_install=1
  fi
fi

if [ -z "$skip_install" ]; then
  cd /tmp
  ok=""
  for i in 1 2 3 4 5; do
    rm -f get-docker.sh
    if curl -fsSL "$INSTALL_URL" -o get-docker.sh && [ -s get-docker.sh ]; then ok=1; break; fi
    echo "download try $i failed"; sleep 3
  done
  [ -n "$ok" ] || { echo "DOWNLOAD FAILED: $INSTALL_URL unreachable"; exit 10; }
  echo "script downloaded: $(wc -c < get-docker.sh) bytes"
  inst=""
  for i in 1 2 3 4 5; do
    if sudo bash get-docker.sh >/tmp/docker-install.log 2>&1; then inst=$i; break; fi
    echo "install try $i failed: $(tail -1 /tmp/docker-install.log)"; sleep 5
  done
  [ -n "$inst" ] || { echo "INSTALL FAILED after 5 tries. last lines:"; tail -6 /tmp/docker-install.log; exit 11; }
  echo "docker installed on try $inst: $(sudo docker --version)"
  sudo usermod -aG docker "${USER:-$(id -un)}"
  rm -f /tmp/get-docker.sh
fi

# Docker 29 全新安装默认启用 containerd 镜像存储，此时 data-root 管不到镜像层（层在 /var/lib/containerd，占系统盘）。
# 所以 daemon.json 里关掉 containerd-snapshotter，让镜像回到 data-root。
# 已在 containerd 存储里有镜像时，关掉会让这些镜像"消失"（数据还在 /var/lib/containerd），需要用户确认后设 FORCE_SWITCH=1，
# 并在切换前自行 docker rmi（或 save 备份）、切换后重新 pull。
if command -v docker >/dev/null 2>&1 && sudo docker info -f '{{.DriverStatus}}' 2>/dev/null | grep -q containerd.snapshotter \
   && [ -n "$(sudo docker images -q 2>/dev/null)" ] && [ "${FORCE_SWITCH:-0}" != 1 ]; then
  echo "ABORT: containerd image store holds images; switching hides them. Remove/save them first, then rerun with FORCE_SWITCH=1"
  sudo docker images --format '  {{.Repository}}:{{.Tag}} {{.Size}}'
  exit 12
fi

sudo mkdir -p /etc/docker
[ -f /etc/docker/daemon.json ] && sudo cp /etc/docker/daemon.json /etc/docker/daemon.json.bak.$(date +%Y%m%d%H%M%S)
# 合并写入：保留已有的其他键，只设 data-root、features 和显式指定的 registry
sudo DR="$DR" REG="$REG" python3 - <<'PY'
import json, os
p = os.environ.get('DAEMON_JSON_PATH', '/etc/docker/daemon.json')
try:
    with open(p, encoding='utf-8') as f:
        d = json.load(f)
    if not isinstance(d, dict):
        d = {}
except (FileNotFoundError, ValueError):
    d = {}
d['data-root'] = os.environ['DR']
features = d.get('features')
if not isinstance(features, dict):
    features = {}
features['containerd-snapshotter'] = False
d['features'] = features
regs = os.environ['REG'].split()
if regs:
    d['insecure-registries'] = regs
with open(p, 'w', encoding='utf-8') as f:
    json.dump(d, f, indent=2)
    f.write('\n')
PY
python3 -m json.tool /etc/docker/daemon.json >/dev/null && echo "daemon.json valid"
sudo systemctl daemon-reload
sudo systemctl restart docker
sudo systemctl enable docker >/dev/null 2>&1 || true
echo "=== verify"
sudo systemctl is-active docker
sudo docker info 2>/dev/null | grep -E "Docker Root Dir|Server Version|Storage Driver|Insecure Registries" -A2 || true
# Storage Driver 应为 overlay2；若仍是 overlayfs（containerd snapshotter），说明 features 没生效，镜像会占系统盘
sudo docker info -f '{{.Driver}}' | grep -qx overlay2 || echo "WARN: storage driver is not overlay2, images will NOT use data-root"
cat /etc/docker/daemon.json
ls -d "$DR" 2>&1 | head -1
df -h "$DR" 2>&1 | tail -1
