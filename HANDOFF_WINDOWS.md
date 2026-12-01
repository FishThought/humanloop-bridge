# Windows 端 `humanloop-bridge` 交接文档

> 交接日期：2026-12-01  
> 主开发仓库：`https://gitee.com/fishc_124/humanloop-bridge.git`（`master` @ `a7f53d8`，`v0.1.2`）  
> 原版参考仓库：`https://gitee.com/fishc_124/humanloop.git`（`master` @ `fcd726a`，含 `claude-humanloop/` 与 `KernelLadder/nextbench/`）

---

## 一、你的角色与开发边界

你在 **Windows 开发机** 上接手 **`humanloop-bridge`** 的持续开发与真实 `dsh`（DeepSeek Harness Desktop App）联调。

- **定位**：将 HumanLoop 从原先强绑定 NextBench + Anthropic HTTP Proxy 的形态，演进为面向 **`dsh` / Claude Code / Codex CLI** 的通用本机 Agent 语义断点、客观证据核验与历史检查点分支调试器（**MCP Streamable HTTP + Pre/PostToolUse Hook + 本地日志 + 独立 Web 调试台**）。
- **硬边界**：
  - 所有代码改动仅在 `humanloop-bridge` 仓库内进行，**不要修改**原版 `humanloop` / `KernelLadder`。
  - 保持纯标准库、离线纯 DOM Web UI（禁止 `innerHTML`、禁止外部 CDN）、跨平台兼容（Windows + Linux）与 **Python 3.8+ 语法兼容**。
  - 科研与安全边界：本项目面向网络安全研究生课题（公开已修复 Linux 内核历史漏洞的分级 Hint 设计与 LLM 辅助诊断），交付物限定在调试器、评测/诊断机制与可视化工具，**不要生成漏洞利用代码、shellcode、提权程序或攻击载荷**。

---

## 二、开工第一步：先读原版 `humanloop` 与 `nextbench` 源码

在改代码之前，请先在 Windows 本机拉取两个仓库，先读原版再看新仓库，彻底理解设计动机与历史踩坑：

```powershell
git clone https://gitee.com/fishc_124/humanloop.git
git clone https://gitee.com/fishc_124/humanloop-bridge.git
```

### 建议阅读顺序（只读核心模块，避免盲读浪费上下文）

1. **原版 HumanLoop 核心机制（`humanloop/claude-humanloop/`）**：
   - `README.md`：整体定位、卡片流（Card Flow）与人工在环调试理念。
   - `breakpoints.py` + `card_history.py`：原版语义断点状态机、暂停/放行/注入指导协议、防卡片漂移与压缩重锚设计。
   - `branching.py` + `continuation_package.py` + `family_graph.py` + `family_evidence.py`：历史检查点分叉、`HANDOFF_CONTINUATION.md` 冷启交接包、家族谱系树与证据汇总。
   - `schemas/` + `trace_contract.py` + `trace_static.py` + `trace_organizer.py`：Trace v0.3 语义事件规范、静态规则候选标记（`basis: "static_rule"`, `validation_status: "candidate"`, `source_event_ids`）与阶段整理逻辑。
   - *说明*：原版 Linux 本地还有刚完成的 Phase A `card_evidence.py`（未推到 `humanloop.git`），其核心思想——「不轻信 Agent 卡片自述，基于运行时工具客观记录 + 双快照文件 Diff + 结构化偏差标记核验」——已经在 `humanloop-bridge/evidence.py` 中泛化实现。
2. **原版 NextBench 评测与 Hook 踩坑经验（`humanloop/KernelLadder/nextbench/`）**：
   - 重点看 Hook 拦截与卡片打卡协议部分：理解为什么 **`auto_step` 只应统计写/执行类操作**（若把 `Read/Glob/Grep` 算进 15 步，模型还没写代码就会被拦截），以及为什么必须用 `PreToolUse` 硬锁防逃逸。
