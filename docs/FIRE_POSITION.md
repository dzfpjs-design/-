# 森林防火 · 同一机位多处报警与远近烟羽复测

## 当前发布范围

值班人员签收第一处后，同一摄像头在画面另一处达到主报警条件时可再次收到独立任务。对照两张原图、核对位置，再分别签收。现场仍要确认是否同一火灾。已验证的行为和同批取样限制见[连续值守](FIRE_CONTINUOUS_WATCH.md)。以下模型试验均在隔离目录进行，未改变生产告警线、工作区配置和训练排序。

## 新资料的检验结果

**暂不发布新的定位方案。** 之前仅保留小框，在泰国和越南都没能准确定位。现在先保留小框，再允许有其他证据的大框补充空缺。在越南留出的 72 张中正确定位 28 张，但另有 26 张提示偏位。相邻帧复核使正确数从 23 增至 28，也使 80 张连续干扰画面的提示从 1 增至 4。对值班人员而言，这个增加的负担仍需解决。

每格为正确定位数 / 提示数。整图按 YOLO11n 主模型分数至少 0.5 取框。四种局部方案都只保留一个位置，单独比较提示效果。未把整图主报警取消，也不将新增提示换算成报警。

| 样本 | 整图 | 仅小框 | 小框优先，其余不限面积 | 加空间印证 | 再允许相邻帧印证 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 澳洲远景 36 张 | 0 / 0 | 25 / 25 | 25 / 27 | 25 / 25 | 25 / 25 |
| 澳洲补充 34 张 | 0 / 0 | 13 / 13 | 15 / 15 | 15 / 15 | 15 / 15 |
| 清迈 56 张 | 10 / 12 | 0 / 1 | 28 / 43 | 21 / 25 | 21 / 25 |
| 越南 72 张 | 0 / 11 | 0 / 0 | 32 / 62 | 23 / 46 | 28 / 54 |
| 历史烟羽框 462 张 | 41 / 78 | 103 / 262 | 135 / 329 | 126 / 312 | 130 / 320 |

