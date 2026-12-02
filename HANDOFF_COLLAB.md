# `humanloop-bridge` 多 Agent 协作与方案探讨交接文档

> 更新日期：2026-12-02  
> 当前版本：`v0.1.4`（`master`）  
> 主开发仓库：`D:\Project\humanloop-bridge`（远程：`https://gitee.com/fishc_124/humanloop-bridge.git`）  
> 只读参考仓库：`D:\Project\humanloop`（`fcd726a`，含原版 `claude-humanloop/` 与 `KernelLadder/nextbench/`，**只读勿改**）

---

## 一、项目定位与当前状态（1 分钟速览）

`humanloop-bridge` 将原版强绑定 Anthropic HTTP Proxy + NextBench 容器的 HumanLoop 调试器，演进为面向 **DeepSeek Harness (`dsh`)、Claude Code、Codex CLI** 的通用本机 Agent 调试与科研观测平台。

### 统一产品定位（「一套底座，双重视角」）
- **对外（零门槛日常用户）**：Coding Agent 的 **路线级进度看板 + 游戏存档点分叉 + 防幻觉红绿灯 + 防死循环规则刹车**（界面讲人话，不把原始 JSONL 摊给普通用户）。
- **对内（科研与模型训练）**：严格承接原版 Trace v0.3 的 **三层可下钻底座**（Raw 无损事件 ↔ Static 确定性统计/偏差候选 ↔ Semantic 路线与转折点），并向 **反事实偏好对（DPO / PRM：`chosen` vs `rejected`）导出** 演进。

### 当前已跑通能力（`v0.1.4`）
1. **MCP Streamable HTTP（`2025-03-26`）+ 独立 Web 调试台（`http://127.0.0.1:8766`）**：已真机跑通 `hl_attach` / `hl_checkpoint`（SSE keepalive + `notifications/progress` 零 Token 长阻塞审批）/ `hl_wait_decision` / `hl_branch_context`。
2. **`dsh` 原生 Cordis `tools/execute` 零配置硬锁与实时计步（`v0.1.4` 新增）**：
   - 直接在 [lib/index.js](./lib/index.js) 注册 `ctx.on("tools/execute", async (exec, next) => ...)`，**无需外部 `@deepseek-ai/dsh-hooks-claude-code`、无需手工配 `hooks.json` 或 `cordis.patch.yml`**，全工作区自动生效。
   - 只读工具（`read`/`glob`/`grep`/`web_fetch`/`skill` 等）计入 `readonly_ops_since_card`，写/执行工具（`pwsh`/`write`/`edit` 等）计入 `ops_since_card`；暂停或手动下断点时，直接返回 `{ content: [{ type: "text", text: reason }], isError: true }` 阻断 `next()` 并把提示回灌给模型，同时放行 `hl_*` 工具。
3. **客观证据与双快照 Diff（`evidence.py` + `store.py`）**：`.runtime/blobs/<sha256[:2]>/<sha256>` 内容寻址去重快照（防 symlink 越界），对比双快照 Diff 与区间工具记录产出候选偏差标记。
4. **历史检查点一键冷启分叉（`brancher.py`）**：一键还原历史工作区并生成 `HANDOFF_CONTINUATION.md` 与父子谱系。
5. **多帧 `session.v4.jsonl.zstd` 零依赖扫描与批量导入（`dsh_log_parser.py` + `lib/zstd-cat.mjs`）**：
   - 自动扫描本机 `C:\Users\xiaoyu\.dsh\sessions`；
   - 无 `zstd.exe` / 无 Python `zstandard` 时通过 Node 22.15+ 内置 `node:zlib` 完整解码多帧（实测 352 帧 / 656 行仅 111 ms、0 解析错误）；
   - 已对齐真实 `dsh` v4 嵌套结构（`data.message.content`、`data.message.isError`、`callId -> tool_name` 关联、`turn/end` dict `reason`、毫秒时间戳）。

---

## 二、Windows 本机环境与 `dsh` 真机实测硬事实（必读避坑）

以下均为 2026-12-01 ~ 12-02 在本机实测核验的一手事实，后续方案探讨与开发请直接以此为准，**不要凭空猜测**：