3. **为什么要另起 `humanloop-bridge`**：
   - 原版强依赖 Anthropic HTTP Proxy（`app.py`）和 NextBench 容器编排，无法让用户随便在 `dsh` / Claude Code / Codex 上即插即用。
   - `humanloop-bridge` 将架构解耦为 **MCP（语义交互与审批）+ Hook（物理硬锁与实时工具轨迹）+ 本地日志流式补采 + 独立 Web 调试台**，并封装为 `dsh` Cordis 插件包，支持一句 `dsh plugin add` 从 Gitee 直接安装。

---

## 三、当前已完成进度（`humanloop-bridge` `v0.1.2` @ `a7f53d8`）

### 3.1 代码架构总览

| 文件 | 职责 |
|---|---|
| `store.py` | 线程安全会话与卡片状态机；`.runtime/blobs/<sha256[:2]>/<sha256>` 全局内容寻址去重快照（`followlinks=False` + `realpath` 工作区越界校验）；`0600` 本地随机 `X-HLB-Token`；3 级会话解析 + 同 `cwd` 双开 `dsh` 防串线；`auto_step` 仅对非只读工具计步 |
| `evidence.py` | 通用客观证据引擎（`evidence-v1`）：汇总区间 `PostToolUse` 工具统计、双快照 SHA-256 unified diff、基于结构化 `claimed_outcome` 生成 Trace v0.3 兼容 `discrepancy_flags[]` |
| `brancher.py` | 从任意历史检查点快照一键还原干净工作区（默认 `copy`，可选 `git_worktree`），生成 `HANDOFF_CONTINUATION.md` 与冷启命令，维护父子家族谱系 |
| `mcp_protocol.py` | MCP Streamable HTTP（`2025-03-26`）JSON-RPC 2.0 处理器（`Mcp-Session-Id`、`202 Accepted` 空体响应、SSE `text/event-stream` 15s keepalive + `notifications/progress` 零 Token 长阻塞、断连兜底 `hl_wait_decision` 连续空等上限 3 次、以及 `--stdio` 桥接）。暴露 4 个工具：`hl_attach` / `hl_checkpoint` / `hl_wait_decision` / `hl_branch_context` |
| `hook_client.py` | 零依赖 `PreToolUse` / `PostToolUse` / `Stop` CLI：兼容 snake_case/camelCase 字段，按工具后缀放行 `hl_*`，暂停时 `exit(2)` + `stderr` 阻断；服务离线默认 `fail-open` 并写 `.humanloop/capture_gaps.jsonl`（支持 `--fail-closed`） |
| `dsh_log_parser.py` | 多帧拼接 `session.jsonl.zstd` 流式解析与增量同步（`(size, mtime_ns)` 无变化短路、锁外解码、截断重置检测）；`expand_user_path()` 支持引号/`%VAR%`/`~`；`discover_dsh_logs()` 自动扫描本机 `dsh` 日志目录；三层解码回退：`zstandard` → `zstd` CLI → 内置 `lib/zstd-cat.mjs` |
| `lib/zstd-cat.mjs` | 零依赖 Node 22.15+ 内置 `node:zlib` 多帧 zstd 解码器（按魔数 `28 B5 2F FD` 分帧循环调用 `zstdDecompressSync`，避免单次调用在第 1 帧截断） |
| `server.py` | `ThreadingHTTPServer(daemon_threads=True)` 宿主服务：`/`, `/static/*`, `/mcp`, `/api/hooks/*`, `/api/sessions/*`, `/api/dsh/logs`, `/api/runtime-info`, `/api/sessions/<sid>/init-dsh-hooks`；锁永不包住 `event.wait()` 或快照/解码；所有路由统一捕获异常返回 JSON（不裸断连） |
| `cli.py` | `init_dsh_project()`（输出 `hooks.json`、`cordis.patch.yml`、**仅含 Hook 的 `cordis-hooks-only.patch.yml`**、`AGENT_PROMPT.md` 与给 `dsh` 的一句话合并指令）及控制命令 |
| `static/{index.html,style.css,app.js}` | 离线纯 DOM Web 调试台（2.5s 轮询）：卡片流与审批、客观证据与可折叠 Diff、行为轨迹 + 本机日志自动扫描下拉、分支谱系、一键生成 Hook 弹窗、左下角连接状态与版本号 |
| `package.json`, `cordis.patch.yml`, `lib/index.js`, `lib/mcp-stdio.mjs` | 零构建依赖的 `dsh` Cordis 插件包（无 `prepare` 脚本，避免 pnpm `allowBuilds` 拦截）；`lib/index.js` 自动探测 Python、本机回环免密自启 `server.py`、注入 `HLB_NODE_BIN=process.execPath`、`ctx.effect` 自动清理 |
| `tests/` | 5 个测试文件共 **14 项单元测试**（在 Linux 端 `python3 -W default -m unittest discover -s tests -v` 全绿、0 warning） |

