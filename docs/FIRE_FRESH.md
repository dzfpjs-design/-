# 固定机位首烟复测的新日期序列

仅供离线非商业研究。此次从 [PyroNear Wildfires 2025 视频卷](https://huggingface.co/datasets/pyronear/wildfires2025/tree/1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79/videos) 定位有公开框的 HPWREN 序列，回到 [FIgLib](https://www.hpwren.ucsd.edu/FIgLib/) 核实时间并取得原始 JPEG。公开框沿用来源标注，不保证每个框都经过独立人工复审。图像署名为 Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/)。[HPWREN 归档图像许可](https://www.hpwren.ucsd.edu/cc.html) 和 [PyroNear 数据卡](https://huggingface.co/datasets/pyronear/wildfires2025) 各自适用，许可应在使用时重新核实。

## 范围和可解释性

共 11 个此前未用于本项目训练、调参或评分的档案日期，27 个日期与视角组合，涉及 14 个站点、21 个不同视角。701 张原始画面中 449 张 3072×2048，252 张 2048×1536。按每个视角的档案时间保留 −970 至 +610 秒内可获得的原片，含 27 处超过 90 秒的间隔，不插帧。日期与视角均不可当作独立火情数。

- 排除最早已看过的日期、样本库既有原片日期、首批盲测、开发、留出、专用模型各拆分和额外背景使用的日期。剔除已知错标组、黑白组、夜间组及演习、房屋等目标。另有三个日期已在早期初筛中出现，即使未参与推理也从本次清单剔除。
- 全部入选原图与既有 5090 张 JPEG 对比 SHA-256，无相同文件。本次 27 组中 22 组的相同机位及朝向曾在项目出现，10 组的相同视角、17 组的相同站点参与过历史模型训练。外部预训练权重可能使用 PyroNear 或 FIgLib，不能据此宣称外部模型的独立盲测。未核实不同日期是否涉及同一场延续火情。
- 视频卷的文件时钟按 Europe/Paris 解释。该处理经原始序列全量时间戳集合逐一匹配验证，不能推广到其他卷。将两来源同一秒的图像缩到 320×240，验证宽高比和 RGB 平均绝对差。预设上限 4 个灰度级，实测最大约 1.17。预测一律使用 HPWREN 原始 JPEG。
- 零点来自 FIgLib 对烟羽可见时刻的记录。检查每组所有文件的时间戳减相对秒得到相同值。一组最靠近零点的是 −1 秒，原值保留并从背景中排除。不得把首个有框时间当作零点，缺框不能判无烟。

## 数据隔离

预测器只读取根目录 inputs.json 列出的 JPEG。每行包含 group、site、stamp（UTC 秒）、digest（SHA-256）、size（宽高）、file（相对路径）。按组和时刻排序，路径不带相对秒。目录中的其他原片、视频卷缩小图和标签均不进入推理。封存预测后才能按 digest 连接 truth/labels.json，顺序与输入一致。

真值字段 event 为档案日期，t 为距档案零点秒数，boxes 为归一化 xyxy 列表，单个有效框另存 box。box_status 为 annotated 时纳入单框评价，pre_onset 为起烟前对照。multiple 保留所有框并单列，omitted 与 missing_annotation 不计作阴性。首分钟按每个视角自身的 0 至 60 秒计算，真实间隔以 stamp 为准。单张画面的检出不能证明 60 秒内已送达现场告警。

|文件|SHA-256|
|---|---|
|inputs.json|b7d05f674809fe5093ebd7f7c7be0a432b1ba42e08f9205255838b1aec3f36c1|
|truth/labels.json|f1368af75dd7e948be3ea207768fb425836c05711041079c1e3c53aabe99079c|

## 复算

沿用项目的私有研究根目录 RESEARCH，需含早期样本清单、图片、排除名单和已固定的视频 ZIP 中央目录。另设 OUT 存放新增数据。需安装 Pillow、NumPy 和 requests。检查旧日期库存后才请求公开资源。分段读取视频卷并校验长度和 CRC，下载 HPWREN 时限速，每次预留字节预算，支持断点恢复。首次获取归档和原片约 914 MB。不得将图片和标签提交仓库。

```sh
python -m unittest tests.test_fire_fresh
python -m scripts.fire_fresh_source "$RESEARCH" "$OUT"
python -m scripts.fire_fresh_images "$RESEARCH" "$OUT"
python -m scripts.fire_fresh_original "$OUT"
python -m scripts.fire_fresh "$RESEARCH" "$OUT"
```

最后一步可离线复核。发现原始画面、几何、时钟或结果摘要变化时须查明原因。truth/provenance.json 记录每个组与既有机位的重合情况，truth/lock.json 固定输入和标签摘要。

## 核对官方事件编号

2026 年 12 月 18 日重新核对这 27 组画面。**新增独立盲测事件 0 起。** 全部画面已经用于回顾评测。缺失烟羽框不代表当时无烟。

使用原图相对秒恢复 [FIgLib 档案零点](https://www.hpwren.ucsd.edu/FIgLib/)，按 UTC 将每组所在日期前后各拓宽一天。合并日期后共 9 段。取回 [WFIGS 火灾登记](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0) 中 915 条加州野火记录。依照[原有规则](FIRE_INCIDENTS.md)检查前后 6 小时的名称、前后 2 小时的方向和距离。机位来自 [HPWREN 相机目录](https://www.hpwren.ucsd.edu/cameras/)，不能确定拍摄日的实际朝向和遮挡。

27 组中有 14 组存在方向与时间相符的登记，9 组缺少可核对的视野，4 组没有对应线索。18 条候选关系仅涉及 9 个不同的官方编号。与先前 164 组比对时，同时检查已关联和未决的候选。跨机位共用的编号、同一个登记号对应多个 IRWIN 编号、同向多起以及名称不一致都保留待核。只有一组通过这些初筛条件，但其首分钟缺标注。没有将候选数量换算成已确认的起火数量。

| 历史日期 | 首分钟有框 | 核对结论 |
|---|---|---|
| 2018-07-18 | 有 | 方向接近 CRUCES，档案没有火情专名 |
| 2019-09-24 | 有 | 同一方向有两条候选，发现时间分别晚 40 秒与 91 秒 |
| 2019-10-01 | 有 | 未找到时间和方向都相符的加州登记 |
| 2020-06-15 | 有 | Rainbow 与 RAINBOW 5 名称有差异，保留编号 |
| 2021-01-10 | 无 | 一条名称、时间及方向相符的 BORDER 记录。缺少原片与事件的独立关联证据 |
| 2021-01-13 | 有 | BORDER 3 与档案名有差异，还涉及跨境归属问题 |

复算程序校验清单、701 张原图、标签、地图目录和既有核对结果的摘要。默认读取已保存的查询批次，在每次复算时比较查询摘要和结果。指定新的空输出目录并附加 `--download` 可重取公开历史登记。该请求仅含地区、时间范围、类别和公开登记字段。不得将新获取的批次覆盖到已封存的批次。

```sh
python -m unittest tests.test_fire_history_links
python -m scripts.fire_history_links "$SERIES" "$SITES_JS" "$PREVIOUS_CROSSCHECK" "$OUT"
```

SERIES 指本页新增序列的 hpwren 子目录。SITES_JS 指固定的相机目录快照。PREVIOUS_CROSSCHECK 指前一批 164 组的 crosscheck.json。OUT 下 raw 存放历史登记批次，review.json 记录候选、未决原因及跨镜头对应关系。本批 review.json 的 SHA-256 为 `2887b8e74ae1ac7052ff481f229a708d61aeefb6400fa572b1e69785e7a94eff`。