| 维度 | 实测事实 / 证据 | 对架构与开发的直接影响 |
| :--- | :--- | :--- |
| **本机环境** | OS: Windows；PATH Python: **`Python 3.8.10`**；系统 Node: **`v24.14.0`**；`dsh` 内置 Electron Node: **`v24.21.0`**；无 `zstd.exe` / 无 Python `zstandard` | **所有 `.py` 严守 Python 3.8 语法**（用 `from __future__ import annotations`，禁用 `match/case`、非注解 `X \| Y`、`str.removeprefix`）；Node 24 可稳定支撑 `node:zlib` 多帧 zstd 解码 |
| **本机路径** | 主仓库：`D:\Project\humanloop-bridge`；参考仓：`D:\Project\humanloop`；`dsh` 安装目录：`D:\Software\deepseek harness`；当前 profile：`C:\Users\xiaoyu\.dsh\profiles\desktop`；运行态：`C:\Users\xiaoyu\.humanloop-bridge\runtime`；日志：`C:\Users\xiaoyu\.dsh\sessions` | **C 盘空间紧张**，一切项目代码、大体积临时文件/测试产物放在 **D 盘** |
| **Hook 机制** | 本机 `dsh` 桌面版内置 338 个 `@deepseek-ai/*` 包中**不存在** `@deepseek-ai/dsh-hooks-claude-code`；原生工具拦截走 `dsh-tools/lib/pipeline.js` 的 `ctx.waterfall(..., "tools/execute", exec, next)` 与 `tools/post-execute` | `dsh` 端不再走外挂 Claude Hook 进程，直接由 `lib/index.js` 原生 `ctx.on("tools/execute")` 接管；`hook_client.py` 保留给 Claude Code / Codex CLI 跨宿主使用 |
| **真实日志 `usage`** | 本机 `session.v4.jsonl.zstd` 中 `assistant/message` 已自带 `data.usage = {inputTokens, outputTokens, totalTokens, cacheReadTokens}` 与毫秒 `time`；`data.keys = ['turn','step','message','usage','stream']` | **#6 路线 Token/缓存/耗时面板可提前在 `v0.2` 落地**，不必等 `v0.3` 接 `ctx.sessions`（未导入日志时严格留 `null`） |
| **`dsh` 原生内置 UI** | 实查本机 `dsh-connect-workbuddy` 与 `dshmarket` 确认：`dsh` 插件通过 `package.json` 的 `exports["./client"]` + `dsh.client: { platform: "web", inject: ["@deepseek-ai/dsh-client-ui-settings", "@deepseek-ai/dsh-client-ui-slots", ...] }` 向 Electron React 18 界面注入页面/侧边栏组件 | 我们的调试台完全可以做成 `dsh` 内部原生页面/侧边栏，不必让用户跳出软件切浏览器 |
| **`dsh` 内置高价值包** | `app.asar` 已内置：`dsh-session`（`ctx.sessions.fork/flush/get`）、`dsh-session-checkpoint-policy`、`dsh-session-stats`、`dsh-session-telemetry`、`dsh-session-turn-outline`、`dsh-user-approval`、`dsh-compaction`、`dsh-subagent`（`fork-in-process` / `spawn-in-process`） | `v0.3` 深度适配热分叉、审批留痕、委派树、压缩健康度均有现成底层服务，动手前先用 `ELECTRON_RUN_AS_NODE=1` 抽读对应包 `.js`/`.d.ts` 精确签名 |
| **Windows 踩坑已修复** | 1) 高频 `os.replace` 触发 `WinError 5` → `store.py` 已加 `PermissionError` 退避重试 + 批量 `append_events()`；2) `spawn(..., { cwd: PKG_ROOT })` 导致 `pnpm update` 报 `EPERM` → 已改为 `cwd: dataDir` | 后续批量写事件一律走 `append_events()`，插件子进程工作目录禁止指向 `node_modules` 内 |

---

## 三、已定版的产品红线与分期规划

详细裁剪规格见仓库内 **[ROADMAP_V02.md](./ROADMAP_V02.md)**（汇总自工作区本地规划讨论稿 `产品经理.md`、`技术人员.md`、`后续计划.md`）。

### 五条不可突破的红线
1. **不以自述为真**：完成状态与红绿灯只认客观证据（退出码、stderr、双快照 Diff）。
2. **未知成本留空不补 0**：无真实 `usage` 或缺失耗时时保持 `null`，绝不把人工等待当推理耗时。
3. **候选不冒充确诊**：根因、越界改动、诚实性偏差均标 `validation_status: "candidate"`，执行层与解释层解耦。
4. **人话不改写 Raw**：前端人话视图与原始 JSON 一键切换，所有结论均可按 `source_event_ids` 回溯原始事件。
5. **不做无环境脑补沙盘**：所有分支对比基于真实快照与真实执行。

### 分期节奏摘要
- **`v0.2`（近期开发主线，0 额外 LLM 成本）**：
  - **Sprint 1（内核底座）**：`hl_plan` 开场路线工具 + `hl_checkpoint` 路线/折返/发现字段 + `judge_review` 预留插槽（默认 `skipped`） + 🟢🟡🔴 静态防幻觉红绿灯（含越界改文件/无证据完成规则） + 静态文件增删行数清单 + 基于 `session.v4.jsonl.zstd` `data.usage` 的路线成本统计。
  - **Sprint 2（看板与导出）**：Web 调试台升级为「路线进度看板」 + 规则刹车阈值前端可配 + 人话/原始切换与 `source_event_ids` 三层下钻 + 存档点 A/B 并排对比页 + `exporter.py`（移植原版 `claude-humanloop` Trace v0.3 静态蒸馏契约，支持导出 Raw/Static/Semantic 与预留 DPO 偏好对结构）。
