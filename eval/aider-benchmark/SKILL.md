---
name: aider-benchmark
description: 通过用户提供的连接方式（SSH/跳板机/Ansible/Kubernetes exec/remote-linux MCP/人工执行等）在 Docker 容器里安装并运行 aider polyglot benchmark（225 道 Exercism 习题，cpp/go/java/javascript/python/rust），对接任意 OpenAI 兼容推理端点。覆盖镜像与工具链准备、容器启动、参数与超时配置、结果汇总，以及单请求复现思考阶段重复循环。当用户要搭建 aider benchmark 环境、跑 polyglot 评测、调参、汇总对照结果或排查超时/循环时使用。
---

# aider polyglot benchmark

面向 aider `5dc9490bb`（v0.86.3.dev53）自带的 `benchmark/benchmark.py` 与 polyglot-benchmark 数据集（225 题：cpp 26、go 39、java 47、javascript 49、python 34、rust 30）。执行节点只需要 Docker，不要求本地有加速卡；被测模型可以是任意 OpenAI 兼容推理服务。

本 skill 不依赖特定连接工具；开始前与用户确认一种连接适配器，提供命令执行（退出码/stdout/stderr）、文件上传（保持 UTF-8、LF）和文件读取能力即可。下文 `<SKILL>` 指本 skill 目录。通用参数与三层超时机制见 [参数与配置](references/params.md)；特定模型/引擎（如 DeepSeek-V4 + SGLang）的历史观测见 [历史观测](references/case-notes.md)，不作为通用默认值。

## 必须遵守

1. benchmark 会执行模型生成的代码，**只在容器内运行，不在宿主机运行**。
2. 开跑前确认目标推理服务空闲且已获授权（如后端提供负载端点，例如 sglang 的 `/get_load`，先确认 `num_reqs` 为 0）；不停、不改他人服务和容器。
3. 检查后台进程用 `pgrep -f '[b]enchmark.py <运行名>'` 或查结果文件，不用裸 `pgrep -f`（避免匹配到外层 shell）。
4. 长任务用 `docker exec -d ... setsid nohup ... &` 放后台，单次轮询控制在约 100 秒内；遇到短时连接中断等待后重试。
5. 容器内以 root 写出的结果目录删除可能需要 sudo；不随意删除历史结果。修改 `benchmark.py` 前先备份。
6. 起容器、`docker commit`、`docker load` 或改 Docker 配置前先告知用户；删容器、删镜像仅在用户明确要求时执行。API key 通过环境变量传入，不写入仓库或共享日志。

## 流程

### 1. 确认现状（只读）

- 镜像：`docker images aider_run`。
- 代码与数据集：确认用户提供的 `<AIDER_DIR>`（含 `benchmark/`）和 `<BENCH_DIR>/polyglot-benchmark`（六个语言目录）。
- 端点可达：`curl -fsS <OPENAI_API_BASE>/models`。
- **数据集常见坑**：
  - Java `gradlew`：若来自 Windows/zip 解压，可能带 CRLF 或缺少可执行位（运行报 127）。用 `head -1 gradlew | od -c` 和 `ls -l gradlew` 检查；修复思路为去 `\r` 并 `chmod +x`（**未在本仓库实测**，用前先在单题试跑）。
  - JS 依赖：若习题目录缺少 `node_modules` 且镜像内无 `/npm-install`，需在容器内对各 JS 习题目录补装依赖。

### 2. 准备镜像

- **快路径**：若用户已有预构建镜像 tar，可先校验哈希再 `docker load -i <tar>`（**未在新节点实测**）。
- **从头构建**（基础镜像 Ubuntu 22.04，例如 `buildpack-deps:jammy`，按需经用户镜像站拉取）：
  1. 启动基础容器并挂载 `<AIDER_DIR>:/aider`、`<BENCH_DIR>:/benchmarks`。
  2. 容器内安装 aider 与依赖：`python3 -m pip install -e /aider`（可传 `-i $PYPI_INDEX_URL`）以及 `pytest`、`lox`、`pandas`、`matplotlib`、`pillow`、`imgcat`（`pip install -e .[dev]` 未单独验证）。
  3. 解决属主告警：`git config --global --add safe.directory /aider`。
  4. 安装多语言工具链与预置 Gradle 8.7：容器内以 root 运行 `bash <SKILL>/scripts/install_toolchains.sh`（幂等；网络受限时可通过 `UBUNTU_MIRROR=...` 和 `GRADLE_ZIP_URL=...` 覆盖默认源）。
  5. 安装 Node 20（apt 默认版本过旧）：从官方 `nodejs.org`（或用户指定镜像）下载 `node-v20.x-linux-x64.tar.xz` 解压至 `/usr/local` 并验证 `node -v`。
  6. 确认工具版本后 `docker commit` 生成镜像，按需 `docker save`。

### 3. 启动容器

`AIDER_DIR` 和 `OPENAI_API_BASE` 必须由用户显式提供，不设默认路径或默认地址：

