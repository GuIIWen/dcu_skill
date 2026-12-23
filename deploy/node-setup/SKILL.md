---
name: node-setup
description: 初始化全新 Ubuntu + DCU/GPU 节点：只读勘察磁盘/Docker/驱动/memlock 与设备权限、格式化挂载数据盘、安装 Docker 改 data-root 关 containerd-snapshotter、安装海光 DCU 驱动。通过用户提供的任意连接方式执行，破坏性操作前须确认。
metadata:
  version: "0.2.0"
---

# 节点初始化 (node-setup)

在目标节点上跑 `scripts/` 下的脚本。本 skill 不依赖特定连接工具；开始前和用户确定一种连接适配器，实现以下三类操作：

- `run(target, command, timeout)`：在节点上执行命令，返回退出码、stdout、stderr。
- `upload(target, local_path, remote_path)`：把脚本传到节点，保持 UTF-8、LF 换行。
- `read_logs(target, path, tail)`：读日志尾部，用于驱动安装轮询。

适配器可以是 SSH/ProxyJump、Ansible、Kubernetes exec/cp、remote-linux MCP 或人工执行，复用用户已有的认证，不把密码、token 或私钥写进脚本、日志或对话。脚本可以先上传到 `/tmp` 再执行，也可以经 stdin 传入，如 `ssh <host> 'bash -s' < scripts/survey.sh`；带参数时写成 `ssh <host> 'PAIRS="..." bash -s' < scripts/setup_mount.sh`。不要让 PowerShell 的文本管道把 CRLF 或本地编码带到远端。

## 原则

- 先勘察，后动手。永远先跑 `scripts/survey.sh`，根据结果决定做哪几步，不凭文档里的示例值假设。
- 示例里的盘名、挂载点、data-root、内网仓库、`.run` 文件名都只是参考。以 survey 结果和用户指示为准，拿不准就问。
- 脚本都是幂等的，已完成的步骤会自己跳过，重复跑安全。
- 分区、格式化、改 fstab、装驱动（会烧 VBIOS）、重启都不可逆或影响大。动手前把要碰的盘/路径列给用户，等明确确认。
- 多节点时每台独立勘察、独立确认，不要把一台的结果套用到另一台。
- 远端工作目录不存在时，先在 `/` 或 `/tmp` 下创建用户确认的目录再切换过去；不要为绕过问题修改连接配置。

## 流程

1. 勘察：在节点上执行 `scripts/survey.sh`（如 `ssh <host> 'cd / && bash -s' < scripts/survey.sh`）。看输出里的：
   - `BLANK_DISK=` 可格式化的空白盘；`USED_DISK=` 有数据迹象的盘，`UNKNOWN_DISK=` 探测失败或不确定的盘，后两者均只报告，绝不格式化。
   - `SUDO=`：不是 `nopasswd` 就停下来问用户。
   - `DOCKER_*`、`DAEMON_JSON`：已装的 docker 版本、data-root、已有容器数。
   - `NET_DOCKER_COM`：`unreachable` 时 docker 安装可能失败，提前告知用户。该探测只试一次，部分网络到 `download.docker.com` 存在间歇波动，仅作提示；安装脚本自带重试，必要时可通过 `DOCKER_INSTALL_URL` 指定安装脚本地址。
   - `HCU_PCI_COUNT`、`HYSMI_CARDS`、`HYCU_MODULE`：驱动是否已装并在线。
   - `ROOT_AVAIL`、`ULIMIT_MEMLOCK`、`DEV_KFD`、`DEV_DRI`：系统盘余量、锁页内存配额及 `/dev/kfd`、`/dev/dri` 设备节点权限（用于提前暴露后续运行时启动 OOM 或设备不可见隐患）。
2. 挂盘（有 `BLANK_DISK` 且用户确认时）：
   `PAIRS="nvme0n1:/data0 nvme1n1:/data1" bash scripts/setup_mount.sh`（可先加 `--check-only` 只跑安全前置校验）
   `PAIRS` 由 survey 的空白盘和用户意图决定，没有默认值。脚本拒绝碰有任何签名、分区、挂载、holders、系统盘、非法或等价系统挂载点（含 `.`/`..` 段及 `/home` 等）、已有非空挂载目录或探测失败的盘；幂等跳过会逐字段核对分区真实 `blkid` UUID 与 `fstab` 记录（冲突即中止）；备份 fstab，用 UUID + `nofail`，目录权限 777。
