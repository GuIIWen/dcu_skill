---
name: regression-evidence
description: 审查测试、压测与评测回归证据，核验目标路径与场景门槛是否真正触发、断言是否有据，识别冷缓存污染、窗口反转、缺观测与假通过，输出 PASS/FAIL/INCONCLUSIVE。
metadata:
  version: "0.2.0"
---

# 有证据的回归验收

从用例脚本、验收标准或运行证据开始。只有脚本时可以审查假通过风险；实际结果仍待验证。

1. 每项测试明确要回答的问题（`question`）、目标路径与场景门槛（如目标上下文长度、冷/热缓存条件、统计窗口）、触发要求、所需观测和断言。阈值注明来源，触发用执行证据确认，核对观测有效且适用于断言。
2. 有效触发且证据支持断言违规时为 `FAIL`；完整证据支持所有断言、无阻断性缺失证据（`missing_evidence` 为空）且跨运行比较具备不同 `baseline_run_id`/`candidate_run_id` 与 `comparability="suitable_for_target_comparison"` 时方为 `PASS`；其余记 `INCONCLUSIVE`。已证实的失败与未判定项分开记录；**未覆盖目标场景（如以 64K 代替 256K）、跨运行缺少可比性证据或仅属 `descriptive_only`/`insufficient_evidence` 时严禁判 `PASS`**。
3. 交付用例、状态、证据位置、缺失证据（`missing_evidence`）和最小补测项（`minimum_retest`）。模拟、短时、降配冒烟或子集结果只支持对应范围。验证验收器时用能暴露假通过的负例；执行只限本次授权范围。

需要统一证据格式、批量判定或场景核验要点时查阅 [验收约定](references/acceptance-contract.md)。

## 快速命令

```bash
# 批量判定证据 JSON（PASS=0 / FAIL=1 / INCONCLUSIVE 或输入非法=2）
python scripts/verdict.py cases.json --out verdict.json

# 可选：交叉核对 experiment-manifest v1 清单的可比性与缺失证据
python scripts/verdict.py cases.json --manifest manifest.json --out verdict.json
```
