# HumanLoop 前端迁移与「横轴路线 × 竖轴进度」动态画布方案

> 状态：**方案对齐稿（未动工）** · 日期：2026-12-02  
> 参考源（只读）：`D:\Project\humanloop\claude-humanloop\static\`（共 21 个文件）  
> 目标仓：`D:\Project\humanloop-bridge\static\`（与 `ROADMAP_V02.md` / `HANDOFF_COLLAB.md` 衔接）

---

## 1. 结论先行：为什么完全可以直接沿用原版 HumanLoop 前端？

实查 `D:\Project\humanloop\claude-humanloop\static\` 后确认：**原版前端 100% 是零构建、纯原生 HTML + CSS + 纯 DOM JS**（无 React、无打包器、无外部 CDN、无 `innerHTML`），与 `humanloop-bridge` 的硬约束完全一致。

原版已经打磨成熟的视觉资产与交互底座可以直接复用：
1. **视觉体系**：深森林绿侧栏（`#182c29` + 浅青绿主按钮 `#d7eab9`）+ 瓷白工作台（`#f5f6f8` / `#ffffff` + 翠绿强调色 `#147961` + `Inter / Consolas`），层级克制、阅读舒适。
2. **真画布交互引擎（`card-canvas.js`，仅 87 行）**：自带点阵背景、空白拖拽平移、鼠标锚点滚轮缩放（4%–250%）、单节点拖拽调布局（不污染源数据）、SVG 贝塞尔连线与箭头、左下角交互式小地图（`minimap`）、缩放条/适应视野、全屏专注模式（`⛶ 专注画布`）、键盘方向键导航。
3. **关键扩展口已现成**：`CardCanvas.mount(options)` 第 13 行原生支持注入自定义布局器 `options.layout`：
   ```js
   const layoutEngine = options.layout || engine.layout;
   ```
   这意味着**不需要重写画布交互引擎**，只需保留 `card-canvas.js` 整套底座，新增一个 `RouteMatrixLayout` 即可落地「**横轴 = 模型规划路线，竖轴 = 每步具体进度**」的 2D 动态画布。
4. **IDE 拖拽分屏检查器（`card-flow.css`）**：画布与右侧详情之间有可拖拽分割条（25%–75% 持久化到 `localStorage`），检查器占独立列绝不遮挡画布，且自带成熟卡片排版组件（`card-meta-tile`、`readable-section`、可折叠 `guidance-document`、`draft-action-card`）。

---

## 2. 目标视觉与交互架构：2D 动态「路线 × 进度」画布

### 2.1 坐标轴与空间语义

```text
  X 轴（横轴）= 模型自己规划的路线步骤（由 hl_plan 动态创建/更新，从左到右推进）
  ┌─────────────────┐     ┌─────────────────────┐     ┌─────────────────────┐     ┌─────────────────────┐
  │ R0 · 规划前探索  │ ──▶ │ R1 · 定位根因与复现   │ ──▶ │ R2 · 实现修复与补丁   │ ──▶ │ R3 · 回归验证与收口   │
  │ (未归属兜底列)   │     │ 🟢 已完成 · 12k tok  │     │ 🟡 进行中 · 18k tok  │     │ ⚪ 待开始             │
  └────────┬────────┘     └──────────┬──────────┘     └──────────┬──────────┘     └─────────────────────┘
           │                         │                           │
           ▼                         ▼                           ▼
  ┌─────────────────┐     ┌─────────────────────┐     ┌─────────────────────┐
  │ ev/读文件摸底    │     │ C01 · 根因确认卡片    │     │ C02 · 补丁实现卡片    │
  │ (3次只读, 0报错) │     │ 🟢 已放行 · +0/-0行   │     │ 🟡 等待审批 · +42/-9 │ ◀── 人工断点在此暂停
  └─────────────────┘     └──────────┬──────────┘     └──────────┬──────────┘
                                     │                           │ (实时步数脉冲)
                                     ▼                           ▼
                          ┌─────────────────────┐     ┌─────────────────────┐
                          │ 💬 人工指导 · 已生效 │     │ ⚡ 正在执行 (2写/1错) │
                          │ "改用 pre-execute"  │     │ pwsh unittest ...   │
                          └──────────┬──────────┘     └─────────────────────┘
                                     │
                                     └╌╌ ⑂ 冷启分支 br-01（点开分支全景对比）

  Y 轴（竖轴）= 每个路线步骤下的具体执行进度（从上到下动态生长）
```

### 2.2 核心动态行为

