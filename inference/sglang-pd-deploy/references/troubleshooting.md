# 停服、清理缓存与排障手册

本文件包含 SGLang PD 分离部署的运行时缓存清理、停服/重启操作以及常见故障排查表。

## 1. 清理推理 Cache

- 运行中的服务优先通过 `plan.json` 中的 `router.flush_cache_cmd` 调用 router 的 `POST /flush_cache`，由 router 广播到所有 HTTP worker；返回的 `workers_flushed` 必须等于 `plan.json` 中的后端数量。
- 该操作只清理 sglang 运行时 KV / radix cache，不删除模型文件、Docker 镜像或宿主机 page cache；有运行中或排队请求时，先等待请求结束再重试，并确认 router 与所有后端仍健康。
- 仅当 router 不支持 `/flush_cache` 时，按实例逐个调用后端的 `POST /flush_cache` 并逐个核对 HTTP 200。

## 2. 停服与重启

- **停全部**：按 `plan.json` 的 `stop_order` 逐个停止。实例名需对其全部 `members` 分别执行 `stop_cmd`；`router` 和（启用时的）`mooncake` 使用顶层 `stop_cmd`。保留容器。
- **重启单个实例**：先对该实例所有 `members` 执行 `stop_cmd`，再执行 `launch_cmd`，按 `SKILL.md` 第 8 步三项就绪判据轮询。重启 prefill 后 router 一般无需重启；改了实例端口必须重新渲染并重启 router。
- **修改 `deploy.toml` 后重新部署**：重新渲染 → 卡检查与预检 → 关口 1 方案确认 → 关口 2 参数确认 → 停掉受影响组件 → 重新上传脚本 → 启动与验收。
- **删除容器**：仅在用户明确点名要求时，对指定容器执行 `rm_cmd`。

## 3. 常见故障排查

| 现象 | 处理 |
|---|---|
| prefill 日志卡在 bootstrap / decode 一直等 prefill | 核对 router 中每个 prefill 的 bootstrap 端口与实例一致（均来自 `plan.json`）；检查 `SGLANG_DISAGGREGATION_BOOTSTRAP_TIMEOUT` |
| Mooncake Store 开启时 `Mem Storage` 为 0 / prefill 日志无 `Mooncake store setup successfully` | 检查是否缺 `--enable-hierarchical-cache`，或 `MOONCAKE_MASTER`/metadata 地址不通（在 prefill 容器内 `curl http://<p1 ip>:<metadata_port>/metadata`）。Store 关闭时这些检查不适用 |
| 服务起不来，需要看硬件 / 网络 | 对相关节点跑 `nodes[].diag_cmd`（只读：卡占用、网卡、IB 设备与端口状态、GID、内存）。按需执行，不作部署前例行检查 |
| RDMA / rocshmem 初始化失败 | 跑 `diag_cmd` 核对 GID：`ROCSHMEM_IB_GID_INDEX`（默认 0）应指向 RoCE v2 + IPv4 对应 index；核对 `ib_devices` 与实际 IB 设备 |
| 请求一直不返回 / 卡在 prefill 或 decode 队列 | 多半是 router 在 worker 就绪前就收到了请求。先 `stop_cmd` 停 router，按 `stop_order` 停并重启所有 prefill/decode，按三项就绪判据全部就绪后再起 router、等 `workers_check_cmd` 输出 `registered` 后再发请求 |
| router 日志 `router gate: ... not 200 ... router not started` | 对应 worker 在超时内未就绪：查该实例 rank0 日志和 `error_scan_cmd`，修复后再起 router |
| `flush_cache` 非 `200 ok`，某 prefill 报 `HTTP 400`，日志有 `Cache not flushed because there are pending requests. #queue-req: 0, #running-req: 0` 且 `#inflight-req` 持续非 0 | 有 `/health` 请求在客户端超时断开后卡在 inflight 队列（常见于手写过短 curl 超时）。仅对该实例所有 members 跑 `stop_cmd` 再 `launch_cmd` 等就绪（已有 JIT 缓存会较快），再重跑 `flush_cache_check_cmd`；router 与其它实例无需重启 |
| `Address already in use` | 端口被其他进程占用；改端口后重新渲染 |
| `already running` | 该 member 的 pid 文件指向的进程仍存活；先对其跑 `stop_cmd` |
| 镜像拉取报 HTTPS 相关错误 | 节点 docker 未将该仓库配置为 insecure registry；停下交给用户处理，不自行改 docker 配置 |
| 以上均不匹配、服务仍起不来，或用户要求参考官方方案 | 查阅 Hygon 推理 cookbook（https://github.com/HYGON-AI/inference-cookbook-das ），按模型名、sglang/DTK 版本与报错关键字比对 env/args。仅在这两种情况下查阅；据此调整参数时仍须改 `deploy.toml` / `deploy.params.json`、重新渲染并经用户确认 |