- **`v0.3`（`dsh` 原生深度适配 + 语义收口）**：
  - 接入 `./client` 原生内嵌 UI（`ctx.slots` / 设置页）、`ctx.sessions.fork` 热分叉、`ctx.approval` 审批留痕、`ctx.subagents` 多 Agent 委派树与独立只读裁判 Agent、`ctx.compaction` 上下文健康度；
  - 统一语义总结入口（默认关闭）：科研精确型 / 用户友好型两档风格 + 精准 / 经济双档开销 + 总结 Token 透明展示。
- **`v0.4`（科研闭环深化）**：反事实偏好对（DPO/PRM）自动成包（同一存档点 ≥2 分支 + 客观终局标注）+ 本地 SQLite FTS5 历史轨迹检索。
- **已明确砍除**：#31 历史沙盘、#32 多人协作审阅、#30 跨会话经验库、#29 独立假设模块、#25 重型在线标注台。

---

## 四、邀请另一位 Agent 共同探讨的 5 个核心设计议题

在进入 `v0.2` 编码前，欢迎共同评审并拍板以下具体设计细节：

1. **`hl_plan` 与 `hl_checkpoint` 的最小字段集**：
   - 模型填表不能过重（否则拖慢主任务、诱发 JSON 截断，真实日志中已出现过一次 `hl_checkpoint` 超长参数 JSON 解析失败）。建议把必填字段压到最少，其余全可选；具体字段命名与默认值怎么定最顺手？
2. **防幻觉红绿灯（🟢🟡🔴）与「越界改文件」规则边界**：
   - 如何在「不依赖 LLM」的前提下判断越界修改？（例如由 `hl_plan` 可选声明 `expected_paths[]`，还是仅在 `claimed_outcome == completed` 但修改了未提及目录/测试失败时标黄/标红？）
3. **`dsh` 内部嵌屏（`./client`）的落地方案**：
   - 方案 1（极速零构建）：保持纯零构建 ESM，提供轻量 `./client` 用 React `createElement` 渲染一个全高 `iframe` 直连 `http://127.0.0.1:8766`，立刻把现有离线纯 DOM 调试台搬进 `dsh` 内部；
   - 方案 2（原生组件）：引入 `tsdown` 构建 React 18 原生面板并挂载对话节点/侧边栏插槽。
   - **讨论点**：是否 `v0.2` 先用方案 1 零成本进驻 `dsh` 内部，`v0.3` 再按需升级原生插槽？
4. **路线级 Token / 时间归因口径**：
   - 从 `session.v4.jsonl.zstd` 提取 `data.usage` 后，如何按 `hl_plan` / `hl_checkpoint` 的时间戳区间切分到各条路线？遇到同一条路线折返重试、人工等待审批时，是否直接沿用原版 `claude-humanloop/family_accounting.py` 的「有效工作 / 重试损耗 / 人工等待」三段口径？
5. **`v0.3` 语义总结与独立裁判的调用载体**：
   - 使用 `dsh` 原生 `ctx.subagents` 启动只读子 Agent（复用用户已有模型与凭据、但需严格隔离防上下文污染），还是外挂独立廉价小模型 API Sidecar？两者的延迟、Token 成本与实现复杂度如何权衡？

---

## 五、工程硬边界与提交自检清单

- **硬边界**：
  - 仅修改 `D:\Project\humanloop-bridge`，**禁止修改** `D:\Project\humanloop`；
  - 保持 Python 3.8+ 纯标准库、离线纯 DOM Web UI（禁止 `innerHTML`、禁止外部 CDN）、跨平台（Windows + Linux）；
  - 科研与安全边界：交付物限定在调试器、诊断评测与可视化工具，**绝不生成漏洞利用代码、shellcode、提权程序或攻击载荷**。
- **每次提交前必跑（确认全部通过且 0 warning）**：

```powershell
cd D:\Project\humanloop-bridge
python -m py_compile store.py evidence.py brancher.py dsh_log_parser.py mcp_protocol.py hook_client.py server.py cli.py
node --check lib/index.js
node --check lib/mcp-stdio.mjs
node --check lib/zstd-cat.mjs
node --check static/app.js
python -W default -m unittest discover -s tests -v
```

- **本机 `dsh` 更新插件命令**（先停旧 8766 进程再更新，重启 `dsh` 即可生效）：

```powershell
cd $env:USERPROFILE\.dsh\profiles\desktop
node "D:\Software\deepseek harness\resources\runtime\primary-runtime\dependencies\pnpm\bin\pnpm.mjs" update dsh-plugin-humanloop-bridge
```
