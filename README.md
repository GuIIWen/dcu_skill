# dcu_skill

Hygon DCU 节点初始化、推理部署（灵活探索与 SGLang PD 模板）、精度排障与实验评测的 Agent Skill 套件；`dcu_skill` 本身不是单个 skill，而是按四阶段工作流组织的独立技能包集合。需要操作远端节点的 skill 均通过用户提供的连接适配器执行（SSH、跳板机、Ansible、Kubernetes exec/cp、[remote-linux MCP](https://github.com/GuIIWen/remote-mcp) 或人工执行），不要求安装特定工具。

```bash
# 30 秒上手：查看全部 10 个技能与分组，并预览安装（只读，不改动任何文件）
python scripts/manage.py list
python scripts/manage.py install --dry-run
```

`sglang-pd-deploy` 以内部 `das/SkillHub` 的 `skills/sglang-pd-deploy/` 为主版本，本目录以其运行文件为基础，补充本地的 Mooncake Store 独立开关、TBO 解耦与 PD 参数耦合校验、场景门槛校验、定向停服验收、单机实例校验拦截及离线单测。其余 9 个 skill 在本仓库维护；归属、分层、版本与可见性边界统一登记在 [registry.json](registry.json)。

## 技能总览（按工作流阶段选型）

| 阶段 | 目录 | skill 名 | 验证类型 | 作用 |
|---|---|---|---|---|
| 1. 装机 | [`deploy/node-setup/`](deploy/node-setup) | `node-setup` | 脚本单测 | 全新 Ubuntu + DCU 节点初始化：勘察（含 memlock/设备权限/盘余量）、挂盘、装 docker、装海光 DCU 驱动 |
| 2. 部署 | [`inference/dcu-serve-deploy/`](inference/dcu-serve-deploy) | `dcu-serve-deploy` | 脚本单测 | 灵活约束型 DCU 推理部署与调优（覆盖 vLLM、非 PD、单实例跨节点 TP/EP、新模型与高频 A/B 调参），守住场景门槛、卡检查、容量核验与定向释卡 |
| 2. 部署 | [`inference/sglang-pd-deploy/`](inference/sglang-pd-deploy) | `sglang-pd-deploy` | 脚本单测 | 模板驱动的标准化 SGLang PD 分离部署、重启、停止与验收（单机或多节点，每个 P/D 实例完整落在单台机器，xPyD + Mooncake + sglang_router） |
| 3. 观测与评测 | [`inference/prefix-cache-probe/`](inference/prefix-cache-probe) | `prefix-cache-probe` | 脚本单测 | 在 OpenAI 兼容端点上探测前缀缓存行为，支持 `--from-plan` 直读 `plan.json`（自动发现同目录 `params.json`）或 `--from-record` 直读 `deploy_record.json` |
| 3. 观测与评测 | [`eval/aider-benchmark/`](eval/aider-benchmark) | `aider-benchmark` | 脚本单测 | 在容器内搭建并运行 aider polyglot benchmark，含参数模板、结果汇总与单请求循环复现 |
| 3. 观测与评测 | [`eval/swe-bench-run/`](eval/swe-bench-run) | `swe-bench-run` | 脚本单测 | SWE-bench Pro V2 / Harbor 环境准备、镜像站映射与批量下载、agent/网关组合与验收 |
| 4. 归因与验收 | [`inference/precision-triage/`](inference/precision-triage) | `precision-triage` | 契约自检 | 精度问题定性、固定输入重放、契约与路径核验及归层定责，含跨平台/跨仓库与参数分支对照 |
| 4. 归因与验收 | [`eval/experiment-manifest/`](eval/experiment-manifest) | `experiment-manifest` | 脚本单测 | 记录本轮实际运行条件、目标场景门槛与可比性（部署后建初版、评测中补证、验收时核对），含防历史反填校验器与 `plan.json`/`deploy_record.json` 桥接 |
| 4. 归因与验收 | [`eval/regression-evidence/`](eval/regression-evidence) | `regression-evidence` | 脚本单测 | 核验目标路径与场景门槛触发、断言证据及对照可比性（可选 `--manifest` 交叉校验），区分 `PASS` / `FAIL` / `INCONCLUSIVE`，防假通过 |
| 4. 归因与验收 | [`eval/token-ledger/`](eval/token-ledger) | `token-ledger` | 脚本单测 | 从请求记录统计 Token、缓存、重试及覆盖缺口；含 Claude Code 轨迹适配与前缀缺口分解 |

## 端到端工作流与场景路由

```mermaid
flowchart LR
  N["1. 装机<br/>node-setup"] --> D1["2. 灵活探索部署<br/>dcu-serve-deploy"]
  N --> D2["2. 标准 PD 模板部署<br/>sglang-pd-deploy"]
  D1 -- "deploy_record.json" --> P["3. 在线缓存探针<br/>prefix-cache-probe"]
  D2 -- "plan.json（同目录 params.json 自动附带）" --> P
  D1 --> B["3. 批量评测<br/>aider-benchmark / swe-bench-run"]
  D2 --> B
  D1 -- "deploy_record.json" --> M["4. 运行清单与可比性<br/>experiment-manifest<br/>（部署后建初版，评测中补证，验收时使用）"]
  D2 -- "plan.json（可选 --params params.json）" --> M
  B -- "轨迹与请求日志" --> L["4. Token 与前缀缺口账本<br/>token-ledger"]
  B -- "异常样本" --> T["4. 精度定性与定位<br/>precision-triage"]
  P --> R["4. 回归验收判定<br/>regression-evidence"]
  M -- "--manifest 交叉核验" --> R
  L --> R
  T --> R
```

| 你当前的任务 | 首选 skill | 常见下游交接 |
|---|---|---|
| 拿到空白 Ubuntu + DCU 机器准备环境 | `node-setup` | 节点就绪后用 `dcu-serve-deploy` 或 `sglang-pd-deploy` 部署推理服务 |
| 单个实例跨节点 TP/EP、vLLM、非 PD（TP/DP/EP）、新模型适配或高频 A/B 调优 | `dcu-serve-deploy` | 落盘脚本、[HIL 清单](inference/dcu-serve-deploy/assets/deploy-checklist.md) 与独立交接文件 [deploy_record.json](inference/dcu-serve-deploy/assets/deploy-record.example.json) 可直接传给 `experiment-manifest` / `prefix-cache-probe` |
| 单机或多节点标准 SGLang PD 分离交付（每个 P/D 实例完整落在单台机器，走 `deploy.toml` 模板与两道硬关口） | `sglang-pd-deploy` | 独立入口为 `plan.json`（同目录 `params.json` 为自动发现的补充参数文件），可直接传给 `prefix-cache-probe --from-plan` 和 `experiment-manifest` |
| 怀疑前缀缓存未命中或两平台未缓存输入差距大 | `prefix-cache-probe` + `token-ledger` | 在线行为看 `cache_probe.py`，离线轨迹分解看 `prefix_gap.py` |
| 跑代码基准评测（Polyglot / SWE-bench Pro） | `aider-benchmark` / `swe-bench-run` | 评测条件用 `experiment-manifest` 冻结，用量用 `token-ledger` 对账 |
| 发现乱码、提前 EOS、输出变长或跨平台分数回归 | `precision-triage` | DCU 专项从 [DCU/HCU 参考](inference/precision-triage/references/dcu-hcu.md) 选首轮最小对照，按需交 `experiment-manifest` / `regression-evidence` / `token-ledger` |
| 判断测试集/压测/回归用例是否真的覆盖目标场景且无假通过 | `regression-evidence` | 整理证据 JSON 后跑 `scripts/verdict.py [--manifest manifest.json]` 输出 `PASS`/`FAIL`/`INCONCLUSIVE` |

全部 10 个包均支持独立安装（`scripts/manage.py install` 会随每个独立技能包附带根 `LICENSE`，`export-manifest` 摘要同步覆盖实际交付的 `LICENSE`）；精度/性能/部署交付也可直接使用 [定位记录](inference/precision-triage/assets/diagnosis-template.md)、[HIL 部署清单](inference/dcu-serve-deploy/assets/deploy-checklist.md)、[精度报告](eval/experiment-manifest/assets/accuracy-template.md) 或 [性能报告](eval/experiment-manifest/assets/performance-template.md)。

## 前置依赖

- `node-setup`、`dcu-serve-deploy`、`sglang-pd-deploy`、`aider-benchmark`、`swe-bench-run`：用户自备连接适配器（执行命令、上传文件、读日志与退出码），凭据由适配器管理，不强制安装特定 MCP。
- `scripts/manage.py` 及 `prefix-cache-probe`、`token-ledger`、`aider-benchmark`、`experiment-manifest`、`regression-evidence` 脚本：Python >= 3.10，纯标准库。
- `inference/sglang-pd-deploy/scripts/render.py` 与 `eval/swe-bench-run/scripts/*.py`：本机 Python >= 3.11，纯标准库。
- 节点初始化与 PD 推理部署目标机：Ubuntu + 海光 DCU + Docker CE（评测执行节点不要求本地有 DCU；SWE-bench 要求见 [harbor-setup.md](eval/swe-bench-run/references/harbor-setup.md)）。

## 安装、升级与自检

推荐使用跨平台标准库工具 [scripts/manage.py](scripts/manage.py)（Windows / Linux / macOS 通用）：

```bash
# 查看全部技能与各 profile 归属（可按 --profile 过滤）
python scripts/manage.py list
python scripts/manage.py list --profile core

# 预览安装（默认安装到 ~/.claude/skills 与 ~/.agents/skills，并自动清理旧版迁移残留）
python scripts/manage.py install --dry-run

# 安装全部技能 / 常驻核心层(core=7) / 按需领域层(domain=3) / DCU 运维部署(dcu=4) / 评测与账本(eval=6) / 硬件无关全集(generic=eval+precision-triage=7) / 指定单个技能
python scripts/manage.py install --profile all
python scripts/manage.py install --profile core
python scripts/manage.py install --profile domain
python scripts/manage.py install --profile dcu
python scripts/manage.py install --profile eval
python scripts/manage.py install --profile generic
python scripts/manage.py install --skill dcu-serve-deploy --skill prefix-cache-probe

# 仓库规范自检（frontmatter、registry.json、openai.yaml、README 覆盖、全仓断链、LF 行尾符、Python 语法、脱敏）
python scripts/manage.py check

# 导出带 SHA-256 摘要的机器可读技能清单（用于与远端运行副本核对漂移）
python scripts/manage.py export-manifest

# 一键运行全仓全部离线单元测试（无需网络和真机）
python scripts/manage.py test
```

> 升级提示：`scripts/manage.py install` 默认会在复制完新文件后自动清理目标目录中的历史迁移残留（`sglang-pd-deploy` 根目录旧脚本/模板、`node-setup` 根目录旧 `.sh`、`aider-benchmark` 旧 `configs/` 与 `repro/`）；如需保留旧文件可加 `--no-clean-legacy`。若以前装在 `~/.codex/skills`，可通过 `--target ~/.codex/skills` 统一更新并避免同名多版本并存。

安装完成后直接用自然语言触发，例如“初始化这台新节点”“在 DCU 上用 vLLM/SGLang 灵活部署 256K 推理服务并做释卡验收”“按 `deploy.toml` 部署 sglang 1P1D”“用 `plan.json` 或 `deploy_record.json` 探测前缀缓存”。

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

## inference/dcu-serve-deploy（`dcu-serve-deploy`）：DCU 灵活推理部署与约束护栏

流程：定用途分级与最低场景门槛（`smoke` / `target`、`min_context_length`）→ `scripts/check_cards.sh` 与宿主机只读预检 → 构造落盘脚本并经 HIL 轻量确认（迭代高亮 diff）→ 后台启动与三判据轮询 → 日志容量核验（`context_len` / KV Cache `#tokens`）与功能验收 → `scripts/verify_release.sh` 定向停服与释卡验收。

| 文件 | 说明 |
|---|---|
| [SKILL.md](inference/dcu-serve-deploy/SKILL.md) | 适用范围、与 `sglang-pd-deploy` 互斥路由、六条硬约束与执行流程 |
| [references/engine-guardrails.md](inference/dcu-serve-deploy/references/engine-guardrails.md) | SGLang / vLLM 关键观测对照、部署雷区护栏与症状离场边界 |
| [assets/deploy-checklist.md](inference/dcu-serve-deploy/assets/deploy-checklist.md) | Human-in-the-Loop 部署确认（含高频 A/B 迭代快签块）、容量验收、所有权登记与释卡交接清单 |
| [assets/deploy-record.example.json](inference/dcu-serve-deploy/assets/deploy-record.example.json) | 轻量结构化部署记录（约 20 键，无渲染器），可直接交 `experiment-manifest` 与 `prefix-cache-probe` |
| `scripts/check_cards.sh` | 只读核验指定卡号显存与 PID 占用（`FREE`/`BUSY`/`UNKNOWN`） |
| `scripts/verify_release.sh` | 停服前容器所有权校验（`Id` + `StartedAt`）与停服后定向释卡验收（禁用全局 `kfd=0`） |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

要点：不绑定模板渲染器，不限 SGLang/vLLM、PD/非 PD 或单机/多机拓扑；严禁静默降配（如用 64K 冒充 256K 有效测试）；停服仅校验本任务自有资源，不误伤同机同事任务。离线测试：`python scripts/manage.py test --skill dcu-serve-deploy`。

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
# 先编辑 deploy.toml 补齐必填项：image.ref、container.work_dir/model_root、model.dir、nodes.*.target 与 ip（未填占位符会被渲染器拒绝）
python inference/sglang-pd-deploy/scripts/render.py deploy.toml
```

要点：所有命令均取自 `plan.json`（下游桥接以 `plan.json` 为独立入口，同目录 `params.json` 为自动发现的补充参数文件）；`hicache=true, mooncake=false` 保留 CPU HiCache 与 PD 传输并关闭 L3 Store；`render.py` 适用于单机或多节点（每个 P/D 实例完整落在单台机器），并在校验阶段直接拒绝单实例跨节点配置；参数确认必须在对话中以 JSON 完整展示最终值。离线测试：`python scripts/manage.py test --skill sglang-pd-deploy`。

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
| `scripts/cache_probe.py` | 探针脚本，支持 `--endpoint` 或 `--from-plan`/`--from-record [NAME=]<plan.json|deploy_record.json>`，默认预览 |
| [references/cases.md](inference/prefix-cache-probe/references/cases.md) | 历史观测，不作为判定依据 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

要点：单端点默认约 20 次请求；`cached_tokens` 缺失记 `UNKNOWN` 不当 0；使用 `--from-plan` / `--from-record` 时自动读取 `plan.json`（及同目录已校验的 `params.json`）或 `dcu-serve-deploy` 的 `deploy_record.json` 中的端点、`served_model_name` 与 `page_size`；离线轨迹缺口分解配合 `token-ledger` 的 `prefix_gap.py`。离线测试：`python scripts/manage.py test --skill prefix-cache-probe`。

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
| `scripts/from_pd_plan.py` | 以 `plan.json`（可选配对 `--params params.json`）或 `deploy_record.json` 为独立入口，生成 `status=declared` 的 `manifest v1` JSON 并记录 SHA256 |
| `scripts/validate_manifest.py` | 纯结构自洽性、目标场景门槛与时间窗口防历史反填只读校验器（`0`=合法，`1`=违规，`2`=输入错误） |
| [assets/accuracy-template.md](eval/experiment-manifest/assets/accuracy-template.md)、[assets/performance-template.md](eval/experiment-manifest/assets/performance-template.md) | 精度与性能实验报告排版模板 |
| `agents/openai.yaml` | skill 展示信息与调用提示 |

快速桥接与校验（可直接用仓库自带示例连跑；验证的是 `planned` 初版清单结构，正式可比结论仍需补齐运行期实测证据）：

```bash
python eval/experiment-manifest/scripts/from_pd_plan.py \
  --plan inference/dcu-serve-deploy/assets/deploy-record.example.json \
  --question "本轮部署是否满足 256K 目标场景？" \
  --out manifest.json
python eval/experiment-manifest/scripts/validate_manifest.py manifest.json --require-question
```

离线测试：`python scripts/manage.py test --skill experiment-manifest`。

## eval/regression-evidence（`regression-evidence`）：有证据的回归验收

流程：核对每条用例的目标路径触发次数、依赖观测信号的有效性与断言证据，严格按 `FAIL > INCONCLUSIVE > PASS` 判定，识别缺观测与假通过。

| 文件 | 说明 |
|---|---|
| [SKILL.md](eval/regression-evidence/SKILL.md) | 审查流程、判定规则与交付要求 |
| [references/acceptance-contract.md](eval/regression-evidence/references/acceptance-contract.md) | 验收证据 v1 结构、单 case 与整套 suite 判定优先级 |
| `scripts/verdict.py` | 只读批量证据判定器（`PASS`=0、`FAIL`=1、`INCONCLUSIVE`/输入非法=2；支持可选 `--manifest` 交叉核对清单可比性） |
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

## 许可证

本仓库采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)（SPDX 标识：`LicenseRef-MITNC-1.0`）；通过 `scripts/manage.py install` 独立安装的每个技能目录均自动附带该根 `LICENSE` 副本。