```bash
AIDER_DIR="/path/to/aider" \
OPENAI_API_BASE="http://<host>:<port>/v1" \
bash <SKILL>/scripts/run_container.sh
```

可选变量见 `scripts/run_container.sh` 头部（`AIDER_IMAGE`、`CONTAINER_NAME`、`BENCH_DIR`、`OPENAI_API_KEY`、`MEMORY`）。因 `docker commit` 不保留挂载与内存限制，必须通过该脚本带齐参数启动。

### 4. 运行 benchmark

先从 `<SKILL>/assets/model-settings.example.yml`（或 `model-settings-temp1.example.yml`）复制一份到工作目录，将 `<MODEL_NAME>` 替换为实际模型名（与 `--model openai/<MODEL_NAME>` 保持一致），再在 `<BENCH_DIR>` 下新建独立结果子目录：

```bash
mkdir -p <BENCH_DIR>/<子目录>
docker exec -d -w /aider <容器名> bash -lc "export AIDER_BENCHMARK_DIR=/benchmarks/<子目录> \
  OPENAI_API_BASE=<OPENAI_API_BASE> AIDER_OPENAI_API_BASE=<OPENAI_API_BASE> OPENAI_API_KEY=\${OPENAI_API_KEY:-EMPTY}; \
  setsid nohup ./benchmark/benchmark.py <运行名> --model openai/<MODEL_NAME> --edit-format diff \
  --threads 8 --tries 2 --num-tests 16 --reasoning-effort max \
  --read-model-settings /benchmarks/<子目录>/model-settings.yml \
  --exercises-dir /benchmarks/polyglot-benchmark --new > /benchmarks/<子目录>/bench.log 2>&1 < /dev/null &"
```

- 工作目录必须为 `/aider`；结果目录名 `<UTC 时间>--<运行名>` 使用 UTC 时间。
- `--new` 会复制整个数据集（百万级文件，主要是 `node_modules`），首个请求前等待数分钟属正常。
- `--num-tests N` 随机抽题；固定题集对照时改用 `--keywords` 精确列出 `语言/exercises/practice/习题名`（逗号分隔）。不加两者即全量 225 题。
- 新增自定义请求参数前，先用本地假服务抓取实际请求体，确认字段落入请求体或客户端配置（详见 [参数与配置](references/params.md)）。

### 5. 汇总与解读结果

```bash
python3 <SKILL>/scripts/summarize_results.py <结果目录>
python3 <SKILL>/scripts/summarize_results.py <目录A> --vs <目录B> --tsv diff.tsv
docker exec -w /aider <容器名> ./benchmark/benchmark.py --stats /benchmarks/<子目录>/<结果目录>
```

- `pass_rate_2` 是累计通过率（第 1 或第 2 次通过均计入）。
- 只有 `exception`、无 `tests_outcomes` 表示环境/工具链崩溃；汇总脚本会列出最后一行异常。
- **零 token 却通过**通常是起始代码本身可过测试（非模型贡献），汇总脚本会单独标出。
- 统计超时请数 `grep -c 'litellm.Timeout' bench.log`，不要直接数单词 `Timeout`（会混入语言测试框架的超时日志）。
- `benchmark.py` 固定使用非流式（`stream=False`），超时前无法看到中途输出。

### 6. 单请求复现思考循环

`<SKILL>/assets/repro-spiral-matrix-lint-fix.json` 是来自 `cpp/spiral-matrix` lint 修复轮次的脱敏多轮请求（不含固定模型名）。`scripts/single_req.py` 仅用标准库，可在宿主机直接运行；先 `--preview` 核对参数再发请求：

```bash
python3 <SKILL>/scripts/single_req.py <SKILL>/assets/repro-spiral-matrix-lint-fix.json \
  http://<host>:<port>/v1/chat/completions <输出前缀> \
  --model <MODEL_NAME> --timeout 1800 --thinking true --reasoning-effort max --preview
```

确认后去掉 `--preview` 执行（需鉴权时加 `--api-key-env <ENV_VAR>`）。脚本按固定间隔记录 `<前缀>.progress.tsv`，结束后输出 `.summary.json`、`.reasoning.txt`、`.content.txt` 和实际发出的 `.req.json`。循环特征通常表现为 `finish_reason` 非 `stop`、`.content.txt` 为空且 `.reasoning.txt` 反复输出同一语句。

## 局限

- 仅覆盖 aider `5dc9490bb` 的 `benchmark/benchmark.py` 与 polyglot-benchmark，不适用于其他版本或其他基准集。
- `docker load`、`gradlew` CRLF 修复、`pip install -e .[dev]` 一步装齐与 Node tarball 完整下载尚未在干净节点逐一实测。
- 思考模式开关因推理引擎而异：`assets/` 中的 `chat_template_kwargs.thinking` 仅适用于支持该字段的后端，其他后端需按接口文档修改 `extra_body` 或使用 `--extra-body`。
- 做跨次/跨服务对照前，务必核对服务端有效参数（并发、上下文长度、reasoning profile、投机解码开关等），避免混杂变量。
