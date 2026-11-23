# 功能开关与参数归属

默认 `hicache=true`、`mooncake=true`、`mtp=true`。`features.mooncake` 仅控制模板的 L3 Store，不控制 PD Transfer Engine。Store 实际启用条件为 `hicache && mooncake`，CPU HiCache 不依赖 Store。功能关闭时以 `scripts/render.py` 的 feature policy 为准；最终值在 `params.json.resolved` 和 `params.md` 中确认。仅生成脚本的请求不授权启动服务。

## 仅关闭 Mooncake Store，保留 CPU HiCache

```toml
[features]
hicache = true
mooncake = false
mtp = true
```

`--params` JSON 同样接受 `features.mooncake=false`，优先于 TOML。此时保留 `--enable-hierarchical-cache`、`--hicache-ratio`、`--hicache-mem-layout`、`--hicache-io-backend`、`--hicache-write-policy` 以及与 HiCache 无关的 `--enable-two-batch-overlap`；仅移除 `--hicache-storage-backend=mooncake`、对应 `--hicache-storage-prefetch-policy` 和下面列出的四项 Store 环境变量。若用户显式改用非 Mooncake 的 L3 后端（例如 `file`），`mooncake=false` 不会删除该后端及其 prefetch 策略。实例覆盖不能重新引入被关闭的 Mooncake Store 参数。

旧版没有独立 Store 开关；若旧参数文件通过 `hicache=false` 关闭了 Mooncake，其 `args` 中的 HiCache 参数已经被移除。迁移时设置 `hicache=true, mooncake=false`，并从原配置或模板补回五项 CPU HiCache 参数后重新渲染；渲染器不会替已有参数文件补齐模板。

## 关闭 HICache

当前模板只在 Prefill 启用 HICache，所以其默认配置移除以下七项；若实例覆盖给 Decode 添加了同组参数，关闭功能时同样移除：

```text
--enable-hierarchical-cache
--hicache-ratio 3
--hicache-mem-layout page_first
--hicache-io-backend kernel
--hicache-write-policy write_back
--hicache-storage-backend mooncake
--hicache-storage-prefetch-policy timeout
```

`--enable-two-batch-overlap`（TBO）是计算/通信重叠优化，与 HICache 无关，因此不再随 `hicache=false` 一并删除。**注意 TBO 与 Prefill Context Parallelism 强耦合**：在 SGLang 0.5.18 / DeepSeek-V4 实测中，关闭 `--enable-prefill-cp` 但保留 `--enable-two-batch-overlap` 会在首 batch 触发 `TboForwardBatchPreparer.filter_batch` 崩溃；`render.py` 会在检测到“无 CP 却开 TBO”时输出明确告警。关闭 HICache 不等于关闭模型自身的 KV cache。

### 从日志确认是否关闭

`KV Cache is allocated`、`Memory pool end` 和 `Initialize ...TokenToKVPool` 是模型推理所需的 GPU KV 内存池记录，关闭 HICache 后仍会出现。不能根据这些日志或 GPU 显存占用判断 HICache 已开启。

核对本次启动的实际 `server_args`：关闭时应为 `enable_hierarchical_cache=False`；当前镜像的 `Tree cache initialized` 记录同时应为 `hicache_attached=False`。`hicache_ratio`、`hicache_mem_layout` 等字段仍可能打印镜像内置默认值，默认值的存在不表示该功能已启用。HICache 的主机内存/外部 Store 缓存层与 GPU KV 内存池分开判断；PD Transfer Engine 的保留也不表示启用了 HICache。

## Mooncake：传输引擎与 Store 分开

| 项目 | hicache=true, mooncake=true | hicache=true, mooncake=false | hicache=false |
| --- | --- | --- | --- |
| CPU HiCache 参数 | 保留 | 保留 | 移除 |
| `hicache-storage-backend` / `hicache-storage-prefetch-policy` | 保留 | 移除 | 移除 |
| worker 内的 Mooncake Transfer Engine | 保留，用于 PD KV 传输 | 保留，用于 PD KV 传输 | 保留，用于 PD KV 传输 |
| `--disaggregation-transfer-backend mooncake` | 保留 | 保留 | 保留 |
| RDMA 设备、`MC_ALLOWED_IBV_DEVICES`、`MOONCAKE_PROTOCOL=rdma` | 保留 | 保留 | 保留 |
| Store master / HTTP metadata | 生成脚本并启动 | 不生成、不上传、不启动 | 不生成、不上传、不启动 |
| master 工具、固定端口、Store segment 检查 | 执行 | 跳过 | 跳过 |
| `MOONCAKE_LOCAL_HOSTNAME` | Prefill 派生 | 不注入 | 不注入 |
| `MOONCAKE_TE_META_DATA_SERVER` | Prefill 派生 | 不注入 | 不注入 |
| `MOONCAKE_MASTER` | Prefill 派生 | 不注入 | 不注入 |
| `MOONCAKE_GLOBAL_SEGMENT_SIZE` | Prefill 派生，模板 25GB/rank | 不注入，不分配 Store segment | 不注入，不分配 Store segment |

