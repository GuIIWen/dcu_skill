# manifest v1

需要交换结构化清单、且下游未指定格式时，可用 UTF-8 JSON。本契约保持工具中立：任何日志、配置、环境快照或下游分析器均可作为证据来源，不绑定特定采集工具。示例：

```json
{
  "schema_version": 1,
  "run_id": "unique-run-id",
  "mode": "reconstructed",
  "question": "比较什么问题（正式对照建议必填）",
  "baseline_run_id": "baseline-run-id",
  "candidate_run_id": "candidate-run-id",
  "intended_variables": ["runtime.routing"],
  "intended_changes": ["runtime.routing: round_robin -> cache_aware"],
  "observed_changes": ["runtime.host: hostA -> hostB (unintended)"],
  "workload_hash": "sha256:...",
  "cache_mode": "cold",
  "metric_definition": {
    "primary_metric": "output_tokens_per_s",
    "window": "steady_20_80",
    "unit": "tok/s"
  },
  "target_constraints": {
    "purpose": "target",
    "min_context_length": 262144,
    "target_concurrency": 64
  },
  "time_range": {"start": "2026-12-22T10:00:00+08:00", "end": "2026-12-22T11:00:00+08:00", "timezone": "Asia/Shanghai"},
  "fields": {
    "request.effort": {
      "requested": "max",
      "observed": null,
      "status": "declared",
      "evidence": [{"path": "source.json", "locator": "parameters.reasoning_effort", "timestamp": "2026-12-22T10:01:00+08:00"}],
      "note": "仅有调用方配置，未保存网关后的请求"
    }
  },
  "comparison_verdict": "descriptive_only",
  "missing_evidence": ["candidate 实机频率策略未知"],
  "minimum_retest": ["在同机同频下重跑 candidate 至少 1 轮并采集实测缓存命中"],
  "rule_bundle": {"version": null, "sha256": null},
  "artifacts": [],
  "limitations": []
}
```

### 字段状态与时间有效性规则

- `fields.<key>.status` 仅允许 `verified`（该轮运行期实测证据）、`declared`（配置/人员声明）、`unknown`（缺信息）、`not_applicable`（有理由不适用）。
- **状态与值一致性**：
  - `verified` 必须同时满足：`observed != null` 且 `evidence` 非空；
  - `unknown` 与 `declared` 不得携带非空 `observed`（已有实测观测请使用 `verified` 或单列冲突记录）；
  - `not_applicable` 须设 `observed = null` 且在 `note` 中写明不适用理由；
  - 严禁在 `requested` 或 `observed` 的任意层级（含嵌套对象/数组）填入字面字符串 `"unknown"`。
- **时间窗口防反填**：
  - 所有非空时间戳（`time_range.start/end`、`evidence[].timestamp`）必须符合严格 ISO-8601（`YYYY-MM-DDTHH:MM:SS[+HH:MM|Z]`）且携带明确时区偏移，禁止无时区与带时区混用；
  - `evidence[].kind` 默认 `"runtime"`（运行期动态观测）；`"frozen_input"` 仅可用于非运行期不可变前置输入（如 `model.*`、`workload.*`、`request.*`），**严禁将 `runtime.*` / `measurement.*` 等动态字段标为 `frozen_input` 绕过时间窗口**；
  - 当设置了 `time_range` 时，支撑 `verified` 的**每一条**证据时间戳均不得晚于 `time_range.end`（即使同时混入窗内证据也不允许放行），且 `"runtime"` 证据不得早于 `time_range.start`；同时至少须有一条窗内有效 `"runtime"` 时间戳。**严禁使用晚于 `time_range.end` 的宿主机快照反填历史运行的 `unknown` 字段。**
