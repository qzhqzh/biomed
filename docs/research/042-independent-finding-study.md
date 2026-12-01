# 042 · 英文论文独立核读与知识损失定位

## 第一轮样本

从 2026-11-18 至 11-30 UTC 的已完成批次中，按固定哈希顺序筛选，冻结 18 个批次的 20 篇英文 JATS 全文。4 篇完成提取且有候选，8 篇完成但零候选，8 篇部分完成。核读前不按模型给出的医学事实挑文章。三个分层是有意抽样，不能用来推算全库比例。冻结前排除了来源快照标记有历史研究暴露的论文和研究文档/公开实验清单中出现的 PMID，样本内排除相同 PMID、规范化题名及可从题名或摘要识别的相同 NCT 注册号。未登记队列及未记载的历史接触仍需研究者核实。

冻结命令读取已存在的研究文件和内容寻址的 JATS，校验快照、段落及原文件。组织者目录内含全文定位数据，放在私有文件目录，不作为静态文件目录发布。重新冻结使用新的目录，已有样本不覆盖。

```bash
DJANGO_DEBUG=1 .venv/bin/python -m scripts.prepare_blind_finding_review \
  --from-day 20261118 --through-day 20261130 --output /tmp/biomed-new-reading-panel
```

在需要的工作台进程为 `BIOMED_BLIND_READING_DIR` 指定冻结目录，具名审阅者从「文献事实 → 文献独立核读」进入。网页只给出题名、标识及开放论文链接，模型结果和抽样分层保留在组织者一侧。原文或表格与网页上由出版商更新的版本出现差异时，可保留明确的“其他位置，待定位”记录。表格可按 `table-wrap:3/r:8/c:4` 指定单元格；段落按冻结英文原句核对。只写核读人实际确认的类型及陈述，不对待定位内容自动作出匹配结论。

完成一篇时记录独立发现、是否已看过模型、可选的净阅读秒数。零发现须明确勾选并确认已核过正文及结果表。提交保留账号和修订版本，网络重试复用请求编号，更正保留历史。演示模式（Django 设置 `BLIND_READING_PRACTICE`）的记录和看过模型的核读都从独立评估中排除。正式采集应为研究者分别分配具名账号。

本轮核读范围为本文报告的肿瘤相关结果，涵盖治疗、诊断、毒性、预后及机制，保留阴性和未达显著的结果。逐项注明研究对象、关键比较、终点与时间；同一结果在摘要、正文和表中复述时，选一处能完整支持它的出处。不同亚组、终点或随访时间可以各自记录。讨论中转述既往研究时应注明来源，方法描述和缩写表不计作本文的研究结果。两位读者对发现边界意见不一时，保留各自判断供对照。

在与工作台相同的库、清单及代码环境下导出组织者回放：

```bash
.venv/bin/python manage.py report_blind_readings \
  --root /appdata/02_resource/apps/biomed/operations/knowledge-processing
```

报告区分表格不在历史段落输入中、来源待定位、筛选未选中、筛选未决或缺结果、筛中但未发现重叠候选引文、已有候选引文待语义核对。引文重叠只用于定位模型记录。同一研究的多个读者单列，人工判断语义等价后才适合统计独立发现召回率。计时的单位为一名读者核读一篇的有效秒数，未填写的时间保留为空。

## 篇内重复及二级分流

单篇核读详情可按需展开「离线分流与篇内重复线索」。用同一版本、同一篇论文、同一可核实原句和定量终点建议对比，保留不同人群、干预、数值或研究条件及各候选 ID。不能从未命中推断两条是独立发现。冻结报告按资料版本与本地导入包身份核验后展示，运行时用 `BIOMED_FINDING_AUDIT_DIR` 指定目录。

- PMID 42782098 的 6 条历史候选形成 2 组各 3 条的复核线索，对应毒性与生存，全部保留在一级。
- 两篇定向论文的 61 条原始记录中，51 条的条件或映射待证实，5 条已有内容但结构或出处不完整，5 条未抽出事实；56 条可进入一级，二级为 0。另一历史阳性对照有 1 条离线通过。不能以分流数或疑似重复数代替新增知识。
- 生成单批报告使用 `manage.py audit_finding_yield --bundle <knowledge.json> --snapshot <sources/snapshot.json> --pmid <PMID> --output <新文件>`。报告使用的实际源批次写在 JSON 的 `source_run`。

