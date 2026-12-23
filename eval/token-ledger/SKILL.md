---
name: token-ledger
description: 从请求记录或 Claude Code 会话轨迹统计 Token 用量、缓存命中率与多轮前缀缺口（prefix_gap），严格区分真实重试、重复事件、分叉副本和缺失用量。不用于估算账单。
metadata:
  version: "0.2.0"
---

# 可追溯 token 账本

从能定位请求事件的记录开始。先整理逐请求数据，再按用户关心的运行、会话或批次汇总。

1. 从源数据确认字段口径和请求边界，保留来源和原始记录位置。区分重复记录、流式增量、累计快照与真实重试；不要按文本相似度去重。重试独立计入，失败请求有可信计数也计入。
2. 缺失保留未知，明确的零才计零。总量和子项不能重复相加；缓存命中率用同时有输入量和读缓存量的请求计算，附适用分母和覆盖数。能对账时以源计数复核并解释差异。
3. 交付逐请求记录、汇总及覆盖缺口。没有完整请求或任务清单时，只报告日志覆盖范围。比较时明确群组、配对依据和分母；条件不齐时可以描述差异，归因留待确认。

可用现有工具处理；需要标准字段、计算口径或批量汇总脚本时查阅[账本约定](references/ledger-contract.md)。

## 快速命令（三步管道）

> 输入目录约定：`adapt_claude_code.py` 默认把 `<sessions_root>` 下**第一级子目录名**当作 `trial_id`（同一 `trial_id` 内的恢复/分叉副本才会自动去重；若直接平铺多个 `.jsonl`，脚本会输出 `WARN` 并将每文件拆为独立 `trial_id`，此时请按 `<sessions_root>/<trial_id>/*.jsonl` 组织，或显式传 `--trial-id <id>` 合并同一试验的恢复会话）。
>
> ```text
> <sessions_root>/
>   trial_01/
>     orig.jsonl
>     resumed_fork.jsonl
>   trial_02/
>     run.jsonl
> ```

```bash
# 1. 将 Claude Code 会话轨迹转为标准记录（平铺恢复会话可加 --trial-id <id>）
python scripts/adapt_claude_code.py <sessions_root> --out records.jsonl

# 2. 去重并汇总逐请求用量、trial 覆盖、conflict_requests 与汇总指标
python scripts/ledger.py records.jsonl --out ledger_out

# 3. 分解多轮未缓存输入的前缀缺口（--page 按引擎 page_size / block_size 设定）
python scripts/prefix_gap.py ledger_out/requests.jsonl --page 64 --detail gaps.jsonl
```
