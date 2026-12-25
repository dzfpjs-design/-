# 火场编号、报警画面与卫星过境记录

2026 年 12 月 18 日，离线核对。**保留摄像头及现场线索独立接警。** 不能要求摄像头等到卫星确认才能报烟，也不能因为两台相机都指向同一个候选火点就合并警情。

## 对值守的实际影响

下表的 113 起只排除了复合火场成员。与影像定标资料联用时，还需另剔除 3 起元数据冲突，最终保留 [110 起独立野火](FIRE_HMS.md)。该批档案用于历史对照，未提供摄像头首烟时间真值。

对[原 116 个历史火场](FIRE_PERIMETERS.md)按 IRWIN 编号查询 [NIFC WFIGS](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)。116 条的州、UTC 发现日、野火类别和唯一编号都能核对。3 条有复合火场归属，成员单独列出。保留的 113 个不同编号可复测过火区域、热观测和时间关联，**不能充当 113 起摄像头首烟盲测**。

| 发现后的观测 | 全部 116 条 | 排除复合火场成员的 113 条 |
|---|---:|---:|
| 在核对时段内有合格热观测 | 95 | 92 |
| 有 MODIS | 76 | 73 |
| 有 Suomi NPP VIIRS | 88 | 85 |
| 两类均有 | 69 | 66 |
| 有热观测且有登记的围控、控制或扑灭时刻 | 70 | 68 |
| 有热观测但无上述结束节点 | 25 | 24 |
| 发现后 24 小时内 | 85 | 82 |
| 发现后 15 分钟内 | 4 | 3 |
| 15 分钟内且覆盖初报位置 | 1 | 1 |
| 若改用登记图点，15 分钟内且覆盖该点 | 3 | 2 |

- 113 条中 89 条有初报坐标。34 个初报点在最终周界内，24 个距离周界超过 2 公里。另有 24 条缺少初报坐标。对全部 116 条，92 条有初报坐标，35 个点在周界内。个别记录的初报纬度与登记图点相差逾 30 度。可能涉及坐标录入、过火范围制图、火势演变等差异，不能用最终周界自动纠偏。
- 示例火场 0748 RV COTTONWOOD 发现当分钟有 7 个合格热像元，最近像元中心距初报点约 1,655 米，按半对角线估算半径约 329 米。即使都在最终周界内，也不能据此确认初报点。
- 另查发现前 15 分钟，113 条中有 5 条共 18 个热像元，2 条覆盖初报点。这 5 条在发现后也有热观测。回看窗口在首轮统计后增设，单独记录，未改变发现后指标。档案缺实际推送与接收时间，不能计算提前预警时长。
- 工作台的 `project`、`relate`、`combine` 直接参与离线复测。每个过境像元只按单次观测输入，不因多颗卫星、多点或多次过境被记成连续三次观测。分别按初报点、登记图点、缺位置运行。缺位置分支没有生成位置支持。只调用研判函数，不生成现场任务、不写工作区、不下发设备指令。

## 样本与方法

