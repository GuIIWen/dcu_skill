#!/usr/bin/env bash
# 用 aider_run 镜像起 benchmark 容器。
# docker commit 不会保存挂载点和内存限制，所以每次起容器都要带上这些参数。
# 镜像里没有 aider 本体（editable 安装，只有指向 /aider 的 .pth）和数据集，必须挂载。
set -euo pipefail

IMAGE="${AIDER_IMAGE:-aider_run:latest}"
NAME="${CONTAINER_NAME:-aider_run_c}"
AIDER_DIR="${AIDER_DIR:?set AIDER_DIR to the host aider repository}"  # 必填；默认只读挂载，防止模型生成代码改写宿主源码
BENCH_DIR="${BENCH_DIR:-${AIDER_DIR}/tmp.benchmarks}"     # 习题数据集 polyglot-benchmark + 结果目录
RESULTS_DIR="${RESULTS_DIR:-}"                             # 可选：独立可写结果卷；设置后 BENCH_DIR 亦按只读挂载以隔离基线
AIDER_MOUNT_MODE=":ro"
[ "${AIDER_MOUNT_RW:-0}" = "1" ] && AIDER_MOUNT_MODE=""
API_BASE="${OPENAI_API_BASE:?set OPENAI_API_BASE to the confirmed service URL, ending in /v1}"
API_KEY="${OPENAI_API_KEY:-EMPTY}"
MEM="${MEMORY:-12g}"

[ -d "${AIDER_DIR}/benchmark" ] || { echo "AIDER_DIR 下没有 benchmark/: ${AIDER_DIR}" >&2; exit 1; }
[ -d "${BENCH_DIR}/polyglot-benchmark" ] || echo "WARN: ${BENCH_DIR}/polyglot-benchmark 不存在，跑 benchmark 前先放数据集" >&2
docker image inspect "${IMAGE}" >/dev/null 2>&1 || { echo "镜像不存在: ${IMAGE}（docker load -i <tar> 或重新构建）" >&2; exit 1; }
if docker ps -a --format '{{.Names}}' | grep -qx "${NAME}"; then
  echo "容器 ${NAME} 已存在，不覆盖: 用 docker start ${NAME}，或换 CONTAINER_NAME" >&2; exit 1
fi

MOUNT_ARGS=(-v "${AIDER_DIR}:/aider${AIDER_MOUNT_MODE}")
BENCH_OUT_ENV="/benchmarks"
if [ -n "${RESULTS_DIR}" ]; then
  mkdir -p "${RESULTS_DIR}"
  MOUNT_ARGS+=(-v "${BENCH_DIR}:/benchmarks:ro" -v "${RESULTS_DIR}:/results")
  BENCH_OUT_ENV="/results"
else
  MOUNT_ARGS+=(-v "${BENCH_DIR}:/benchmarks")
fi
if [ "${API_KEY}" != "EMPTY" ] && [ -z "${RESULTS_DIR}" ]; then
  echo "WARN: 容器同时携带非空 OPENAI_API_KEY 与可写 BENCH_DIR；建议设置独立 RESULTS_DIR 使基线数据只读并避免凭据与不受信任代码共处" >&2
fi

docker run -itd --name "${NAME}" \
  --memory="${MEM}" --memory-swap="${MEM}" \
  "${MOUNT_ARGS[@]}" \
  -e OPENAI_API_KEY="${API_KEY}" \
  -e OPENAI_API_BASE="${API_BASE}" \
  -e AIDER_OPENAI_API_BASE="${API_BASE}" \
  -e AIDER_DOCKER=1 \
  -e AIDER_BENCHMARK_DIR="${BENCH_OUT_ENV}" \
  -w /aider \
  "${IMAGE}" bash

echo "容器 ${NAME} 已启动。检查:"
docker exec "${NAME}" python3 -c 'import aider, sys; print("aider:", aider.__file__)'