| 场景 | 画布动态反应 |
|---|---|
| **模型尚未调用 `hl_plan`** | 自动展示 `R0 · 探索/未规划` 单列，实时挂接 `tools/result` 脉冲节点与卡片，**不强制白屏等待** |
| **模型调用 `hl_plan(routes)`** | 横轴动态展开 `R1 → R2 → R3 ...` 柱头节点，已有卡片按 `route_id` 自动归列，并平滑 `fit()` 居中 |
| **模型在某步推进中（实时）** | 当前 `active` 路线列最下方显示一个「⚡ 实时执行脉冲节点」，显示本步写/执行步数、只读步数、连续报错数与最近工具名（来自 `dsh` `tools/pre-execute` + `tools/result`） |
| **模型提交 `hl_checkpoint(route_id=R2)`** | 在 `R2` 列下方新增一张卡片节点（带 🟢/🟡/🔴 红绿灯、变更文件数、审批状态），若触发断点则金色呼吸边框高亮并自动展开右侧 IDE 分屏检查器 |
| **模型中途改路线 / 回退** | 新增横轴列（如 `R2b`）或标灰 `abandoned` 列，并在画布上绘制虚线回退弧（`R2 --backtrack--> R1`） |
| **人工点击「从此卡开分支」** | 在对应卡片节点右侧挂出 `⑂ 分支徽标`，一键打开复用的「分支全景（`family-panorama.js`）」或 A/B 并排对比弹窗 |
| **点击任意节点** | 右侧 IDE 分屏检查器联动：<br>• 点 **横轴路线节点**：看该步骤目标、退出标准、耗时/Token 账本、本列卡片清单<br>• 点 **竖轴卡片节点**：3 个 Tab —— `问题与客观证据`（红绿灯 + 偏差项 + `source_event_ids` 下钻） / `文件 Diff 与轨迹` / `审批放行与开分支` |

### 2.3 视图切换关系（保留简洁，不堆叠过多层级）

主工作区顶部保留原版 `session-view-switch` 风格的 3 个主视图切换：
1. **◇ 路线进度画布（默认主视图）**：上面的 2D「横轴路线 × 竖轴进度」动态画布 + 右侧 IDE 分屏检查器。
2. **≋ 行为轨迹与证据**：复用原版「章节脉络 / 活动泳道 / 原始流水」切换 + `dsh` 日志扫描导入 + Trace v0.3 导出。
3. **⑂ 分支全景与对比**：直接复用原版 `family-panorama.js` 跨分支泳道画布 + A/B 指标并排对比。

---

## 3. 原版 21 个前端文件迁移盘点（逐项分类）

### A. 可直接搬运（复用率 85%–100%，几乎零改动）

| 原版文件 | 行数 | 复用内容 | 仅需微调点 |
|---|---:|---|---|
| `style.css` | 629 | 整套森林绿侧栏 + 瓷白工作台设计令牌、顶栏、指标条、按钮、对话框、Toast、响应式布局 | 去掉仅用于人工代答器的 `.workspace-grid` 旧规则，补充红绿灯（🟢🟡🔴）与路线柱头令牌 |
| `card-flow.css` | 120 | 点阵画布视口、节点卡片外壳、小地图、缩放条、全屏专注、**IDE 拖拽分屏检查器**、卡片可读排版（`card-meta-tile` / `readable-section` / `guidance-document`） | 补充 2D 路线列容器（`.route-column-header`）、脉冲节点（`.live-pulse-node`）、红绿灯徽标样式 |
| `card-canvas.js` | 87 | 完整画布引擎：平移、缩放、节点拖拽偏移、SVG 贝塞尔连线、小地图、键盘导航、ResizeObserver | **近乎零改动**，仅增加支持垂直连线端口（上进下出，供竖轴进度节点串联）与跨列回退弧样式 |
| `trace-canvas.css` / `trace-node.css` | 50 | 节点徽标配色、端口圆点、焦点轮廓与柔和画布样式 | 保持一致，少量清理紫色冲突使其更贴合翠绿主色 |
| `trace-chapters.css` | 42 | 轨迹章节阅读视图样式 | 直接沿用 |
| `trace-history.js` | 21 | 轨迹视图前进/后退浏览历史栈 | 直接沿用 |

### B. 轻度适配后搬运（保留 UI 结构与交互，替换后端 API 映射）

