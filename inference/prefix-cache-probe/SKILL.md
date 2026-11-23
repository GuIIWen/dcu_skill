---
name: prefix-cache-probe
description: 在任意 OpenAI 兼容端点上探测前缀缓存行为（重复、追加、中途截断、复用生成 token、多轮会话），可多端点对照。用于判断引擎或部署的缓存是否按预期命中，例如两个平台上同一 agent 的未缓存输入差距很大时。离线轨迹分析用 token-ledger。
---

# 前缀缓存探针

判断引擎或部署的前缀缓存行为，做跨平台、跨版本对照。离线轨迹的未缓存输入分解交给 token-ledger 的 `prefix_gap.py`；两者结合，一个看在线行为，一个看真实负载。

1. 执行前确认端点是测试用的，或已获授权且当前空闲。默认参数下每个端点约 20 次请求（repeat 3、append 2、mid 3、gen 2、session 10）；共享服务上不要加大批量。API key 只通过环境变量名传入。
2. 先预览，确认端点、用例和请求数，再加 `--execute`：

   ```bash
   python scripts/cache_probe.py --endpoint 'A=http://<host>:<port>/v1|<model>' \
     --endpoint 'B=http://<host>:<port>/v1|<model>|<KEY_ENV>' --page <page_size>
   python scripts/cache_probe.py ...同上... --out results.jsonl --execute
   ```

   URL 是 `/v1` 根。若被测服务由 `sglang-pd-deploy` 部署，也可直接用 `--from-plan A=/path/to/plan.json`（可选 `|KEY_ENV`）自动读取 `router.url`、`served_model_name` 以及同目录 `params.json` 中的 `page-size`。`--page` 按引擎的 page/block 大小设置（sglang 的 `page_size`，vLLM 的 `block_size`），未指定且无法从 `params.json` 唯一确定时默认 256。默认 `--api chat`；`--ignore-eos` 是 sglang/vLLM 扩展参数，只在需要固定生成长度时加。
3. 输出每个请求一行（prompt_tokens、cached_tokens、ideal_cached、verdict 等），最后每个端点每个用例一行汇总。verdict：请求失败为 ERROR；cached_tokens 缺失为 UNKNOWN，不当 0；没有理想值为 INFO；`cached >= ideal - page` 为 HIT；大于 0 为 PARTIAL；否则 MISS。mid 用例的理想值按词比例估算，标 `ideal_approx`。有 ERROR 时退出码为 1。

## 解读

- 结论只适用于本次的 page、api、模板和版本，换任何一项要重测。
- chat 模式下若模板会丢弃历史 reasoning，gen 用例天然无法命中；要区分是引擎行为还是模板行为，用 `--api completions` 对照。
- `cached_tokens` 在某些引擎上是 batch 级或按层的计数，与逐请求口径不同时注明。
- 同一 prompt 第几次开始命中（repeat 的 `first_hit_at`）和是否复用生成 token（gen）在不同部署形态上可能不同，历史观测见[案例](references/cases.md)，只作参考，不作为判定依据。

## 交付

对照表（端点 × 用例 × verdict，附 session 的 Σcached/Σideal）、原始 jsonl 路径、本次 page/api/版本和限制说明。
