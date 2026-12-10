# dcu_skill

Hygon DCU 节点初始化、SGLang PD 推理部署、精度排障与实验评测的 Agent Skill 套件（Claude Code / Codex 通用）；`dcu_skill` 本身不是单个 skill，而是按工作流组织的独立技能包集合。需要操作远端节点的 skill 均通过用户提供的连接适配器执行（SSH、跳板机、Ansible、Kubernetes exec/cp、[remote-linux MCP](https://github.com/GuIIWen/remote-mcp) 或人工执行），不要求安装特定工具。

`sglang-pd-deploy` 以内部 `das/SkillHub` 的 `skills/sglang-pd-deploy/` 为主版本，本目录以其运行文件为基础，补充本地的 Mooncake Store 独立开关、TBO 解耦与 PD 参数耦合校验、单机实例校验拦截及离线单测。其余 8 个 skill 在本仓库维护。

## 技能总览

| 目录 | skill 名 | 分组 | 单测 | 作用 |
|---|---|---|---|---|
| [`deploy/node-setup/`](deploy/node-setup) | `node-setup` | `dcu` | ✅ | 全新 Ubuntu + DCU 节点初始化：勘察、挂盘、装 docker、装海光 DCU 驱动 |
| [`inference/sglang-pd-deploy/`](inference/sglang-pd-deploy) | `sglang-pd-deploy` | `dcu` | ✅ | 部署、重启、停止与验收 SGLang PD 分离推理服务（xPyD + Mooncake + sglang_router） |
| [`inference/precision-triage/`](inference/precision-triage) | `precision-triage` | `dcu` / `generic` | — | 精度问题定性、固定输入重放、契约与路径核验及归层定责，含跨平台/跨仓库与参数分支对照 |
| [`inference/prefix-cache-probe/`](inference/prefix-cache-probe) | `prefix-cache-probe` | `eval` / `generic` | ✅ | 在 OpenAI 兼容端点上探测前缀缓存行为，支持 `--from-plan` 直读 PD 计划与多端点对照 |
| [`eval/aider-benchmark/`](eval/aider-benchmark) | `aider-benchmark` | `eval` / `generic` | ✅ | 在容器内搭建并运行 aider polyglot benchmark，含参数模板、结果汇总与单请求循环复现 |
| [`eval/swe-bench-run/`](eval/swe-bench-run) | `swe-bench-run` | `eval` / `generic` | ✅ | SWE-bench Pro V2 / Harbor 环境准备、镜像站映射与批量下载、agent/网关组合与验收 |
| [`eval/experiment-manifest/`](eval/experiment-manifest) | `experiment-manifest` | `eval` / `generic` | ✅ | 记录本轮实际运行条件、证据定位与可比性；支持从 `plan.json` 直接生成 `declared` 清单 |
| [`eval/regression-evidence/`](eval/regression-evidence) | `regression-evidence` | `eval` / `generic` | ✅ | 核验目标路径触发和断言证据，区分 `PASS` / `FAIL` / `INCONCLUSIVE`，防假通过 |
| [`eval/token-ledger/`](eval/token-ledger) | `token-ledger` | `eval` / `generic` | ✅ | 从请求记录统计 Token、缓存、重试及覆盖缺口；含 Claude Code 轨迹适配与前缀缺口分解 |

## 端到端工作流与场景路由

```mermaid
flowchart LR
  N["1. 新节点初始化<br/>node-setup"] --> D["2. 部署 PD 服务<br/>sglang-pd-deploy"]
  D -- "plan.json / params.json" --> P["3a. 在线缓存探针<br/>prefix-cache-probe --from-plan"]
  D -- "plan.json / params.json" --> M["3b. 记录运行条件<br/>experiment-manifest from_pd_plan.py"]
  D --> B["3c. 批量评测<br/>aider-benchmark / swe-bench-run"]
  B -- "轨迹与请求日志" --> L["4a. Token 与前缀缺口账本<br/>token-ledger"]
  B -- "异常样本" --> T["4b. 精度定性与定位<br/>precision-triage"]
  P --> R["5. 回归验收判定<br/>regression-evidence"]
  M --> R
  L --> R
  T --> R
```

| 你当前的任务 | 首选 skill | 常见下游交接 |
|---|---|---|
| 拿到空白 Ubuntu + DCU 机器准备环境 | `node-setup` | 节点就绪后用 `sglang-pd-deploy` 部署推理服务 |
| 启动/切版本/关 Mooncake Store 或 MTP 的 PD 服务 | `sglang-pd-deploy` | 渲染出的 `plan.json`/`params.json` 可直接传给 `prefix-cache-probe --from-plan` 和 `experiment-manifest` |
| 怀疑前缀缓存未命中或两平台未缓存输入差距大 | `prefix-cache-probe` + `token-ledger` | 在线行为看 `cache_probe.py`，离线轨迹分解看 `prefix_gap.py` |
| 跑代码基准评测（Polyglot / SWE-bench Pro） | `aider-benchmark` / `swe-bench-run` | 评测条件用 `experiment-manifest` 冻结，用量用 `token-ledger` 对账 |
| 发现乱码、提前 EOS、输出变长或跨平台分数回归 | `precision-triage` | DCU 专项从 [DCU/HCU 参考](inference/precision-triage/references/dcu-hcu.md) 选首轮最小对照，按需交 `experiment-manifest` / `regression-evidence` / `token-ledger` |
| 判断测试集/回归用例是否真的触发且无假通过 | `regression-evidence` | 整理证据 JSON 后跑 `scripts/verdict.py` 输出 `PASS`/`FAIL`/`INCONCLUSIVE` |

全部 9 个包均支持独立安装；精度/性能交付也可直接使用 [定位记录](inference/precision-triage/assets/diagnosis-template.md)、[精度报告](eval/experiment-manifest/assets/accuracy-template.md) 或 [性能报告](eval/experiment-manifest/assets/performance-template.md)。

## 前置依赖

- `node-setup`、`sglang-pd-deploy`、`aider-benchmark`、`swe-bench-run`：用户自备连接适配器（执行命令、上传文件、读日志与退出码），凭据由适配器管理，不强制安装特定 MCP。
- `scripts/manage.py` 及 `prefix-cache-probe`、`token-ledger`、`aider-benchmark`、`experiment-manifest`、`regression-evidence` 脚本：Python >= 3.8，纯标准库。
- `inference/sglang-pd-deploy/scripts/render.py` 与 `eval/swe-bench-run/scripts/*.py`：本机 Python >= 3.11，纯标准库。
- 节点初始化与 PD 推理部署目标机：Ubuntu + 海光 DCU + Docker CE（评测执行节点不要求本地有 DCU；SWE-bench 要求见 [harbor-setup.md](eval/swe-bench-run/references/harbor-setup.md)）。

## 安装、升级与自检

推荐使用跨平台标准库工具 [scripts/manage.py](scripts/manage.py)（Windows / Linux / macOS 通用）：

```bash
# 查看全部技能与分组
python scripts/manage.py list

# 预览安装（默认安装到 ~/.claude/skills 与 ~/.agents/skills，并自动清理旧版迁移残留）
python scripts/manage.py install --dry-run

# 安装全部技能 / 仅 DCU 组 / 仅评测与诊断组 / 指定单个技能
python scripts/manage.py install --profile all
python scripts/manage.py install --profile dcu
python scripts/manage.py install --profile eval
python scripts/manage.py install --skill sglang-pd-deploy --skill prefix-cache-probe

# 仓库规范自检（frontmatter、openai.yaml、README 覆盖、断链、LF 行尾符、Python 语法、个人脱敏）
python scripts/manage.py check

# 一键运行全仓全部离线单元测试（无需网络和真机）
python scripts/manage.py test
```

> 升级提示：`scripts/manage.py install` 默认会在复制完新文件后自动清理目标目录中的历史迁移残留（`sglang-pd-deploy` 根目录旧脚本/模板、`node-setup` 根目录旧 `.sh`、`aider-benchmark` 旧 `configs/` 与 `repro/`）；如需保留旧文件可加 `--no-clean-legacy`。若以前装在 `~/.codex/skills`，可通过 `--target ~/.codex/skills` 统一更新并避免同名多版本并存。

安装完成后直接用自然语言触发，例如“初始化这台新节点”“按 `deploy.toml` 部署 sglang 1P1D”“用 `plan.json` 探测前缀缓存”。

---

## deploy/node-setup（`node-setup`）：节点初始化

流程：`scripts/survey.sh` 勘察 → 挂盘 → 装 docker → 装 DCU 驱动 → 收尾（重启前需确认）。

| 文件 | 说明 |
|---|---|
| [SKILL.md](deploy/node-setup/SKILL.md) | 流程、确认关口与局限 |
| `scripts/survey.sh` | 只读勘察：空白盘、sudo、docker、驱动、网络 |
| `scripts/setup_mount.sh` | 格式化并挂载空白盘（UUID + `nofail`，备份 fstab） |
| `scripts/install_docker.sh` | 安装 docker，合并写 `daemon.json`，改 `data-root`，关闭 `containerd-snapshotter` |
| `scripts/install_driver.sh` | 安装海光 DCU 驱动（`.run` 文件，后台运行，日志轮询） |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

要点：先勘察后动手；脚本幂等；分区/格式化/改 fstab/装驱动（含 VBIOS 烧录）/重启均需用户明确确认；内网仓库通过 `REGISTRY` 显式提供。局限见 [SKILL.md](deploy/node-setup/SKILL.md)。离线测试：`python scripts/manage.py test --skill node-setup`。

## inference/sglang-pd-deploy（`sglang-pd-deploy`）：SGLang PD 分离部署

流程：`deploy.toml` → `scripts/render.py` 渲染 → 卡检查与预检 → **关口 1 方案确认** → 后台拉镜像与一次性镜像工具检查 → **关口 2 最终参数 JSON 确认** → 建容器并上传 → 连续启动至验收完成。

| 文件 | 说明 |
|---|---|
| [SKILL.md](inference/sglang-pd-deploy/SKILL.md) | 适用范围、硬性关口、主流程与验收判据 |
| [assets/deploy.example.toml](inference/sglang-pd-deploy/assets/deploy.example.toml) | 脱敏部署清单模板（默认 1P1D、每实例 8 卡、两台节点） |
| [assets/deepep-config.json](inference/sglang-pd-deploy/assets/deepep-config.json) | 默认 DeepEP 配置 |
| `scripts/render.py` | 拓扑展开、单机实例校验、生成脚本、`plan.md`、`params.md`、`params.json`、`plan.json` |
| [references/features.md](inference/sglang-pd-deploy/references/features.md) | CPU HiCache、Mooncake Store、MTP 开关、PD 传输、默认模型 profile 与日志判别 |
| [references/execution-and-adapter.md](inference/sglang-pd-deploy/references/execution-and-adapter.md) | 连接适配器契约、主流程/子 agent 分工与 `deploy.params.json` 编辑规则 |
| [references/troubleshooting.md](inference/sglang-pd-deploy/references/troubleshooting.md) | 清理推理 cache、停服/重启与常见故障排查表 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

快速渲染：

```bash
cp inference/sglang-pd-deploy/assets/deploy.example.toml deploy.toml
python inference/sglang-pd-deploy/scripts/render.py deploy.toml
```

要点：所有命令均取自 `plan.json`；`hicache=true, mooncake=false` 保留 CPU HiCache 与 PD 传输并关闭 L3 Store；`render.py` 在校验阶段直接拒绝未验证的跨节点配置；参数确认必须在对话中以 JSON 完整展示最终值。离线测试：`python scripts/manage.py test --skill sglang-pd-deploy`。

## inference/precision-triage（`precision-triage`）：精度问题定性与定位

流程：从单条异常样本入手 → 区分外部配置/服务/解析/正常波动与计算正确性异常（`EXTERNAL` / `COMPUTE_EVIDENCE` / `UNRESOLVED` / `WITHIN_MEASURED_VARIATION`）→ 固定输入重放 → 证明实际路径与写回契约 → 定位首个分歧 → 单变量验证、归层定责与分层验收。

| 文件 | 说明 |
|---|---|
| [SKILL.md](inference/precision-triage/SKILL.md) | 入口分流、计算定位六步法与最小交付标准 |
| [references/dcu-hcu.md](inference/precision-triage/references/dcu-hcu.md) | Hygon DCU/HCU 专项：最小运行信息、厂商私有路径、融合开关二分与工具选择 |
| [references/cross-platform-parity.md](inference/precision-triage/references/cross-platform-parity.md) | DCU/NV 等跨平台对照准入、条件对齐与跨生态/跨仓库源码溯源 |
| [references/parameter-effects.md](inference/precision-triage/references/parameter-effects.md) | 部署与生成参数反查方法 |
| [references/replay-and-comparison.md](inference/precision-triage/references/replay-and-comparison.md) | 固定输入重放、写回/别名契约探针、logits/张量误差口径与比较方法 |
| [references/case-evidence.md](inference/precision-triage/references/case-evidence.md) | 历史案例线索与结论边界 |
| [assets/diagnosis-template.md](inference/precision-triage/assets/diagnosis-template.md) | 可按需删减的精度定位记录模板 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

## inference/prefix-cache-probe（`prefix-cache-probe`）：前缀缓存探针

流程：确认端点可用且已授权 → 默认预览计划 → `--execute` 发送（repeat / append / mid / gen / session）→ 读对照表。

| 文件 | 说明 |
|---|---|
| [SKILL.md](inference/prefix-cache-probe/SKILL.md) | 用途、执行前检查、解读和交付 |
| `scripts/cache_probe.py` | 探针脚本，支持 `--endpoint` 或 `--from-plan [NAME=]plan.json`，默认预览 |
| [references/cases.md](inference/prefix-cache-probe/references/cases.md) | 历史观测，不作为判定依据 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

要点：单端点默认约 20 次请求；`cached_tokens` 缺失记 `UNKNOWN` 不当 0；使用 `--from-plan` 时自动读取 `plan.json` 的 `router.url`、`served_model_name` 及同目录 `params.json` 的 `page-size`；离线轨迹缺口分解配合 `token-ledger` 的 `prefix_gap.py`。离线测试：`python scripts/manage.py test --skill prefix-cache-probe`。

## eval/aider-benchmark（`aider-benchmark`）：Aider Polyglot 评测

流程：确认现状 → 准备镜像（`docker load` 或从头构建）→ 起容器 → 跑 benchmark → 汇总结果 → 按需用单请求复现思考阶段重复循环。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/aider-benchmark/SKILL.md) | 通用流程、容器与安全边界、局限说明 |
| [references/params.md](eval/aider-benchmark/references/params.md) | 通用参数、YAML 模板、三层超时/重试机制与 `litellm` 价格表说明 |
| [references/case-notes.md](eval/aider-benchmark/references/case-notes.md) | DeepSeek-V4 + SGLang 0.5.18 历史观测与本地补丁记录（非通用默认值） |
| `scripts/install_toolchains.sh` | 容器内装 go / rust / java / cmake 并预置 gradle 8.7（幂等，镜像源按需通过环境变量覆盖） |
| `scripts/run_container.sh` | 起 `aider_run` 容器，强制显式传入 `AIDER_DIR` 与 `OPENAI_API_BASE` |
| `scripts/summarize_results.py` | 汇总结果目录，支持 `--vs` 逐题对照与 `--tsv` 导出，口径与 `--stats` 一致 |
| `scripts/single_req.py` | 流式单请求复现工具，支持 `--preview`、`--model`、`--thinking`、`--api-key-env` |
| `assets/` | 脱敏模型设置模板（`model-settings*.example.yml`）与复现请求（`repro-spiral-matrix-lint-fix.json`） |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

