# 静态蒸馏器 v2：保真索引 + 实际循环压缩

v1 的真实合并不足已经修正。本包对应原版 HumanLoop 的两层结构：canonical 事实负责精确归属，operator projection 负责连续读取、探测变体和脚本修改/运行批压缩。**不是把规范化事件改名为“已压缩”，也不是按固定步数切片。**

## 输出与边界

`facts.json` 使用 `humanloop.static-facts/v2`：

- `blocks`：真正压缩后的可读操作组；`canonical_blocks`：原保真账本，含隐藏协议事件。
- `alias_map`：组到原事件 ID 的映射；每个可见事件在压缩投影中也恰好归属一次。
- 每组保存成员、目标、参数变体数量、有序 HTTP 轨迹、诊断次数与原始动作。封口组不回写；晚到返回追加观察。
- 同路由模板的参数变体可进入一个 `probe_loop`，但每次变体和返回仍可追溯；不同路由/上下文不混合。
- 去掉已识别的 `cd`/环境包装，识别字面 Python/Node 脚本和 here-string → Set-Content → Python。多目标工作区批标为 `workspace_iteration`，**不声称其中不同文件是同一假设**。最多 16 次调用、5 个字面目标，硬边界仍生效。
- AST 只读解析字面信息，不执行代码；无法可靠识别的外部副作用保持 opaque。完整 PowerShell AST、跨进程运行复现不在本模块内。
- `todo/write` 顶层事件和成功配对的原生同名工具返回都能更新计划；仅有请求或失败返回不算已提交。

## 翻译输入

九组骨架保持：identity/task/scope/delta_blocks/carry/tree/memory/controls/limits。输入消费压缩组，而不是完整 canonical 行。组内保留逐调用紧凑序列、参数变体、首个代表错误、末次返回、最近原生 Diff 和决策摘录。省略有计数和源引用；原文不丢失。

完整参数、字段 selector、offset 和 SHA256 在本地 `evidence-index.json`，不再反复嵌入模型包。任务/前情/未决状态有界；长目标、超量 Todo/问题明确 partial/omitted，不伪装完整。还没有结构化验收条件时保持 unknown，不声称“期望对齐哨兵”已经运行。

输入导出前复用 `offline_trace.dataset.Redactor` 的 HMAC 标记，完整可见记录先发现已知凭据，再处理摘录。已知值替换使用编译后的匹配器，避免逐字符串遍历全部凭据。URL userinfo 也会登记；**规则不能保证识别所有秘密**。

每个输出目录的 `redaction.key` 是本地实验密钥，不放入 ZIP、不随输入发送。跨进程对比可通过 `--redaction-key` 复用同一密钥；seek 在同消费者内复用密钥。Raw/canonical 仍是本地未脱敏证据，只有 translator 输入被脱敏。

## 运行

```powershell
Set-Location D:/Project/humanloop-bridge
python -m distiller serve work/raw-replay-v1/rain-session --port 0
python -m distiller build work/raw-replay-v1/rain-session --through-seq 2600 --after-seq 2595 --output work/my-static-NEW
python -m distiller batches work/raw-replay-v1/rain-session --output work/my-packets-NEW
```

输出目录必须不存在。`batches` 单遍消费完整原始信封，在每个真实前缀核算字节，超限前提交最后一个可容纳前缀，再继续下一批；不会拿最终结果给前面批次补前情。默认每批 **≤12,288 UTF-8 bytes（12 KiB）**，不是 token 保证。单个不可拆的必要单元仍超限时明确失败，不静默丢事件。

`PacketBatcher` 可直接订阅 `Driver.subscribe`；`ingest()` 返回本次封口的 packet 列表，结束调用 `finish()`。`ReplayConsumer.rebuild_to()` 仍负责显式静态重算；seek 不会自动收费调用模型。

`serve` 是独立三栏对照台，默认暂停，不改原录像器和生产服务。事件/事实详情保持完整本地证据，第三栏是 HMAC 脱敏后的输入预检。预检包不等于已发出的 LLM 请求；`model_ready=false`。

## 验证与交付

```powershell
python -m unittest discover -s tests -p test_distiller.py -v
python -m unittest discover -s tests -p test_distiller_v2.py -v
python -m unittest discover -s tests -p test_dsh_replay.py -v
```

同一 Turn 6 上的修复前后调用组数、背景/增量字节、全会话拆批和封口稳定性是本轮的验收重点，不以“测试很多”代替压缩效果。实测及四角色文件沿用 `D:/Project/humanloop-bridge/out/static-distiller-v1-delivery/`；目录名保留兼容，内容版本已升级，v1 已备份在 `work/static-distiller-v2/previous-delivery/`。
