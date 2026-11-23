# claude-mem-observer-ops

本分支单独存放 Windows 本机 `claude-mem` observer 运维 skill，已从 `main` 分支的 DCU skill 集合中拆出，避免与 Hygon DCU 节点部署/评测技能混装。

## 内容

| 文件 | 说明 |
|---|---|
| [`deploy/claude-mem-observer-ops/SKILL.md`](deploy/claude-mem-observer-ops/SKILL.md) | 运维边界、状态模型和恢复流程 |
| [`deploy/claude-mem-observer-ops/references/recovery.md`](deploy/claude-mem-observer-ops/references/recovery.md) | outbox 状态、Windows worker 命令和恢复不变量 |
| [`deploy/claude-mem-observer-ops/scripts/replay_parked_outbox.py`](deploy/claude-mem-observer-ops/scripts/replay_parked_outbox.py) | 带数量保护和 SQLite 备份的受控恢复脚本 |

## 安装

将 `deploy/claude-mem-observer-ops/` 复制到本机 skill 目录（目录名保持为 `claude-mem-observer-ops`）：

```powershell
foreach ($root in @("$HOME\.claude\skills", "$HOME\.agents\skills")) {
  New-Item -ItemType Directory -Force -Path "$root\claude-mem-observer-ops" | Out-Null
  Copy-Item -Recurse -Force "deploy\claude-mem-observer-ops\*" "$root\claude-mem-observer-ops\"
}
```
