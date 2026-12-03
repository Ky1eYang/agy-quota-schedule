# agy-quota-schedule

基于 Google Antigravity 标准 Plugin、Lifecycle Hooks、Status Line 探针与内置 `schedule` 工具的低额度自动总结与定时续跑插件（仅依赖 Python 3 标准库，支持 Windows / macOS / Linux）。

## 一键安装

**Windows (PowerShell):**

```powershell
irm https://raw.githubusercontent.com/YOUR_GITHUB_USER/agy-quota-schedule/main/install.ps1 | iex
```

**Linux / macOS:**

```bash
curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/agy-quota-schedule/main/install.sh | bash
```

> 上传到你的 GitHub 仓库前，将 `install.ps1`、`install.sh`、`plugin.json` 与 `README.md` 中的 `YOUR_GITHUB_USER/agy-quota-schedule` 替换为你的仓库路径即可。

## 卸载

- Windows: 下载 `install.ps1` 后运行 `.\install.ps1 -Uninstall`
- Linux / macOS: `curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/agy-quota-schedule/main/install.sh | bash -s -- --uninstall`

## 环境变量调优

- `AGY_QUOTA_THRESHOLD`（默认 `0.10`）：触发自动总结与定时的 5h 剩余比例阈值
- `AGY_QUOTA_RESUME_THRESHOLD`（默认 `0.25`）：判定额度已刷新并复位状态机的阈值
- `AGY_QUOTA_BUFFER_SEC`（默认 `45`）：在 `reset_time` 后额外增加的安全缓冲秒数
- `AGY_QUOTA_STRICT_BLOCK`（默认 `1`）：待定时阶段拦截除 `schedule`/`read_file` 外的工具
- `AGY_QUOTA_CACHE_DIR`（默认 `~/.cache/agy-quota-gate`）：快照与会话状态缓存目录
