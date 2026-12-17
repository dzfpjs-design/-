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