| 原版文件 | 行数 | 保留的核心交互 | 适配改动 |
|---|---:|---|---|
| `index.html` | 294 | 侧栏 + 顶栏 + 欢迎页 + 工作台 + 画布容器 + IDE 分屏检查器 + 弹窗骨架 | 删除原版 Claude Code 人工代答面板（`decision-panel`）、NextBench 题库选择器、容器启动弹窗；换成 `humanloop-bridge` 的会话控制条（断点模式/阈值/手动下断点/生成 Hook 配置）与 2D 路线画布结构 |
| `card-flow.js` | 362 | 卡片选中状态管理、右侧 IDE 分屏拖拽（`card-flow-splitter`）、3-Tab 检查器、搜索高亮、分叉前历史（`BranchLineage`） | 把数据拉取从原版 `/api/sessions/:id/cards?before=...` 改为 `humanloop-bridge` 的 `/api/sessions/:id` + `/api/sessions/:id/events`；把 3-Tab 映射为「问题与客观证据 / Diff 与轨迹 / 审批与开分支」 |
| `breakpoints.js` | 140 | 断点审批面板、悬浮说明气泡（`#breakpoint-action-tooltip`）、可折叠历史指导列表、双框指导编辑（本次/长期） | 接入 `humanloop-bridge` 的 `POST /api/sessions/:id/cards/:cid/decision`（`approve / revise / branch / stop`）和 `POST /api/sessions/:id/pause` |
| `family-panorama.js` | 106 | 跨分支多代泳道图（`FamilyPanoramaModel.laneLayout`）、按筛选高亮、折叠/展开分支、点击节点抽屉 | 后端 API 改为对接 `humanloop-bridge` 的 `/api/sessions/:id/lineage`（补齐 `fork_groups` 与成本字段），弹窗直接打开分支全景 |
| `branch-ui.js` | 192 | 分支对比弹窗入口、分支参数表单 | 去掉 NextBench 模型代理探测（`fetch-models/test-connection`），改接 `humanloop-bridge` 的 `POST /api/sessions/:id/cards/:cid/branch` 与 A/B 并排对比 |
| `trace-canvas.js` / `trace-chapters.js` / `trace-swimlanes.js` | 171 | 轨迹只读三视图（章节/泳道/节点图）与分组折叠逻辑 | 适配 `humanloop-bridge` 事件结构（`hook_pre` / `hook_post` / `dsh_log_*` / `card_submitted`）与导出后的 Trace v0.3 JSON |

### C. 核心新增模块（面向本次 2D 路线画布与 `dsh` 场景）

| 新增文件 | 预估规模 | 职责 |
|---|---:|---|
| `route-matrix-layout.js` | ~120 行 | 插件式布局器，直接传入 `CardCanvas.mount({ layout: RouteMatrixLayout.layout })`：<br>• 横轴按 `routes[]` 顺序排布列头（`x = 72 + col * 310, y = 48`）<br>• 竖轴按每个 `route_id` 下属节点顺序向下排布（`y = 196 + row * 138`）<br>• 区分三类连线：横轴路线主干（水平实线）、竖轴步骤推进（垂直实线）、跨列回退/分支（彩色虚线贝塞尔弧） |
| `bridge-api.js` | ~150 行 | 统一封装 `humanloop-bridge` 的认证令牌（`X-HLB-Token`）、轮询/SSE 状态同步、错误提示、Hook 一键生成与 `dsh` 日志扫描导入，取代原版 `app.js` 中 883 行与 Claude Code 强耦合的胶水代码 |
| `evidence-drawer.js` | ~180 行 | 右侧检查器中的「客观证据红绿灯（🟢🟡🔴）」渲染器：展示偏差候选原因、文件 Diff 增删行统计、以及每条结论的 `source_event_ids` 一键下钻到原始事件与人类可读/Raw JSON 切换 |
| `lib/client/index.js`（可选二期） | ~40 行 | `dsh` 应用内面板壳（零构建 React `createElement` + `iframe` 指向 `http://127.0.0.1:8766`），让用户在 `dsh` 软件左侧/设置页内直接打开同一套调试台（参考已验证的 `dsh-connect-workbuddy` `./client` 机制） |

### D. 明确裁剪不搬（避免带入历史包袱）

以下原版模块强绑定「人类替代 Claude Code 逐轮手填工具参数」或「NextBench/KernelLadder Docker 靶场」，**明确不搬入 `humanloop-bridge`**：
- `app.js` 中的手工工具参数表单与响应代答器（`decision-panel` / `tool-form` / `call-queue`）
- `checkpoint-ui.js` 中的 NextBench 容器快照恢复与靶场题目配置
- `reviewer-provider.js` / `reference-cards.js` / `trace-organizer.js`（语义蒸馏独立 LLM 配置弹窗 —— 按 `ROADMAP_V02.md` 留到 `v0.3` 接入 `dsh` 子代理或独立旁路模型时再按需迁入）
- `trace-viewer.js`（102 KB 全量离线档案浏览器 —— 只抽取其三层切换与节点检查器精华，不整文件硬搬，避免引入 659 行冗余状态机）

