---
name: sglang-pd-deploy
description: 按模板渲染部署、重启、停止并验收标准化 SGLang PD 分离推理服务（单机或多节点，每个 P/D 实例完整落在单台机器，xPyD + Mooncake + sglang_router），提供两道硬确认关口、零手拼命令与定向释卡验收。单实例跨节点 TP/EP、探索优化、非 PD 或 vLLM 改用 dcu-serve-deploy。
metadata:
  version: "0.2.0"
---

# sglang PD 分离部署

## 适用范围与核心约定

- **仅支持标准化 SGLang PD 分离（单机或多节点，但每个 P/D 实例须完整落在单台机器上，即 `cards <= cards_per_node`）**（prefill + decode + mooncake + sglang_router，xPyD）。单实例跨节点 TP/EP、其它推理框架（如 vLLM）、非 PD 分离，或高频探索期调参（不想走完整 TOML/JSON 重渲染流程），请直接改用 **`dcu-serve-deploy`**，不要硬套本模板；`scripts/render.py` 会在校验阶段直接拒绝单实例跨节点配置。
- **目标场景门槛（可选 `[scenario]` 段）**：可在 `deploy.toml` 中声明 `purpose = "target" | "smoke"`、`min_context_length`（`target` 时必填，如 `262144`）、`target_concurrency`（配合 `target_concurrency_scope = "per_role" | "per_instance"`）与可选 `allow_pd_mismatch`。正式测试（`target`）下 `context-length < min_context_length` 或未声明的 P/D 容量差异会在渲染阶段直接拦截；未写 `[scenario]` 的旧配置标记为 `undeclared`（不自动背书为正式目标场景）。严禁为绕过启动 OOM 或图省事而静默缩减上下文长度、并发上限或关闭关键特性；确需降配排障必须显式标为 `purpose = "smoke"`。
- **可切换项**：模型（`[model] dir`、`served_model_name`）和 SGLang 版本（`[image] ref`）。模板默认参数面向 DeepSeek-V4-Flash + SGLang 0.5.18，换模型/版本后需按实际调整 `[env.*]` / `[args.*]`，渲染器不代为校验语义兼容性。
- **宿主机与容器模型路径**：`container.model_root` 以只读挂载到容器 `/model`，宿主机 `${model_root}/${model.dir}` 对应容器 `/model/${model.dir}`，容器检查必须确认 `config.json` 存在。
- **功能开关（`[features]`，默认全开）**：修改 `hicache`、`mooncake`（仅控制 L3 Store，保留 PD Transfer Engine）或 `mtp` 必须写入 `deploy.toml` 或 `--params` JSON 并重新渲染，不可仅口头记录。`hicache=true, mooncake=false` 保留 CPU HiCache 且关闭 Store；`hicache=false` 同时关闭 Store；默认 `--json-model-override-args '{"dsv4_reasoning_effort_profile":"official"}'` 与两项开关无关，关闭时保留。参数归属与日志判别（注意 `KV Cache is allocated` 不代表开启 HiCache）详见 [功能开关与参数归属](references/features.md)。
- **技能包文件（`<SKILL>`）**：[assets/deploy.example.toml](assets/deploy.example.toml)、[assets/deepep-config.json](assets/deepep-config.json)、[scripts/render.py](scripts/render.py)（输出放包外工作目录，保持包可独立安装）。**所有启动、docker run 和检查命令均取自 `plan.json`，禁止手拼；改参数一律改配置并重新渲染。**

## 必须遵守

1. **适配器解耦与前置只读**：连接适配器由用户选择，本 skill 不安装/修改连接服务（契约见 [连接适配器与分工](references/execution-and-adapter.md)）。第 3 步方案确认前，适配器仅允许执行只读命令。
2. **两道硬性确认关口**：第 3 步部署方案确认前不拉镜像/不建临时检查容器；第 5 步**对话中以 JSON 代码块完整展示最终参数**并获得明确确认前，不创建/启动部署容器、不上传部署脚本、不执行任何 `launch_cmd`。
3. **服务只在容器内运行**：mooncake master、sglang worker、router 及其运行期检查均通过 `plan.json` 中的 `docker exec` 在目标容器内执行，不在宿主机直接起服务或装依赖。
4. **环境检查只认镜像或目标容器**：目标容器未建时用 `image.tools_check_cmd`（`docker run --rm`，不挂设备、不起服务）；目标容器已存在用 `tools_check_cmd`（`docker exec`）。**严禁借用节点上其他容器判断环境**。
5. **启动阶段连续推进**：第 8 步开始后，日志无致命报错则自动推进至第 9 步验收完成，不在组件间停下询问“是否继续”；仅在致命报错、超 `startup_timeout_s` 或全部验收完成时停下。
6. **不动共享基础设施与定向释卡**：不改/不重启 docker，不改宿主机网络，不占他人卡/端口，不 `pkill` 他人进程；未经点名不删容器（含 `on_conflict = "recreate"`）。容器就绪后跑 `record_owner_cmd` 原子登记 64 位 ID 与 `StartedAt`，`stop_cmd`/`rm_cmd` 均先核验 `.owner` 并按 64 位 ID 执行。失败或停服时按 `stop_order` 停自有进程、**保留容器**，并跑 `nodes[].stop_verify_cmd` 仅核验自有容器、PGID、端口与分配卡号（**严禁全局 `kfd=0`**），未确认释卡标为 `cleanup_pending`。
7. **启动前复核与短轮询**：`exec` 默认超时 60 秒；拉镜像、服务启动均后台起、短轮询。若第 2 步预检与第 8 步启动之间经过拉镜像或较长等待，启动前紧贴着再复核一次 `cards_check_cmd` 与端口/容器身份以缩小共享节点竞态窗口（无外部租约时复核仅缩小窗口，不构成原子独占）。