- 采用[上次澳洲和泰国对照](FIRE_AUS_THAILAND.md)的权重、网关画质和四角窗口。保留同一局部的两模型小框一致结果，其余候选仍要求两个模型分数分别至少 0.05、0.2，交并比至少 0.25。空间印证来自第三模型同时吻合两个框，或另一块画面中也有相互吻合的双模型候选。没有空间印证时，只允许与前一张合格同景图的大框候选重叠来补充。前后帧须同机位、同段、像素不同、背景特征稳定。带时钟的历史片段要求间隔 2 至 180 秒。越南和连续干扰按四帧窗逐帧相邻，禁跨窗、禁折算秒数。澳洲和清迈这两组不使用时间关系。
- 澳洲、清迈、越南按预测中心是否在标注内计分。越南另外 26 个偏位框与标注有局部重叠，仍不算中心命中。按机位分开，04 号为 11/36 张，16 号为 17/36 张。18 个窗口中 11 个至少命中一次。机位、窗口、片段都不作为独立事故计数。
- [历史烟羽框](FIRE_TRACK_TRUTH.md)含 53 组和 479 个标注框，已用于开发。按框交并比至少 0.5 一一匹配。相邻帧方案的 320 次提示中有 190 次未达到该标准。在整图主报警未触发时额外提示 243 张，只有 91 张满足定位标准。384 对在原核对时间窗内的同轨样本中，前后都定位正确的有 69 对，进一步满足前后框交并比 0.5 的有 53 对。轨迹不是事故身份，以上数字不用于验收重复报警合并率。多处烟同时出现时需要另外评估多目标保留。
- 干扰采用 [GWFP v4](https://www.kaggle.com/datasets/emadeldeenhamdan/wildfire/versions/4) 的 20 段已知录像。旧间隔样本 120 张，四种局部方案依次提示 1、6、3、3 次。另从每段取序号 100 至 103 的四张连续画面，共 80 张，依次提示 1、9、1、4 次。后者最后的 4 次来自 2 张雾天和 2 张无火对照。两种采样索引不同，但机位和录像有重合。不能估计真实台日误报率。
- 新增越南留出取自 [MultiNatSmoke 固定数据版本](https://huggingface.co/datasets/hongjinzhao0615/MultiNatSmoke/tree/5b7a4e0f7a094d7e27381a5154ad71be99f58137) 中 [WSDataset](https://www.kaggle.com/datasets/gloryvu/wildfire-smoke-detection/versions/7) 的两台可转动摄像头。原始框和二次分割标注的来源见 [Li 等人的论文](https://arxiv.org/abs/2604.23542)。剔除以往看过的匿名和 VLC 两个来源，原测试分区的 6 段各分三等份，取靠近各等份中心的四张连续原图。640 × 640 的原始导出未放大。封存全部预测和位置后才解码掩膜。预训练数据是否重叠未知。后续研发需另留新样本。
- 本机混合 Core ML 和 CPU 并行执行三个模型。462 张整图和四个局部总推理时间中位数约 1.83 秒，未计入设备传输、编码、派单等时间。不能外推到全部机位。资料限本地研究，不分发图像及模型，不进入现场证据。

## 跨机构事件与影像核对

先将 [HPWREN 影像库](https://www.hpwren.ucsd.edu/FIgLib/) 与[外部火情索引固定版本](https://github.com/rharnish/plume-triangulation/tree/c62feed1d9d274ebcac996735f40e8d250bdf871/data/meta/all)核对。再从 [WFIGS 登记](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)、[CAL FIRE 档案](https://www.fire.ca.gov/incidents)和[州历史周界](https://data.ca.gov/%40cal-fire/california-historical-fire-perimeters)分别复查。外部关联只提供线索，不能代替机构记录。

| 范围 | 数量 | 限制 |
| --- | ---: | --- |
| 外部有候选等级的记录 | 160 | 对应 158 个不同的联邦事件编号，存在重复分配 |
| 本地影像目录精确匹配 | 122 | 去除与本地已知训练和选样同日的目录后余 99 |
| 外部索引有州通报对应关系 | 48 | 49 组、429 张原图，逐张核验摘要和时间目录 |
| 联邦登记与州周界有共同编号 | 29 | 证明两份登记有关联，照片仍需另行核对 |
| 同时满足名称、位置、日期及视角核对 | 12 | 保留数字后缀，排除同名冲突和复合火场等情况 |
| 同一视野未发现竞争候选 | 8 | 还需核对拍摄时钟和训练来源 |
| 优先回放 | 3 | Border58、Kitchen、Tenaja，均无独立首烟真值 |

有 27 条与旧周界工作重合。未重复计算。**新增可作独立首分钟盲测的事件为 0。** 官方发现时刻不能代替画面首次可辨烟雾时刻。部门记录同号，也不能证明镜头中的烟一定来自该火场。

有两组值得保留为名称待核。圣迭戈县的 [Coches Fire 通报](https://www.alertsandiego.org/en-us/incident-page.1453.html)与州里的 [Coches 2 Fire](https://www.fire.ca.gov/incidents/2025/9/8/coches-2-fire/)日期、社区和路口相符。[北向机位](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20250908_CochesFire_sm-n-mobo-c/index.html)的三张画面时钟与档案相对秒数为 −60、0、59。另一组 [Rancho Fire 通报](https://www.fire.ca.gov/incidents/2025/10/9/rancho-fire/updates/080b69e0-8e2c-4897-b75c-789ad82c790f)和 [Rancho 3 Fire](https://www.fire.ca.gov/incidents/2025/10/9/rancho-3-fire/)的日期和道路相符。[南向机位](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20251009_RanchoFire_bm-s-mobo-c/index.html)的三张相对秒数为 −59、0、61。主管部门未将具体画面编号直接绑定事件，保留原始差异。

### 拍摄时间

本机 Vision 读取 429 张原图顶部的画面时钟。344 张读数与档案秒值相等，77 张读数不足，8 张不同需复核。32 组在零点前后 90 秒内有零点、前一张与后一张，范围内读数全部与档案一致且没有既有时钟争议。保留此前 5 组人工核对冲突。Sorrento 一张按文件名为第 60 秒，画面时钟相对档案零点为第 61.233 秒，自动读数和原人工记录一致。该样本不用于证明达标。284 张有两项相同的 EXIF 日期字段但缺少时区。脚本仅检查假设为 UTC 的差值，不拿它改写档案或填补读数。

## 离线复算

按[上一轮环境说明](FIRE_AUS_THAILAND.md)准备本地模型、固定目录和已有对照资料。另需[跟踪核对集](FIRE_TRACK_SCORE.md)、[干扰片段基线](FIRE_EXTRA.md)、[州记录快照](FIRE_STATE_REVIEW.md)、原始 JPEG 和项目内已封存的训练划分。历史输入和本轮预测的摘要都在脚本中固定。未提供私有档案时不生成验收结论。

```sh
python -m scripts.fire_vn_source "$ROOT" --verify
python -m scripts.fire_position_views "$ROOT" archive
python -m scripts.fire_position_views "$ROOT" vn --source e29cdbbb4da6d4cb121c22bc855d242dc82d74c493fbd83f3c7a335aa8c2f156
python -m scripts.fire_position_background "$ROOT"
# 用上一组命令的输出填入三个输入摘要
"$MODEL_PY" -m scripts.fire_position_views "$ROOT" archive --predict "$ARCHIVE_INPUT"
"$MODEL_PY" -m scripts.fire_position_views "$ROOT" vn --predict "$VN_INPUT"
"$MODEL_PY" -m scripts.fire_position_background "$ROOT" "$STRESS_INPUT"
python -m scripts.fire_position_comparison "$ROOT" --archive "$ARCHIVE" --vn "$VN" --stress "$STRESS"
python -m scripts.fire_position_audit "$ROOT" "$PROPOSALS"
python -m scripts.fire_cross_registry "$ROOT"
python -m scripts.fire_cross_clock "$ROOT"
```

越南资料首次获取用 `--fetch`。登记索引和机构资料只有 `--download` 才会联网，历史机构的在线数据可能发生变化，校验失败应保留原快照。登记核对页由 `--seal` 生成。画面时钟在 macOS 用 `--scan` 读取，其他环境可通过 `--headers` 复核已经封存的读数。首次重算使用单独目录，模型计时与 OCR 系统版本会影响摘要。

| 本次固定结果 | SHA-256 |
| --- | --- |
| 位置方案 | `7e747a5ec0fff3835fe2ff7f241c72a6f2d9431b19554fcaa7441bbde321665b` |
| 开卷前位置清单 | `ab91d359eaf1c79db90bc5ad8457d0fbdf076d085713921729586fb943963e78` |
| 定位复测 | `92e1e6e9e2b0c9b9d7755a046b96907a01aac9a4e607bd4b5c4db3a6cc242d5d` |
| 机构核对 | `9c771e16029c25833c9164612ca394c1fc1cb25abb06950a2fd2e44ac2db07f9` |
| 画面时钟 | `3bd76e0bbc0371b133c0cd0e004b5d0d72cc6a33805e2f0a30eb9cce3b5db1e9` |
