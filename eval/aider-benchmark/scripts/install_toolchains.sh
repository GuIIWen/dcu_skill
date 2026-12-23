#!/usr/bin/env bash
# 在容器内以 root 运行：安装 polyglot benchmark 需要的非 Python 工具链（go / rust / java / cmake），并预置 gradle 8.7。
# 基础镜像：Ubuntu 22.04（例如 buildpack-deps:jammy）。幂等，重复运行安全。
#
# 可选镜像加速环境变量（默认不改 apt 源、默认走官方 gradle 地址）：
#   UBUNTU_MIRROR   例如 http://mirrors.tuna.tsinghua.edu.cn/ubuntu
#   GRADLE_ZIP_URL  例如 https://mirrors.cloud.tencent.com/gradle/gradle-8.7-bin.zip
set -euo pipefail

UBUNTU_MIRROR="${UBUNTU_MIRROR:-}"
# 习题里 gradle/wrapper/gradle-wrapper.properties 写的地址；wrapper 用它的 md5 决定缓存目录名
WRAPPER_URL="https://services.gradle.org/distributions/gradle-8.7-bin.zip"
GRADLE_ZIP_URL="${GRADLE_ZIP_URL:-${WRAPPER_URL}}"

if [ -n "${UBUNTU_MIRROR}" ] && grep -qE 'archive\.ubuntu\.com|security\.ubuntu\.com' /etc/apt/sources.list 2>/dev/null; then
  cp -n /etc/apt/sources.list /etc/apt/sources.list.bak_orig
  sed -i -E "s#https?://(archive|security)\.ubuntu\.com/ubuntu#${UBUNTU_MIRROR}#g" /etc/apt/sources.list
fi

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  python3 golang-go cargo rustc default-jdk-headless cmake unzip curl ca-certificates

HASH=$(python3 - "$WRAPPER_URL" <<'PY'
import hashlib, sys
n = int(hashlib.md5(sys.argv[1].encode()).hexdigest(), 16)
a = "0123456789abcdefghijklmnopqrstuvwxyz"
s = ""
while n:
    n, r = divmod(n, 36)
    s = a[r] + s
print(s)
PY
)
D="/root/.gradle/wrapper/dists/gradle-8.7-bin/${HASH}"
GRADLE_ZIP_SHA256="${GRADLE_ZIP_SHA256:-}"
if [ ! -f "${D}/gradle-8.7-bin.zip.ok" ]; then
  TMP_DL=$(mktemp -d)
  trap 'rm -rf "$TMP_DL"' EXIT
  curl -fL --retry 3 -o "${TMP_DL}/gradle-8.7-bin.zip" "${GRADLE_ZIP_URL}"
  if [ -n "${GRADLE_ZIP_SHA256}" ]; then
    act_sha=$(sha256sum "${TMP_DL}/gradle-8.7-bin.zip" | awk '{print $1}')
    if [ "${act_sha}" != "${GRADLE_ZIP_SHA256}" ]; then
      echo "ABORT: gradle-8.7-bin.zip sha256 mismatch (actual=${act_sha} expect=${GRADLE_ZIP_SHA256})" >&2
      exit 1
    fi
  fi
  mkdir -p "${D}"
  mv "${TMP_DL}/gradle-8.7-bin.zip" "${D}/gradle-8.7-bin.zip"
  (cd "${D}" && unzip -q -o gradle-8.7-bin.zip && touch gradle-8.7-bin.zip.ok)
fi

echo "---- installed"
go version
rustc --version
cargo --version
java -version 2>&1 | head -1
cmake --version | head -1
echo "gradle dist dir: ${D}"
ls "${D}"