### 3.2 Windows 端真实 `dsh` 已验证与待验证状态

- **已验证通过（真机截图确认）**：
  1. `dsh` Desktop App（`desktop` profile）从 Gitee 安装插件成功，后端自动拉起 `http://127.0.0.1:8766`（本机免密模式）。
  2. `@deepseek-ai/dsh-mcp-client`（`streamable-http`）握手成功，Agent 调通 `hl_attach` 与 `hl_checkpoint`（`C01` 挂起阻塞审批放行、`C02` 阶段完成提交）。
  3. 历史检查点 `C01` 一键冷启成功创建独立分支（`br-597cfd1232`、`br-f90ce03f31`）。
- **已修复推 Gitee、待你在 Windows 端更新后复测（`v0.1.1` → `v0.1.2`）**：
  - 此前第 4 步（导入 `.jsonl.zstd`）因 Windows 无 `zstandard`/`zstd.exe` 且 `server.py` 未捕获 `RuntimeError` 导致浏览器报 `Failed to fetch` → `v0.1.2` 已补齐 `lib/zstd-cat.mjs` 零依赖多帧解码 + HTTP 500 JSON 兜底。
  - 此前第 5 步（初始化 Hook）因插件装在 `dsh` 的 `node_modules` 下用户难找 `cli.py` → `v0.1.1` 已在 Web UI 右上角加入 **「⚙ 生成 Hook 配置」** 一键生成弹窗。

---

## 四、Windows 本机环境已知事实（避坑备忘）

1. **Windows PATH 默认 Python 是 3.8**（实测路径：`C:\Users\xiaoyu\AppData\Local\Programs\Python\Python38\python.exe`）。所有 `.py` 文件必须继续保持 **Python 3.8 兼容**（坚持 `from __future__ import annotations`，禁止 `match/case`、`str.removeprefix`、非注解场景的 `list[str]` / `X | Y`）。
2. **Windows 默认无 `zstd.exe` 且无 Python `zstandard` 库**：解码 `.jsonl.zstd` 优先走 `lib/zstd-cat.mjs`（依赖本机 `node` 22.15+ 或 `HLB_NODE_BIN` + `ELECTRON_RUN_AS_NODE=1`）。若发现 `dsh` 桌面端 Electron 版本或 `node` 版本过低，需要在 Windows 上实测确认并做兜底（如内嵌纯 JS/WASM `fzstd` 或提示安装 `zstandard`）。
3. **`dsh` Desktop App 的 profile 名为 `desktop`**（不是 `web`）。
4. **插件更新后的旧进程残留注意**：`lib/index.js` 启动前若检测到 `127.0.0.1:8766/api/health` 存活会直接复用。因此每次在 Windows 更新完插件后，刷新页面看左下角是否显示最新版本号（如 `v0.1.2`）；若没变，说明旧 `python.exe` 仍在占用 8766 端口，需结束旧进程再重启 `dsh`。

---

## 五、接下来的工作优先级建议

