# 原始事件录像机 v1

这是 **静态事实蒸馏和翻译模型的上游回放源**，不是另一版意图树，也不会执行日志里的工具。独立包 `dsh_replay` 不导入生产 `store.py/server.py`，不接入 dsh 宿主，不调用模型或重启 8777。

## 已准备的真实样本

项目内已经冻结并导入雨课堂完整会话：

`D:\Project\humanloop-bridge\work\raw-replay-v1\rain-session`

其中包含会话头和 4,565 条带序号事件（seq 0..4564）。这不是只有 203 步的 Turn 6 切片，因此能从会话开头预热。原始数据未自动脱敏，仅在本地使用，不随代码交付包外发。

## 启动独立面板

在 `D:\Project\humanloop-bridge` 运行：

```powershell
python -m dsh_replay serve work/raw-replay-v1/rain-session --port 8781
```

终端输出带随机令牌的本地 URL，手动在浏览器打开。只监听 127.0.0.1，默认暂停。支持播放/暂停、1/10/60 倍速、下一事件、下一模型步骤、seq 滑条、按原生毫秒时间定位、完整事件下载和状态检查。端口占用时换一个空闲端口，不终止占用者。Ctrl+C 停止这个独立回放服务。

页面沿用 HumanLoop 深绿/浅色面板；这里故意标为“原始事件录像机”，没有伪造语义节点。侧栏最近 120 条仅是导航窗口，不截断原始日志；查看更早的事件可以按 seq 跳转。工具返回完整保存在原文，不做 500 字摘要裁剪。

**服务入口链接包含本地访问令牌，不转发给其他人。** 原始输出/入参可能有凭据。服务拒绝跨 Origin 和异常 Host，不连接外部网络；这不是对本机其他进程的安全隔离。页面中的脚本、工具入参和 HTML 输出均作为文本显示。

## 导入自己的日志

```powershell
python -m dsh_replay import C:/PATH/session.v4.jsonl.zstd --output work/my-replay-NEW
python -m dsh_replay inspect work/my-replay-NEW
```

输出目录必须不存在。先冻结并校验源文件，再解压、索引。当前复用 `offline_trace.dataset.read_records` 和 Node zstd 解码器，Python 3.8+、Node 22.15+；无新第三方依赖。压缩输入目前整体缓冲，默认源上限 256 MiB、解码结果上限 1 GiB，单帧解压受已有 64 MiB 限制，不宣称已做无限日志流式解码。超过上限失败，不静默丢失正文。

- `source.zstd/source.jsonl`：冻结的原始副本。
- `events.jsonl`：完整解压字节，保留原行、换行、未知字段。
- `replay.sqlite`：seq/time/turn/step/调用索引、派生检查点。
- `frames.json`：解码帧与损坏/截断信息。
- `manifest.json`：来源、散列、完整性、首末 seq 与限制。

事件 seq 必须连续、唯一且为有效整数；遇坏 JSON、重复字段、缺号、倒退 seq 时只回放此前可验证前缀，后续已解码字节仍保存。缺 time 或墙钟倒退不改变 seq 顺序，时序播放相邻异常间隔按 0 处理并记录；按时间 seek 在此情况下被拒绝。部分前缀明确显示缺口，不假装完整。

## 命令行和下游接口

```powershell
# 不等待墙钟，向 stdout 派发当前前缀的完整事件信封。
python -m dsh_replay play work/raw-replay-v1/rain-session --mode step --through-seq 100

# 原始节奏 / 快进：保留原间隔，只除以倍速。
python -m dsh_replay play work/raw-replay-v1/rain-session --mode original --speed 60

# 演示用：截短长等待后再缩放，不叫真实 1x。
python -m dsh_replay play work/raw-replay-v1/rain-session --mode compressed --speed 10 --max-gap-ms 2000

# 任意历史点的派生状态（不执行历史工具）。
python -m dsh_replay state work/raw-replay-v1/rain-session --seq 2600

# 原始日志前缀导出，不冒充可直接加载的 dsh 分支。
python -m dsh_replay prefix work/raw-replay-v1/rain-session --seq 2600 --output work/prefix-2600-NEW
```

NDJSON `humanloop.raw-event/v1` 包含原始 `payload`、`native_seq`、源时间、源字节引用、dataset/session 身份；只有 `replay` 字段包含派发时间/倍速/epoch 等实验元数据。回放速度不应参与未来静态事实块的封口规则。

后续蒸馏器通过 `Driver.subscribe(on_event, on_reset)` 消费完整原事件，而不是读展示摘要或最终 action 索引。`Driver.context()` 提供会话头和当前游标，不包含未来事件摘要。正常执行只用单一 owner；Web 服务在共享 Tape/Driver 外串行加锁。

1. `on_event` 同步接收新派发信封；每个订阅者拿独立副本。应在回调中做短时确定性摄入或入队，不直接阻塞等待 LLM。
2. `seek` 增加 `generation`，只发 reset，不把中间数千条偷偷送去收费模型。
3. 下游收到 reset 要清除当前分析状态或恢复**同前缀、同版本**的缓存。需要重算时显式回到开头逐条播放，不将 seek 后新事件接在旧缓存上。
4. 异步结果回写先检查 `is_current(generation, through_seq)`；同 epoch 内请求的排序/树版本校验仍由翻译队列自己负责，此函数不负责完整提交协议。
5. 回放器不替下游生成九组 TranslatorInput，不伪造未知目标、约束、任务/分支/epoch；它保留构造这些字段所需的完整源记录。

同步消费者阻塞时会记录派发迟到且不丢事件，但这不是隔离的恒速压力发生器。要独立测翻译队列吞吐，需接非阻塞入队消费者，并另测积压；本版未提供持久异步队列或 Exactly-once 保证。回调失败后暂停、保留失败 seq；重新派发需显式 seek 到失败 seq 之前，下游负责幂等。

## 状态含义与边界

- 截至 K 未返回的调用仍 pending；到日志尾也不自动成功或取消。
- 只用明确 call/job ID 关联；重复、先结果后调用和多个结果保守标为歧义，不按时间接近猜。
- 原生 todo/write 才是已记录的待办投影；todo_write 工具请求不当作已提交状态。
- top-level surfaceOp=append 支持显示引用。其他操作原样保留并标 `projection_gaps`，不假装完整复刻 dsh 全部 UI。
- `plan/mode` 和 `model/selection` 保留原生记录；没有宣称复刻原生所有 pending/selection 状态机。
- 消息、工具和大输出在派生状态中保存 seq 引用，原文仍可按引用获取；这不是裁掉正文。
- 检查点绑定解压源散列及 reducer 版本，只用于 seek 加速，不是磁盘 RestorePoint。
- 切片缺少会话开头时标 `prior_state_unknown`。完整日志仍不保证实际模型请求上下文、逐 token 时刻和外部环境可复现。

原生 `sessionProjections.restore` 的机制已经核查，但本版实现的是独立保守 reducer，**未在真实 dsh runtime 调用 restore/hydrate**。前缀导出只导出记录，不创建原生会话、不恢复工作区。

## 复现验证

```powershell
python -m unittest discover -s tests -p test_dsh_replay.py -v
node --check dsh_replay/viewer.js
```

HTTP 接口通过标准库客户端检查；当前未进行实际浏览器视觉验收，不把 JS 语法和 HTTP 测试冒充渲染验证。代码与运行证据在 `out/raw-replay-v1-delivery/`；真实原始日志不放入代码压缩包。
