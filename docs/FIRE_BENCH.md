# 森林防火专业模型独立回放

2026 年 12 月 17 日　|　模型选型与试运行判断

**维持人工核查。** 四种模型和现有时序提示均未证明能达到可见烟雾事件检出率 95%、60 秒发现的目标。全图保留原始细节值得继续验证。局部切片增加待核线索，同时带来额外误触发和处理负担。未更换值守模型，未调整业务告警阈值，未发出设备指令。

经[官方事故记录交叉核对](FIRE_INCIDENTS.md)，勘误后 107 组中有 34 组与不同官方编号的名称、时间及方向一致，关联仍待核。下文保留当时的原始计数，不能作为 108 起独立火灾的证明。

## 怎样理解数据

- [HPWREN FIgLib](https://www.hpwren.ucsd.edu/FIgLib/) 提供历史烟羽录像。首组使用此前未评估的 108 组具名档案、734 张图片。排除了早期开发的 4 个日期和 Henderson 样本。每起选取档案零点前及零点至约 10 分钟的离散观测，零点或首个非负时间作为首张正向观测，按采集时间排序。87 起有零秒原帧，其余 21 起首张正向样本位于 1 至 60 秒。
- **有响应**指该组存在至少一张零点后或零点当时的画面满足模型条件。首分钟只统计相对档案时间在 0 至 60 秒内的样本。历史画面只可用于之后的判断。没有首分钟观测时单列分母，未命中不从全部事件中删除。联合补查行含已有告警和复看建议，不等于告警数量。
- 这些新样本无逐帧烟羽框标签。画面中的误检也可能计入响应。零点前也可能已有弱烟。档案相对时间为代理标签，不能直接报告真实召回、定位精度或告警送达时延。抽取相邻图片的观测不能当作独立台日。
- 同一研究组内按事件划分，禁止跨组重复图像或使用后来帧判断过去。首组、20 起开发组和 42 起新留出组按清单的事件和文件摘要隔离。另对后两组检查机站无交集。通用名称的档案只能按日期和机站等元信息分组，真实事件关联可能不完整。第三方权重的全部训练集不可核查，不能保证权重从未见过这些公开图像。

## 首组结果

每个单帧模型用相同的 0.5 分值线。第一列为触发次数按事件去重。独立干扰为美国国家公园管理局 6 段新视频、219 帧；开发干扰为已测 8 段、179 帧。各视频稀疏抽取，按镜头隔离历史。表中“零点前”和“干扰”数值是画面数。

| 方法 | 有响应 / 108 | 首分钟 / 108 | 零点前 / 213 | 新干扰 / 219 | 开发干扰 / 179 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 现有主模型 YOLO11n | 39 | 3 | 1 | 2 | 24 |
| 现有辅助模型 YOLOv8s 独立判读 | 48 | 6 | 7 | 8 | 24 |
| Pyronear YOLO11s | 44 | 5 | 4 | 0 | 1 |
| 现有双模型加历史补查 | 42 | 5 | 1 | 6 | 25 |
| YOLO11s 最高分候选加时序 ViT | 38 | 14 | 8 | 0 | 0 |

YOLOv8s 的事件响应最多，零点前和新干扰的触发也偏多。ViT 的 14 起首分钟响应中可能有提前误报延续。它采用单个候选框的独立对照，未经多框正式部署验证。没有依据将它设成自动过滤或解除警报的条件。

主模型和辅助模型按现有业务代码做等比缩放、灰色填边及 RGB 归一化，使用单类最高分框。单类最高分框与先按分值排序再做非极大值抑制的首框相同。与上游示例在阈值、保留框数、裁边和像素取整上有区别。主模型的上游示例阈值为 0.62。第三个 YOLO 的输出类别元数据为 item，只有核对指定的烟雾模型卡、固定文件摘要和张量后才接受。使用 1024 像素等比缩放，并在下组对照上游的直接拉伸示例。

首组直接使用归档图，正向观测 441 张为 3072 × 2048、80 张为 2048 × 1536。以三进程在本机 CPU 判读，现有双模型加时序约 579 毫秒每帧，P95 约 793 毫秒。YOLO11s 约 396 毫秒每帧，P95 约 490 毫秒。前缀 ViT 另耗时约 47 秒。并发进程下的时间包括解码和推理，不含摄像头连接、排队、数据库或人员响应。所有图片在本地处理，未调用付费云模型。

## 分辨率和切片复验

另用 20 起开发事件的 139 帧设计对照。现有双模型含补查有 6 起响应，额外局部单片补查有 9 起。由此固定局部单片为首选对照，重复切片和高分或持续切片为次要对照。随后用不同机站的 42 起留出事件、294 帧和 4 段新干扰的 58 帧复验。下表为留出结果。

| 方法 | 有响应 / 42 | 首分钟 / 42 | 零点前 / 84 | 独立干扰 / 58 |
| --- | ---: | ---: | ---: | ---: |
| 原图主模型 | 14 | 2 | 0 | 11 |
| 按工作台 1280 × 720 上限与 JPEG 质量 72 转码的主模型 | 9 | 1 | 0 | 9 |
| 第三模型等比填边 | 16 | 3 | 0 | 1 |
| 第三模型按上游示例直接拉伸 | 16 | 2 | 0 | 0 |
| 现有双模型含补查 | 15 | 3 | 0 | 14 |
| 再加局部单片补查 | 21 | 5 | 3 | 16 |
| 再加同机位重复切片补查 | 16 | 5 | 0 | 15 |
| 再加高分或重复切片补查 | 16 | 5 | 0 | 15 |

实际视频链路还可能有 H.264 编码损失。原图主模型相对压缩图多响应的 5 起都需要人工核对烟羽位置。局部切片以三列两行的重叠区域为输入，每片取主模型最高分框并还原位置，保留分值至少 0.5 且占整图面积不超过 6% 的框。重复切片要求背景一致、间隔 2 至 180 秒，映射框交并比至少 0.25。高分分支单帧阈值为 0.8。四段新干扰中，局部单片策略的 16 张触发均为间歇泉蒸汽。七个并行进程的六片额外开销均值约 1.02 秒每帧，P95 约 1.33 秒。若接入业务，应先验证按需保留高分辨率和限定补查频率的成本，不能用切片阻塞原告警。

## 来源和复算

- [YOLO11n 主模型](https://huggingface.co/TianchenGuan/FireSmockDetect-models/tree/72fa71650cdaced5b9fd712e7df8a0ff4dc846ec/v6A_y11n)、[YOLOv8s 辅助模型](https://huggingface.co/pyronear/yolov8s/tree/0f0be985bee96c4cb2320cf753c818cf7e4025be)、[YOLO11s 候选](https://huggingface.co/pyronear/yolov11s/tree/de398b5192b2c1d5f8963aef56bf8df1f13c159e) 的模型页均标注 AGPL-3.0。候选文件来自 onnx_cpu.tar.gz 内的 best.onnx，运行脚本核对 SHA-256。
- [时序模型 ONNX 0.6.1](https://huggingface.co/pyronear/temporal-model/tree/419a057edc0cc189de6f4b932d952816455f8821) 配合[对应推理代码版本](https://github.com/pyronear/temporal-model/tree/51a9faf785699f8b989cf9feb916ef19df040ae8/core)。输入为每帧最高分框，分值至少 0.1；模型分类采用原包校准、填充与阈值，每帧只回看当前与此前最多 19 帧。每个镜头重新开始，不将回溯的早期框作为报警时间。模型卡和仓库许可证文件存在不一致，部署前须澄清。
- 本次未获得可核验的 RT-DETR 烟雾专用 ONNX 或 safetensors 版本。后续单独核验了 [FireViewer LiteRT 版及两段无人机初烟](FIRE_EARLY_RTDETR.md)，未并入本表或独立验收。
- [档案许可与署名](https://www.hpwren.ucsd.edu/cc.html)。Data courtesy of HPWREN, University of California San Diego. Copyright © The Regents of the University of California. 仅本机离线评估。数据、模型及第三方依赖均不随仓库分发。重新使用前须按用途核对各自许可。

在仓库根目录，使用包含 NumPy、Pillow、OpenCV 和 ONNX Runtime 的本地 Python 3.12 解释器。运行时配置提供两个已固定权重路径。时序复算需要经审查的上游推理源码、PyYAML 和 Pydantic。下面的 DATA 为本地清单目录，RESULTS 为私有结果目录。新一轮更换数据、代码或并行度时使用新目录。

```sh
export PYTHONPATH="src:."
python -m unittest tests.test_fire_bench
python scripts/fire_bench.py "$DATA/manifest.json" "$RUNTIME" "$CANDIDATE" "$RESULTS/blind" --jobs 3 --expected 108
python scripts/fire_bench.py "$DATA/negative.json" "$RUNTIME" "$CANDIDATE" "$RESULTS/noise" --jobs 2 --expected 6
python scripts/fire_bench_report.py "$DATA/manifest.json" "$RESULTS/blind"
PYTHONPATH="$PYTHONPATH:$REVIEWED_CORE_SRC" python scripts/fire_bench_report.py "$DATA/manifest.json" "$RESULTS/blind" --temporal "$TEMPORAL_ONNX_ZIP"
PYTHONPATH="$PYTHONPATH:$REVIEWED_CORE_SRC" python scripts/fire_bench_report.py "$DATA/negative.json" "$RESULTS/noise" --temporal "$TEMPORAL_ONNX_ZIP"
python scripts/fire_bench_tiles.py "$DATA/development.json" "$RUNTIME" "$CANDIDATE" "$RESULTS/development" --jobs 5 --expected 20 --prior "$DATA/manifest.json"
python scripts/fire_bench_tiles.py "$DATA/holdout.json" "$RUNTIME" "$CANDIDATE" "$RESULTS/holdout" --jobs 7 --expected 42 --prior "$DATA/manifest.json" --isolate "$DATA/development.json"
python scripts/fire_bench_tiles.py "$DATA/holdout_negative.json" "$RUNTIME" "$CANDIDATE" "$RESULTS/holdout-negative" --jobs 3 --expected 4 --prior "$DATA/manifest.json" --prior "$DATA/negative.json"
```

首次采集时可加 `--watch 1000` 追踪新增完整事件。运行中查看 status.json 的进度，中断后重跑相同命令，复用逐事件文件并核对样本摘要。完整清单才能生成汇总。试验记录无台日误报估计，亦未对夜间、恶劣天气和目标林区现场质量作保证。

## 验收边界

本轮没有连续 30 天的全量观测时钟、实际在线监控台数及云台工况，也没有针对全部误报的独立复核结果。无法据此推算 99.5% 可用率、每台每日误报数、95% 同事件合并率、现场发现与送达时限或部署规模容量。视频回放未检验葵花卫星火点检出率。后续以上指标应按真实运行日志、人工复核真值和同步卫星轨迹分别核算，不能将抽帧响应比率直接替代其中任一项。

## 按作者勘误核对烟羽位置

2026 年 12 月 17 日追加核对。保留上文的原始入组及结果。依据 [SmokeyNet 资料说明](https://gitlab.nrp-nautilus.io/mhnguyen/smoke-detection-multimodal-smokeynet/-/blob/master/README.md) 和 [FIgLib 论文](https://doi.org/10.3390/rs14041007)，从两版公开标注中按机位目录和时间文件名匹配。人工框由 Argonne National Laboratory 提供。仅在隔离环境按 CC BY-NC-SA 4.0 用于非商业评估。未将原图、标注或第三方权重纳入仓库或部署。该标注来源与被测模型的预训练数据是否相交仍待核对。

### 原始分母与勘误后分母

剔除作者列入错误序列的整组，并排除作者列出的缺框帧。沿用原预测和时序状态，仅对评分样本做敏感性检查。时间零点仍是档案时刻。短片可能不含完整的可见烟雾，未排除夜间记录。

| 样本组 | 保留组数 | 保留帧数 | 双模型含补查有响应 | 首分钟有响应 / 有该时段样本 | 单片补查加入后有响应 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 首组 | 107 / 108 | 727 | 41 | 4 / 107 | 未测 |
| 开发 | 18 / 20 | 122 | 6 | 2 / 17 | 9 |
| 追加留出 | 39 / 42 | 263 | 14 | 2 / 37 | 20 |

### 能匹配人工框的位置核对

匹配到的 166 帧来自三组不同的事件。原图使用像素坐标，网络输出使用相对坐标，统一后按同帧交集面积除以并集面积计算交并比。按原阈值先选最高分框，补查采用方案实际返回的框。每组仅在有标注的正向时次计分。框缺失不能记为定位成功。按交并比至少 0.50 记达标，0.30 仅用于分析偏框程度。该诊断标准在追加核对时设定，不属于原盲测或现场验收标准。

| 原双模型含补查 | 匹配到标注的帧 | 有响应 | 交并比至少 0.30 | 交并比至少 0.50 | 首分钟定位达标 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 首组 | 53 | 7 / 13 | 7 / 13 | 5 / 13 | 0 / 10 |
| 开发 | 32 | 2 / 8 | 1 / 8 | 1 / 8 | 0 / 6 |
| 追加留出 | 81 | 9 / 22 | 6 / 22 | 3 / 22 | 1 / 16 |
| 追加留出加切片 | 同上 | 11 / 22 | 7 / 22 | 4 / 22 | 1 / 16 |

首组复用已锁定的框和分值。追加留出和开发集原切片记录没有保留框坐标，所以在使用相同权重、阈值和整组时序的条件下重放，复核最高分切片的分值、原补查决定是否一致。切片只在少量事件中改善位置核对，首分钟没有改善。未触发准确定位的案例包括未越线、框偏离及框过大等不同原因。

标签输入为私有 JSON 对象，键为清单内相对图片文件名，值为原图像素坐标的左、上、右、下边界。首次盲测使用原清单；补充的开发和留出清单只选择有框的完整事件，保留前序帧，后者仅在副本中把 split 从 holdout 映射为 blind 供原回放器校验。显式提供作者勘误清单。切片复查可附加 `--tiles` 指向对应原切片试验目录，`--primary` 指向固定的主模型。命令只接受经审查的本地标注文件，切勿反序列化来源不明的第三方对象。

```sh
python -m scripts.fire_localization "$MANIFEST" "$TRIAL" "$LABELS/bboxes.json" "$OUTPUT" \
    "$LABELS/mislabeled_fires.txt" "$LABELS/omit_mislabeled.txt"
```

这次人工框对照属于回顾性诊断。后续应锁定新的独立机位和时间区间，优先补充远距离初起烟羽、低对比度晨雾、固定蒸汽和夜视场景，区分没有观察到烟的片段与可观察到但未报的片段。
