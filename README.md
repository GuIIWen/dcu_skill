# dcu_skill

Hygon DCU 节点部署、推理排障和实验评测的 agent skill 集合（Claude Code / Codex 通用）；`dcu_skill` 本身不是一个 skill。需要操作远端节点的 skill 都通过用户提供的连接适配器执行（SSH、跳板机、Ansible、Kubernetes exec/cp、[remote-linux MCP](https://github.com/GuIIWen/remote-mcp) 或人工执行），不要求安装特定工具。

`sglang-pd-deploy` 以内部 `das/SkillHub` 的 `skills/sglang-pd-deploy/` 为主版本，本目录以其运行文件为基础，并同步本地的 Mooncake Store 独立开关。PD 通用版本在 SkillHub 维护，`skill-card.md` 等目录注册元数据由 SkillHub 管理。其余 skill 在本仓库维护。

| 目录 | skill 名 | 作用 |
|---|---|---|
| [`deploy/node-setup/`](deploy/node-setup) | `node-setup` | 全新 GPU/DCU 节点初始化：勘察、挂盘、装 docker、装海光 DCU 驱动 |
| [`inference/sglang-pd-deploy/`](inference/sglang-pd-deploy) | `sglang-pd-deploy` | 在节点上部署 sglang PD 分离推理服务（xPyD + mooncake + sglang_router） |
| [`inference/precision-triage/`](inference/precision-triage) | `precision-triage` | 精度问题定性、固定输入重放与路径核验，含 DCU/NV、版本和参数分支对照 |
| [`inference/prefix-cache-probe/`](inference/prefix-cache-probe) | `prefix-cache-probe` | 在 OpenAI 兼容端点上探测前缀缓存行为，支持多端点对照 |
| [`eval/aider-benchmark/`](eval/aider-benchmark) | `aider-benchmark` | 在容器里安装并运行 aider polyglot benchmark，对接任意 OpenAI 兼容推理服务；含参数模板、结果汇总、重复循环的单请求复现 |
| [`eval/swe-bench-run/`](eval/swe-bench-run) | `swe-bench-run` | SWE-bench Pro V2 / Harbor 环境准备、镜像站映射与批量下载、agent/网关组合、测试运行与验收 |
| [`eval/experiment-manifest/`](eval/experiment-manifest) | `experiment-manifest` | 记录本轮实际运行条件、证据位置和对照限制 |
| [`eval/regression-evidence/`](eval/regression-evidence) | `regression-evidence` | 核验目标路径触发和断言证据，区分通过、失败与不可判定 |
| [`eval/token-ledger/`](eval/token-ledger) | `token-ledger` | 从请求记录统计 Token、缓存、重试及覆盖缺口；含 Claude Code 轨迹适配器和前缀缺口分解 |

做 DCU 精度对照时，从 [DCU/HCU 专项参考](inference/precision-triage/references/dcu-hcu.md) 选首轮最小对照。只有需要额外整理运行条件、验收证据或用量时，才选用对应的通用 skill。四个包都支持独立安装；可直接填写[定位记录](inference/precision-triage/assets/diagnosis-template.md)、[精度报告](eval/experiment-manifest/assets/accuracy-template.md)或[性能报告](eval/experiment-manifest/assets/performance-template.md)。

## 前置依赖

- PD 部署、node-setup、aider-benchmark：提供能执行目标命令、上传文件、读取日志和退出码的连接适配器，不要求安装特定 MCP。连接凭据由适配器管理。选用 remote-linux MCP 时，其安装见 remote-mcp 仓库的 `remote-linux-mcp` skill。
- prefix-cache-probe、token-ledger、aider-benchmark 辅助脚本：Python >= 3.8，只用标准库。
- 节点初始化和推理部署：Ubuntu + 海光 DCU + docker CE。
- SWE-bench：使用现有 SSH/远端连接；执行节点的 Python、Docker/Modal 和 Harbor 要求见 [环境准备](eval/swe-bench-run/references/harbor-setup.md)，评测执行节点不要求有 DCU。
- `inference/sglang-pd-deploy/scripts/render.py` 需要本机 Python >= 3.11，可使用已有虚拟环境。

## 安装

在仓库根目录执行以下命令，复制实际 skill 目录的内容；目标目录名要和 `SKILL.md` 中的 `name` 一致。示例安装全部技能到 CC 的 `~/.claude/skills` 和 Codex 的 `~/.agents/skills`；只需要某个技能时，把循环的路径替换为表里对应的目录：

```bash
for skill_path in deploy/* inference/* eval/*; do
  [ -f "$skill_path/SKILL.md" ] || continue
  skill_name="${skill_path##*/}"
  for skill_root in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
    mkdir -p "$skill_root/$skill_name"
    cp -R "$skill_path/." "$skill_root/$skill_name/"
  done
done
```

升级前备份已有同名包。旧版包中已迁移的路径（`sglang-pd-deploy` 根目录的 `render.py` / `deploy.example.toml` / `deepep-config.json`、`node-setup` 根目录的 `*.sh`、`aider-benchmark` 的 `configs/` 与 `repro/`）现均统一到 `scripts/` 和 `assets/`；新文件复制完整后再清理旧路径残留。若以前装在 `~/.codex/skills`，选定一个 Codex 安装位置并迁移或更新，避免同名包保留不同版本。

之后直接用自然语言触发，例如“初始化这台新节点”“按 deploy.toml 部署 sglang 1P1D”。

## deploy/node-setup（node-setup）：节点初始化

流程：`scripts/survey.sh` 勘察 → 挂盘 → 装 docker → 装 DCU 驱动 → 收尾（重启前需确认）。

| 文件 | 说明 |
|---|---|
| `deploy/node-setup/SKILL.md` | 流程与规则 |
| `deploy/node-setup/scripts/survey.sh` | 只读勘察：空白盘、sudo、docker、驱动、网络 |
| `deploy/node-setup/scripts/setup_mount.sh` | 格式化并挂载空白盘（UUID + `nofail`，备份 fstab） |
| `deploy/node-setup/scripts/install_docker.sh` | 安装 docker，合并写 `daemon.json`，改 data-root，关闭 containerd-snapshotter |
| `deploy/node-setup/scripts/install_driver.sh` | 安装海光 DCU 驱动（`.run` 文件，后台运行，日志轮询） |
| `deploy/node-setup/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：

- 先勘察后动手；脚本幂等，重复运行安全。
- 分区、格式化、改 fstab、装驱动（含 VBIOS 烧录）、重启都需要用户明确确认。
- 盘名、挂载点、data-root、驱动版本都只是参考，以 survey 结果和用户指示为准。内网仓库通过 `REGISTRY` 显式提供；省略或为空时不新增仓库，已有配置保留。
- 局限：仅覆盖 Ubuntu + 海光 DCU + docker CE；部分分支（真实空白盘、ABORT 路径）未在真机验证，详见 `deploy/node-setup/SKILL.md`。

离线测试可在 skill 目录运行 `python -B -m unittest discover -s scripts/tests -v`（覆盖脚本语法、`daemon.json` 合并逻辑与脱敏检查）。

## inference/sglang-pd-deploy（sglang-pd-deploy）：sglang PD 分离部署

流程：填写 `deploy.toml` → `scripts/render.py` 渲染 → 卡检查与预检 → 用户确认方案 → 镜像及工具检查 → 用户确认最终 env/args → 建容器、上传 → 启动已启用的组件 → 验收。使用子 agent 时由它执行当前授权阶段，主流程审核关键结果；也可单流程执行，保持相同顺序和两道确认。

| 文件 | 说明 |
|---|---|
| `inference/sglang-pd-deploy/SKILL.md` | 流程与规则 |
| `inference/sglang-pd-deploy/assets/deploy.example.toml` | 脱敏的部署清单模板（默认 1P1D、每实例 8 卡、两台节点） |
| `inference/sglang-pd-deploy/assets/deepep-config.json` | 默认 deepep 配置 |
| `inference/sglang-pd-deploy/scripts/render.py` | 展开拓扑，校验，生成脚本、`plan.md`、`params.md`、`params.json`、`plan.json` |
| `inference/sglang-pd-deploy/references/features.md` | CPU HiCache、Mooncake Store 和 MTP 开关，PD 传输、默认模型 profile 与日志判断 |
| `inference/sglang-pd-deploy/agents/openai.yaml` | skill 展示信息与调用提示 |

快速使用：

```bash
cp inference/sglang-pd-deploy/assets/deploy.example.toml deploy.toml   # 按场景填写节点、镜像、目录
python inference/sglang-pd-deploy/scripts/render.py deploy.toml      # 生成 plan.md / params.json 等
```

要点：

- 所有启动命令都取自 `plan.json`，不手拼；改参数就改 `deploy.toml` 后重新渲染。
- `[features]` 默认启用 `hicache`、`mooncake` 和 `mtp`。修改后重新渲染。必须在对话中以 JSON 展示完整最终 env/args、功能移除清单及 Mooncake/router 状态和命令，再取得确认；文件路径和表格仅作辅助，不能代替 JSON 展示。
- 要保留 CPU HiCache 并关闭 L3 Store，设置 `hicache=true`、`mooncake=false`。关闭 HiCache 也会关闭 Store。两种情况下均保留 Mooncake Transfer Engine 用于 PD KV 传输。
- `KV Cache is allocated` 是普通 GPU KV 内存池日志，关闭 HiCache 后仍会出现；核对实际 `enable_hierarchical_cache=False` 和当前镜像的 `hicache_attached=False` 判断开关。
- Prefill/Decode 默认包含 `--json-model-override-args '{"dsv4_reasoning_effort_profile":"official"}'`，已有配置需显式合并该键。
- 服务只在容器内运行；未经确认不执行任何写操作，不删容器，不动 docker 配置。
- 可切换的只有模型（`[model]`）和 sglang 版本（`[image]`）；模板默认值是 DeepSeek-V4-Flash + sglang 0.5.18，换模型后 env / args 需自行调整。
- 局限：仅支持 sglang PD 分离、单机实例（每个实例在一台节点内），多机 TP / EP 暂不支持。

## inference/prefix-cache-probe（prefix-cache-probe）：前缀缓存探针

流程：确认端点可用且已授权 → 预览计划 → `--execute` 发送 → 读对照表。用例：重复、追加、中途截断、复用生成 token、多轮会话。

| 文件 | 说明 |
|---|---|
| `inference/prefix-cache-probe/SKILL.md` | 用途、执行前检查、解读和交付 |
| `inference/prefix-cache-probe/scripts/cache_probe.py` | 探针脚本，chat/completions 两种接口，默认预览，加 `--execute` 发送 |
| `inference/prefix-cache-probe/references/cases.md` | 历史观测，不作为判定依据 |
| `inference/prefix-cache-probe/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：

- 默认参数下每个端点约 20 次请求；共享服务上不要加大批量。
- `--page` 按引擎的 page/block 大小设置；`cached_tokens` 缺失记为 UNKNOWN，不当 0。
- 结论只适用于本次的 page、api、模板和版本；区分引擎行为和模板行为时用 `--api completions` 对照。
- 离线轨迹的未缓存输入分解用 token-ledger 的 `prefix_gap.py`。

测试可在 skill 目录运行 `python -B -m unittest discover -s scripts/tests -v`，使用本地假服务，不访问网络。

## eval/aider-benchmark（aider-benchmark）：aider polyglot benchmark 的安装与测试

流程：确认现状 → 准备镜像（`docker load` 或从头构建，含工具链安装脚本）→ 起容器 → 跑 benchmark → 汇总结果 → 需要时用单请求复现“思考阶段重复循环”。

| 文件 | 说明 |
|---|---|
| `eval/aider-benchmark/SKILL.md` | 流程与规则 |
| `eval/aider-benchmark/references/params.md` | 通用参数配置：benchmark 命令行、YAML 模板、三层超时与重试、temperature、`litellm` 价格表 |
| `eval/aider-benchmark/references/case-notes.md` | DeepSeek-V4 + SGLang 0.5.18 历史观测与本地改动记录（非通用默认值） |
| `eval/aider-benchmark/scripts/install_toolchains.sh` | 容器内装 go / rust / java / cmake 并预置 gradle 8.7（幂等，镜像源按需通过环境变量覆盖） |
| `eval/aider-benchmark/scripts/run_container.sh` | 用 `aider_run` 镜像起容器，带齐挂载和内存限制 |
| `eval/aider-benchmark/scripts/summarize_results.py` | 汇总结果目录，可两次运行逐题对照；口径与官方 `--stats` 一致 |
| `eval/aider-benchmark/scripts/single_req.py` | 单个流式请求，支持 `--preview`、`--model`、`--thinking`、`--api-key-env`，用于复现重复循环 |
| `eval/aider-benchmark/assets/` | 脱敏的模型设置模板（`model-settings.example.yml`、`model-settings-temp1.example.yml`）与复现请求（`repro-spiral-matrix-lint-fix.json`） |
| `eval/aider-benchmark/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：

- benchmark 会执行模型生成的代码，只在容器里跑；执行节点不要求本地有 DCU，对接任意 OpenAI 兼容端点即可。起任务前确认服务空闲，不动别人的服务和容器。
- 启动容器必须显式提供 `AIDER_DIR` 和 `OPENAI_API_BASE`，例如 `AIDER_DIR="/path/to/aider" OPENAI_API_BASE="http://<host>:<port>/v1" bash eval/aider-benchmark/scripts/run_container.sh`；节点、模型和个人路径均不作为默认值。
- 超时有三层：请求超时（yml `timeout`）、失败后重试几次（`benchmark.py` 的 `LONG_TIMEOUT`）、openai 客户端自带重试（yml `max_retries`），不要混。
- 统计超时数要数异常名 `litellm.Timeout`，不要数单词 `Timeout`。
- 局限：只覆盖 aider `5dc9490bb` 的 `benchmark/benchmark.py` 和 polyglot-benchmark；`docker load` 路径、数据集 `gradlew` 的修复命令等没有实测的部分，在 SKILL.md 里逐条标注。

离线测试可在 skill 目录运行 `python -B -m unittest discover -s scripts/tests -v`（使用本地假服务，不访问网络）。

## eval/swe-bench-run（swe-bench-run）：SWE-bench 测试

流程：固定题集与环境 → 生成镜像清单 → 预览/执行下载 → 验证 agent 与模型入口 → 小样本基线 → 指定矩阵 → 评分和 usage 对账。脚本面向 Pro V2 / Harbor；其它数据集版本按对应 harness 调整。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/swe-bench-run/SKILL.md) | 执行入口、必要输入和常用命令 |
| [references/harbor-setup.md](eval/swe-bench-run/references/harbor-setup.md) | 独立环境安装、Docker/Modal 选择和 oracle/nop 基线 |
| [references/images-and-proxy.md](eval/swe-bench-run/references/images-and-proxy.md) | 镜像站映射、网络出口和离线导入 |
| `scripts/prepare_images.py` | 从 task 配置生成准确镜像清单，可 inspect 本地镜像 |
| `scripts/pull_images.py` | 默认预览；指定 registry 映射后可批量拉取、恢复官方 tag、有限重试并跳过已有镜像 |
| `scripts/run_subset.py` | 精确选题的 Harbor 启动器，默认预览，加 `--execute` 执行 |
| `references/agents-and-gateways.md`、`references/run-and-evidence.md` | Agent/API 适配、运行矩阵、停止和结果验收 |
| `assets/`、`references/litellm-legacy-hook.md` | 历史 LiteLLM / DSV4 固定 max 钩子及适用边界 |

镜像下载流程有标准库测试，可在 skill 目录运行 `python -B -m unittest discover -s scripts/tests -v`。当前自动验证覆盖模拟 Docker 和真实 CLI 预览，未包含真实镜像站拉取。