当前核对的 SGLang 0.5.18 / DTK 26041 镜像，`sglang/srt/distributed/device_communicators/mooncake_transfer_engine.py` 的 `MooncakeTransferEngine.initialize()` 使用 `P2PHANDSHAKE`，不连接外部 Store master/metadata。`MOONCAKE_CHECK_SERVER` 和 `SGLANG_KV_LAYOUT_HCU_FA` 保留模板值，不属于这四项 Store 地址/容量配置。

`plan.json` 保留 `mooncake` 对象以明确状态：Store 关闭时 `enabled=false`；`hicache_enabled` 独立反映 CPU HiCache 状态，可以为 `true`。`launch_cmd`、`stop_cmd`、`listen_check_cmd`、`mem_cmd`、`log`、`expected_total` 为 `null`，`ports=[]`、`ranks=0`；`stop_order` 不包含 `mooncake`。输入 `[mooncake]` 的端口、segment 和 extra_args 可保留，关闭时不用于启动或检查。旧输出目录中的 `scripts/mooncake_master.sh` 在重新渲染时移除，远端已有组件必须另按已确认的旧计划停服，渲染器不操作远端。`features` 保存请求值，`feature_policy.mooncake.enabled` 与 `plan.mooncake.enabled` 保存实际状态；即使请求 `mooncake=true`，`hicache=false` 也会关闭 Store。

因此这里“关闭 Mooncake”指关闭 Store 服务；若用户要求连传输引擎也关闭，须另行选择并确认受当前模型/镜像支持的 PD 传输后端，不能只删传输库。

