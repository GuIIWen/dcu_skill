---
name: dcu-serve-deploy
description: 灵活部署和调优 DCU/HCU 容器推理服务（覆盖 vLLM、非 PD、单实例跨节点 TP/EP、新模型与高频 A/B 探索），用硬约束守住场景门槛、共享宿主机安全、落盘可追溯与定向释卡验收。不绑模板渲染器；按模板交付的单机/多节点标准 SGLang PD（单实例不跨节点）改用 sglang-pd-deploy。
metadata:
  version: "0.1.0"
---

# DCU 灵活推理部署与约束护栏

面向海光 DCU/HCU 推理探索、新模型适配与高频 A/B 调优。**不绑定模板渲染器，不限 SGLang / vLLM、PD / 非 PD 或单机 / 多机拓扑**；放开启动脚本构造自由度，同时锁死场景有效性、宿主机安全、可追溯性与定向释卡 6 条硬约束。

## 适用范围与互斥路由

- **使用本 skill**：单个实例跨节点 TP/EP、vLLM 或其他容器化推理框架、非 PD（单机 TP/DP/EP、普通多副本）、新模型适配、高频 A/B 调参，或不想受限于固定 TOML/JSON 模板的部署探索。
- **改用 `sglang-pd-deploy`**：单机或多节点标准 SGLang PD 分离交付（每个 P/D 实例完整落在单台机器，按 `deploy.toml` + `render.py` 全量渲染并走两道模板关口）。
- **不负责（按症状离场）**：
  - 纯硬件/OS/驱动/Docker 初始化 → `node-setup`；
  - 显存未满启动 OOM、多卡 pinned memory / KFD 限额、驱逐停顿、设备不可见或共享盘只读满盘 → 底层运行时诊断流程；
  - 已上线服务的队列堆积、超时、请求重放与线上运维 → 服务层事故排障流程；
  - 输出乱码、提前 EOS、logits 分叉或跨平台精度回归 → `precision-triage`；
  - 完整压测统计与算子调优 → 对应性能压测/调优流程。
- **连接适配器解耦**：通过用户提供的任意连接方式执行（SSH/ProxyJump、Ansible、Kubernetes exec/cp、remote-linux MCP、CI runner 或人工执行），不安装或修改连接服务；若外部环境已提供集群卡状态或受管任务租约，可复用其观测或租约，但不作为前置依赖。

## 六条不可妥协的硬约束

1. **目标场景门槛先行（严禁静默降配）**
   - 写操作前必须明确**用途分级**：
     - `smoke`：仅验证镜像/权重可拉起或排障崩溃，**交付与记录必须打标 `SMOKE ONLY`，严禁用于正式性能/评测结论**；
     - `target`（`benchmark` / `eval` / `serving`）：必须先锁定最低有效门槛——必填 `min_context_length`（例如 256K 场景须 `>= 262144`），按需写明目标并发（明确单实例还是全角色总并发）与必开特性（MTP / HiCache / Prefix Cache / KV dtype / 并行形态）。
   - **禁止静默降配**：遇启动 OOM 或显存紧张时，严禁未经用户明确同意擅自调小上下文上限、并发上限、CUDA Graph 捕获批大小或关闭关键特性来“先拉起来”。若确需降配排障，须获确认并显式降级为 `smoke/degraded`，与正式基线物理隔离。
   - **同组参数一致**：PD 或多副本场景下，除明确声明的计划对照外，同组实例的上下文上限、KV 精度与核心特性配置须保持一致。

2. **共享宿主机与资源安全红线**
   - **动卡前只读预检 + 启动前二次复核**：按物理机执行 `bash <SKILL>/scripts/check_cards.sh --cards <卡号列表>`；任一目标卡 `BUSY` 立即停止并报告占用者，`UNKNOWN` 交原始输出由用户确认后继续，绝不抢占他人卡。经历耗时等待（确认/拉镜像）后，启动前紧贴再复核目标卡、端口与容器身份（无外部租约时仅缩小竞态窗口，不构成原子独占）。
   - **保护共享基础设施与零凭据泄漏**：镜像盘不得在 `/` 且留足余量；仅在容器内运行，不改宿主机 Docker/网络，未经明确点名不 `docker rm` 已有容器，不借用无关容器判镜像；凭据由连接适配器或运行环境管理，绝不落盘进脚本/日志/对话。

3. **脚本落盘、结构化记录与轻量确认**
   - **禁止黑盒命令行启动**：完整环境、启动命令与参数必须落盘为独立脚本（UTF-8、LF、`bash -n` 校验，并用 `setsid` 写单行 PGID 快照），同步记录镜像真实 `digest` 与轻量结构化交接文件 [deploy-record.example.json](assets/deploy-record.example.json)（无需模板渲染器，下游 `prefix-cache-probe` / `experiment-manifest` 可直接读取）。
   - **轻量确认关口**：首次新配置填 [HIL 清单](assets/deploy-checklist.md) 取得人工放行；同轮高频 A/B 迭代仅填清单顶部 6 行「迭代快签块」高亮 diff 及是否触碰门槛即可推进。

4. **按组件职责的就绪与引擎雷区护栏**
   - **按组件职责核验就绪**（兼顾 SGLang/vLLM、单机/多机、PD/非 PD）：
     - **HTTP 服务入口**：进程存活 + 启动日志 ready marker + 端口监听 & `/health` 200（前两项满足前**严禁短超时探 `/health`**，防 inflight 队列卡死导致缓存清理持续失败）；
     - **非 HTTP worker / 多机非 rank0 / 分布式 executor**：进程存活 + 预期 rank/worker 数全部加入通信组 + 无致命报错（不强求其暴露 HTTP `/health`）；
     - **PD 协调/路由组件**：全部上游 worker 就绪后再启动，确认全部 worker 注册完成且完成跨阶段联通验证后才放开业务流量。
   - **引擎细节核验不靠猜**：SGLang 与 vLLM 的具体参数、多机分布式要点、日志判别与排障离场边界见 [引擎护栏参考](references/engine-guardrails.md)。长任务一律后台起、短轮询。

