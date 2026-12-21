# 按火场核对首次烟雾提示

## 业务判断

继续分别接收不同机位的报警。时间相近的两张画面可以一起核对，不能仅据接近的拍摄时刻自动并单。首次提示落在人工见烟之前时，仍需核实它指向哪处烟。保留原报警、主警阈值及当前负责人确认同火的流程。

## 关联和证据

1. 只使用[历史时钟复算](FIRE_CITE.md)已开放的 CITE-R 训练与验证资料，共 109 段。核对序列名、相机、首末秒、曝光数和帧名相对秒。108 段能在[公开多相机研究目录](https://github.com/rharnish/plume-triangulation/tree/c62feed1d9d274ebcac996735f40e8d250bdf871/data/meta/all)关联到相同时间范围。45 段进入外部研究标为 confirmed 或 probable 的候选，固定到 29 个不同的 IRWIN 编号，11 组含多个视角。没有将外部评级转换成现场确认。
2. 循公开日期重新查[联邦 WFIGS](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)和 [CAL FIRE](https://www.fire.ca.gov/incidents/) 档案。29 条均有有效的野火编号和不同的调度号，10 条与已保存的州火场周界表有相同 IRWIN。保留同名冲突、位置不符、所属复合火场和日期差异。州网页标识不充当 IRWIN。
3. 利用 [HPWREN 机位资料](https://www.hpwren.ucsd.edu/cameras/sites.js)及[此前核对方法](FIRE_INCIDENTS.md)，把方向、0.1 至 80 公里距离和前后两小时视野内其他登记列为筛查条件。缺历史方位、遮挡、地形和实际可见性时不能确认归属。[Ranch 2 Fire](https://www.fire.ca.gov/incidents/2020/8/13/ranch-2-fire/) 的登记交叉核对没有发现冲突，但两个机位同方向还有其他登记。其中一个距离约 81 公里。没有一个候选能排除全部已查冲突。新增独立验收火情 0 起。
4. 先单独保存关联，再从原始冻结模型输出中读取各路第一次提示。所有曝光重新校验图像摘要、模型版本和时钟。用于近时比较的排序只用拍摄时间和稳定片段键，按相邻两路间隔不超过 900 秒统计，最后才查火场身份。同秒先后和接警次序未知。未使用火场编号、人工见烟时钟或模型输出反选试验机位。

## 首报复核

| 方案 | 109 段有提示 | 29 组中首次提示早于本机位判读 | 事件首分钟通过 | 时间相邻且候选同号 | 同号中至少一端提前 |
|---|---:|---:|---:|---:|---:|
| YOLO11n 主警 | 85 | 7 | 4 | 8 | 3 |
| YOLOv8s | 101 | 7 | 4 | 12 | 6 |
| 主警与时序补查 | 94 | 10 | 4 | 13 | 8 |
| SmokeyNet | 106 | 20 | 0 | 10 | 9 |

首分钟从候选组内各机位最后未见烟时刻的最小值开始。首次提示必须在 60 秒以内，且该机位已到人工首次见烟时刻，同时提示的机位均须满足。还要求各路到首次见烟前后的起始历史可用，没有跨组开头或缺测。29 组中仅 16 组的最早可见区间宽度不超过 60 秒。前三个方案各有 28 组通过起始历史检查，SmokeyNet 缺必要的前序配对，完整组为 0。以上为保守的时间一致性检查，没有确认每一张提示的空间命中，不能视作事件召回率。

主警的 13 对相邻提示中有 8 对候选同号，涉及 7 个候选编号。另 5 对缺少完整的身份关联。没有明确不同号的对照，不能估计误合并率。实际工作台还要核对同一管理对象、接警次序、授权、独立来源、补拍关系和经办人的确认。本分析未执行现场并单。

## 复算

在项目目录，ROOT 为已有模型攻关的私有档案根目录，OUT 为本批私有输出位置。需要原始 CITE-R 资料、既有州记录、机位目录、跨机构快照和模型推理依赖，保持与原有工程一致。新建目录首次抓取公开登记时加 `--fetch`，原机构数据更新后须单独建版，不能覆盖固定摘要。

~~~sh
umask 077
export PYTHONPATH=src:.
python -B -m scripts.fire_cite_incidents "$ROOT" "$ROOT/首烟与连续值守实测-0130/人工核验" "$OUT"
GA_TAS_POLAR_ROOT="$ROOT" python -B -m unittest tests.test_fire_cite_incidents
~~~

原图、带坐标档案及生成的核对页只留在本地。Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/). Copyright © The Regents of the University of California. 遵守 [HPWREN 数据许可](https://www.hpwren.ucsd.edu/cc.html) 和上游资料条件。核对页与[塔州卫星档案](FIRE_TAS.md)共用离线入口，两地资料没有成对关联。
