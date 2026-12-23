# DCU 推理部署 Human-in-the-Loop 确认与交付清单

用于 `dcu-serve-deploy` 启动前人工放行、逐实例容量验收与跨 Agent/人工交接。人工清单缺失项填写 `unknown`，不得凭猜测补齐；结构化机器交接文件 [deploy-record.example.json](deploy-record.example.json) 中可选未知字段使用 JSON `null` 或省略（不可写字面 `"unknown"`），必填字段缺失时停止交接。

## 高频 A/B 迭代快签块（同轮微调仅填此块，首次部署展开下方 0–5 节）

| `run_id` | 基线 `run_id` | 相对基线参数 Diff | 是否触碰 `min_context_length`/门槛 | 动卡前二次复核（卡/端口/容器） | 放行结论 |
| :--- | :--- | :--- | :---: | :---: | :---: |
| `{{run_id}}` | `{{baseline_run_id}}` | `{{param_diff}}` | `否 / 是（降级 smoke）` | `FREE / OK` | `GO / SMOKE ONLY / NO-GO` |

---

## 0. 任务元信息与最终放行结论

| 项目 | 内容 |
| :--- | :--- |
| 任务 / 运行 ID（`run_id`） | `{{run_id}}` |
| 基线 ID（迭代对比时填写） | `{{baseline_run_id_or_none}}` |
| 确认人 / 确认时间 | `{{approver}}` / `{{timestamp}}` |
| 最终放行结论 | **`GO`**（正式目标场景） / **`SMOKE ONLY`**（仅冒烟，禁用于正式结论） / **`NO-GO`**（阻断） |
| 阻断项或降配限制说明 | `{{blocking_reasons_or_degraded_limits}}` |

## 1. 目标场景与门槛（写操作前确认）

| 项目 | 本次设定 | 是否阻断 | 人工确认 |
| :--- | :--- | :---: | :---: |
| 用途分级 | `target`（`benchmark`/`eval`/`serving`） / `smoke`（禁用于正式结论） | 必填 | [ ] |
| 目标模型与引擎 | 模型路径 / served name / 引擎与版本（SGLang / vLLM / 其他） | 必填 | [ ] |
| 最低有效上下文（`min_context_length`） | 正式场景必填（如 `262144`）；降配冒烟须写明降配原因与限制范围 | `target` 阻断 | [ ] |
| 目标并发与作用域 | 并发数 + 作用域（`per_instance` / `per_role`）+ 必开特性（MTP/HiCache/Prefix Cache/KV dtype/并行形态） | 按需 | [ ] |
| 是否有静默降配或 P/D 不一致 | 否 / 是（若调小上下文、并发、抓图上限或关闭特性，必须显式列出） | 未确认阻断 | [ ] |

## 2. 宿主机只读预检、脚本快照与参数 Diff（动卡前确认）

| 物理节点 | 目标卡号 | 预检 `check_cards.sh` | 启动前二次复核 | 镜像存储盘（非 `/`）与余量 | 容器名与动作（新建/复用） | 人工确认 |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| `{{host}}` | `{{cards}}` | `FREE/BUSY/UNKNOWN` | `FREE/租约有效` | `{{mount / free}}` | `{{container / action}}` | [ ] |

- 真实镜像引用与 `digest`：`{{image_ref}}` / `{{sha256:...}}`
- 落盘启动脚本路径、SHA-256 摘要及校验状态（LF + `bash -n`）：`{{script_paths_and_sha256}}`
- 相对上一轮 / 基线的关键参数 Diff（首次启动写“首次部署”，迭代必列）：
  - `{{diff_summary}}`
- 脱敏后的完整启动命令（不可仅写文件路径或用省略号替代）：

```bash
{{sanitized_full_launch_command}}
```

## 3. 启动所有权登记（用于防误杀与定向释卡）

| 组件 | 物理节点 | 容器名 | 64 位完整 `container_id` | `StartedAt` | PGID / PID 快照路径 | 监听端口 | 分配卡号 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `{{comp}}` | `{{host}}` | `{{container}}` | `{{full_64_hex_id}}` | `{{started_at}}` | `{{pgid_and_file}}` | `{{ports}}` | `{{cards}}` |

## 4. 逐节点 / 逐实例容量与功能验收（交付前核对）

| 节点 / 实例 | 组件角色 | 就绪证据（HTTP 三判据或非 HTTP 通信组） | 实测 `context_len`（须 `>= min_context_length`） | 实测单实例 KV `#tokens` | 关键特性生效日志 | 结论 |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| `{{node/inst}}` | `HTTP / worker / router` | `{{log_line}}` | `{{effective_ctx}}` | `{{kv_tokens}}` | `{{features}}` | `PASS / FAIL / INCONCLUSIVE` |

- 最小推理请求验收（非空输出；多实例/PD 路由覆盖证据）：`{{probe_result_and_locator}}`
- 缓存清理验收（`/flush_cache` 或 `/reset_prefix_cache`，适用时）：`{{flush_result_or_na}}`
- 对外访问地址与日志定位：`{{endpoint_url}}` ｜ `{{log_paths}}`
- 已知告警与限制（含是否降配冒烟）：`{{warnings_and_limits}}`

## 5. 所有权核验、定向停服与释卡验收（结束或失败收尾时核对）

- 停服前所有权校验（`bash <SKILL>/scripts/verify_release.sh --mode check-ownership`）：`ownership_ok` / `not_present` / `ownership_mismatch` / `unknown`
- 停服后定向释卡校验（`bash <SKILL>/scripts/verify_release.sh --mode verify-release`，**仅核验本任务分配卡号，禁用全局 `kfd=0`**；无监听端口的非 HTTP worker 须显式传 `--no-ports-reason`；仅查卡请用 `--mode check-cards-only` 输出 `STATE=cards_free`）：
  - 输出状态：`STATE=released` / `STATE=cleanup_pending` / `STATE=ownership_mismatch`
  - 证据摘要（自有 PGID、端口、目标卡显存与 PID）：`{{release_summary}}`
  - 异常处置（当状态非 `released` 时必填）：责任人 `{{owner}}` ｜ 残留项 `{{residuals}}` ｜ 后续动作 `{{next_action}}`