---

## 4. 数据契约最小增量（配合画布，保持轻量）

为了让 2D 动态画布立即可工作，后端仅需配合极简增量（与 `ROADMAP_V02.md` Sprint 1 一致）：
1. **新增 MCP 工具 `hl_plan`**：
   ```json
   {
     "session_id": "hl-...",
     "routes": [
       { "route_id": "R1", "title": "定位问题与复现", "goal": "...", "exit_criteria": "...", "status": "active" },
       { "route_id": "R2", "title": "实现修复补丁", "goal": "...", "exit_criteria": "...", "status": "planned" },
       { "route_id": "R3", "title": "回归测试验证", "goal": "...", "exit_criteria": "...", "status": "planned" }
     ]
   }
   ```
   允许模型随时重复调用 `hl_plan` 动态更新路线状态（`planned / active / done / backtracked / abandoned`）或追加新步骤。
2. **`hl_checkpoint` 新增可选字段**（全向后兼容，老调用不受影响）：
   - `route_id`（不填自动归入当前 `active` 路线或 `R0`）
   - `route_status`（同步推进该列状态）
   - `backtrack_from` / `abandon_reason`（画布自动绘出回退虚线弧）
3. **实时脉冲数据**（无需新接口）：直接复用现有 `session.breakpoint`（`ops_since_card` / `readonly_ops_since_card` / `consecutive_errors` / `status`）+ 最近 3 条 `hook_post` 事件，挂载在当前 `active` 路线列底部。

---

## 5. 分阶段落地节奏（对齐后执行）

| 阶段 | 交付内容 | 验收标准 |
|---|---|---|
| **Phase 1（视觉换壳 + 2D 画布骨架）** | 搬运 `style.css` + `card-flow.css` + `card-canvas.js`；实现 `route-matrix-layout.js` + `bridge-api.js`；替换 `static/index.html`；接入现有卡片、审批、Hook 生成与日志导入 | 界面视觉与原版 HumanLoop 对齐；未调 `hl_plan` 时 `R0` 列正常展示卡片与实时步数；右侧 IDE 分屏可拖拽且不遮挡画布 |
| **Phase 2（动态路线协议 + 红绿灯证据）** | 后端新增 `hl_plan` + `hl_checkpoint` 路线字段 + `evidence.py` 红绿灯与文件增删行 + `dsh` v4 日志 Token/耗时解析；前端落地横轴动态生长、竖轴脉冲与 `evidence-drawer.js` | 模型调 `hl_plan` 后横轴实时长出路线列；每步执行时竖轴实时更新进度卡与红绿灯；点卡片可按 `source_event_ids` 下钻原文 |
| **Phase 3（分支全景 + 轨迹阅读 + `dsh` 内嵌）** | 迁移 `family-panorama.js` 跨分支泳道图与 A/B 对比；接入章节/泳道轨迹视图与 Trace v0.3 导出；可选加 `dsh` `./client` 侧边入口 | 历史卡片一键开分支后可在全景图里查看多代分叉并做 A/B 对比 |

---

## 6. 动工前待对齐的 4 个确认点（供你与协作 Agent 共同拍板）

1. **横轴「路线步骤」的粒度**：横轴每列是**阶段级路线**（通常 3–6 列，如「摸底 → 修复 → 验证」），还是允许模型细拆到 10+ 个子步骤？（建议默认 **3–7 列阶段级路线**，每列下面用竖轴展开细粒度进度与卡片，画布一眼能看完，不必频繁横向滚动。）
2. **竖轴进度的自动颗粒度**：竖轴除了 `hl_checkpoint` 卡片外，平时工具调用是**聚合为 1 张实时脉冲卡**（点开看最近 N 条工具，避免刷屏），还是每次关键动作（如写文件/跑测试）都自动长出一个小节点？（建议：**默认聚合为当前步的 1 张动态进度卡 + 每个 `hl_checkpoint` 正式卡片 + 人工指导节点**，并提供「展开细粒度工具节点」开关。）
3. **视觉主色调**：原版 `style.css` 是「深森林绿侧栏 + 翠绿强调色」，而原版 `trace-canvas.css` 混用了一套淡紫色画布控件；迁移时是否**统一收敛为深森林绿 + 翠绿主色**（保留卡片白底与红绿灯语义色），让整体风格更统一？
4. **`dsh` 软件内嵌入口优先级**：Phase 1 先做好独立网页 `http://127.0.0.1:8766` 跑通体验，还是在 Phase 1 就同步加上 `dsh` 左侧/设置页的 `iframe` 内嵌入口（`exports["./client"]`）？