逐个核对[美国林务局 MTBS](https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MTBS_01/MapServer/63)火场编号、制图编号、IRWIN 编号与周界摘要。按[原有筛选条件](FIRE_PERIMETERS.md)复用同一批资料。保留火前与火后时相，检查两者夹住发现时间。使用 [NASA FIRMS 年度档案](https://firms.modaps.eosdis.nasa.gov/download/)美国 2023、2024、2025 三个完整年度。仅取推定植被火，按 [MODIS 指南](https://www.earthdata.nasa.gov/s3fs-public/imported/MODIS_C6_Fire_User_Guide_A.pdf)取置信度不低于 30，按 [VIIRS 指南](https://earthdata.nasa.gov/s3fs-public/2024-07/VIIRS_C2_AF-375m_User_Guide_1.0.pdf)取标称或高置信度。低置信度与其他类别分开留数。固定热源出现时不屏蔽同一周界内的其他观测。

1. 只接受中心点严格落在唯一周界内部的记录。周界外不作无火样本。重复时空记录、跨多个周界、缺失来源、记录截断、编号冲突或摘要变化均中止。
2. 从发现开始，截止取围控、控制、扑灭、火后影像采集和发现后七日中最早一项。无结束节点时，截止是研究观察上限。卫星观测精度为分钟，整个分钟必须处于窗口内。跨越发现、截止或 15 分钟界线的记录不计入相应短窗。
3. 模拟空间判读采用 `500 × hypot(scan, track)` 米。该外接半径没有考虑像元实际朝向，不是定位精度保证。三个位置分支均将官方发现时间当作接警时间的代理。结果受过境时刻、云、时间记录质量和点位差异影响。不能换算葵花可观测火点检出率，更不能据此计算摄像头漏报率。
4. 火前火后图为 Sentinel-2 L2A 近红外、短波红外双波段合成，仅提供背景，热观测按独立过境时刻切换。Contains modified Copernicus Sentinel data (2022–2025)。

## 同名火情如何拆分

[原相机样本](FIRE_INCIDENTS.md)使用 [HPWREN FIgLib](https://www.hpwren.ucsd.edu/FIgLib/) 与[公示机位](https://www.hpwren.ucsd.edu/cameras/sites.js)。本轮仅用已开放的档案元数据和两路已复核的历史报警框。Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/). Copyright © The Regents of the University of California. 遵循[原资料使用边界](FIRE_CORPUS.md)。

[美国林务局 FPA FOD 第七版](https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_FireOccurrenceCurrentEdition_01/MapServer/0)截至 2024 年。取相关天的加州全量 5,258 条记录，按当地发现时间转换。164 组历史档案中 39 组超出年份，21 组缺可用镜头信息，21 组涉及缺时、重复小时或边界不确定，34 组没有符合条件的记录，41 组有一条、8 组有多条。沿用 80 公里和前后两小时的检索窗口。原有具名候选中，9 组与 FPA 同名、与官方位置相差不超过 2 公里、发现时刻相差不超过 5 分钟，5 组在两份资料各自的时间和视角范围内均无第二候选。资料可能共用上游记录，缺少直接的画面与事故编号对应关系，新增确认首烟事件数仍为 0。

[2019 年 94 号公路附近火情](https://www.kpbs.org/news/public-safety/2019/05/29/brush-fire-prompts-closure-sr-94-dulzura)附近十分钟内有三条记录。按公示水平视角和平面针孔近似计算烟框中心的方位。Lyons Peak 南向的首次报警框与 GASOLINE 方向相差 0.83°，与 FREEZER 相差 28.88°。Otay Mountain 北向与 GASOLINE 相差 1.17°，与 SKYDIVE 相差 65.75°。两路初次标注视线锐角为 0.65°，报警时为 1.26°。视线近乎共线，又缺少历史标定与烟羽漂移量，不求交点，不入独立事件计数。保留各机位从首个标注到首报的 60 秒和 240 秒，继续撤销 150 秒跨镜头结论。

## 复测

需要 Python 3.12、应用依赖、NumPy 2.5.4、Shapely 2.2.0、pyproj 3.7.2 和 Pillow。本机 R 为已归档的研究目录，D 是专用私有输出目录。准备[相机记录](FIRE_INCIDENTS.md)、[双机位实测](FIRE_RING.md)及[周界影像](FIRE_PERIMETERS.md)。先校验数据源，再离线运行。重启后重用已校验的整文件。新版本的机构记录必须另存并重新核对差异。

```sh
export PYTHONPATH=src:.
python -m scripts.fire_occurrence_source "$D/source" "$R/事故核对" "$R/火场边界"
python -m scripts.fire_occurrence "$R" "$D"
python -m scripts.fire_occurrence_review "$R" "$D" 09c812b8977690f31bb63bbef1bd6e70e6b5b21897bece113450757de3563959
python -m unittest tests.test_fire_occurrence
```

归档索引 SHA-256 为 `8ab314749a1ebf5a9a1263251fbc4e854473a527c8d44f9545166835af4fc467`。离线核对页不连接生产服务。切换事件后刷新保留当前火场和筛选条件。原片、坐标清单、逐案输出、离线核对页及截图不随代码发布。