## 流程

> 执行与审核分工（主流程/子 agent/单流程）及适配器核对细则见 [references/execution-and-adapter.md](references/execution-and-adapter.md)。顺序不得颠倒。

### 0. 确定连接适配器

选定能覆盖每个 `[nodes.<alias>]` 的连接方式（SSH/ProxyJump、Ansible、K8s exec/cp、remote-linux MCP、CI runner 或人工执行），核对 `run` / `upload`（保持 LF）/ `read_logs` 可用且不泄露凭据。

### 1. 准备 `deploy.toml`

1. 向用户确认 `deploy.toml` 本机路径；若无则从 `<SKILL>/assets/deploy.example.toml` 复制到工作目录。
2. 确认场景在适用范围内（非 PD 分离或单实例跨节点直接告知不支持）。按自然语言场景写 `[topology]`（由 `render.py` 自动展开卡号/端口/容器）；仅需指定卡号/端口或单实例覆盖时改用显式 `[[prefill]]`/`[[decode]]`（二选一）。
3. 收集必填项：`deploy.prefix`、节点 `target` 与 `ip`、`image.ref`、`container.work_dir`、`container.model_root`、`model.dir`，并用适配器确认各 `target` 可达。

### 2. 渲染 + 卡检查 + 预检（只读）

1. 本机运行（Python >= 3.11）：`python <SKILL>/scripts/render.py <deploy.toml>`（有参数文件时加 `--params <deploy.params.json>`）。校验失败直接汇报错误，不绕过。
2. **卡检查（远端最先做，主流程复查）**：对 `plan.json` 每个节点执行 `cards_check_cmd`（自动 `source /opt/hyhal/env.sh` 查 `hy-smi`/`rocm-smi`，不用其它容器或 `fuser` 替代）。任一卡 `BUSY` 立即停止并报告占用；`UNKNOWN` 须交原始输出由用户确认空闲。
3. **预检**：确认全卡空闲后对每个节点执行 `preflight_cmd`（`timeout=120`，只读检查 docker、真实镜像存储盘与 `/` 是否同盘、镜像、同名容器、端口、模型 `config.json`、`work_dir` 可写）。有 `FAIL` 立即停下修改配置重来；`WARN` 汇总到第 3 步。

### 3. 部署方案确认（硬性关口 1）

向用户汇报 `plan.md` 要点与预检 `WARN`：拓扑展开表与场景告警、对外地址与模型名、卡检查结果、需拉镜像的节点、容器复用/新建方案与完整 `docker run`、env/args 与默认基线的差异摘要。用户明确同意后才进入第 4 步。

### 4. 镜像拉取与工具检查（后台，与第 5 步并行）

1. 各节点执行 `image.check_cmd`（已存在且 `pull_policy != always` 则跳过）；需拉取时后台运行 `image.pull_cmd` 后**立即进入第 5 步**，间隙每约 30 秒检查 `pull_log` 与 `check_cmd`。遇拉取报错立即停止汇报，不改 docker 配置。
2. 镜像就绪的节点立即执行 `image.tools_check_cmd`（临时只读检查容器）。缺 `sglang`/`curl`/`sglang_router`，或 Store 开启时缺 `mooncake_master` → 停下报告，不建部署容器。

### 5. 参数确认（硬性关口 2，与拉镜像并行）

必须在本次对话中显式完成，不能用历史零散回复或“继续”替代：

