# 烟羽档案与官方火灾记录交叉核对

2026 年 12 月 17 日。首批 107 组历史画面与美国官方火灾记录交叉核对后，34 组与不同编号的名称、时间和方向一致，其中 22 组所在的方向与时间范围内仅一条位置相符的记录。两组均为待核线索。**尚未达到 100 起已确认独立火情的目标。**

## 事故关联

[HPWREN FIgLib 原档案](https://www.hpwren.ucsd.edu/FIgLib/)缺少可直接关联的官方火灾编号。使用原有分组、原图摘要与作者勘误，覆盖首批、开发和追加留出资料。通过[NIFC 的 WFIGS 事故位置服务](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)读取档案零点的 UTC 日期及前后一天、加州、野火类别的记录，获得 17,420 条不同 IRWIN 编号的历史数据。按[HPWREN 公共地图](https://www.hpwren.ucsd.edu/cameras/help.html)的完整镜头名，从[公开位置索引](https://www.hpwren.ucsd.edu/cameras/sites.js)读取当前站点坐标、朝向与水平视角。164 组中 138 组有完整同名镜头。全程不连接摄像机或调用实时流。

| 核对结果 | 首批 107 组 | 开发 18 组 | 留出 39 组 |
|---|---:|---:|---:|
| 名称、时间、方向及编号条件均满足 | 34 | 0 | 0 |
| 六小时内有多个同名候选 | 7 | 0 | 0 |
| 同名但另有条件不满足 | 14 | 0 | 0 |
| 仅有方向与时间线索 | 32 | 6 | 18 |
| 缺少同名镜头的朝向 | 9 | 5 | 5 |
| 无符合条件的记录 | 11 | 7 | 16 |

1. 只取有效野火记录。比较档案名和官方名时忽略大小写、标点、空格及末尾 Fire。纯数字、空名、无特征名称不匹配，保留名称中的编号。六小时内有多个同名结果时保留全部待核。
2. 官方发现时间与档案零点的绝对差不超过两小时。按站点到火点的大圆初始方位角核对是否落在公示视角内，距离限制为 0.1 至 80 公里。优先取初报位置，缺失时用地图点。两处位置相差超过 5 公里时留待核查。上述范围是本次历史候选筛选条件，不能替代通视分析、火场边界或实际可见时间。
3. 剔除火场复合编号、缺失或重复的业务编号，并检查多个档案是否同时匹配一个 IRWIN 编号。当前的地理索引无法证明拍摄当日的转向和标定，烟羽也可能随风偏移。没有独立来源确认的候选不进入验收集合。
4. 匹配阶段不读取模型分数。用既有逐帧预测进行事后分层统计，保持[原有盲测](FIRE_BENCH.md)的模型、阈值和时间戳，不用模型响应反推事故身份。

## 候选样本中的响应

数字按档案组计。首分钟与十分钟两列均含端点，同一组可同时进入两列。仅按画面出现模型响应计数，未核定响应位置是否对准烟羽。资料时间稀疏，未计入传输和通知延迟。

| 方案 | 零点前响应 /34 | 首分钟 /34 | 十分钟 /34 | 方向内仅一条记录时首分钟 /22 | 同条件十分钟 /22 |
|---|---:|---:|---:|---:|---:|
| YOLO11n | 0 | 1 | 11 | 1 | 9 |
| YOLOv8s | 1 | 2 | 15 | 2 | 10 |
| YOLO11s | 0 | 0 | 11 | 0 | 7 |
| 原双模型含补查 | 0 | 2 | 12 | 2 | 10 |
| 时序模型 | 1 | 4 | 13 | 3 | 9 |

时序模型的 4 组首分钟响应中，1 组在档案零点前已有响应。双模型的 22 组十分钟未响应均在复核页提供原图。34 组集中于 2019 年、2020 年和 2024 至 2026 年，不能外推到其他站点或本地林场。后续需要官方编号与影像直接对应的记录、当日视角标定、烟羽起点及持续负样本。已用于这次分析的样本不得充当下一批全新盲测。

## 恢复与复测

沿用首批样本私有目录 `CORPUS` 和原检测结果目录 `TRIAL`。将 `WF` 设为私有研究目录，`GEO` 设为保存公开地图必要字段的新文件。视觉环境与[历史补查研究](FIRE_HISTORY.md)相同。

```sh
export PYTHONPATH=src:.
"$VISION_PY" -m scripts.fire_incident_source "$CORPUS" "$WF" --download
"$VISION_PY" -m scripts.fire_incident_map "$WF" "$GEO" --download
"$VISION_PY" -m scripts.fire_incident_links "$WF" "$GEO"
"$VISION_PY" -m scripts.fire_incident_score "$CORPUS" "$TRIAL" "$WF" "$GEO"
"$VISION_PY" -m unittest tests.test_fire_incidents
"$TRAIN_PY" -m scripts.fire_history_review "$EXP" "$CORPUS" "$FR" --incidents "$WF"
```

下载中断后复用已校验的批次。服务截断时拆分时间段，缺少批次时离线复测会明确失败。两条下载命令去掉下载选项后只读取本地文件。公共服务会修订历史记录，要精确复测需使用已保留的快照。生成的复核页“事故档案”只接受与此次归档一致的摘要。

| 归档 | SHA-256 |
|---|---|
| 影像组 | `be40d9a902926dafbfda865b50ca21e63aa89170513a0baf9140d35dea4211ff` |
| WFIGS | `cd6bb481f26b552fc45f42d4ab0e2531f538f2f7767dea1466ea041e4dd5b4e3` |
| 逐帧复核索引 | `39c89d60fec1aec5508f111573b81e459ba131217504c8aa75425fc09ac514b7` |

官网坐标、关联结果、研究权重、逐帧输出和原图保存在私有目录。研究结果不会触发现场告警、控制设备或发布模型。

## 可复核的卫星火场影像

采用 [TS-SatFire 论文](https://pmc.ncbi.nlm.nih.gov/articles/PMC12630597/)、作者发布的 [火场清单](https://github.com/zhaoyutim/TS-SatFire/tree/da7573219967edfe17e317310b66fd8a913f4a2e/roi)、[通道定义代码](https://github.com/zhaoyutim/TS-SatFire/blob/da7573219967edfe17e317310b66fd8a913f4a2e/satimg_dataset_processor/satimg_dataset_processor.py#L52-L85) 和 [Kaggle 上 timus 发布的 TS-SatFire v12](https://www.kaggle.com/datasets/z789456sx/ts-satfire/versions/12)。数据页标示 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。本次抽取原始栅格、拆分通道、核验坐标并新增分组。仓库只保存脚本和合成测试。

### 如何复测

仅用于离线研究。在仓库根目录使用 Python 3.12，安装 requests、numpy、tifffile 2025.5.10、imagecodecs 2025.3.30，指定私有存储位置，保留约 4 GB 空间。以下命令按首次采集、离线复验、单测排列。

```sh
umask 077
python -m scripts.fire_incident_catalog "$PRIVATE_DIR" --pixels --workers 4
python -m scripts.fire_incident_catalog "$PRIVATE_DIR" --pixels --cached
python -m unittest tests.test_fire_incident_catalog
```

单个目录只运行一个采集进程。按 HTTP Range 读 ZIP64 目录和指定成员，拒绝整包响应。中断后重用同一目录，已落盘的分片无需重新取回。像素续取预留 41 MB 计入索引和前缀开销，按请求字节保守记账并限制在 1.5 GB。缓存不一致时停止，须核对来源并隔离损坏的对应文件。不要清除记账或以缺图当作成功。省略 `--pixels` 只核对目录、地理范围和 3 对完整图，不能据此声明全量图像已解码。

### 数据范围与隔离

- 只接纳作者 CSV 的同一 ID、原始日期窗内的同名文件夹及影像。以首个昼间产品和晚于它的末个夜间产品抽样，核验 GeoTIFF 的 EPSG:4326 及研究区参考点。文件名仅精确到日期，两个时相跨日，不能推定为同日、首次起火、精确过境时间或连续观测。
- CSV 共 162 个 ID，24332700 没有合格的昼夜对。其余 137 个 GlobFire、24 个 2021 年 MODIS 过火区 ID 对应 6,724 个窗内成员。两个夜间五通道异常样本 21804884、23410594 单列。其余 **159 对 318 幅**均校验完整 ZIP CRC、SHA-256，解码及离线复读。3 对存在全幅无有效热像的情况，保留缺失记录。156 对均在两个时相至少存在一处有限正值的双热通道像素，这不保证中心火点可见。
- `ts-inputs.json` 的 frames 含相对文件路径、SHA-256、日期、范围及形状。用 `numpy.load(path, allow_pickle=False)` 读取 HWC float32 原图。白昼仅 I1–I5、M11，夜间仅 I4、I5。只把影像交给预测器，ID、参考点与日期用于审计。按 overlap_group 整组划分训练和评估，日期窗与地理范围重叠的样本传递归并。
- `ts-labels.json` 按 key 对照原始成员和标签摘要。白昼标签数组仅含原第七通道活动火点 AF 与第八通道过火区 BA。保留原值，AF 有限且大于零才算源标记，禁止把全部非标记背景、云、缺测或夜间数据算成无火真值。活动火点产品与 VIIRS 观测相关，不能独立验证同源产品。另需明确的无火干扰资料、独立现场真值和葵花卫星实测。
- `ts-pixel-summary.json` 记录 112 幅有 AF 及有效热观测，涉及 89 个日期和 18,265 个标记像素。同日重叠图幅合并得 100 组，这只用于检查重复取景。111 对同时有上述标记与两幅热数据，按完整时间窗与空间范围重叠归入 56 组，全部 159 对归入 82 组。ID 表示研究区，不能将画面内所有热源都归于该火场。未建立与 FIgLib 或官方处警事件的直接关联，不据此宣称完成 100 起独立现场火情验收。
