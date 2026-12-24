# dcu_skill

Hygon DCU 节点初始化、推理部署（灵活探索与 SGLang PD 模板）、精度排障与实验评测的 Agent Skill 套件；`dcu_skill` 本身不是单个 skill，而是按四阶段工作流组织的独立技能包集合。需要操作远端节点的 skill 均通过用户提供的连接适配器执行（SSH、跳板机、Ansible、Kubernetes exec/cp、[remote-linux MCP](https://github.com/GuIIWen/remote-mcp) 或人工执行），不要求安装特定工具。

```bash
# 30 秒上手：查看全部 10 个技能与分组，并预览安装（只读，不改动任何文件）
python scripts/manage.py list
python scripts/manage.py install --dry-run
```

`sglang-pd-deploy` 以内部 `das/SkillHub` 的 `skills/sglang-pd-deploy/` 为主版本，本目录以其运行文件为基础，补充本地的 Mooncake Store 独立开关、TBO 解耦与 PD 参数耦合校验、场景门槛校验、定向停服验收、单机实例校验拦截及离线单测。其余 9 个 skill 在本仓库维护；归属、分层、版本与可见性边界统一登记在 [registry.json](registry.json)。

## 技能总览（按工作流阶段与三层职责选型）

全部 10 个技能按目录归入 3 个类目（详细文件表、快速命令与单测见各类目 README），按职责划分为 3 个互斥分层（与 [registry.json](registry.json) 及 `manage.py --profile` 一一对应）：

- **类目详细说明**：[deploy/README.md](deploy/README.md)（装机）｜ [inference/README.md](inference/README.md)（部署、缓存探测与精度定位）｜ [eval/README.md](eval/README.md)（基准评测、清单、账本与验收）
- **三层职责划分**：`infra`（装机与部署，3 项）｜ `methodology`（硬件/框架无关的探测、归因、清单、账本与验收方法论，5 项）｜ `benchmark`（具体基准评测套件，2 项）

| 阶段 | 分层 (`tier`) | 目录 | skill 名 | 验证类型 | 作用 |
|---|---|---|---|---|---|
| 1. 装机 | `infra` | [`deploy/node-setup/`](deploy/node-setup) | `node-setup` | 脚本单测 | 全新 Ubuntu + DCU 节点初始化：勘察（含 memlock/设备权限/盘余量）、挂盘、装 docker、装海光 DCU 驱动 |
| 2. 部署 | `infra` | [`inference/dcu-serve-deploy/`](inference/dcu-serve-deploy) | `dcu-serve-deploy` | 脚本单测 | 灵活约束型 DCU 推理部署与调优（覆盖 vLLM、非 PD、单实例跨节点 TP/EP、新模型与高频 A/B 调参），守住场景门槛、卡检查、容量核验与定向释卡 |
| 2. 部署 | `infra` | [`inference/sglang-pd-deploy/`](inference/sglang-pd-deploy) | `sglang-pd-deploy` | 脚本单测 | 模板驱动的标准化 SGLang PD 分离部署、重启、停止与验收（单机或多节点，每个 P/D 实例完整落在单台机器，xPyD + Mooncake + sglang_router） |
| 3. 观测与评测 | `methodology` | [`inference/prefix-cache-probe/`](inference/prefix-cache-probe) | `prefix-cache-probe` | 脚本单测 | 在 OpenAI 兼容端点上探测前缀缓存行为，支持 `--from-plan` 直读 `plan.json`（自动发现同目录 `params.json`）或 `--from-record` 直读 `deploy_record.json` |
| 3. 观测与评测 | `benchmark` | [`eval/aider-benchmark/`](eval/aider-benchmark) | `aider-benchmark` | 脚本单测 | 在容器内搭建并运行 aider polyglot benchmark，含参数模板、结果汇总与单请求循环复现 |
| 3. 观测与评测 | `benchmark` | [`eval/swe-bench-run/`](eval/swe-bench-run) | `swe-bench-run` | 脚本单测 | SWE-bench Pro V2 / Harbor 环境准备、镜像站映射与批量下载、agent/网关组合与验收 |
| 4. 归因与验收 | `methodology` | [`inference/precision-triage/`](inference/precision-triage) | `precision-triage` | 契约自检 | 精度问题定性、固定输入重放、契约与路径核验及归层定责，含跨平台/跨仓库与参数分支对照 |
| 4. 归因与验收 | `methodology` | [`eval/experiment-manifest/`](eval/experiment-manifest) | `experiment-manifest` | 脚本单测 | 记录本轮实际运行条件、目标场景门槛与可比性（部署后建初版、评测中补证、验收时核对），含防历史反填校验器与 `plan.json`/`deploy_record.json` 桥接 |
| 4. 归因与验收 | `methodology` | [`eval/regression-evidence/`](eval/regression-evidence) | `regression-evidence` | 脚本单测 | 核验目标路径与场景门槛触发、断言证据及对照可比性（可选 `--manifest` 交叉校验），区分 `PASS` / `FAIL` / `INCONCLUSIVE`，防假通过 |
| 4. 归因与验收 | `methodology` | [`eval/token-ledger/`](eval/token-ledger) | `token-ledger` | 脚本单测 | 从请求记录统计 Token、缓存、重试及覆盖缺口；含 Claude Code 轨迹适配与前缀缺口分解 |

## 端到端工作流与场景路由

### 架构与能力全景（ASCII 逻辑图）

```text
================================================================================
                  dcu_skill · 四阶段流程与三层职责全景
  治理底座: scripts/manage.py (list / check / install / export-manifest / test)
  三层职责: [infra] 装机与部署 (3) | [methodology] 通用方法论 (5) | [benchmark] 基准评测 (2)
  合规分发: MITNC-1.0 根 LICENSE 随单包自动附带 + Section 2 SHA-256 完整性校验
================================================================================

[ 阶段 1 · 装机 ]  (infra)
  +-----------------------------------------------------------------------------
  | deploy/node-setup [infra]
  |   survey.sh         只读勘察: 空白盘 / 根盘祖先 / holders / memlock / KFD / Docker / 驱动
  |   setup_mount.sh    安全挂盘: 拒系统目录、点段、非空目录与异常探针; UUID 精确幂等
  |   install_docker.sh 关 containerd-snapshotter, 合并写 daemon.json, 禁数据目录落 /
  |   install_driver.sh 前置依赖失败阻断 + SHA-256 哈希绑定 + 后台装 DCU 驱动/VBIOS
  +-----------------------------------------------------------------------------
                                       |
                            节点就绪 (按场景互斥路由)
                       +---------------+---------------+
                       v                               v
[ 阶段 2 · 部署 ]  (infra · 同级并列双入口)
  +--------------------------------------+   +--------------------------------------
  | inference/dcu-serve-deploy [infra]   |   | inference/sglang-pd-deploy [infra]
  | 路由: vLLM / 非PD / 单实例跨节点TP/EP|   | 路由: 标准化 SGLang PD 分离模板交付
  |       / 新模型适配 / 高频 A/B 探索   |   |       (单机或多节点, 单实例不跨节点)
  | 能力:                                |   | 能力:
  |  - 不绑渲染器, 6 条不可妥协硬约束    |   |  - deploy.toml -> render.py 渲染
  |  - target/smoke 分级, 严禁静默降配   |   |  - 两道硬确认关口 + 零手拼命令
  |  - check_cards.sh 卡状态只读核验     |   |  - 5 段卡解析器与 check_cards 逐字同步
  |  - verify_release.sh 所有权 + 释卡   |   |  - 分层 KV 容量核验 + 非空文本验收
  |  - HIL 清单 + 6 行迭代快签块         |   |  - 容器所有权 + 孤儿 PGID 定向停服
  +--------------------------------------+   +--------------------------------------
        |                     |                    |                     |
        | deploy_record.json  |                    | plan.json           |
        | (独立交接入口)      |                    | (+ 同目录params.json)|
        |       +-------------+--------------------+-------+             |
        v       v                                          v             v
[ 阶段 3 · 观测与评测 ]  (methodology + benchmark)
  +--------------------------------------+   +--------------------------------------
  | inference/prefix-cache-probe         |   | 基准评测套件 [benchmark]
  |   [methodology]                      |   |  - eval/aider-benchmark [benchmark]
  |  - --from-record / --from-plan /     |   |    容器化 Polyglot (/benchmarks:ro +
  |    --endpoint (默认只读预览)         |   |    /results), 未知 tok 不归零,
  |  - 5 类探针: repeat/append/mid/      |   |    --vs --tsv 真对照, 单请求循环复现
  |    gen/session                       |   |  - eval/swe-bench-run [benchmark]
  |  - 成员页长严检 + 回退 WARN          |   |    Harbor/V2 镜像映射批量拉取 + 精确
  |  - 严格 HIT/PARTIAL/MISS/UNKNOWN     |   |    选题启动器 (--ak 预览默认脱敏)
  +--------------------------------------+   +--------------------------------------
        |                                          |                  |
        | 在线缓存实测证据                          | 轨迹/请求日志    | 异常样本
        |   +--------------------------------------+                  |
        |   | (部署后建初版 -> 评测中补证 -> 验收时核对)              |
        v   v                                                         v
[ 阶段 4 · 归因、账本与验收 ]  (methodology)
  +---------------------------+  +---------------------------+  +---------------------------
  | eval/experiment-manifest  |  | eval/token-ledger         |  | inference/precision-triage
  |   [methodology]           |  |   [methodology]           |  |   [methodology]
  |  - from_pd_plan.py 桥接   |  |  - adapt_claude_code.py   |  |  - 单异常样本入口分流:
  |  - validate_manifest.py:  |  |    双作用域去重/--trial-id|  |    EXTERNAL / COMPUTE /
  |    * verified/declared/   |  |  - ledger.py 校验/汇总/   |  |    WITHIN_VARIATION
  |      unknown 严分         |  |    冲突数透出             |  |  - 固定输入重放 + 写回探针
  |    * 时间窗防历史反填     |  |  - prefix_gap.py 物理有界 |  |  - DCU/HCU 融合开关二分与
  |    * 上下文/并发/缓存严检 |  |    前缀缺口分解           |  |    跨平台归层定责
  +---------------------------+  +---------------------------+  +---------------------------
        |                                      |                                      |
        | manifest.json (--manifest 交叉核验)  | 用量与前缀缺口证据                    | 精度归因证据
        +--------------------------------------+--------------------------------------+
                                               |
                                               v
                +---------------------------------------------------------------
                | eval/regression-evidence [methodology]
                |   verdict.py [--manifest manifest.json]
                |    - 严格优先级: FAIL(1) > INCONCLUSIVE(2) > PASS(0)
                |    - 与 validate_manifest 全契约同源对齐 (防降配/反填/非法别名)
                |    - cross_run 双向精确匹配 (baseline_run_id + candidate_run_id)
                |    - 指标口径语义一致性校验 (primary_metric / metric / name)
                |    - 清单损坏或异常时永不吞掉已证实的 FAIL
                +---------------------------------------------------------------

安装 Profile 组合 (python scripts/manage.py install --profile <name>)
  ├── 按三层职责: infra (3) | methodology (5) | benchmark (2)  [三者互斥且覆盖全仓 10 项]
  └── 按工作场景: dcu (4) | eval (6) | generic (7, 硬件无关全集) | all (10)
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
# 查看全部技能与三层/场景 profile 归属（可按 --profile 过滤）
python scripts/manage.py list
python scripts/manage.py list --profile infra

# 预览安装（默认安装到 ~/.claude/skills 与 ~/.agents/skills，并自动清理旧版迁移残留）
python scripts/manage.py install --dry-run

# 按三层职责安装：装机与部署(infra=3) / 通用方法论(methodology=5) / 基准评测(benchmark=2)
python scripts/manage.py install --profile infra
python scripts/manage.py install --profile methodology
python scripts/manage.py install --profile benchmark

# 或按组合场景安装：全量(all=10) / DCU 运维排障(dcu=4) / 评测与账本(eval=6) / 硬件无关全集(generic=7) / 指定单个技能
python scripts/manage.py install --profile all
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

安装完成后直接用自然语言触发，例如“初始化这台新节点”“在 DCU 上用 vLLM/SGLang 灵活部署 256K 推理服务并做释卡验收”“按 `deploy.toml` 部署 sglang 1P1D”“用 `plan.json` 或 `deploy_record.json` 探测前缀缓存”。各技能的文件结构、参数要点与快速命令见对应类目文档：[deploy/README.md](deploy/README.md)、[inference/README.md](inference/README.md)、[eval/README.md](eval/README.md)。

## 许可证

本仓库采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)（SPDX 标识：`LicenseRef-MITNC-1.0`）；通过 `scripts/manage.py install` 独立安装的每个技能目录均自动附带该根 `LICENSE` 副本。