参考：[Mooncake 官方 PD 部署](https://kvcache-ai.github.io/Mooncake/deployment/integrations/sglang/pd-disaggregation.html)、[SGLang 传输引擎源码](https://github.com/sgl-project/sglang/blob/main/python/sglang/srt/distributed/device_communicators/mooncake_transfer_engine.py)。版本切换后核对实际镜像实现。

## 当前模板的 MTP / DSPARK 参数

以下是推测解码/草稿模型专用 server 参数；`mtp=false` 时全部移除：

| 参数 | Prefill 默认值 | Decode 默认值 | 用途 |
| --- | --- | --- | --- |
| `--speculative-algorithm` | `DSPARK` | `DSPARK` | 选择推测解码算法 |
| `--speculative-num-steps` | `1` | `1` | 推测步骤配置 |
| `--speculative-eagle-topk` | `1` | `1` | 草稿分支 top-k 配置，是否实际使用由算法实现决定 |
| `--speculative-num-draft-tokens` | `6` | `6` | 草稿 token 预算 |
| `--speculative-draft-model-path` | 派生为当前模型路径 | 派生为当前模型路径 | 草稿模型路径，关闭 MTP 时不派生 |
| `--speculative-moe-a2a-backend` | `none` | `deepep` | 草稿 MoE 通信后端 |
| `--speculative-moe-runner-backend` | 未显式传入 | `deep_gemm` | 草稿 MoE 计算后端 |

相关环境变量；`mtp=false` 时移除这些显式设置：

| 环境变量 | 当前两角色默认值 | 用途 |
| --- | --- | --- |
| `SGLANG_DSPARK_CONFIDENCE_RELAY_LAG_STEPS` | `2` | DSPARK 置信度传递的延迟步数 |
| `SGLANG_DSPARK_OPT_MARKOV_W2_TP_SHARD` | `1` | DSPARK Markov W2 的 TP 分片优化 |
| `SGLANG_DSPARK_ENABLE_MULTI_STREAM` | `1` | DSPARK 多 stream 优化开关，还受其它实现条件约束 |
| `SGLANG_DSPARK_FAST_KERNEL` | `1` | DSPARK 快速 kernel 路径 |
| `SGLANG_DSPARK_FAST_SAMPLING` | `1` | DSPARK 草稿快速采样 |
| `SGLANG_RAGGED_VERIFY_MODE` | `static` | 推测解码 verify 布局；也可能被其它推测解码算法使用 |

移除显式 env 设置并不意味着把镜像内置默认值强制设为 false；关闭入口是移除 `--speculative-algorithm` 等 server 参数。

下列配置虽与 MTP 性能/资源有关，主模型也使用，关闭 MTP 时保留：

- `SGLANG_DEEPEP_NUM_MAX_DISPATCH_TOKENS_PER_RANK`：通用 DeepEP dispatcher 容量，当前 Prefill `256`、Decode `512`；可能随草稿 token 数调优，但并非 MTP 专属。
- `--moe-a2a-backend`、`--moe-runner-backend`、`--deepep-mode`、DeepEP 配置文件；以及 `SGLANG_USE_FP8_W8A8_MOE`、`SGLANG_USE_DEEPGEMM_MOE`、ROCSHMEM/网络等通用运行配置。
- TP/DP/EP、CUDA Graph、显存比例、上下文长度等通用 server 参数；不能仅因与 MTP 一起出现在示例中就移除。

这些归属已通过当前使用镜像内的 `srt/models/deepseek_v4_dspark.py`、`srt/speculative/dspark_components/`、`srt/managers/overlap_utils.py`、`srt/layers/moe/token_dispatcher/deepep.py` 和 `srt/server_args.py` 核对，不能据名称推断其它版本的实现。

## 默认模型 profile

Prefill、Decode 模板默认均加入：

```bash
--json-model-override-args '{"dsv4_reasoning_effort_profile":"official"}'
```

这是 DeepSeek-V4 chat reasoning effort profile 的模型配置；不是 HICache 或 MTP 参数。两项功能关闭时仍保留。镜像内对应实现为 `srt/entrypoints/openai/chat_encoding.py` 的 `resolve_dsv4_reasoning_effort_profile()`，由 `serving_chat.py` 读取配置。

已有参数文件需显式迁移：将键 `dsv4_reasoning_effort_profile` 合并进两个角色已有的 `json-model-override-args` JSON 对象，再重新渲染。保留用户的其它 override 键，并把最终 JSON 交给用户核对。

## PD 参数强耦合与校验规则（`render.py`）

`scripts/render.py` 在校验阶段会检查以下基于 SGLang 0.5.18 源码与实测的参数约束：

- **TBO 与 Prefill CP（告警）**：`--enable-two-batch-overlap` 与 HiCache 无关，不再随 `hicache=false` 删除；但若 Prefill 关闭 `--enable-prefill-cp` 却保留 `--enable-two-batch-overlap`，SGLang 0.5.18 / DSV4 会在首 batch 触发 `TboForwardBatchPreparer.filter_batch` 崩溃，渲染器会发出告警（同时检查残留的 `cp-strategy`/`attn-cp-size`）。
- **非 Mooncake L3 后端（保留）**：`hicache=true, mooncake=false` 仅删除 `hicache-storage-backend=mooncake` 及对应 `prefetch-policy`；显式配置为 `file` 等其它后端时予以保留。若 `mooncake=true` 但 backend 不是 `mooncake`，渲染器提示改为 `mooncake=false`。
- **多 Prefill + `round_robin` + `write_back`（告警）**：`len(prefills) > 1` 且 `router.prefill_policy=round_robin` 搭配 `hicache-write-policy=write_back` 时，轮询分散易致跨实例 L3 命中率为 0，渲染器提示改用 `write_through` 或调整路由策略。
- **Decode 侧缓存强约束（硬校验错误 + 告警）**：
  - `--disaggregation-decode-enable-radix-cache` 仅可用于 decode；与 `disable-radix-cache`、`enable-hierarchical-cache`（L1-only）、`disaggregation-transfer-backend=fake` 互斥；与 `speculative-algorithm=DSPARK` 同开时必须同时设 `SGLANG_EXPERIMENTAL_DSV4_DECODE_RADIX_CACHE=1`。
  - `--disaggregation-decode-enable-offload-kvcache` 仅可用于 decode，必须配 `hicache-storage-backend` 且不能与 `disaggregation-decode-retraction-backup=host_pool` 共存；当前 DSV4 混合 SWA 池实测报 `Unsupported KV cache type`，渲染器另发告警。
  - `--enable-unified-cache-external-linker` 与 `--disable-radix-cache` 互斥；设置已弃用的 `SGLANG_ENABLE_UNIFIED_RADIX_TREE` 会发告警。
- **并行与 MTP 残留检查**：同时校验短名/长名 `dp`/`dp-size`、`ep`/`ep-size`（冲突报错）；手动删除 `speculative-algorithm` 但未关 `features.mtp` 时对残留 DSPARK 配置告警。
