# 引擎护栏与离场边界（SGLang / vLLM 通用）

本文件沉淀 DCU/HCU 推理部署中高频踩坑的引擎核验口径、多机/非 HTTP 组件验收要点与症状离场边界，不绑定特定模型或旧版默认参数。具体 CLI 标志名以目标镜像内真实源码或 `--help` 为准。

## 1. SGLang 与 vLLM 关键观测对照

| 核验项 | SGLang | vLLM | 常见误判与注意 |
| :--- | :--- | :--- | :--- |
| **上下文上限参数** | `--context-length` | `--max-model-len` | 模型 `config.json` 可能给出更小上限；超出时 SGLang 常见需要 `SGLANG_ALLOW_OVERWRITE_LONGER_CONTEXT_LEN=1`，vLLM 常见需要 `VLLM_ALLOW_LONG_MAX_MODEL_LEN=1`。**必须核对启动日志实际生效值，不信传参。** |
| **KV Cache 实际容量** | 日志 `KV Cache is allocated. #tokens: <N>` / `max_total_num_tokens` | 日志 `GPU KV cache size: <N> tokens` / `# GPU blocks × block_size` | `KV Cache is allocated` 仅代表 GPU KV 池，**不代表开启了 HiCache**。必须按**单实例**核对总 token 容量是否支撑单条满 `min_context_length` 请求与目标并发；不可把多个独立副本的 KV 池相加冒充单请求容量。 |
| **并发与抓图边界** | `--max-running-requests`、`--cuda-graph-max-bs`（或 decode 专用） | `--max-num-seqs`、`--max-num-batched-tokens`、compilation / cudagraph capture sizes | 压测并发超过 CUDA Graph 捕获上限会退回 eager，性能剧烈失真；探索调优时需区分**单实例并发**与**全角色总并发**并分别核对调度上限和抓图上限。 |
| **前缀/分层缓存开关** | `enable_hierarchical_cache` + 日志 `hicache_attached`；PD 场景区分 Mooncake L3 Store 与 PD Transfer Engine | `--enable-prefix-caching`（及启动日志确认 prefix caching enabled） | SGLang 关闭 Mooncake Store 时仍需保留 `--disaggregation-transfer-backend mooncake`（PD 传输）；日志打印默认 `hicache_ratio` 不等于启用了 HiCache。 |
| **就绪判据（HTTP 入口）** | PID 存活 + `The server is fired up and ready to roll!` + 端口监听 & `/health` 200 | PID 存活 + `Application startup complete.` / `Uvicorn running on` + 端口监听 & `/health` 200 | **未看到 ready marker 与端口监听前，严禁短超时探 `/health`**；SGLang PD prefill `/health` 服务端超时默认 20s，客户端提前断开（如 `-m 5`）会卡死 inflight 队列并使后续 `/flush_cache` 持续返回 400。 |
| **清理推理缓存** | `POST /flush_cache`（优先经 router 广播，核对状态码 200 且无非空 `*fail*` 字段） | `POST /reset_prefix_cache`（如该版本支持） | 仅清运行时 KV/radix cache，不清模型权重或外部 L3 Store；冷缓存压测前须核对清理成功与实际 `cached_tokens == 0`。 |

## 2. 按组件职责的验收矩阵（多机 / 非 HTTP / PD 通用）

| 组件角色 | 适用形态示例 | 最低验收证据 |
| :--- | :--- | :--- |
| **HTTP 服务入口** | 单机 SGLang/vLLM API server、多机 rank0、PD router | 进程组存活 + 日志 ready marker + 端口监听 & `/health` 200 + 非空推理输出 |
| **非 HTTP worker / rank>0** | SGLang 多机 `--node-rank >= 1`、vLLM Ray/分布式 worker、无独立 HTTP 的执行 rank | 进程存活 + 预期 world/rank 数全部加入通信组（如 `--dist-init-addr` / Ray 节点登记完成）+ 无致命报错（不要求独立 HTTP `/health`） |
| **PD 传输与协调组件** | SGLang router + prefill/decode、vLLM disaggregated KV connector + proxy | 全部 worker 就绪后再启路由/代理 + 对端注册完成 + 实际跨阶段推理请求返回非空输出 |
| **多副本部署** | 多实例副本或多 prefill/decode | **逐实例**核验生效上下文与 KV 容量 + 核对路由日志确认流量覆盖所有目标副本 |

## 3. 常见部署阶段护栏

- **禁止借用无关容器做环境判断**：宿主机上其他运行中容器可能被手动装包或打过补丁；容器未建时只用目标镜像跑一次性只读 `docker run --rm`（不挂设备、不起服务），容器已建时只查目标容器。
- **系统盘保护**：Docker 29+ 若开启 `containerd-snapshotter`，镜像层落在 `/var/lib/containerd` 而非 `DockerRootDir`。预检时必须核对真实镜像存储路径所在挂载点不是 `/`。
- **物理宿主机归一化**：避免把同一台物理机写成多个别名并重复分配相同卡号；在所有节点上按物理宿主机维度核对卡号和端口不冲突。
- **启动前二次复核**：预检与实际启动之间若经过拉镜像或人工等待，启动前紧贴着再跑一次只读卡与端口复核，缩小共享节点竞态窗口（有外部租约时同步确认租约未过期）。
- **非致命告警与致命错误区分**：遇到已知非致命告警（如部分镜像上的 `multimem all-gather disabled`）且进程 alive 并正常 ready 时，记入交付清单不强行中止；出现 `Traceback`、OOM、`Address already in use`、`HIP error` / `CUDA error` 导致退出时立即停自有进程并保留容器与日志。

## 4. 症状离场边界（解耦交接，不硬绑外部仓库）

当问题超出“启动与容量部署”本身时，保留现场日志、落盘脚本与容器信息，按症状层级转入对应流程：

| 观察到的症状 | 归属层级 | 建议移交方向 |
| :--- | :--- | :--- |
| 宿主机缺驱动、未挂数据盘、Docker 落在系统盘 `/` | 节点初始化层 | `node-setup` |
| 显存远未满却启动 OOM、多卡 pinned memory / KFD 限额报错、驱逐停顿、容器内 `/dev/kfd` 不可见、共享盘只读满盘 | 引擎下层运行时层 | 底层运行时诊断流程（先查 `ulimit -l`、KFD/TTM 限额、锁页探测与磁盘水位） |
| 服务已启动但请求队列堆积、路由超时、健康检查抖动、线上请求重放 | 服务运维层 | 服务层事故排障流程 |
| 乱码、提前 EOS、logits 分叉、新旧镜像/跨平台精度回归 | 计算正确性层 | `precision-triage` |
| 前缀缓存命中率异常、多轮未缓存输入偏高 | 缓存观测层 | `prefix-cache-probe` / `token-ledger` |
| 端到端吞吐/延迟压测、算子调优与跨轮性能对比 | 压测与实验对比层 | 对应性能压测流程 + `experiment-manifest` / `regression-evidence` |