## 结果表与可靠写回

在论文详情打开「原文结果表」，可按 JATS 资料版本查看表、单元格及脚注。PMID 42782098 的 3 张表有 437 个原始单元格；表 3 两个单元格的 0.159 和 0.929 均未进入此前 89 段文本。现有段落定位和旧知识来源保持可复核。原表展示用于核读，本轮没有测量表格独有医学发现的总量。

11 月 24 日的四批原始失败记录用于校验写回恢复。在隔离库用正式导入器重现数据已提交、进程没有拿到回执的故障，恢复出的候选 ID 及最终摘要均与历史产物对上。已有完整回执时重复执行跳过导入。等待写回、已完成及部分完成各自显示；生产状态应在部署新版本后另行观察。[常驻运行与恢复](../knowledge-processing.md)

## 在正式工作台启用已冻结的研究

Compose 的 web 服务已有从宿主机 `/appdata/02_resource/apps/biomed/operations/knowledge-processing` 到容器 `/app/knowledge-processing` 的只读挂载。部署时可在该宿主机目录的 `review-studies/<研究版本>/` 下放置这次选用的 `study/` 和 `audit/`，让 web 运行用户具有读取这些文件的权限。两项均为可选，留空即可保持原来的未配置状态。

```dotenv
BIOMED_BLIND_READING_DIR=/app/knowledge-processing/review-studies/independent-reading-v1/study
BIOMED_FINDING_AUDIT_DIR=/app/knowledge-processing/review-studies/independent-reading-v1/audit
BIOMED_BLIND_READING_PRACTICE=0
```

独立演示实例使用 `BIOMED_BLIND_READING_PRACTICE=1`，由服务端给提交加上练习标记。正式采集使用各研究者的具名核读账号。工作台需要包含迁移 `0015_passage_annotations`、`0016_blind_reading` 的应用与对应的前端构建。冻结样本及组织者回放使用宿主机项目虚拟环境和同一研究目录，在宿主机为命令指定对应的宿主机路径。

## 两人交叉计时

`scripts/compare_reading_times.py plan` 可以针对同一冻结样本和两位不同的具名研究者分配阅读顺序。每人各做 10 篇独立阅读和 10 篇辅助阅读，每篇两人方法相反；辅助入口带上原冻结候选批次。个人清单包含来源和入口，组织者另存分配。用 `report` 比较配对结果时，缺交、方式不符、无有效用时和演示练习分别列出。没有有效配对时，用时差保持为空。具体参数可用 `plan --help` 和 `report --help` 查看。

[私有冻结清单](../../var/experiments/independent-reading-20261201-v1/study/organizer.json) · [隔离恢复回执](../../var/experiments/independent-reading-20261201-v1/delivery-recovery.json) · [计时分配及结果](../../var/experiments/independent-reading-20261201-v1/timing)

## 双读者模拟回放

在同一份冻结论文上，两个模拟账号各做 10 次原文登记、10 次辅助登记。辅助端从历史已交付、能投影到事实工作台的候选中读取引文。原文端按固定规则选取带数值的英文句子和表格单元格。模拟器使用内存 SQLite，经核读 API 提交，正式评估会排除所有练习记录。复现命令如下，输出文件须是新文件。

```bash
.venv/bin/python -m scripts.simulate_blind_readings \
  --study /appdata/02_resource/apps/biomed/research/artifacts/independent-reading-20261201-v1/study \
  --root /appdata/02_resource/apps/biomed/operations/knowledge-processing \
  --output /tmp/blind-reading-simulation.json
```

本次 20 篇完成 40 份模拟登记，12 次辅助阅读可见历史候选，8 次为空。50 次段落引文与 26 次原表坐标通过原始版本核对，次数包含两位模拟读者可能使用的同一处来源。登记样本上的真人核读时差、独立发现数和语义召回率都待测。练习实例可以通过 `BIOMED_BLIND_READING_SIMULATION_REPORT` 指向模拟回执；网页只展示与当前冻结样本一致的汇总。逐篇回执、历史分层和原文仍留在组织者目录。

实际核读方式分为独立阅读原文、工作台有候选、工作台无候选和核读前已接触模型结果。空工作台属于辅助阅读，也允许提交从原文补录的发现。既往只有暴露标记的记录继续按旧口径比较。两组有效用时才形成一个可比较的真人配对。

