# 烟羽定位与首分钟复测

2026-12-18。分区复查保留在离线研究环境。现场告警、派单、设备控制、反馈学习和工作台版本均未变更。

## 为什么暂不发布

在带时间记录的历史图中，加入分区复查后，首分钟正确定位从 0 组增至 1 组，参与比较的有 28 组。另有 681 张经发布者确认的无烟干扰图，提示从 119 张增至 148 张。两组资料独立选取，不能将两者相除推算实际告警的准确率。

从另外两个来源的画面上，分区复查新增 6 张与标注位置吻合的图。逐图检查有两个重要发现。

- Pyro25 的 4 张集中在 HPWREN 同一机位 2021 年 1 月 15 日的夜景，框住的是发亮区域，无法确认是可见烟羽。保留原始得分，单列为夜间亮点。其余 18 张中，主模型和分区复查各定位到 4 张。
- NEMO 的 2 张都来自 Angels Roost 同一视频。另一帧已被主模型定位。两种方案各覆盖 8 个片名组。取消同一模型用全图支持自身局部判断后，只多命中 1 张。

两套画面都未证明新增识别了独立烟情。下一次候选发布应优先考察新增正确定位的火场、首条有效提示到达时间和同时增加的值班负担。

## 六种固定方案

同一张原图及其网关转码图分别测量。转码最长 1280 × 720，等比缩小，JPEG 质量 72。每种方案只取分数最高的一个框。分数至少 0.50，且与任一档案框的交并比至少 0.50 才算位置吻合。一个结果最多匹配一个框。相交不足的提示单记位置偏差。未标注、空标注、明确无烟分开记录。

| 转码后 | Pyro25 位置吻合 / 22 张 | NEMO 位置吻合 / 87 张 | NEMO 位置偏差 | 无烟提示 / 681 张 | 起点前提示 / 1,332 张 | 首分钟正确定位 / 28 组 | 早于 60 秒且起点前无提示 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 主模型 YOLO11n | 4 | 25 | 10 | 119 | 1 | 0 | 0 |
| 辅助 YOLOv8s 单独使用 | 5 | 31 | 34 | 87 | 15 | 1 | 0 |
| PyroNear Sensitive | 7 | 16 | 11 | 180 | 7 | 1 | 0 |
| Rapid Raccoon 全图 | 5 | 10 | 6 | 31 | 11 | 1 | 0 |
| Rapid Raccoon 三个分区 | 8 | 13 | 8 | 65 | 7 | 1 | 1 |
| 主模型加分区复查 | 8 | 27 | 13 | 148 | 8 | 1 | 1 |

Pyro25 的 22 张包含上述 4 张夜景。18 个长边不超过 48 原图像素的目标中，主模型定位 2 个，加复查后 6 个。NEMO 初筛 89 张中的低密度标注有 66 个，两者均匹配 12 个。新增命中均非低密度目标。按原图标注范围计算，不能仅由密度判断初燃。

复查始终保留达标的主提示。主模型未达标时，取左、中、右三个正方形窗口中最高分的结果。丢弃落在内部裁切线边缘的框。至少一个辅助模型、Sensitive 或全图 Raccoon 分数达到 0.20 且与局部框交并比至少 0.30 才补提示。全图和分区 Raccoon 共享权重。事后去掉全图 Raccoon 的支持，表内最后一行相应变为 8、26、13、147、7、1、1。此对照仅用于解释结果。

