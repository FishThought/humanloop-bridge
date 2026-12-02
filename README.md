# HumanLoop Bridge (`dsh-plugin-humanloop-bridge`)

面向 **DeepSeek Harness (`dsh`)、Claude Code、Codex CLI** 的通用本机 Agent 语义断点与分支调试器。

- **语义断点与零 Token 长阻塞审批**：通过 MCP Streamable HTTP (`SSE keepalive` + `notifications/progress`) 挂起等待人工审批，放行时直接注入人工纠偏指导。
- **客观证据核验（不轻信 Agent 自述）**：实时收集 `Pre/PostToolUse` 工具执行结果、内容寻址去重工作区快照（`.runtime/blobs`）与双快照 Diff，结合结构化 `claimed_outcome` 输出 Trace v0.3 候选偏差标记。
- **历史检查点一键冷启分支**：任意历史卡片可一键还原干净工作区并生成 `HANDOFF_CONTINUATION.md`，维护完整家族谱系树。
- **多帧 `dsh` 日志流式解析**：完整解码拼接多帧 `session.jsonl.zstd`（支持 `zstandard` 库或 `zstd` CLI）。

---

## 一、`dsh` 用户一键安装（支持 Gitee / GitHub）

前置要求：本机已装 `dsh`（自带 Node.js）与 Python 3.8+。

在终端执行（或直接在 `dsh` 对话框里让它执行）：

```bash
# 从 Gitee 安装（按你实际使用的 profile，常见为 web 或 desktop）
dsh plugin --profile web add "https://gitee.com/fishc_124/humanloop-bridge.git"
```

安装后**重启 `dsh`**：
1. 插件会自动在本机启动调试台与 MCP 服务：`http://127.0.0.1:8766`
2. 浏览器打开 `http://127.0.0.1:8766` 即可实时查看卡片流、客观证据 Diff、审批放行和一键开分支。
3. 在 `dsh` 里对 Agent 说：
   > 请先调用 `hl_attach(workspace_dir="<当前项目路径>")`，每个阶段完成后调用 `hl_checkpoint` 等待我审阅放行。

### 工具实时计步与防逃逸硬锁

- **`dsh` 插件用户（零配置自动生效）**：`v0.1.5+` 的 Cordis 插件入口（`lib/index.js`）直接挂载 `dsh` 官方 `ctx.on("tools/pre-execute")` 策略门禁与 `ctx.on("tools/result")` 观察器，无需安装额外 Hook 插件或手工改 `cordis.patch.yml`，安装插件重启后即在所有工作区自动启用实时计步与手动/自动断点硬锁。
- **Claude Code / Codex CLI 或外接 Hook 场景（Web UI 一键生成）**：
  1. 在 `http://127.0.0.1:8766` 选中目标会话，点击右上角 **「⚙ 生成 Hook 配置」** → **「一键生成」**；
  2. 服务端自动使用当前运行的插件路径与 Python 解释器在项目目录写出 `.humanloop/hooks.json` 与 `.humanloop/cordis-hooks-only.patch.yml`；
  3. 配合 `hook_client.py` 启用 `PostToolUse` 实时轨迹采集与 `PreToolUse` `exit(2)` 硬锁。
- **行为轨迹日志导入**：切到 Web UI **「行为轨迹」** Tab，点击 **「扫描日志」** 自动发现本机最近的 `session.jsonl.zstd`（支持 `%USERPROFILE%` / `~` 环境变量与引号路径展开），选中后点 **「导入 DSH 日志」** 即可。
- **命令行方式**（独立仓库或脚本场景）：
  ```bash
  python3 /path/to/humanloop-bridge/cli.py init-dsh --project /path/to/your/project --no-auth
  ```

---

## 二、独立启动（Claude Code / Codex CLI / 多用户共享服务器安全模式）

在多用户 Linux 服务器上，推荐保持默认 `0600` 令牌保护启动：

```bash
python3 server.py --host 127.0.0.1 --port 8766
cat .runtime/auth.token
```

浏览器打开 `http://127.0.0.1:8766`，点击左侧「令牌设置」粘贴令牌即可。

---

## 三、开发与测试

```bash
python3 -W default -m unittest discover -s tests -v
```
