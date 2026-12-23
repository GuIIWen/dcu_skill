# 验收证据 v1

小批审查可直接交付证据表。有批量判定需求时，可整理成 JSON 数组，再从技能目录运行 `python scripts/verdict.py cases.json --out verdict.json`。每项来自已核验的原始证据，不应凭空填写 observed 或 passed。

```json
{
  "case_id": "cancel-releases-resources",
  "scope": "offline",
  "comparison_type": "single_run",
  "question": "取消请求后是否及时释放运行中资源",
  "baseline_run_id": null,
  "candidate_run_id": "run-2026-12-22",
  "comparability": "not_applicable",
  "metric_definition": {"metric": "inflight_count", "window": "post_cancel_10s"},
  "trigger": {"required": 1, "observed": 3, "evidence": "events.jsonl:10-20"},
  "signals": [
    {"name":"inflight-count", "available":true, "valid":true, "evidence":"metrics.json:inflight"}
  ],
  "assertions": [
    {"name":"returns-to-baseline", "passed":true, "evidence":"metrics.json:inflight", "requires":["inflight-count"]}
  ],
  "execution_error": null,
  "missing_evidence": [],
  "minimum_retest": [],
  "recommendations": []
}
```

必填项：`case_id`、`scope`（`offline`/`live`/`historical`）、`trigger`（`required >= 1`、`observed >= 0` 均为整数且不接受 bool、`evidence` 为非空定位字符串）、`signals`（非空且名称唯一，`available`/`valid` 为布尔值）、`assertions`（非空且名称唯一，`passed` 为 `true`/`false`/`null`，`requires` 非空且引用存在的 signal）、`execution_error`（**必填键**，值为非空字符串或 `null`，缺键判输入错误）。按断言核验解析成功、数据完整、数值有限及采样时效；只写 `available=true` 不构成证据。

可选中立扩展字段（向后兼容已有单运行 case，不绑定外部工具）：
- `comparison_type`：`single_run` / `cross_run` / `null`（省略或 `null` 时自动推断：出现非空 `baseline_run_id` 或 `comparability` 为 `suitable_for_target_comparison` / `descriptive_only` / `insufficient_evidence` 之一时按跨运行比较判定；仅提供 `candidate_run_id` 且 `comparability` 为 `null`/`not_applicable` 时按单运行判定；`comparison_type="single_run"` 不得与 `baseline_run_id` 或跨运行 `comparability` 冲突）。
- `question`：非空字符串（或 `null`），明确本条用例回答的问题。
- `baseline_run_id` / `candidate_run_id`：非空字符串或 `null`，跨运行比较时绑定基线与候选。
- `comparability`：`suitable_for_target_comparison` / `descriptive_only` / `insufficient_evidence` / `not_applicable` / `null`。
  - **跨运行比较的正向 `PASS` 门槛**：跨运行 case 必须同时满足 (1) `baseline_run_id` 与 `candidate_run_id` 均为非空且互不相同、(2) `comparability == "suitable_for_target_comparison"`、(3) 提供非空 `metric_definition`，否则禁止判 `PASS`（自动落为 `INCONCLUSIVE`，**已证实的 `FAIL` 仍保留 `FAIL`**）；所有 `evidence` 字符串均拒绝 `"unknown"` / `"TBD"` / `"N/A"` 等占位词。支持可选 `--manifest <manifest.json>` 交叉核对 `experiment-manifest` 的 `comparison_verdict` 与 `missing_evidence`。
- `metric_definition`：非空对象（须包含至少一个有效非空值）、非空字符串或 `null`，记录统计口径与窗口，并保留在输出 verdict 中。
- `missing_evidence`：非空字符串数组，表示**阻断性必需证据缺失**；非空时阻断 `PASS`（落为 `INCONCLUSIVE`，已证实的 `FAIL` 仍保留 `FAIL`）。
- `minimum_retest` / `recommendations`：非空字符串数组，分别为补测动作与非阻断建议，透传到输出 verdict 中，单独存在不阻断 `PASS`。

整套输入先做完整结构校验并汇总全部独立错误（同时存在格式错误 case 与重复 `case_id` 时在 `reasons` 中同时报告两类原因，并用 `duplicate_case_ids` 标出重复项）：任意 case 格式错误或 `case_id` 重复，整体 `INCONCLUSIVE`/退出码 2，逐 case 结果仍保留合法 case 已证实的 `FAIL`；`invalid_case_count` 表示格式错误 case 数。`case_id` 必须是非空字符串，错误类型不能使判定器崩溃。所有 case 格式合法后，整套状态按 `FAIL` 优先于 `INCONCLUSIVE` 优先于 `PASS`；有效失败与另一个缺指标的合法 case 并存时仍为 `FAIL`/1。

单 case 判定顺序：
1. 格式不合法：INCONCLUSIVE，不能继续解释实验。
2. 有效触发达到 required，且某条 assertion 的依赖信号完整、passed=false：FAIL。其他信号缺失或另有执行错误不会抹掉已证实失败，但需保留诊断。
3. 触发不足、执行异常、缺失/无效信号、未判定断言：INCONCLUSIVE。
4. 有效触发、证据完整、所有断言 true：PASS。

客户端取消/超时可以是预期刺激，若实验计划如此，应作为 trigger 证据；不是一律记 execution_error。异常发生在服务恢复/对照请求则依其证据判定。不能因 expected failure 使脚本固定 exit 0。

脚本只判定已整理的证据，不执行测试或读取原始文件。核验来源和定位，不能仅相信填入的布尔值。旧版 FAIL/新版 PASS 还要根据已有配置、日志或清单确认条件可比。

## 按场景选用

- 服务与分布式任务：模拟传输、就绪检查和真实目标路径分开报告。对取消、超时或清理，核验各相关执行单元、稳定基线和采样窗口；只在请求完成后更新的计数不能证明取消后的实时行为。
- 目标场景门槛与部署验收：将服务端实测生效容量（如实际 `context_len >= 目标 min_context_length`、KV Cache `#tokens` 足够支撑目标上下文/并发）作为前置 signal 核验；降配冒烟（例如 64K 替代 256K）即使 `/health` 与短请求全绿，也不能对目标场景判 `PASS`。
- 停服与资源释放验收：必须核验容器身份（`container_id + StartedAt`）、自有 PID 退出、监听端口释放及**仅限本任务分配卡号**上残余 PID 与显存回落；**禁止使用全局 `kfd=0` 或仅凭发送 `kill` 作为释卡证据**。
- 性能压测与反污染：冷缓存声明必须以 `cached_tokens == 0` 作为独立断言（出现非零命中判 `FAIL`）；热缓存声明须断言命中率 `> 0`。A/B 对比须核验计时窗口口径一致（防止整批 vs 截断窗口造成胜负反转）且不从分母静默剔除失败/超时请求；跨机/跨频等混杂对照须填 `comparability="descriptive_only"` 阻断单因素 `PASS`。
- 数值对照：核验参考输出、误差口径和参与计算的范围，再解释阈值结果。
- 批量评测：保存完整任务清单、原始评分和异常；分别核验环境、服务、执行和评分阶段，类别要有证据。保留原始分母，子集和缺失项另报。用量缺失不自动否定评分结果。
- 实际执行：审阅已有证据时保持只读；检查验收脚本时先确认导入和运行的副作用。涉及线上状态变化时，沿用授权范围并明确目标、恢复和停止条件。