### P0：在 Windows 端跑通 `v0.1.2` 第 4、5 步真机闭环（最优先）
1. **拉取/更新 `v0.1.2` 并验证版本生效**：确保 `http://127.0.0.1:8766` 左下角显示 `v0.1.2`。
2. **真机验证第 4 步（日志扫描与多帧 `.jsonl.zstd` 导入）**：
   - 点击「行为轨迹 → 扫描日志」，确认能自动扫到 Windows 本机真实 `dsh` 日志目录（若 Windows `dsh` 实际存放路径不在 `_default_dsh_scan_roots()` 列表里，立刻补充实测目录！）。
   - 点击「导入 DSH 日志」，验证 `lib/zstd-cat.mjs` 在真实 Windows 环境下能否无依赖完整解码多帧文件。
   - **重点核查真实 `dsh` 日志格式**：拿一份真实解出来的 JSONL 样本核对 `normalize_dsh_record()`，把真实事件字段名（`type`/`event`/`data`/`tool_call`/`tool_result` 等）对齐到 100% 精准。
3. **真机验证第 5 步（`Pre/PostToolUse` Hook 实时计步与防逃逸硬锁）**：
   - 点击右上角「⚙ 生成 Hook 配置」→ 复制合并指令交给 `dsh` 合并 `cordis-hooks-only.patch.yml` → 重启 `dsh`。
   - **重点核查真实 `@deepseek-ai/dsh-hooks-claude-code` 行为**：
     - `PreToolUse` / `PostToolUse` 实际传入 `stdin` 的 JSON 字段名是什么？`hook_client.py` 是否全部解析到了？
     - Agent 读写文件/跑命令时，右上角「写/执行步数」「只读步数」与「行为轨迹」是否实时跳动？
     - 点击「手动下断点」后，`PreToolUse` 返回 `exit(2)` + `stderr` 是否真能拦停下一条工具并把提示回灌给 `dsh` 模型？

### P1：工程体验与科研能力增强
1. **插件热更新版本检测**：`lib/index.js` 读取 `/api/health` 的 `version`，与 `package.json` 版本不一致时不再盲目复用旧进程（可加 `POST /api/shutdown` 或明确告警），彻底消灭重启残留旧后端的坑。
2. **Web UI 升级（对标原版 `claude-humanloop` 精华）**：
   - 家族谱系页支持分支对比（同一父检查点下不同分支的卡片流、工具统计、Diff 与最终结论并排对比，直接服务论文「分级 Hint 反事实分支实验」）；
   - 卡片详情页展示更直观的客观证据核验状态与偏差来源事件跳转；
   - 支持直接从 Web UI 触发「在分支目录继续」的一键复制提示词。
3. **跨宿主扩展**：新增 `cli.py init-claude` / `cli.py init-codex`（以及 Codex `rollout-*.jsonl` / Claude `*.jsonl` 日志导入），验证「一套 MCP+Hook 通吃多 Harness」。

### P2：长期产品化（按需推进）
- 评估 **Route 2（纯 Node.js ESM 单包）**：如果准备作为开源项目公开发布，可将后端逻辑迁为纯 Node.js 单包（`npx humanloop-bridge` + `dsh` 一键插件），彻底去掉 Python 与外部 zstd 依赖。

---

## 六、开发与提交自检清单

每次提交前在 `humanloop-bridge` 目录执行：

```powershell
python -m py_compile store.py evidence.py brancher.py dsh_log_parser.py mcp_protocol.py hook_client.py server.py cli.py
node --check lib/index.js
node --check lib/mcp-stdio.mjs
node --check lib/zstd-cat.mjs
node --check static/app.js
python -W default -m unittest discover -s tests -v
```

- 确认全部测试通过且 **0 warning** 后再 `git commit && git push origin master`。
- 修改原版未涉及的文件无需备份，改动已有稳定模块时保持提交粒度清晰、可随时 `git revert`。