5. **面向目标场景的真实验收（防短句假通过）**
   - **逐实例启动日志容量核对（必做）**：
     1. 按每个独立服务实例分别核对日志中**实际生效的上下文上限**（确认未被模型 `config.json` 静默截断，且正式场景满足 `>= min_context_length`）；
     2. 按每个独立实例分别核对**实际分配的 KV Cache 总 token 容量**：**不可将多个独立副本的 KV 池简单相加冒充单请求上下文能力**（例如两个 128K 副本不代表单请求可跑 256K）；总池不足以承载目标上下文或并发时直接标红，不得宣称满足目标场景；缺失容量日志记 `INCONCLUSIVE`；
     3. 核对关键特性实际生效日志（HiCache / Prefix Cache / MTP / 量化 / 后端路径），不以传参代替生效证据。
   - **最小功能与缓存验收**：对每个 HTTP 入口发最小推理请求验证非空有效输出（多实例/PD 确认路由与跨阶段覆盖）；若引擎暴露缓存清理接口且适用，验证清理返回正常。

6. **容器所有权防误杀与定向释卡验收**
   - **登记并核验所有权**：启动后立即将 64 位 `container_id`、`started_at`、`pgid_file`、`ports` 与 `cards` 写入 `deploy_record.json` / HIL 清单。任何停服或删容器前必须先跑 `verify_release.sh --mode check-ownership`（`STATE=ownership_mismatch` 退出码 3 立即中止），后续 `docker exec`/`docker rm` 绑定已核验容器 ID，严禁宽泛 `pkill`。
   - **定向释卡三重断言（禁用全局 `kfd=0`）**：保留单行 PGID 快照直至进程组彻底退出，随后运行 `verify_release.sh --mode verify-release` 同时核验（1）进程组/容器退出、（2）端口释放（无监听端口的非 HTTP worker 传 `--no-ports-reason <理由>`）、（3）仅本任务分配卡号空闲。详见脚本 `--help`；任何观测缺失或未确认完成均判 `STATE=cleanup_pending`，启动失败时停自有进程但保留容器与日志。

## 关键命令速查

```bash
# 1. 动卡前只读预检（阈值参数统一用 --busy-pct）
bash <SKILL>/scripts/check_cards.sh --cards 0,1,2,3 --busy-pct 5

# 2. 落盘脚本内用 setsid 启动并保存严格单行 PGID 快照（纯单行整数，或 PGID=<n>|START_TICKS=<t>|STARTED_AT=<ISO8601>）
setsid python3 -m sglang.launch_server ... >"$LOG" 2>&1 </dev/null &
pgid=$!
st=$(awk '{sub(/^.*\) /,""); print $20}' "/proc/$pgid/stat" 2>/dev/null || true)
if [[ $st =~ ^[0-9]+$ ]]; then
  printf 'PGID=%s|START_TICKS=%s|STARTED_AT=%s\n' "$pgid" "$st" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$PGID_FILE"
else
  printf '%s\n' "$pgid" >"$PGID_FILE"
fi

# 3. 停服前所有权校验
bash <SKILL>/scripts/verify_release.sh --mode check-ownership \
  --container <name> --expect-container-id <64位完整ID> --expect-started-at <StartedAt>

# 4. 停服后定向释卡三重验收（输出 STATE=released 方可宣布释卡完成）
bash <SKILL>/scripts/verify_release.sh --mode verify-release \
  --cards 0,1,2,3 --ports 30000 --busy-pct 5 \
  --container <name> --expect-container-id <64位完整ID> --expect-started-at <StartedAt> \
  --container-pid-file /work/run/serve.pgid

# 5. 结构化交接下游（直接传 deploy_record.json，无需手工抄字段）
python eval/experiment-manifest/scripts/from_pd_plan.py --plan deploy_record.json --out manifest.json
python inference/prefix-cache-probe/scripts/cache_probe.py --from-plan deploy_record.json
```

## 执行流程

1. **定场景与连接方式**：确认连接适配器、用途分级（`smoke` / `target`）、最低场景门槛（`min_context_length`、目标并发作用域、关键特性）及引擎/拓扑形态。
2. **只读预检**：在各物理节点执行 `check_cards.sh --cards <卡号>`，核对镜像盘（非 `/`）、磁盘余量、端口、容器现状与模型 `config.json`。有阻塞项立即停下汇报。
3. **构造脚本与 HIL 确认**：落盘启动脚本（LF、`bash -n` 校验、写单行 PGID 快照），按 [HIL 清单](assets/deploy-checklist.md) 展示摘要（迭代用顶部快签块高亮 diff）并取得人工放行。
4. **启动前复核与后台启动**：紧贴启动前复核卡/端口/容器身份；记录 `deploy_record.json`（含 64 位容器 `Id` 与 `StartedAt`），后台启动并按组件职责轮询就绪；全部 worker 就绪后再启 router/网关。
5. **逐实例容量核验与交付**：从各实例日志提取实测 `context_len`、KV `#tokens` 与特性生效证据，完成最小推理和缓存验收，更新 HIL 清单与 `deploy_record.json` 交付下游（`experiment-manifest` / `prefix-cache-probe` 可直接读取，无强依赖）。
6. **所有权核验、定向停服与释卡验收**：先跑 `verify_release.sh --mode check-ownership`，再按已核验容器 ID 停自有进程组，最后跑 `verify_release.sh --mode verify-release` 确认 `STATE=released`。