无烟资料来自 [Pyro-SDIS v2](https://huggingface.co/datasets/pyronear/pyro-sdis/blob/ebfc02d0cba7f7dfe0623d13bcf0f0aa8a38e3ee/README.md) 的历史误报，覆盖 513 个机位日期组合。主提示覆盖其中 104 组，加复查后覆盖 127 组。选择偏向容易误报的画面，无连续值守台日。详见[干扰来源](FIRE_CONTRAST.md)。

有时间记录的资料沿用[历史原片复测](FIRE_WIRE.md)的档案，保留截至第 60 秒的 1,425 张原片。1,332 张属起点前对照，49 张有位置标注，43 张缺标，另有 1 张起点前被原档排除。任何起点前提示均取消该组的严格命中资格。复查在同一机位组档案第 0 和 60 秒各命中一张。起点、可辨烟雾出现和送达工作台是三种不同时间。本轮没有实际送达时延。

在本机并行复测全量转码图时，主模型单次推理第 95 百分位约 23 至 24 毫秒，三个分区约 2.2 秒。前两种模型采用 Core ML，后面三种推理采用 CPU。不同执行环境和并行负载下不可直接推算现场吞吐。分区复查组合由既有输出计算，没有测完整调度耗时。

## 样本和排除依据

先封存预测再对齐标注。没有利用这些标注训练或选择阈值。公开权重预训练重合情况未知，原始数据集的训练、验证分区也可能来自相同火场。结果为回顾性复测。

- [Wildfires2025](https://github.com/joseg20/wildfires2025) 的 [Pyro25 固定版本](https://huggingface.co/datasets/pyronear/wildfires2025/tree/1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79/Pyro25) 测试区共 536 张。发布清单校验 489 份同名标注，其中 462 张有框，共 487 框，27 张空标注，另有 47 张缺少同名标注。414 张与开发分区来源和日期相同。89 张 AWF 与本地旧档案逐字节相同。排除条件会重合。初筛余 28 张，22 张有框、3 张空标注、3 张缺标。
- [NEMO 作者标注](https://github.com/SayBender/Nemo/tree/a2e5576fec00ea0c0532cb4c81040ba388e54097/dataset/density/dg) 与 [Kaggle 第 1 版](https://www.kaggle.com/datasets/werus23/nevada-smoke-detection-data/versions/1)的密度验证标注字节相同。250 张图有 420 框，均核对图像尺寸和标注引用。按发布清单校验长度并保存首次下载的原图摘要。原图没有上游逐件哈希。验证图中 33 张与训练目录片名重合。去除重复、同标题和疑似同地名后初筛 89 张、18 个片名组。再隔离 Bald Mt CA 西南方向两张，训练卷存在同机位同方向片段，日期未知。保守集为 87 张、17 组。Kaggle 许可标为 Unknown，本轮仅作内部评估，未训练、分发或部署其图片。
- 全部原图摘要、解码像素摘要或网关 JPEG 摘要相同的副本均排除。同组任一帧被排除则整组排除。Pyro25 额外查同来源日期及旧清单。NEMO 对片名去帧号、大小写和符号，再查已知地名。随机、合成以及缺少来源标识的训练图无法完整按事件排重。机位日期、片名和图像数均不能折算为独立火情。帧号没有可信秒数映射。
- 全量有框图仅作诊断。Pyro25 的主模型原图命中 115 张，转码丢 8 张、增 7 张，剩 114 张。分区复查由 192 张变为 194 张。NEMO 的主模型由 70 张变为 64 张，丢 8 张、增 2 张。分区复查由 96 张变为 91 张。

## 复算和逐图检查

沿用模型攻关私有资料库、[主模型及网关运行环境](FIRE_WIRE.md)、[Raccoon](FIRE_CANOPY.md) 和 [Sensitive](FIRE_SENSITIVE.md) 的固定权重。另需历史样本原件和脚本列出的 11 份历史清单。新评测使用 Python 3.12.14、NumPy 2.5.3、Pillow 12.3.0、OpenCV 5.0.0、ONNX Runtime 1.31.0，并使用 Torch 2.8.0 的历史计分模块。旧档案的回归测试按其原记录使用 NumPy 2.5.4。推理方案记录 OpenCV 和执行后端，其他运行库按本节单独核对。

```bash
set -euo pipefail
umask 077
export PYTHONPATH="src:."
export GA_SMOKE_PROVIDER=coreml
R="$GA_FIRE_TEMPORAL"
F="$R/早期观测增补"
P="$GA_SMOKE_PYTHON"
mkdir -p "$F/NEMO"
"$P" -m scripts.fire_pyro25_archive "$F" images
"$P" -m scripts.fire_pyro25_archive "$F" labels
"$P" -m scripts.fire_nemo_archive "$F/NEMO" --prepare
"$P" -m scripts.fire_pyro25_predict "$R" "$F" 4
"$P" -m scripts.fire_nemo_predict "$R" "$F/NEMO" 4
"$P" -m scripts.fire_public_controls "$R" 4
"$P" -m scripts.fire_public_minute "$R" 4
archive_file_sha256() { shasum -a 256 "$1" | cut -d' ' -f1; }
"$P" -m scripts.fire_public_score "$F" "$(archive_file_sha256 "$F/predictions.json")" "$(archive_file_sha256 "$F/NEMO/predictions.json")"
"$P" -m scripts.fire_public_replay "$R" "$(archive_file_sha256 "$F/干扰/controls.json")" "$(archive_file_sha256 "$F/首分钟/controls.json")" "$(archive_file_sha256 "$F/paired-score.json")"
"$P" -m scripts.fire_public_review "$F" "$(archive_file_sha256 "$F/paired-score.json")" "$(archive_file_sha256 "$F/replay.json")"
```

重启后沿用有回执的批次，复核输入及结果摘要。若回执不全或文件不匹配，保留原目录，在独立副本中重算受影响的批次。无新下载时可用封存的目录页作为 `--prepare` 的参数。已有结论使用事先封存的摘要核对，不以现场重新计算的摘要替换。新运行的耗时和输出摘要会变化。

本次原图对照摘要为 `538d6e0c41a6883839dd382818847507e87c138d47b2f894fa6a8d0c8b151213`，历史复测摘要为 `9954a2fe96219f77c8b9b4ae862ed2523edbc8c51188788606e6296091c42e35`。在私有目录打开《烟羽识别对照》，可查看 109 张筛查后带标注画面、29 张新增无烟误报和 49 张首分钟画面。界面支持局部放大、原图与转码图对照和隐藏标注。全程只读，不接触现场工作区。
