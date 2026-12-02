# `humanloop-bridge` v0.2 – v0.4 演进路线图（裁剪定版）

> 定版日期：2026-12-02  
> 定位：**对外（日常/零门槛）** = 路线级进度看板 + 游戏存档点分叉 + 防幻觉红绿灯 / 防死循环规则刹车；**对内（科研/训练）** = 三层可下钻底座（Raw / Static / Semantic v0.3）+ 反事实偏好对（DPO/PRM）导出。

---

## 一、五条产品与科研红线

1. **不以自述为真**：路线完成与红绿灯状态只认客观证据（工具退出码、stderr、双快照 Diff、测试输出）。
2. **未知成本严格留空**：未导入真实 `usage` 或缺失耗时时保持 `null`，绝不补 `0`，不把人工等待当推理耗时。
3. **候选不冒充确诊**：根因、越界改动、诚实性偏差均标注 `validation_status: "candidate"`，执行层与解释层分离。
4. **人话不篡改 Raw**：前端展示可切换人话视图，但任意结论必须可通过 `source_event_ids` 回溯未篡改的原始事件。
5. **不做无环境脑补沙盘**：所有对比基于真实文件快照与真实运行轨迹，不模拟未执行的分支结果。

---

## 二、`v0.2` 近期主线（0 额外 LLM 成本，纯静态规则闭环）

> 判断标准：不调用外部总结/裁判模型、不依赖 `dsh` 内部 Cordis Service、不依赖分叉终局标注。

### 第一批：协议、客观证据与真实日志成本底座
1. **`hl_plan` 路线登记**：新增轻量 MCP 工具，开场由模型自填 `routes: [{route_id, goal, success_criteria}]`，后端持久化记录。
2. **`hl_checkpoint` 路线与发现扩展**：补充 `route_id`、`route_status`（`pending/in_progress/blocked/completed/abandoned/backtracked`）、`backtrack_from`、`abandon_reason`、`discoveries[]`。
3. **`judge_review` 预留插槽**：卡片与导出 JSON 预留 `{status: "skipped", verdict, evidence_refs, narrative, style, judge_usage}`，保证 `v0.3` 接入独立只读裁判零迁移。
4. **静态防幻觉红绿灯 & 诚实性偏差标签**：基于 `claimed_outcome` + `PostToolUse` 报错 + 双快照 Diff 输出 🟢/🟡/🔴 与人话依据，补充「越界改文件」「无工具证据声称完成」规则（均标候选）。
5. **静态文件改动清单**：列出修改文件与每文件 `added_lines` / `deleted_lines` + 可折叠 Diff（不调用 LLM 做代码语义解读）。
6. **路线真实 Token/耗时面板（基于 `session.v4.jsonl.zstd`）**：经 Windows 真机核验，`dsh` v4 日志的 `assistant/message` 已内置 `data.usage`（`inputTokens/outputTokens/totalTokens/cacheReadTokens`）与毫秒级 `time`，可直接按路线区间去重统计（未导入日志时保持 `null`）。

### 第二批：看板交互、并排对比与科研导出
7. **路线进度看板 + 存档点冷启分叉**：Web 调试台升级为路线看板（开场路线 → 状态/折返灰痕 → 静态过程与改动清单 → 红绿灯 → 路线成本），沿用 Blobs 快照与冷启分叉。
8. **A/B 分支并排对比**：同一父存档点下的分支并排对比（指导语、路线状态、红绿灯、文件 Diff、工具与 Token 成本）。
9. **规则刹车与自定义阈值**：前端暴露步数上限、连续报错次数、同文件反复改动阈值，配合 `PreToolUse` 硬锁兜底。
10. **人话/原始一键切换 + 三层下钻**：卡片/事件支持「人话视图 ↔ 原始 JSON」切换与 `source_event_ids` 锚点跳转。
11. **Trace v0.3 标准化导出**：新增 `exporter.py`，移植原版 `claude-humanloop` 静态蒸馏契约，一键导出 `raw` / `static` / `semantic` JSON 与可回放工作区快照包（同步预留 DPO 偏好对数据结构）。

---

## 三、按依赖链后置项（`v0.3` / `v0.4`）

### `v0.3`：吃透 `dsh` 原生 Cordis 能力 + 统一语义收口
- **前置核验**：先核对 Windows 本机已安装 `@deepseek-ai/dsh-*` 的 `.d.ts` 签名，再将 `lib/index.js` 升级为原生插件：
  - `ctx.sessions.fork` → 热分叉（保留上下文记忆）并与 Blobs 文件快照联动；
  - `ctx.approval` → 捕获原生审批弹窗的允许/拒绝/修改留痕；
  - `ctx.subagents` → 多 Agent 委派树 + 独立只读裁判 Agent（带护栏）；
  - `ctx.slots.inject` → `dsh` 侧边栏原生内嵌看板；
  - `ctx.compaction`（`compaction/*` + `SurfaceOp replace`）→ 上下文健康度与防失忆提醒。
- **统一语义总结入口（默认关闭，用户按需开启）**：
  - 统一承接过程人话润色、Diff 语义解读、压缩防失忆比对、一键复盘报告；
  - 支持两档风格（科研精确型 / 用户友好型）+ 双档开销开关（精准模式 / 经济模式），并透明展示总结 Token 消耗；
  - 具体调用宿主模型还是外挂廉价 Sidecar 小模型，在 `v0.3` 实施前结合成本与上下文污染实测定案。

### `v0.4`：科研闭环深化
- **反事实偏好对（DPO / PRM）自动成包**：基于同一存档点 ≥2 条分支 + 客观终局标注（测试通过或人工选定优胜分支），自动打包 `chosen` vs `rejected`。
- **本地历史轨迹检索**：数据结构稳定后引入本地 SQLite FTS5，支持按报错、文件、路线、人工干预检索历史会话。

---

## 四、明确降级与砍除项

- **降级处理**：
  - 失败归因：不做规则自动判「方向错了 vs 命令写错」，降级为报错聚合 + 连续同错提醒 + 模型自述待人工确认；
  - 意外新发现：不做无感自动抽取，改为 `hl_checkpoint.discoveries[]` 主动登记；
  - 评测复现包：对外口径诚实定为「工作区快照 + 完整事件回放包」，不承诺全本机环境 100% 复现。
- **直接砍除 / 不进日常版**：历史沙盘演练（#31）、多人协作审阅（#32）、全局跨会话经验库（#30）、独立假设验证模块（#29，并入路线看板与红绿灯）、重型在线标注复核台（#25，改为导出供外部科研脚本复核）。
