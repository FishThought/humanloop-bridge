# 离线轨迹数据底座与对照台

Python 3.8+、Node 22.15+，无第三方依赖、无 API、无生产模块导入。不修改 `dsh_log_parser.py` 或服务。支持数据冻结/标准化/核验，以及独立 A/B 回放台、C/D 输入模板和 Tree Patch 校验。**尚未调用真实翻译模型，不输出虚构的语义评测成绩。**

从项目根目录运行：

```powershell
python -m offline_trace fixtures work/offline-fixtures-NEW
python -m offline_trace build --spec work/offline-samples.json --output work/offline-dataset-NEW
python -m offline_trace verify work/offline-dataset-NEW
python -m offline_trace report --dataset work/offline-dataset-NEW --output work/offline-report-NEW
python -m unittest discover -s tests -p test_offline_dataset.py -v
python -m unittest discover -s tests -p test_offline_step2.py -v
```

spec 格式：

```json
{"samples":[{"id":"exploration-turn6","source":"C:/PATH/session.v4.jsonl.zstd","turn":6,"split":"development","label":"探索"}]}
```

split 为 development / heldout / synthetic。数据目录必须不存在；失败保留现场与 failed manifest，不覆盖旧实验。原始文件正在变动则拒绝接受副本，重新指定新输出目录运行；没有自动把部分运行伪装完整。

## 产物及隐私

- dataset_manifest.json：冻结来源及哈希、原生 turn、历史归属未知标记、计数、缺口、下阶段接口约定。
- private/sources：完整压缩副本与严格帧索引；只解析真实帧头和 block 长度，不搜索 magic 猜边界。
- private/blobs：入选记录的原始 UTF-8 JSONL 字节，含换行、未知字段，按 SHA256 寻址。
- private/samples/ID/events.jsonl：类型化、未脱敏的完整研究数据，每块指向原记录。
- samples/ID/events.redacted.jsonl：规则脱敏派生视图，HMAC-SHA256 的实验内稳定占位符。
- samples/ID/actions.jsonl：调用/返回/声明的关联与终态；只有显式 tool/call 计调用，不把声明重复计算。

**整个数据目录仅供本地使用，不直接打包分享或上传。** 稳定指纹使用实验密钥，不用短裸哈希防止低熵值被离线猜解；同一字段类型的相同值实验内一致，不同实验不关联。规则不能保证发现所有秘密；未命中的 URL、非标准字段、个人信息仍可能存在，外发前必须检查。Windows chmod 不是 NTFS ACL 隔离承诺，目录仍继承用户工作区权限。私有日志及 redaction.key 不进入代码交付 ZIP。

构建器在生成目录放置独立 `.gitignore`，默认忽略该目录的数据文件，减少误提交原始日志和实验密钥的概率；这不替代访问控制或外发检查。

## 语义与边界

原始消息中的 reasoning 为暴露的文本，不表示完整真实认知；missing/blank/present 分开。无计划不伪造正式目标，Task/Run/epoch 未知不从生产活跃状态补齐。模型 text 不当验证事实。

zstd 解码在首个损坏/未完成帧停止并记录偏移，只保留已完整解码的前缀，不跨损坏区猜测恢复。未知事件和坏 JSON 保留原始证据；统计有缺口时标 complete_with_gaps。所有原文保存在本地，脱敏只是单独派生，不修改原始证据。

actions 是最终样本截止时刻的索引；下一步做逐批回放时必须按可见事件过滤重建，不可把最终结果提前显示。并发关联按原生 ID 与 source/turn，不按时间接近；重复 ID/返回显式 ambiguous，无 ID unmatched。无显式 exit_code 不凭 isError=false 声称测试通过。job 元数据仍在事件及 blob 中，不用时间邻近强行挂命令。

## 独立对照台

双击生成目录的 report.html，可切换 A 静态章节与 B text/todo 轻量目录、逐批前进回退、折叠历史目录、查看工具记录和脱敏 Diff。页面沿用 HumanLoop 的深绿侧栏、浅色面板与紫色页签，保留可调分栏及窄屏堆叠。

HTML 只保存一份脱敏基础事件表和轻量批次索引，视图由共享纯 JS 引擎计算，不嵌入每批完整前缀。长文本/Diff 明确省略；D 开发抽样只保留带原文区间的脱敏摘录。完整私有原文、实验密钥不嵌入 HTML。页面 CSP 禁止网络连接。

评测只支持已实现 A/B，匿名标签不是严格双盲，失焦计时分账，可续答并下载 human_ratings.jsonl。没有人工作答/评分时，不显示模拟成绩。浏览器无法存储时仍可内存作答、直接下载。条件与 cutoff 在作答期间锁定。

TreeState 仅维护只读分析投影，提供原子补丁验证、可编辑尾部、版本与幂等控制；不能批准任务、执行工具或创建真实恢复点。fixture_provider 只供协议测试，不进入正式阅读成绩。

## 四条优化的落地

1. 已统一生成 batches 与 C/D 请求模板，C 不挪用 D 的推理预算。真实语义骨架尚未绑定，实际请求仍需重新核算预算。
2. 本步已提供稳定 HMAC 指纹；不承诺“零泄露”，不保存公开可反查的原文映射。
3. 展示层折叠历史目录，突出当前和近邻节点；不伪造 Attempt，不改变底层证据覆盖。
4. 已提供本地匿名视图、计时与 JSONL 下载；不声称用户看不出视图类型或达到严格双盲。

回滚使用对应阶段交付的 ROLLBACK.sh：第二步会恢复第一步的 CLI 与 README，并撤销第二步新增源码，不触及生产模块或研究数据。遇后续改动的文件应拒绝覆盖。
