# 只读采集器

五个 Python 入口独立运行。它们读取配置的来源，再把结果写入 Drover。所有入口支持 `--addr` 与 `--dry-run`。预览模式仅打印记录数量或候选主机，跳过写入。GPU 预览仅解析本地 SSH 配置。

| 脚本 | 输入 | 写入 |
| --- | --- | --- |
| `gpu_collect.py` | SSH 配置中显式列出的 WAM 别名与 Drover 的已登记主机交集。先检查策略和解析后的目标，再运行只读 nvidia-smi | 主机心跳、显存、利用率、温度 |
| `wechat_collect.py` | 一个或多个 `--chat` 指定的会话，使用现有 wechat-skill 的 `dump-chat --backend database`。可用 `--input` 回放单个导出文件 | 信息收件箱，按来源、会话和消息 ID 去重 |
| `feishu_collect.py` | `--chat <chat_id>` 或 `--sheet <spreadsheet_token> --range "sheetId!A1:H50"`。使用 Codex 包身份，在 headless conhost 中调用 Node CLI | 群消息或选定表格范围的行摘要 |
| `ablation_sync.py` | 含 `studies`、`arms` 的 JSON、种子格式 JSON，或以 schema 列名为表头的 UTF-8 CSV。记录需有稳定 ID | 研究与消融变体，整批事务更新 |
| `quota_collect.py` | Codex 日志的 rate_limits.primary、Claude statusLine 导出的 rate_limits.five_hour、可选中转 usage 端点 | 实测额度、采样时间、重置时间 |

从仓库根目录运行，例如：

```powershell
python collectors/gpu_collect.py --dry-run
python collectors/wechat_collect.py --chat "配置的群名" --limit 30 --dry-run
python collectors/feishu_collect.py --chat "oc_..." --dry-run
python collectors/ablation_sync.py fixtures/seed.json --dry-run
python collectors/quota_collect.py --claude-status C:\data\statusline.json --dry-run
```

微信依赖已经初始化的本地只读导出器。飞书依赖当前 Codex MSIX 包内已有的用户身份，子进程完成后才读取输出。飞书聊天读取一页近期消息，表格读取指定范围。配置源数据请使用最小够用的日期、群名与表格范围。

GPU 采集允许已登记的 `4090-*` / `4090-48-*`、`5090-12..15`、`5090D-1..6` 及 `Pro6000D-*` 别名。`H200-*`、`H20-*`（含 `H20-96-*`）、`5090-16..19`、非 1–6 的 `5090D-*` 和 `policy=restricted` 均会跳过。单台连接超时会继续处理其他允许主机，最后汇报失败的别名。

额度采集优先读取 `--codex-log`，省略时查找最近的 Codex rollout。Claude 可指定 `--claude-status`，默认读取 Claude 配置目录的 `statusline.json`。设置 `DROVER_RELAY_BASE_URL` 后读取该服务的 `GET /v1/usage`，期望响应含 `used_percent`、`used_percentage` 或 `utilization`。可通过 `DROVER_RELAY_TOKEN` 提供鉴权。缺少测量值会跳过或报告来源错误。

## 在工作台手动刷新

将 `DROVER_COLLECTORS_CONFIG` 指向本地 UTF-8 JSON 文件后启动主服务。配置是待执行的读取清单，例如：

```json
[
  {"name":"wechat","args":["--chat","已授权群名","--limit","30"]},
  {"name":"feishu","args":["--chat","oc_已授权群ID"]},
  {"name":"gpu","args":[]}
]
```

在信息页选择来源并点击「运行采集」，或在全局搜索中点击「刷新采集」。配置文件由本地操作员管理。浏览器只能选择配置中的采集器。工作台启动的采集器回写当前服务地址。可用 `DROVER_COLLECTORS_DIR` 和 `DROVER_PYTHON` 指定脚本目录与解释器。正式配置和令牌保留在仓库外。
