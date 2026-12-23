# 标准记录 v1 与账本语义

本格式用于可选的批量汇总脚本；有现成工具时可沿用其数据格式，并验证相同的计数规则。脚本从技能目录运行：`python scripts/ledger.py records.jsonl --out OUTPUT_DIR`，输出 `requests.jsonl`、`trials.csv` 和 `summary.json`。退出码 2 表示输入或计数契约错误；修正或披露错误，不能静默丢行后宣称完整。

每行一个累计用量快照（流式增量先按源语义归并）：

```json
{"run_id":"r1","trial_id":"t1","session_id":"s1","request_id":"m1","attempt_id":"1","revision":0,"kind":"main","status":"success","format":"openai","usage":{"prompt_tokens":100,"completion_tokens":20,"prompt_tokens_details":{"cached_tokens":80}},"source":{"path":"trace.jsonl","locator":"line:5"}}
```

必填：run_id、trial_id、session_id、request_id、attempt_id（非空字符串），revision（非负整数），kind（main/subagent/compaction/unknown），status（success/failed/cancelled/unknown），format（openai/anthropic/normalized），usage（对象或 null），source（非空 path 和 locator）。ID 缺失时用原始文件+事件位置生成稳定 ID，并报告无法跨文件去重的局限，不按文本相似度去重。

可选：seq（非负整数，请求在会话内首次出现的顺序）、context_reset（bool，该请求前上下文被重置，如 compaction）。字段存在时校验类型；同一去重键的各条 revision 必须一致，否则报错。两者原样带到 `requests.jsonl`，缺省时不输出。前缀缺口分解（`scripts/prefix_gap.py`）依赖 seq，并把 context_reset 为真的请求按会话首次调用处理。

`scripts/adapt_claude_code.py` 把 Claude Code 会话 transcript 转成本格式：`python scripts/adapt_claude_code.py <root> [--run-id ID] --out records.jsonl`。trial_id 取 root 下第一级目录名，run_id 默认取 root 目录名；request_id=message.id，同一 message.id 的多行按行号作为 revision；seq 为该 message.id 在本文件首次出现的序号，compact_boundary 之后的第一个请求 context_reset=true。恢复或分叉会话会把旧消息连同原 message.id、usage 和时间戳复制进新文件并换新 sessionId；适配器按文件时间先后认定原件，副本跳过并在 stderr 报告条数，不重复计数；分叉会话的第一个新请求按首次调用计。局限：CC 重试会产生新的 message.id，attempt_id 固定为 "1"，无法把重试关联到同一逻辑请求。

去重键包含 run/trial/session/request/attempt。attempt_id 代表真实模型调用尝试，同请求重试不能合并；同一调用复制到另一文件时保留相同键。revision 表示源事件顺序，不是输入文件遍历顺序。重复 revision 的内容若冲突，脚本报错。末尾 usage 为空时保留最近非空快照；多个非空快照以最高 revision 的完整快照为准，不逐字段取最大或累加。缺少字段的增量必须由适配器依据源语义先合并。

summary 的去重审计字段分别为 duplicate_records（相同 attempt/revision 的重复记录）、superseded_snapshots（同 attempt 的其他 revision 快照数）和 collapsed_records（归并总行数，等于前两项之和）。不能把快照历史计作真正重复日志。

计数即使不完整也必须自洽：已知的 read、creation、uncached 不能超过已知 total；已知 read+creation 不能超过 total；creation 不能超过 uncached；三者齐备时 total=read+uncached。未知字段保留 null，不为通过校验强行补零。

格式定义：任意来源都可以适配到 `normalized`；另外两个名称只指定已核实的字段布局。
- openai：input_total=prompt_tokens；output=completion_tokens；cache_read=prompt_tokens_details.cached_tokens；input_uncached=input_total-cache_read。cache_creation 缺省为 null，因为该接口通常未单列；未缓存总量可由差值确定。
- anthropic：input_total=input_tokens+cache_read_input_tokens+cache_creation_input_tokens；input_uncached=input_tokens+cache_creation_input_tokens；output=output_tokens。三个输入字段任意缺失，则相应无法计算的和为 null。
- normalized：usage 直接给 input_total、cache_read、cache_creation、input_uncached、output，所有值为非负整数或 null；并保留适配依据。不允许从服务端 prefill batch 计数伪装成逐请求 usage。

OpenAI 输出 detail 中的 reasoning_tokens 通常是 completion_tokens 子项，不额外相加；Anthropic 或网关转换的具体口径先核实。脚本不计算 reasoning 拆分，也不进行价格计算。

汇总每个指标为 {known_subtotal, known_requests, total_requests, complete_total}；有任何请求未知时 complete_total=null。零请求的 complete_total=null。命中率仅在 total/read 两项都已知的请求子集计算，附 eligible_requests 和 eligible_input_total，名为 cache_hit_rate_known_subset；输入总量为零时比例为 null。

status 是执行状态，不决定消耗是否计入。原始题目 reward/exception 另存，不把 failed 自动映射为零 token。summary 按 run 以及调用 kind 汇总，跨 run 的数值不能用作一个实验结论。

对于没有天然试验编号的日志，可以用稳定的会话或采集批次作为聚合组，并标注其含义。`trials.csv` 只包含日志里见到的组；只有掌握完整任务清单才可报告总体和零调用组。按双方共同样本分析时另列分母，不能以成功样本代替全量。

## 前缀缺口分解

`python scripts/prefix_gap.py OUTPUT_DIR/requests.jsonl [--kind main] [--page 256] [--small 4096] [--detail gaps.jsonl]`。按 run/trial/session 分组、按 seq 排序；组内有请求缺 seq 或存在重复 seq 记为 unordered，input_total 或 cache_read 为 null 记为 incomplete，两类都不参与分解，只计数。相邻两次调用（P=上次 input_total，T=本次 input_total，C=本次 cache_read）：首次调用或 context_reset 计 first（T-C）；否则按物理可复用上界 `M = min(P, T)` 分解为非负新增 `app = max(0, T - P)`、复用生成 `beyond = max(0, C - P)` 与真实前缀缺口 `gap = max(0, M - C)`（严格满足 `0 <= gap <= T - C`，按 `<=page` / `<=small` / 更大分三档），上下文收缩另记 `shrink_pairs` 与 `shrink_tokens = max(0, P - T)`，不再把裁剪掉的 token 伪装成负 `app` 或虚假 `gap_big`。恒等式 `uncached = first + app - beyond + gap_page + gap_small + gap_big` 与物理边界不成立时脚本报错。每个 run 输出一行 JSON；`--detail` 每个 big gap 输出一行，含 seq、P、C、T、gap、prev_output、shrink（T<P）和来源。

`--page` 要按引擎的 page/block 大小设置（sglang 的 page_size，vLLM 的 block_size），256 只是默认值。beyond>0 表示复用到了上一轮生成的 token。big gap 只说明上一轮前缀未被复用，原因（缓存驱逐、模板改写历史、shrink 时的上下文裁剪）要另行核实。