- 扩展对照字段（按需填写，均为 `manifest v1` 兼容字段）：
  - `baseline_run_id` / `candidate_run_id`：跨运行比较时明确基线与候选 ID。
  - `intended_changes` vs `observed_changes`：将计划改动与非预期漂移（换机、换频、换镜像、缩减上下文等）分开列明。
  - `workload_hash`、`cache_mode`（`cold` / `warm` / `mixed` / `unknown`）、`metric_definition`（指标名称、计时窗口、单位与口径，须包含有效非空叶值）。
  - `target_constraints`：记录 `purpose`（`target` / `smoke`）、`min_context_length`（`purpose="target"` 时必填正整数）、`target_concurrency`、`target_concurrency_scope`（`per_instance` / `per_role`）与 `allow_pd_mismatch`；`runtime.context_length` 实测值必须为正整数（或正整数映射），实测并发仅接受正整数、扁平正整数列表或 `role -> instance -> 正整数` 映射（拒绝歧义嵌套列表）；当 `purpose="smoke"`、缺失有效实测上下文/并发或实测低于门槛时，禁止标为 `suitable_for_target_comparison`。
  - `comparison_verdict`（`suitable_for_target_comparison` / `descriptive_only` / `insufficient_evidence`）、`missing_evidence`、`minimum_retest`：`suitable_for_target_comparison` 须同时满足 `mode in ("observed", "reconstructed")`、至少 1 条 `status="verified"` 实测字段、`observed_changes` 为空（存在非预期混杂须降为 `descriptive_only`）、显式 `cache_mode in ("cold", "warm", "mixed")`（禁止 `unknown`/`null`/省略）、完整 `time_range`（起止均非空）、有效 `metric_definition`、`missing_evidence` 为空、互异的 `baseline_run_id`/`candidate_run_id` 以及（存在目标门槛时）已核验正整数上下文与并发达标；`insufficient_evidence` 要求非空 `missing_evidence`，`descriptive_only` 要求在 `limitations` / `observed_changes` / `missing_evidence` 中至少写明一项原因。
  - **与 `regression-evidence` 交接字段映射**：`comparison_verdict` → `comparability`、`baseline_run_id` / `candidate_run_id` 同名对齐、`metric_definition`（推荐含 `primary_metric`/`metric`、`window`、`unit`）同名透传、`missing_evidence` 与 `minimum_retest` 同名对齐（可在 `verdict.py` 中传 `--manifest manifest.json` 自动交叉核对）。
  - `rule_bundle`（可选）：未使用时 `version`/`sha256` 均为 `null`；使用时须同时提供非空 `version` 与 64 位十六进制 `sha256`。

可用只读校验脚本 `python scripts/validate_manifest.py manifest.json [--require-question]` 检查上述结构自洽性与时间戳防反填规则。

按任务选择字段，影响比较的字段不能静默省略：

| 字段组 | 建议内容 |
|---|---|
| model | 名称/修订/量化、tokenizer 和模板标识或小文件哈希 |
| runtime | 主机、卡型/数量、频率策略、driver/runtime、镜像 digest、引擎版本、补丁哈希、实际 cmdline、拓扑/TP/DP/EP、实际生效 `context_length` 与 `kv_cache_tokens` |
| cache | 层级与 backend、路由、session/DP 绑定、预热/清理方式与成功证据 |
| request | 温度、seed（区分 omitted）、输出限制、effort、工具、模板转换、重试 |
| workload | dataset 修订、题目列表哈希、agent/harness 版本、并发/请求率、超时、轮数 |
| measurement | 单位、采样窗口、同步/预热、计时方法、统计口径 |

算子任务用 shape、dtype、stride、layout、算子实现和计时替代不适用的模型字段。原始请求/工具输出可能包含敏感内容，只保存在获准目录；共享清单使用路径或哈希。

按问题选用核验细节：配置写了某值不证明运行进程读取了它；同名组件不证明版本、内容或转换规则一致。精确回放核对实际输入及转换链路；统计型负载核对输入分布。固定随机种子也不能替代对重复波动的检查。区分未知、明确未设置与明确关闭。

comparison.md 每项写：字段、A 值与证据等级、B 值与证据等级、是否为计划差异、对目标指标的影响/未知性。结论为以下一种，附理由：
- suitable_for_target_comparison：支持指定范围的对照，不暗示所有条件完全一致。
- descriptive_only：可报告结果差异，存在混杂因素，不能单因素归因。
- insufficient_evidence：关键条件或测量无法确认，补充最少证据后再判断。

清单结束时列出：已经保存的原始文件、摘要/哈希、采集工具或脚本版本、缺失项。冻结的是该轮证据，不是未来始终不变的机器信息。