3. 装 docker：
   `DATA_ROOT=/data0/docker bash scripts/install_docker.sh`
   `DATA_ROOT` 必须是已挂载数据盘上的路径，先和用户确认。需要配置内网仓库时显式传 `REGISTRY="<仓库主机>:<端口>"`（多个以空格分隔）；省略或传 `REGISTRY=""` 时不新增仓库（已有配置仍保留）。`daemon.json` 是合并写入（保留已有的其他键，改前备份为 `daemon.json.bak.<时间>`），并固定加 `"features": {"containerd-snapshotter": false}`：Docker 29 默认启用 containerd 镜像存储，此时 `data-root` 管不到镜像层，镜像会写入系统盘的 `/var/lib/containerd`，大镜像会迅速撑满系统盘。已装且版本 ≥24 时只更新 `daemon.json` 并重启 docker，节点上有运行中的容器时要先提醒用户重启 docker 的影响。
   如果 containerd 存储里已有镜像，切换会让它们“看不见”，脚本会 ABORT（退出码 12）并列出镜像。此时和用户确认后：先 `docker rmi` 掉（或 `save` 备份），再设 `FORCE_SWITCH=1` 重跑，最后重新 pull。装完用 `docker info -f '{{.Driver}}'` 确认是 `overlay2`，不是 `overlayfs`。安装有重试，网络差时可能要几分钟，timeout 给足（600s 以上）。
4. 获取并安装驱动：
   - 先向用户确认加速卡/OS、驱动版本和来源。优先让用户提供下载 URL、内部路径或 `.run` 文件；不能根据历史节点、文件名或本地记录猜版本并直接下载。
   - 用户没有提供来源、但明确要求检索时，才检索官方或用户指定的来源；先把候选版本、URL、文件大小和 SHA256 告知用户，得到确认后再下载。下载和安装是两个独立步骤，下载完成后再次校验哈希，未经明确授权不安装。
   - 安装使用：`RUN_FILE=/abs/path/rock-<version>.run bash scripts/install_driver.sh`。先 `ls` 确认文件存在和哈希正确。脚本后台运行并立即返回，之后用 `tail -n 5 <目录>/install_drv.log` 轮询，出现 `EXIT_CODE_DRIVER=0` 即表示安装脚本成功；安装含 VBIOS 烧录，期间不要中断或并发执行其他重操作。
5. 收尾：
   - 日志末尾提示 `Reboot ... to complete installation` 时，需要重启节点才算完成。重启要先问用户，不要自行 reboot。
   - 安装完成但重启前，`hycu` 未加载或 `hy-smi` 报错、部分卡 offline 都可能是预期状态。重启后重新跑 `scripts/survey.sh`，先 `. /opt/hyhal/env.sh`，确认 `HYSMI_CARDS` 等于 `HCU_PCI_COUNT`。
   - 临时文件：脚本已清理 `/tmp/get-docker.sh`。驱动目录里的日志和 `.run` 留给用户决定。

## 已知注意点

- 数据盘分区名由 `scripts/setup_mount.sh` 按设备类型处理：NVMe/mmc 使用 `p1`，sd/vd 使用 `1`。仍以 survey 输出为准，不要套用历史盘名。
- 驱动日志里 `apt ... plymouth.service` 重启失败和 `/usr/bin/bash ... is damage` 等 Warning 在部分成功安装的节点上出现过，不影响结果，以最终 `Install successful` 和 `EXIT_CODE_DRIVER` 为准。
- survey 的“空白盘”判定是保守的：宁可漏报也不误报。盘上哪怕有旧签名也不会进 `BLANK_DISK`，需要用户明确说要清掉才另行处理，本 skill 不提供擦盘功能。

## 局限

- `scripts/survey.sh` 的空白盘分支（真有空白盘时的输出）尚未在真实空盘上验证过，只验证过“无空白盘”节点的输出；`scripts/setup_mount.sh` 和 `scripts/install_docker.sh` 参数化后尚未在新节点端到端重跑，首次在新节点使用时留意输出。
- `scripts/install_docker.sh` 的 `daemon.json` 合并、关闭 `containerd-snapshotter` 已做本地单元测试，同等配置改动已在实机手动验证过 `Driver=overlay2` 与 `DockerRootDir`，但脚本整体重跑与 `ABORT`/`FORCE_SWITCH` 分支尚未在真机触发验证。
- 仅覆盖 Ubuntu + 海光 DCU + docker CE。其他系统/加速卡需要另行适配。
