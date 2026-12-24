# eval/ · 基准评测、实验清单、Token 账本与回归验收类目

> 返回总览：[仓库根目录 README](../README.md) ｜ 包含分层：`benchmark`（`aider-benchmark`、`swe-bench-run`）、`methodology`（`experiment-manifest`、`regression-evidence`、`token-ledger`）

本类目覆盖硬件无关的基准评测执行、实验运行清单与防反填校验、可追溯 Token 账本以及防假通过回归验收。

## eval/aider-benchmark（`aider-benchmark`）：Aider Polyglot 评测

- **分层**：`benchmark`
- **流程**：确认现状 → 准备镜像（`docker load` 或从头构建）→ 起容器 → 跑 benchmark → 汇总结果 → 按需用单请求复现思考阶段重复循环。

| 文件 | 说明 |
|---|---|
| [SKILL.md](aider-benchmark/SKILL.md) | 通用流程、容器与安全边界、局限说明 |
| [references/params.md](aider-benchmark/references/params.md) | 通用参数、YAML 模板、三层超时/重试机制与 `litellm` 价格表说明 |
| [references/case-notes.md](aider-benchmark/references/case-notes.md) | DeepSeek-V4 + SGLang 0.5.18 历史观测与本地补丁记录（非通用默认值） |
| `aider-benchmark/scripts/install_toolchains.sh` | 容器内装 go / rust / java / cmake 并预置 gradle 8.7（幂等，镜像源按需通过环境变量覆盖） |
| `aider-benchmark/scripts/run_container.sh` | 起 `aider_run` 容器，强制显式传入 `AIDER_DIR` 与 `OPENAI_API_BASE`，默认 `/benchmarks:ro` + `/results` 分离挂载 |
| `aider-benchmark/scripts/summarize_results.py` | 汇总结果目录，支持 `--vs` 逐题对照与 `--tsv` 双方对照导出，未知 token 不归零 |
| `aider-benchmark/scripts/single_req.py` | 流式单请求复现工具，支持 `--preview`、`--model`、`--thinking`、`--api-key-env` |
| `aider-benchmark/assets/` | 脱敏模型设置模板（`model-settings*.example.yml`）与复现请求（`repro-spiral-matrix-lint-fix.json`） |
| `aider-benchmark/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：只在容器内跑；执行节点不要求本地有 DCU；三层超时（YAML `timeout`、`LONG_TIMEOUT`、`max_retries`）分开配置；统计超时数请数 `litellm.Timeout`。离线测试：`python scripts/manage.py test --skill aider-benchmark`。

## eval/swe-bench-run（`swe-bench-run`）：SWE-bench 测试

- **分层**：`benchmark`
- **流程**：固定题集与环境 → 生成镜像清单 → 预览/执行下载 → 验证 agent 与模型入口 → 小样本基线 → 指定矩阵 → 评分与 usage 对账（面向 Pro V2 / Harbor）。

| 文件 | 说明 |
|---|---|
| [SKILL.md](swe-bench-run/SKILL.md) | 执行入口、必要输入、常用命令与安全边界 |
| [references/harbor-setup.md](swe-bench-run/references/harbor-setup.md) | 独立环境安装、Docker/Modal 选择和 oracle/nop 基线 |
| [references/images-and-proxy.md](swe-bench-run/references/images-and-proxy.md) | 镜像站映射、网络出口和离线导入 |
| [references/agents-and-gateways.md](swe-bench-run/references/agents-and-gateways.md) | Agent 与网关适配、streaming/thinking/工具往返核验 |
| [references/run-and-evidence.md](swe-bench-run/references/run-and-evidence.md) | 运行矩阵、停止策略与结果/usage 验收 |
| `swe-bench-run/scripts/prepare_images.py`、`pull_images.py`、`run_subset.py` | 生成镜像清单、默认预览的批量拉取与精确选题启动器（`--ak` 预览默认脱敏） |
| `swe-bench-run/assets/`、[references/litellm-legacy-hook.md](swe-bench-run/references/litellm-legacy-hook.md)、[references/history-and-sources.md](swe-bench-run/references/history-and-sources.md) | 历史 LiteLLM/DSV4 钩子与版本来源 |
| `swe-bench-run/agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill swe-bench-run`（模拟 Docker 与真实 CLI 预览，不含真实镜像站拉取）。

## eval/experiment-manifest（`experiment-manifest`）：运行清单与可比性

- **分层**：`methodology`
- **流程**：从配置、渲染产物、日志或快照整理影响复现与比较的运行条件，严格区分 `verified` / `declared` / `unknown` / `not_applicable`，输出条件差异表与可比性结论（`suitable_for_target_comparison` / `descriptive_only` / `insufficient_evidence`）。

| 文件 | 说明 |
|---|---|
| [SKILL.md](experiment-manifest/SKILL.md) | 清单采集原则与交付要求 |
| [references/manifest-contract.md](experiment-manifest/references/manifest-contract.md) | `manifest v1` JSON 结构、证据等级与 `comparison.md` 判定口径 |
| `experiment-manifest/scripts/from_pd_plan.py` | 以 `plan.json`（可选配对 `--params params.json`）或 `deploy_record.json` 为独立入口，生成 `status=declared` 的 `manifest v1` JSON 并记录 SHA256 |
| `experiment-manifest/scripts/validate_manifest.py` | 纯结构自洽性、目标场景门槛与时间窗口防历史反填只读校验器（`0`=合法，`1`=违规，`2`=输入错误） |
| [assets/accuracy-template.md](experiment-manifest/assets/accuracy-template.md)、[assets/performance-template.md](experiment-manifest/assets/performance-template.md) | 精度与性能实验报告排版模板 |
| `experiment-manifest/agents/openai.yaml` | skill 展示信息与调用提示 |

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

- **分层**：`methodology`
- **流程**：核对每条用例的目标路径触发次数、依赖观测信号的有效性与断言证据，严格按 `FAIL > INCONCLUSIVE > PASS` 判定，识别缺观测与假通过。

| 文件 | 说明 |
|---|---|
| [SKILL.md](regression-evidence/SKILL.md) | 审查流程、判定规则与交付要求 |
| [references/acceptance-contract.md](regression-evidence/references/acceptance-contract.md) | 验收证据 v1 结构、单 case 与整套 suite 判定优先级 |
| `regression-evidence/scripts/verdict.py` | 只读批量证据判定器（`PASS`=0、`FAIL`=1、`INCONCLUSIVE`/输入非法=2；支持可选 `--manifest` 同源契约交叉核对） |
| `regression-evidence/agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill regression-evidence`。

## eval/token-ledger（`token-ledger`）：可追溯 Token 账本

- **分层**：`methodology`
- **流程**：从调用日志或 Claude Code 会话轨迹生成逐请求累计用量快照，区分重复事件、流式增量快照与真实重试，输出汇总、覆盖缺口及多轮前缀缺口分解。

| 文件 | 说明 |
|---|---|
| [SKILL.md](token-ledger/SKILL.md) | 账本口径、缺失保留原则与脚本入口 |
| [references/ledger-contract.md](token-ledger/references/ledger-contract.md) | 标准记录 v1、去重审计字段、OpenAI/Anthropic/normalized 口径与前缀缺口恒等式 |
| `token-ledger/scripts/adapt_claude_code.py` | 将 Claude Code 会话 transcript 转为标准记录，支持 `--trial-id` 与双作用域去重 |
| `token-ledger/scripts/ledger.py` | 校验计数自洽并汇总输出 `requests.jsonl`、`trials.csv`、`summary.json`（含 `conflict_requests`） |
| `token-ledger/scripts/prefix_gap.py` | 将多轮未缓存输入分解为 `first` / `app` / `beyond` / `gap_page` / `gap_small` / `gap_big` 并做恒等式自校验 |
| `token-ledger/agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill token-ledger`。
