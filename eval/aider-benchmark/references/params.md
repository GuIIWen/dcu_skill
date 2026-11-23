# aider-benchmark 参数与配置说明

本文件记录 aider `5dc9490bb` 的通用评测参数、模型配置 YAML、三层超时/重试语义以及 `litellm` 本地价格表行为。特定模型与推理引擎（DeepSeek-V4 + SGLang）的历史观测和本地仓库补丁记录见 [case-notes.md](case-notes.md)。

## 1. benchmark.py 常用命令行参数

| 参数 | 常见用法 | 说明 |
|---|---|---|
| `<运行名>`（位置参数） | `smoke-16`、`full-run` 等 | 结果目录名 = `<UTC 时间>--<运行名>` |
| `--model` | `openai/<MODEL_NAME>` | 必须与 `--read-model-settings` YAML 里的 `name` 完全一致，配置才会生效 |
| `--edit-format` | `diff`（常用）或 `whole` | 代码编辑格式 |
| `--threads` | 如 `8` | 并发执行的习题数 |
| `--tries` | 如 `2` | 每题最多尝试轮数；首轮未过时将测试报错反馈后重试 |
| `--num-tests` | 如 `8`、`16`，或不设（全量 225） | 先随机打乱再取前 N 题；需复现同一批题时改用 `--keywords` |
| `--keywords` | `go/exercises/practice/counter,java/...` | 逗号分隔，按**子串**匹配习题相对路径；写到 `语言/exercises/practice/习题名` 可精确命中 |
| `--new` | 每次新建运行均加 | 新建时间戳目录并复制整个数据集（约百万级文件，主要为 `node_modules`，耗时数分钟） |
| `--reasoning-effort` | 如 `low` / `high` / `max` | 透传进请求体顶层的 `reasoning_effort`（是否生效取决于后端） |
| `--read-model-settings` | `/benchmarks/<子目录>/model-settings.yml` | 加载自定义模型设置（见第 2 节） |
| `--exercises-dir` | `/benchmarks/polyglot-benchmark` | 容器内数据集目录 |
| `--stats <结果目录>` | 汇总统计 | 题数不足 225 时会提示 incomplete，属正常 |
| 环境变量 `AIDER_BENCHMARK_DIR` | `/benchmarks/<子目录>` | 隔离不同实验的结果输出目录 |
| `--thinking-tokens` | 慎用 | `models.py` 的 `set_thinking_tokens` 会把 `use_temperature` 置为 `False`，改变请求形态；若后端靠 `extra_body` 开思考，优先用 YAML 配置 |

## 2. 模型设置 YAML（`assets/`）

参考模板 [model-settings.example.yml](../assets/model-settings.example.yml)：

```yaml
- name: openai/<MODEL_NAME>
  extra_params:
    timeout: 600          # 单次请求超时（秒）
    max_retries: 0        # 关闭 openai 客户端自带重试
    temperature: 1        # 可选；不写时默认发送 0（见第 3 节）
    extra_body:
      chat_template_kwargs:
        thinking: true    # 仅适用于支持该字段的后端；其他后端按需替换或删除
```

- `extra_params` 在 aider 设完默认 `temperature` 之后才执行 `kwargs.update`（`aider/models.py`），因此可以覆盖 `temperature`。
- `extra_body` 中的键值会被合并到 HTTP 请求体顶层；`timeout`、`max_retries` 是客户端参数，**不会**出现在请求体里。
- **不关闭 `max_retries` 的影响**：openai 客户端默认再重试 2 次（共 3 次尝试），会与 aider 层重试相乘放大请求数和等待时间。
- 调整自定义参数后，建议先用本地假服务抓取一次实际请求体确认生效，再启动批量评测。`benchmark.py` 默认写死 `stream=False`（非流式）。

## 3. temperature

- 若模型名未命中 aider 内置 `model-settings.yml` 的特殊规则，`use_temperature` 默认为 `True`，aider 会发送 `temperature: 0`。
- 需要覆盖时，在自定义 YAML 的 `extra_params` 中显式设置 `temperature`（参见 [model-settings-temp1.example.yml](../assets/model-settings-temp1.example.yml)）。
- 即使 `temperature: 0`，推理服务的输出仍可能因批处理顺序、投机解码或浮点归约出现波动，单次运行不足以代表稳定性结论。

## 4. 超时与重试：三层机制

不要混淆以下三层配置：

| 层 | 位置 | 上游默认 | 常见评测配置 |
|---|---|---|---|
| 单次请求超时 | YAML `extra_params.timeout`（`models.py` 的 `request_timeout`） | 600 秒 | 按模型速度调整（如 300 / 600 / 1800 秒） |
| aider 层失败重试 | `benchmark/benchmark.py` 中的 `LONG_TIMEOUT`（`RETRY_TIMEOUT`） | `24 * 60 * 60` | 按需调小（例如 `0.25` 对应只重试 1 次） |
| openai 客户端重试 | YAML `extra_params.max_retries` | 2 | 建议设为 `0`，避免与上层重试相乘 |

`LONG_TIMEOUT` **不是**单次请求超时，而是指数退避的放弃阈值：每次失败后退避延迟从 `0.125` 秒起翻倍，超过 `LONG_TIMEOUT` 即放弃。因此重试次数约等于 `floor(log2(LONG_TIMEOUT / 0.125))`：

| `LONG_TIMEOUT` | 重试次数 |
|---|---|
| `< 0.25`（如 `0.1`） | 0 |
| `0.25` | 1 |
| `0.5` | 2 |
| `1` | 3 |
| `4` | 5 |
| `180` | 10 |
| `86400`（原值） | 19 |

- 单次 aider 调用最坏耗时约为 `(重试次数 + 1) × 请求超时`。一道题最多 `--tries` 轮，且每轮在模型回复后还可能触发额外调用（如修复 lint 提示），因此单题总耗时可能高于 `tries × (重试次数 + 1) × 请求超时`。
- aider 层重试时日志会出现 `Retrying in ... seconds`。

## 5. litellm 价格表与离线环境

- `litellm` 默认在 import 时请求 GitHub 拉取最新价格表，外网不可达时会等待约 5 秒超时后回退到内置备份。
- 在离线或外网受限环境中，可为容器设置环境变量 `LITELLM_LOCAL_MODEL_COST_MAP=True` 以跳过远程拉取（曾实测可显著缩短 `import litellm` 耗时，但在完整 benchmark 全流程中未单独做对照验证）。
- `benchmark.py` 的 import 链不加载 `aider.main`；若本地仓库改动了 `aider/main.py` 去读取相对路径文件（如 `model_prices.json`），只影响直接执行 `aider` CLI，不影响 `benchmark.py`。