## 同一批文献的后续对照

表格回放从显式 P 值列生成组织者清单，按论文、表及可识别的模型或结局列分组，保留原始行列、脚注及同行统计量。冻结 20 篇形成 8 组，另一批 5 篇形成 1 组。核读前先确认研究目标和知识库接收范围。用 `python -m scripts.audit_table_opportunities --help` 查看复现选项。[组织者核读清单](../../var/experiments/independent-reading-20261201-v1/audit/table-review-queue-v1.md)

预后与毒性补抽复用同一批 20 篇的 1,297 段，以及历史已交付的 250 条记录。首轮限定 35 段并覆盖全部 20 篇，固定输入、使用本地 9B、保留逐段断点。研究目录内的 `comparison.json` 报告已处理段数、待处理段数及模型测量；`scheduled-status.json` 记录有截止时间的资源等待和执行状态。可通过 `python -m scripts.run_prognostic_panel --help` 查看准备、执行与回放参数。结果确认前保持研究用途。[跨段复述对照与留出结果](finding-restatement-replay.md)

作为独立于历史模型筛选的来源对照，`scripts/replay_quantitative_results.py` 只从标明 Results 或 Findings 的正文或摘要中挑选定量结果。每篇最多三个不同段落，尽量保留明确的阴性陈述。冻结 20 篇中有 13 篇共 37 句满足规则，其中 1 句与旧候选引用位置重叠，1 句所在段落已筛中但无重叠，35 句在旧筛查未选段落。8 篇历史零候选中有 6 篇共 17 句满足规则。统计用来回到原文核对旧任务口径，语义和入库价值须单独判断。[组织者逐句出处](../../var/experiments/independent-reading-20261201-v1/audit/quantitative-results-v1.json)

## 核对旧筛选跳过的英文结果句

在「文献事实」进入「宽松候选复核」，或打开 `/knowledge/result-review/?scope=zero` 查看历史零候选论文。专用权限为 `curation.change_resultreview`。阅读者可以在英文原段定位高亮句，分别记录同一句支持的多项陈述，并选择保留、搁置或排除。每个账号保有自己的修订历史。该流程用于补充宽松观察，既有模型审核和知识发布仍由原入口处理。

`BIOMED_RESULT_REVIEW_DIR` 指向包含 `study/` 和 `audit/` 的私有组织者目录。可以从已交付的完整批次生成该目录。以下命令于宿主机项目根目录执行，输出必须是新目录。

```sh
DJANGO_DEBUG=1 .venv/bin/python -m scripts.freeze_result_review_queue \
  --batch kp-20261130T233814-c2c78b4f \
  --output /tmp/result-review-panel
```

按同一规则，原 20 篇中有 13 篇、35 句进入复核。另取四个与之无 PMID 重叠的完整批次，全数计入 20 篇。其中 9 篇出现 27 个合规则的结果句，2 句与原候选的证据重叠，15 句缺少旧筛选判定，最终有 4 篇、10 句进入复核。按全部论文计算，中位数为 0 句，平均为 0.5 句。真正晚于初始队列最新来源批次的 10 篇中，2 篇共 4 句入队。本次独立样本里只有 1 篇历史已完成的零候选论文，该篇入队 0 句。[完整批次回放](../../var/experiments/independent-reading-20261201-v1/audit/result-review-holdout-20261201-v1.json)

在对应的数据库和队列配置下执行 `python manage.py export_result_review_examples --output /私有目录/examples.json`，可以为后续抽取导出正式保留陈述。每项陈述携带核读人、修订号及同一原句的字符坐标，并保留原文版本和权利信息。若不同账号对同一句的最新处置有分歧，则该句暂不进入参考例；相同处置下的不同陈述分别保留。导出时不会合并来自不同核读人的标签。加 `--practice` 则只导出练习记录。新计数的单位是陈述条目，发现等价性和人工金标准需要单独核定。

同一复核员可从结果句列表打开「按原表核对」(`/knowledge/result-review/tables/`)。配置了匹配研究版本的表格报告时，此页展示当前样本的核读组、每行原始值与列头、脚注及 PMC 原表链接。整表页供回看证据，复核陈述和训练参考例通过结果句页面单独保存。
