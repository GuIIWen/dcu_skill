# inference/ · 推理部署、缓存探测与精度定位类目

> 返回总览：[仓库根目录 README](../README.md) ｜ 包含分层：`infra`（`dcu-serve-deploy`、`sglang-pd-deploy`）、`methodology`（`precision-triage`、`prefix-cache-probe`）

本类目覆盖海光 DCU 推理服务部署（灵活约束型与标准化 PD 模板两条互斥路线）、在线前缀缓存探测以及精度问题定性与定位。

## inference/dcu-serve-deploy（`dcu-serve-deploy`）：DCU 灵活推理部署与约束护栏

- **分层**：`infra`
- **流程**：定用途分级与最低场景门槛（`smoke` / `target`、`min_context_length`）→ `scripts/check_cards.sh` 与宿主机只读预检 → 构造落盘脚本并经 HIL 轻量确认（迭代高亮 diff）→ 后台启动与三判据轮询 → 日志容量核验（`context_len` / KV Cache `#tokens`）与功能验收 → `scripts/verify_release.sh` 定向停服与释卡验收。

| 文件 | 说明 |
|---|---|
| [SKILL.md](dcu-serve-deploy/SKILL.md) | 适用范围、与 `sglang-pd-deploy` 互斥路由、六条硬约束与执行流程 |
| [references/engine-guardrails.md](dcu-serve-deploy/references/engine-guardrails.md) | SGLang / vLLM 关键观测对照、部署雷区护栏与症状离场边界 |
| [assets/deploy-checklist.md](dcu-serve-deploy/assets/deploy-checklist.md) | Human-in-the-Loop 部署确认（含高频 A/B 迭代快签块）、容量验收、所有权登记与释卡交接清单 |
| [assets/deploy-record.example.json](dcu-serve-deploy/assets/deploy-record.example.json) | 轻量结构化部署记录（约 20 键，无渲染器），可直接交 `experiment-manifest` 与 `prefix-cache-probe` |
| `dcu-serve-deploy/scripts/check_cards.sh` | 只读核验指定卡号显存与 PID 占用（`FREE`/`BUSY`/`UNKNOWN`） |
| `dcu-serve-deploy/scripts/verify_release.sh` | 停服前容器所有权校验（`Id` + `StartedAt`）与停服后定向释卡验收（禁用全局 `kfd=0`） |
| `dcu-serve-deploy/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：不绑定模板渲染器，覆盖 vLLM、非 PD、单实例跨节点 TP/EP、新模型适配与高频 A/B 调参；严禁静默降配（如用 64K 冒充 256K 有效测试）；停服仅校验本任务自有资源，不误伤同机同事任务。离线测试：`python scripts/manage.py test --skill dcu-serve-deploy`。

## inference/sglang-pd-deploy（`sglang-pd-deploy`）：SGLang PD 分离部署

- **分层**：`infra`
- **流程**：`deploy.toml` → `scripts/render.py` 渲染 → 卡检查与预检 → **关口 1 方案确认** → 后台拉镜像与一次性镜像工具检查 → **关口 2 最终参数 JSON 确认** → 建容器并上传 → 连续启动至验收完成。

| 文件 | 说明 |
|---|---|
| [SKILL.md](sglang-pd-deploy/SKILL.md) | 适用范围、硬性关口、主流程与验收判据 |
| [assets/deploy.example.toml](sglang-pd-deploy/assets/deploy.example.toml) | 脱敏部署清单模板（默认 1P1D、每实例 8 卡、两台节点） |
| [assets/deepep-config.json](sglang-pd-deploy/assets/deepep-config.json) | 默认 DeepEP 配置 |
| `sglang-pd-deploy/scripts/render.py` | 拓扑展开、单机实例校验、生成脚本、`plan.md`、`params.md`、`params.json`、`plan.json` |
| [references/features.md](sglang-pd-deploy/references/features.md) | CPU HiCache、Mooncake Store、MTP 开关、PD 传输、默认模型 profile 与日志判别 |
| [references/execution-and-adapter.md](sglang-pd-deploy/references/execution-and-adapter.md) | 连接适配器契约、主流程/子 agent 分工与 `deploy.params.json` 编辑规则 |
| [references/troubleshooting.md](sglang-pd-deploy/references/troubleshooting.md) | 清理推理 cache、停服/重启与常见故障排查表 |
| `sglang-pd-deploy/agents/openai.yaml` | skill 展示信息与调用提示 |

快速渲染：

```bash
cp inference/sglang-pd-deploy/assets/deploy.example.toml deploy.toml
# 先编辑 deploy.toml 补齐必填项：image.ref、container.work_dir/model_root、model.dir、nodes.*.target 与 ip（未填占位符会被渲染器拒绝）
python inference/sglang-pd-deploy/scripts/render.py deploy.toml
```

要点：所有命令均取自 `plan.json`（下游桥接以 `plan.json` 为独立入口，同目录 `params.json` 为自动发现的补充参数文件）；`hicache=true, mooncake=false` 保留 CPU HiCache 与 PD 传输并关闭 L3 Store；`render.py` 适用于单机或多节点（每个 P/D 实例完整落在单台机器），并在校验阶段直接拒绝单实例跨节点配置；参数确认必须在对话中以 JSON 完整展示最终值。离线测试：`python scripts/manage.py test --skill sglang-pd-deploy`。

## inference/precision-triage（`precision-triage`）：精度问题定性与定位

- **分层**：`methodology`
- **流程**：从单条异常样本入手 → 区分外部配置/服务/解析/正常波动与计算正确性异常（`EXTERNAL` / `COMPUTE_EVIDENCE` / `UNRESOLVED` / `WITHIN_MEASURED_VARIATION`）→ 固定输入重放 → 证明实际路径与写回契约 → 定位首个分歧 → 单变量验证、归层定责与分层验收。

| 文件 | 说明 |
|---|---|
| [SKILL.md](precision-triage/SKILL.md) | 入口分流、计算定位六步法与最小交付标准 |
| [references/dcu-hcu.md](precision-triage/references/dcu-hcu.md) | Hygon DCU/HCU 专项：最小运行信息、厂商私有路径、融合开关二分与工具选择 |
| [references/cross-platform-parity.md](precision-triage/references/cross-platform-parity.md) | DCU/NV 等跨平台对照准入、条件对齐与跨生态/跨仓库源码溯源 |
| [references/parameter-effects.md](precision-triage/references/parameter-effects.md) | 部署与生成参数反查方法 |
| [references/replay-and-comparison.md](precision-triage/references/replay-and-comparison.md) | 固定输入重放、写回/别名契约探针、logits/张量误差口径与比较方法 |
| [references/case-evidence.md](precision-triage/references/case-evidence.md) | 历史案例线索与结论边界 |
| [assets/diagnosis-template.md](precision-triage/assets/diagnosis-template.md) | 可按需删减的精度定位记录模板 |
| `precision-triage/agents/openai.yaml` | skill 展示信息与调用提示 |

离线测试：`python scripts/manage.py test --skill precision-triage`。

## inference/prefix-cache-probe（`prefix-cache-probe`）：前缀缓存探针

- **分层**：`methodology`
- **流程**：确认端点可用且已授权 → 默认预览计划 → `--execute` 发送（repeat / append / mid / gen / session）→ 读对照表。

| 文件 | 说明 |
|---|---|
| [SKILL.md](prefix-cache-probe/SKILL.md) | 用途、执行前检查、解读和交付 |
| `prefix-cache-probe/scripts/cache_probe.py` | 探针脚本，支持 `--endpoint` 或 `--from-plan`/`--from-record [NAME=]<plan.json|deploy_record.json>`，默认预览 |
| [references/cases.md](prefix-cache-probe/references/cases.md) | 历史观测，不作为判定依据 |
| `prefix-cache-probe/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：单端点默认约 20 次请求；`cached_tokens` 缺失记 `UNKNOWN` 不当 0；使用 `--from-plan` / `--from-record` 时自动读取 `plan.json`（及同目录已校验的 `params.json`）或 `dcu-serve-deploy` 的 `deploy_record.json` 中的端点、`served_model_name` 与 `page_size`；离线轨迹缺口分解配合 `token-ledger` 的 `prefix_gap.py`。离线测试：`python scripts/manage.py test --skill prefix-cache-probe`。
