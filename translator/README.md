# Step 1 translator v1.2.1

本次增加 settled/tentative 冻结、无意义标题改写钳制、祖先链前沿、保留可见尾部的语义回退、双臂等效配置核对，以及共享的 keyed DOM 视图。batch_diff、四类 advisory boundary_markers 和双档提示预览只存本地记录，不塞回模型包。没有额外模型调用；stability 字段与提示语本身有少量固定输入字节，不能解释成字面上的零 Token。

已关闭尝试/已完成阶段及其子节点、已完成行动簇定稿后不可改写；晚到冲突只能追加 uncertainty，或只读从旧尝试连转向边。模型前沿最多9个节点，新分支按整条祖先链纳入。UI 同一语义快照不重绘树、保留节点 DOM/折叠状态与阅读中的旧证据，回退代际才清除未来内容。review 支持 A1/A2/B1/B2 独立时间轴、now_caption、转向原因与安静/积极提示预览。

模板 revision 更新为 translator-v1.2.1；客户端还比对宿主健康探针的模板 SHA，防止本机新模板和旧宿主混跑。真实跑批 manifest 会分别记录候选切点基线 SHA 与本轮实际代码/模板 SHA。

只读翻译器：不拦截工具，不给工作 Agent 发消息，不写其会话历史。观察者暂停只暂停翻译下发与语义提交；原始工作流不因此暂停。

## 已提供的实现

- `packet.py`：统一 `_refs/evidence_refs`、contract 和语义 memory、9 节点模型前沿、HMAC 后最终 hash、12,288 UTF-8 bytes 联合预算。完整树仍在本地，非核心历史允许裁剪，当前增量不删除。
- `prefix.py`：只从实际前缀构造包；静态初始目标 8,192 B，语义预留 4,096 B。不可拆且真正超限的事件显式报错；预留是目标，不把能装下的单事件误判为不可用。
- `scheduler.py`：三游标、单飞、等待在飞批次落地后暂停、立即定格、单批推进、回退代际隔离、两轮失败熔断。一个 round 最多两次协议尝试；熔断后不继续自动计费。
- `schema.py/reducer.py`：6 种操作、稳定 ID、ROOT 启动、同批临时 ID、父节点权限、增量 revision 覆盖与副本原子提交。
- `sentinel.py`：作用域风险优先级、旧错误不重复计数、no_criteria 不吞风险、冷却与建议询问卡。canonical/symlink 记录不足时返回 indeterminate，不伪造路径判断。仅原生 diff 确认的变更参与硬路径判断；shell 文本不能证明其实际写入目标。
- `lib/translator-lab-bridge.js`：默认关闭，独立 loopback job 队列，先鉴权、冻结宿主 session 选择、幂等任务、显式取消、限额与实例探针。
- `runner.py`：动态四臂 native 跑批，失败重打包、一次修复、来源 hash/候选切点校验；失败与修复均记录耗时，未映射的 usage 保持 null，不估算 Token。
- `observer.py`：本地冻结录像观察者页面，默认暂停；后台只运行翻译请求，不重放源工具。原始/静态可见前缀为所选录像范围，后续可由采集订阅者调用 Scheduler.observe 推进。不是已接生产实时事件的页面。
- `review.py`：已提交录制快照的离线审阅，使用 CSP 与 textContent，不能把回放按钮当成正在运行的翻译器开关。

## 阶段 A：零模型预算预检

从 `D:\Project\humanloop-bridge` 执行，输出目录必须不存在：

```powershell
$env:PYTHONUTF8='1'
python -m translator preflight --tape work/raw-replay-v1/rain-session --output work/translator-preflight-NEW --first 2405 --last 3702
```

该命令只生成预算 manifest/共享候选切点；空语义树加预算预留不代表真实翻译质量，也不生成伪造 metrics。

## 阶段 B：在真实 dsh 宿主显式启用

在现有 humanloop-bridge 插件配置中增加以下两项，保留原有其他配置：

```json
{"translatorLabBridge":true,"translatorLabDir":"D:\\Project\\humanloop-bridge\\work\\translator-lab"}
```

加载本仓库新版插件后，必须同时存在可注入的 llm、agents、sessionProjections 服务；可选注入不可用时主插件不因此退出。bridge.json 仅由真实宿主启动时生成，不能用 Node 单测 fixture descriptor 代替。此实现未自动修改 dsh 配置或重启任何宿主/8777。

descriptor 的 token 在私有文件中，不放 URL；客户端会对比健康探针 instance_id/pid。未验证 Windows ACL，不承诺 chmod 即为用户隔离。不要打包 descriptor、redaction.key 或 trace.jsonl。

## 阶段 D：真实实验入口

准备显式标记 `origin=experiment_counterfactual` 的 B 组合同 JSON，version 为正整数、confirmed_at 为 null，acceptance/boundaries 为带 id/text 的数组。若缺少 canonical/symlink 证据，路径规则不设置 canonical_paths_confirmed=true。

```powershell
python -m translator evaluate --tape work/raw-replay-v1/rain-session --output work/step1-translator-eval/RUN_NEW --baseline work/translator-preflight-NEW/manifest.json --descriptor work/translator-lab/bridge.json --host-session-id HOST_SESSION_ID --contract-b CONTRACT_JSON
```

HOST_SESSION_ID 是正在运行的宿主 Agent session，不是历史录像 ID。命令始终尝试四臂；未全部完成则 partial，实际配置相同则 equivalent_config_not_ablation。Token schema 无法可靠归一化时总量保持 null，所有有界原始 usage 位于私有逐次 trace。原始文本、生成提案和最终覆写记录分开保留。

## 慢速观察树生长

```powershell
python -m translator observe --tape work/raw-replay-v1/rain-session --output work/translator-observer-NEW --baseline work/translator-preflight-NEW/manifest.json --descriptor work/translator-lab/bridge.json --host-session-id HOST_SESSION_ID
```

控制台会返回带 fragment 的本地地址；fragment 不发到服务器，请求使用 Bearer header。页面默认暂停，单步才提交一批；立即定格会请求取消，但不能保证上游立即停止计费。回退只使用该 cut 之前的快照，不把未来树、提示或证据留在画面里。本地归档及证据接口需要同一鉴权，只能读语义已提交前缀。

## 验收边界

fixture 单测只验证协议/调度，不证明真实 provider/model 可用、翻译质量或用户 30 秒可懂。真实烟测、完整四臂、Windows ACL、视觉布局与四题人工验收应分别记录，不能用总单测数替代。
