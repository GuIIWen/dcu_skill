# 历史观测与特定模型/引擎参考（非通用默认值）

本文件保留历史评测中围绕 **DeepSeek-V4-Flash + SGLang 0.5.18** 以及特定本地 aider 改动所记录的经验线索。**这些数字和行为只对应当时的版本与部署条件，不能直接当作其他模型、其他引擎或当前部署的默认前提。**

## 1. SGLang 0.5.18 + DeepSeek-V4 服务端参数要点

以下条目来自对 SGLang 0.5.18 源码与启动日志的核对：

- **`--json-model-override-args '{"dsv4_reasoning_effort_profile":"official"}'`**
  - 启动时读取一次，不能按请求切换；更换 profile 需改参数重启服务。
  - `encoding_dsv4.py` 存在两种 profile：`official`（支持 `low`/`high`/`max`，默认 `low`）和 `preview`（支持 `high`/`max`，默认 `high`）。未传该参数且模型目录缺少 `encoding/encoding_dsv4.py` 时会回退到 `preview`。
  - 两种 profile 的系统提示文本映射不同，跨服务对照前必须核对两侧有效 profile 一致。
- **`reasoning_effort` 隐式开启思考**
  - 请求中携带非 `none` 的 `reasoning_effort` 时，`protocol.py` 会把 `chat_template_kwargs.thinking` 置为 `true`（若请求已显式给出 `thinking` 则以显式为准）。默认开关由环境变量 `SGLANG_DEFAULT_THINKING` 控制（默认 `False`）。
- **投机解码（MTP / DSPARK）**
  - `--speculative-algorithm DSPARK` 启用；移除全部 `--speculative-*` 参数即退回逐 token 解码（日志中 `speculative_algorithm=None` 且 `Decode batch` 无 `accept len`）。
  - `--speculative-num-draft-tokens` 需等于 `gamma + 1`（`gamma` 来自 checkpoint `config.json` 的 `dspark_block_size` 或 `--speculative-dspark-block-size`）；`--speculative-num-steps` 与 `--speculative-eagle-topk` 在 DSPARK 下固定为 1。
- **其他影响项**
  - `--context-length` 超过模型推导上限时需配 `SGLANG_ALLOW_OVERWRITE_LONGER_CONTEXT_LEN=1`。
  - `--reasoning-parser deepseek-v4` 将思考内容输出到 `reasoning_content`，最终回答输出到 `content`。

## 2. 单请求思考循环历史观测

使用 `assets/repro-spiral-matrix-lint-fix.json`（`cpp/spiral-matrix` lint 修复轮次）在 DeepSeek-V4-Flash 上观测到的现象（样本小且未控制并发/超时/上下文长度变量，**不可用于比较发生率**）：

- **启用 MTP（DSPARK）的 PD 实例**：10 并发、600 秒超时、`effort=low/high/max` 各 10 次，在 600 秒内正常结束的分别为 1/10、6/10、5/10，其余陷入重复输出 `Maybe the error is ...` 直至超时。
- **关闭 MTP 的实例**：3 并发、1200 秒与 1800 秒超时下均各出现 2/3 循环至超时（约 2.46 万 chunk、答案为空），说明循环现象**不依赖** MTP。
- 较慢实例（约 13.5 token/s）在 600 秒内最多输出约 8000 token，因此长思考请求即便未循环也可能触及超时。

## 3. 历史本地仓库补丁记录

历史测试中曾在 aider `5dc9490bb` 上做过两处本地改动（不要求新环境照搬，改动前务必备份）：

1. `benchmark/benchmark.py` 中将 `LONG_TIMEOUT = 24 * 60 * 60` 改为 `0.25`（将失败退避重试限制为 1 次）。
2. `aider/main.py` 中在 `import litellm` 前设置 `os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"`，并读取当前目录 `model_prices.json` 调用 `litellm.register_model(...)`（只影响直接运行 `aider` CLI，不影响 `benchmark.py`）。

## 4. 历史运行量级参考（仅作耗时与口径参考）

- 全量 225 题、8 线程、`--tries 2`、`diff`、思考开启、单次超时 600 秒、重试 1 次（启用 MTP 的 PD 服务，未传 effort）：总耗时约 12.5 小时，容器 12GB 内存未 OOM；`pass_rate_1` 18.2%（41/225），`pass_rate_2` 36.9%（83/225）；`summarize_results.py` 口径与官方 `--stats` 一致。
- 曾观察到 `bench.log` 中 `litellm.Timeout` 计数（538）与结果文件 `num_error_outputs` 之和（498）存在差异（原因未完全查明），以及词匹配 `Timeout`（637）会误计入 Java/Rust 测试堆栈中的超时词。
- 历史记录中曾出现零 token 却通过测试的习题（如 `ledger`、`tree-building`、`counter`），原因系初始模板代码已通过测试，汇总时须剔除核验。
