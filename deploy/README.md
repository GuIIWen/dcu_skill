# deploy/ · 节点初始化类目

> 返回总览：[仓库根目录 README](../README.md) ｜ 所属分层：`infra`

本类目覆盖全新 Ubuntu + 海光 DCU 节点的基础环境初始化（勘察、空白盘挂载、Docker CE 与海光 DCU 驱动安装）。

## deploy/node-setup（`node-setup`）：节点初始化

流程：`scripts/survey.sh` 勘察 → 挂盘 → 装 docker → 装 DCU 驱动 → 收尾（重启前需确认）。

| 文件 | 说明 |
|---|---|
| [SKILL.md](node-setup/SKILL.md) | 流程、确认关口与局限 |
| `node-setup/scripts/survey.sh` | 只读勘察：空白盘、根盘祖先、holders、sudo、docker、驱动、网络、memlock/KFD |
| `node-setup/scripts/setup_mount.sh` | 格式化并挂载空白盘（拒系统路径/点段/非空目录/异常探针，UUID 精确幂等 + `nofail`，备份 fstab） |
| `node-setup/scripts/install_docker.sh` | 安装 docker，合并写 `daemon.json`，改 `data-root`（拒落 `/`），关闭 `containerd-snapshotter` |
| `node-setup/scripts/install_driver.sh` | 安装海光 DCU 驱动（前置依赖失败阻断、SHA-256 校验、后台运行与日志轮询） |
| `node-setup/agents/openai.yaml` | skill 展示信息与调用提示 |

要点：先勘察后动手；脚本幂等；分区/格式化/改 fstab/装驱动（含 VBIOS 烧录）/重启均需用户明确确认；内网仓库通过 `REGISTRY` 显式提供。局限见 [SKILL.md](node-setup/SKILL.md)。离线测试：`python scripts/manage.py test --skill node-setup`。