要点：只在容器内跑；执行节点不要求本地有 DCU；三层超时（YAML `timeout`、`LONG_TIMEOUT`、`max_retries`）分开配置；统计超时数请数 `litellm.Timeout`。离线测试：`python scripts/manage.py test --skill aider-benchmark`。

## eval/swe-bench-run（`swe-bench-run`）：SWE-bench 测试

流程：固定题集与环境 → 生成镜像清单 → 预览/执行下载 → 验证 agent 与模型入口 → 小样本基线 → 指定矩阵 → 评分与 usage 对账（面向 Pro V2 / Harbor）。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/swe-bench-run/SKILL.md) | 执行入口、必要输入、常用命令与安全边界 |
| [references/harbor-setup.md](eval/swe-bench-run/references/harbor-setup.md) | 独立环境安装、Docker/Modal 选择和 oracle/nop 基线 |
| [references/images-and-proxy.md](eval/swe-bench-run/references/images-and-proxy.md) | 镜像站映射、网络出口和离线导入 |
| [references/agents-and-gateways.md](eval/swe-bench-run/references/agents-and-gateways.md) | Agent 与网关适配、streaming/thinking/工具往返核验 |
| [references/run-and-evidence.md](eval/swe-bench-run/references/run-and-evidence.md) | 运行矩阵、停止策略与结果/usage 验收 |
| `scripts/prepare_images.py`、`scripts/pull_images.py`、`scripts/run_subset.py` | 生成镜像清单、默认预览的批量拉取与精确选题启动器 |
| `assets/`、[references/litellm-legacy-hook.md](eval/swe-bench-run/references/litellm-legacy-hook.md)、[references/history-and-sources.md](eval/swe-bench-run/references/history-and-sources.md) | 历史 LiteLLM/DSV4 钩子与版本来源 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill swe-bench-run`（模拟 Docker 与真实 CLI 预览，不含真实镜像站拉取）。

## eval/experiment-manifest（`experiment-manifest`）：运行清单与可比性

流程：从配置、渲染产物、日志或快照整理影响复现与比较的运行条件，严格区分 `verified` / `declared` / `unknown` / `not_applicable`，输出条件差异表与可比性结论（`suitable_for_target_comparison` / `descriptive_only` / `insufficient_evidence`）。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/experiment-manifest/SKILL.md) | 清单采集原则与交付要求 |
| [references/manifest-contract.md](eval/experiment-manifest/references/manifest-contract.md) | `manifest v1` JSON 结构、证据等级与 `comparison.md` 判定口径 |
| `scripts/from_pd_plan.py` | 从 `sglang-pd-deploy` 的 `plan.json`/`params.json` 直接生成 `status=declared` 的 `manifest v1` JSON 并记录 SHA256 |
| [assets/accuracy-template.md](eval/experiment-manifest/assets/accuracy-template.md)、[assets/performance-template.md](eval/experiment-manifest/assets/performance-template.md) | 精度与性能实验报告排版模板 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

快速桥接：`python eval/experiment-manifest/scripts/from_pd_plan.py --plan build/<prefix>/plan.json --out manifest.json`。离线测试：`python scripts/manage.py test --skill experiment-manifest`。

## eval/regression-evidence（`regression-evidence`）：有证据的回归验收

流程：核对每条用例的目标路径触发次数、依赖观测信号的有效性与断言证据，严格按 `FAIL > INCONCLUSIVE > PASS` 判定，识别缺观测与假通过。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/regression-evidence/SKILL.md) | 审查流程、判定规则与交付要求 |
| [references/acceptance-contract.md](eval/regression-evidence/references/acceptance-contract.md) | 验收证据 v1 结构、单 case 与整套 suite 判定优先级 |
| `scripts/verdict.py` | 只读批量证据判定器（`PASS`=0、`FAIL`=1、`INCONCLUSIVE`/输入非法=2） |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill regression-evidence`。

## eval/token-ledger（`token-ledger`）：可追溯 Token 账本

流程：从调用日志或 Claude Code 会话轨迹生成逐请求累计用量快照，区分重复事件、流式增量快照与真实重试，输出汇总、覆盖缺口及多轮前缀缺口分解。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/token-ledger/SKILL.md) | 账本口径、缺失保留原则与脚本入口 |
| [references/ledger-contract.md](eval/token-ledger/references/ledger-contract.md) | 标准记录 v1、去重审计字段、OpenAI/Anthropic/normalized 口径与前缀缺口恒等式 |
| `scripts/adapt_claude_code.py` | 将 Claude Code 会话 transcript 转为标准记录，自动跳过恢复/分叉会话的重复副本 |
| `scripts/ledger.py` | 校验计数自洽并汇总输出 `requests.jsonl`、`trials.csv`、`summary.json` |
| `scripts/prefix_gap.py` | 将多轮未缓存输入分解为 `first` / `app` / `beyond` / `gap_page` / `gap_small` / `gap_big` 并做恒等式自校验 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill token-ledger`。
