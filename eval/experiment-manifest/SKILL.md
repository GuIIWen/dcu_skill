---
name: experiment-manifest
description: 记录实验运行清单、实际条件与对照可比性（基线/候选差异、冷热缓存、目标场景门槛、混杂变量与最小补测），重建历史条件而不反填未知项。不负责执行实验或判定测试是否通过。
metadata:
  version: "0.2.0"
---

# 运行清单与可比性

从已有配置、运行记录或快照开始。只记录影响复现、目标场景有效性与比较的条件。

1. 确定运行范围、要回答的问题（`question`）及目标场景门槛（如 `min_context_length`、并发、冷/热缓存模式）。优先沿用已有标识；没有时分配稳定的本地 `run_id`，对照时标明 `baseline_run_id` / `candidate_run_id`。
2. 分开记录计划值（`requested`）与实际观测值（`observed`），标注证据来源、位置和适用时间。仅有配置时标 `declared`；缺证据标 `unknown`；**当前状态快照不得反填历史 `unknown` 为 `verified`**。条件中途变化时分段，无法分段标明混合运行。采集默认只读并去除凭据。
3. 有对照时区分计划变量（`intended_changes`）与额外漂移（`observed_changes`）及未知项。若实际配置未覆盖目标场景（如以 64K 测 256K 目标）、关键条件不齐或同时改变多个变量，必须说明归因限制、可比性结论（`suitable_for_target_comparison` / `descriptive_only` / `insufficient_evidence`）、`missing_evidence` 与 `minimum_retest`。

交付运行条件、证据定位和限制，有对照时附差异表。需要结构化契约与字段定义时用 [清单约定](references/manifest-contract.md)；报告排版可复制 [精度模板](assets/accuracy-template.md) 或 [性能模板](assets/performance-template.md)。

## 快速命令

```bash
# 1. 从独立入口 plan.json（同目录 params.json 自动发现，或显式 --params）或 deploy_record.json 生成初版 declared/planned 清单
python scripts/from_pd_plan.py \
  --plan ../../inference/dcu-serve-deploy/assets/deploy-record.example.json \
  --question "本轮部署是否满足 256K 目标场景？" \
  --out manifest.json

# 2. 纯结构自洽性与时间戳防反填校验（该步验证清单结构；planned 清单仍需补齐运行期实测证据方可支撑正式对照）
python scripts/validate_manifest.py manifest.json --require-question
```