1. 首次到此步将输出目录 `params.json` 复制为同目录 `<deploy名>.params.json`，后续渲染均加 `--params`（编辑规则见 [execution-and-adapter.md](references/execution-and-adapter.md#3-参数文件deployparamsjson编辑规则)）。
2. 在对话中用 ` ```json ` 代码块完整展示 `features`、`feature_policy` 移除清单、每个 member 的 `resolved` 完整最终 env/args、以及 `plan.json` 中 Mooncake/router 的启用状态与实际命令（较长时按角色/member 拆块，**不用省略号，不能仅给文件路径**），同时列出 `deploy.toml`/参数路径、卡号、端口、镜像、目录与容器/上传动作。
3. 明确询问“是否按这份最终参数启动？”。若用户要求改参数，写入 `deploy.params.json` 重新渲染并再次展示新 JSON；获明确确认后参数冻结。

### 6. 准备目录与容器（镜像工具检查通过 + 参数确认后）

1. 每节点以宿主机用户执行 `nodes[].prepare_dirs_cmd`（先建可写目录，避免容器 root 抢建）。
2. 按预检结论对 `containers[]` 执行 `run_cmd` / 复用 / `start_cmd`（`recreate` 须已单独确认容器名，并用 `ownership_check_cmd` 核对后按已核验完整 ID 执行 `rm_cmd` 再 `run_cmd`），随后对每个容器执行 `record_owner_cmd` 登记 64 位完整容器 ID 与 `StartedAt`。
3. 对每个目标容器执行 `tools_check_cmd`、`write_check_cmd`（确认工具、模型 `config.json`、`work_dir` 可写；复用老容器以此步为准）。仅 Store 开启且 `prefill_1` 缺 `rpc_port_ok` 时，提示用户把 `mooncake.rpc_port` 改回 50051 并重新渲染。

### 7. 上传文件与校验

对 `plan.json` 的每个节点按 `uploads` 列表上传第 5 步冻结版本的渲染文件（shell 脚本统一 LF），随后执行 `nodes[].upload_check_cmd`（校验存在、无 CRLF、`bash -n` 通过）与 `ls -l <deploy_dir>/scripts`，主流程复查后才允许启动。

### 8. 顺序启动（连续推进，不中途停下）

1. **Mooncake Store master**：仅 `plan.mooncake.enabled=true` 时跑 `mooncake.launch_cmd`，轮询 `listen_check_cmd` 至 `listening`（约 2 分钟）；关闭时跳过直接起 worker。
2. **所有 prefill 与 decode**：依次发出每个实例 member 的 `launch_cmd`。
3. **轮询就绪**（间隔 `poll_interval_s`，总超时 `startup_timeout_s`）：
   - 任一 member `alive_cmd` 为 `dead`、`error_scan_cmd` 命中致命错误或日志末 100 行出现 `Traceback`/OOM/端口占用 → 立即失败回滚。
   - 同步跑 `warning_scan_cmd`：已知非致命告警 `multimem all-gather disabled` 不判失败，记入最终报告。
   - **三项全部满足才算实例就绪**：(1) `ready_cmd` 输出 `ready`（`The server is fired up and ready to roll!`）；(2) `listen_check_cmd` 输出 `listening`；(3) `health_cmd` 返回 `200`。
   - **前两项满足前严禁探 `/health`，且不得缩短 `health_cmd` 的 30 秒超时**（服务端默认 20 秒，客户端提前断开会导致请求永久卡在 prefill inflight 队列并使后续 `flush_cache` 持续报 400）。
   - 任一实例超时未就绪按失败处理，**绝不**提前启动 router。
4. **router**：全部 worker 就绪后执行 `router.launch_cmd`（脚本自带 `router gate` 复查 worker health），依次轮询 `router.health_cmd` = `200` 与 `router.workers_check_cmd` = `registered`（最多约 5 分钟）。未全部 `registered` 前**严禁**向 router 发推理请求。

任何一步失败：按 `stop_order` 对已启动组件执行 `stop_cmd`，保留容器并汇报。

### 9. 验收与交付

主流程复查以下 6 项全部通过方算部署成功：

1. 每个 prefill/decode 的 `health_cmd` = `200`。
2. **启动日志容量核对**：对每个实例 rank0 执行 `log_capacity_cmd`（日志缺失或缺少容量关键行返回退出码 2 与 `CAPACITY_STATUS=INCONCLUSIVE`），逐实例核对启动日志中**实际生效 `context_len`**（不得被模型配置静默截断，正式场景须满足 `>= min_context_length`）以及**单实例实际分配的 `KV Cache` 总 token 容量**是否支撑目标上下文与并发；不满足或返回 `INCONCLUSIVE` 时不得宣称覆盖目标场景。
3. Store 开启时，每个 prefill member 的 `mooncake_ok_cmd` 等于 `mooncake_expected`；Store 关闭时跳过。
4. Store 开启时，`mooncake.mem_cmd` 总量等于 `mooncake.expected_total`；Store 关闭时跳过。
5. 在 `prefill_1` 容器执行 `final_curl_validate_batch_cmd`（`timeout=660`），确认按 prefill 数量发出的请求均有非空 `content` 或 `reasoning_content`，并核对 router 日志按 `round_robin` 覆盖全部 prefill。
6. 执行 `router.flush_cache_check_cmd`，末行必须为 `200 ok`（否则部署未通过，按排障手册处理）。

验收通过后汇报：对外地址（`router.url` + `/v1`）、模型名、用途分级（`target`/`smoke`）及实测 `context_len` / KV 容量、各组件日志路径、`plan.json` 独立入口路径（同目录 `params.json` 为自动发现的补充参数文件，按 `cache_probe.py --from-plan build/plan.json` 或 `from_pd_plan.py --plan build/plan.json [--params build/params.json]` 交接，不可把 `params.json` 单独当作入口）以及停服与定向释卡验收方法（`stop_order` + `nodes[].stop_verify_cmd`）。

## 运维与排障

清理推理 cache、停服/重启及常见故障排查见 [停服、清理缓存与排障手册](references/troubleshooting.md)。
