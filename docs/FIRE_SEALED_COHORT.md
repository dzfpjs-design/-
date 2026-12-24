# 独立火情候选与三路盲测

补充资料见[跨段取样、合并重复画面和联合排重](FIRE_BOUNDARY_ARCHIVE.md)。本页的 40 组只描述原批次。合并新线索后，两个批次共有 39 个关联组，不能将批次组数相加。

## 要回答的问题

同一机位、同一时刻取得的画面，分别交给 SmokeyNet、YOLO11n 和双模型时序方案。先保存各自的输出，独立判读人员看不到结果。全部判读完成并处理分歧后，再按相同的首烟位置和时间计算。保留全部难例、无烟和无法判断的录像。

本次修复让三路推理与人工判读能够并行。旧复核入口仍可使用。以下是样本条件，不能作为检出率、发现延迟或验收通过数。

## 本批封存记录

对应代码版本 `3395f086d48d841717ba59ff39708c4f8fc2b08b`。已对全部 113 段、20,340 帧完成三路离线计算并核对 113 个互不相同的定长密文。八个 CPU 工作进程共用时约 233 分钟，包含解码与逐帧计算。时序方案缺少合格前帧时记录不可用。耗时不代表现场告警延迟或 295 路并发能力。

| 封存内容 | SHA-256 |
| --- | --- |
| 推理计划 | `101a97de1c2f3be99d03bfe2442d90400987db7c717cedb67dc50736361b3889` |
| 总索引 RECEIPT | `f3b44710c3cbb6c57ef1971695743536554087ec7b0e6f7d8e593b293c10b70e` |
| 机位、时间和权重版本核对 | `d8e63d0685f6800af9ef596a21765a7b986f36658ba649ab50c0f0cbdb5b94e9` |
| 两种位置与地表覆盖 | `4df5f24ce36841c591b954f6803693e358b49e10c34eebbce63b07fb98518cb6` |
| 环境分组 | `3d23e414aaf19c09e4561e053e243dee3df3746c407b01089a4e4cfaae943541` |

核对原录像、时钟和原始计划后，在未加载 PyAV、OpenCV、ONNX Runtime 的另一个环境中再次比对总索引，结果一致。检查时独立判读库为 113 段、0 条已保存意见。本批尚未解密、未计分、未训练、未切换线上权重。总回执可供日后核对原包，不能证明火场归属或模型准确率。

## 火场、机位与时间

- 原有 [WFIGS 火场登记](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0) 快照只能匹配本批 113 个候选编号中的 6 个。合并原档、摄像头档及已开放资料的官方快照后，113 个候选与 37 个已开放编号均可按唯一登记和调度号核对。相同登记跨批字段冲突、同批重复或目标调度号不唯一时中止。历史开发结果仍使用原快照。
- 原档共 113 段、20,340 个采样时刻、41 台摄像头、138 个 UTC 机位日。36 段跨 UTC 午夜。另 13 段同期视角仅用于排重。原 41 个分组因额外视角关联为 40 组。113 个登记不能直接当作 113 起可见烟雾，40 组也不等于 40 起火情。
- 62 段的视野内另有火场候选，12 段涉及缺位置的登记。两类合计 70 段，另 43 段没有这两类干扰。已核对的登记、机位日及关联组未发现与已开放资料的直接交集。别名、画面重复、训练及选型资料仍需另查。
- 火场发现前后各 60 秒内，最大相邻采样间隔为 60、61、62、63 秒的录像依次有 32、57、19、5 段。前后各 10 分钟内所有录像都存在超过一分钟的间隔。登记时间只用于核查取样范围，不能充当首次可见时刻。以最后无烟和首次见烟分别计时，跨过 60 秒的区间保持不确定。现场发现耗时还要核对推理、排队和通知回执。

## 权重时间与样本独立性

| 方案用到的权重 | 核对依据 | 晚于对应版本的录像 |
| --- | --- | ---: |
| [YOLO11n](https://huggingface.co/TianchenGuan/FireSmockDetect-models/tree/67e22e68b734d09ef69ec2925d6581b46ab8e170/v6A_y11n) | 2026-10-30 公开提交的 LFS 摘要与本机一致 | 46 |
| [YOLOv8s](https://huggingface.co/pyronear/yolov8s/tree/cd075ceb0cc278a6217c01899caf58ea94535812) | 2024-07-08 公开提交的 LFS 摘要与本机一致 | 113 |
| [SAGE SmokeyNet](https://portal.sagecontinuum.org/apps/app/iperezx/wildfire-smoke-detection?tab=tags) | 2026-07-21 构建的 Linux amd64 镜像中模型文件与本机一致 | 113 |

SmokeyNet 核对使用 [0.8.0 源码](https://github.com/sagecontinuum/sage-smoke-detection/tree/32273a95912ce62a6300566eb1a236fb2e3e56b5)和 SAGE 公开仓库 iperezx/wildfire-smoke-detection 的版本 0.8.0。核对镜像索引、平台清单、构建历史、模型层及层内 src/model.onnx 的 SHA-256。未启动容器。构建日期来自镜像元数据，不采用可变下载地址的最后修改时间推断历史权重。原始脚本、权重、时钟和版本收据由私有档案保存。

三个权重均早于拍摄且同组各视角和关联线索都晚于最晚版本的有 46 段，分属 19 组。其中 19 段没有其他视野内候选或未定位登记。时间先后仅为排查训练重叠的一个条件。日期不足的其他 67 段照常比较，单独说明风险。不得从输出中选取好例替换原分母。

## 林地代表性

重新取 2026 年 9 月 19 日至 12 月 21 日前加州野火登记 1,733 条。113 个编号的初始坐标和发现时间均与原档一致。102 条缺最终面积，全部缺主导燃料信息。登记点与图层点相差超过 250 米的有 17 条，超过 1 公里的有 9 条，最大约 4.67 公里。保留两组坐标。

用 [ESA WorldCover 2021 v200](https://esa-worldcover.org/en/data-access) 的 6 块 10 米地表覆盖图，以像元中心到各坐标的椭球距离划定半径。树木类别像元占比至少一半的统计只用来描述背景。这里的树木类包括非林业用地，且存在五年时差，不能作为起火地类真值。

| 半径 | 两个位置均达到一半 | 两处判断不一致 | 两处均低于一半 |
| --- | ---: | ---: | ---: |
| 100 米 | 12 | 4 | 97 |
| 250 米 | 13 | 2 | 98 |
| 500 米 | 10 | 2 | 101 |

另按 250 米内[像元数最多的地类](https://developers.google.com/earth-engine/datasets/catalog/ESA_WorldCover_v200)分层，不要求超过一半。两处最大类别一致的结果为树木 15、灌丛 16、草地 19、耕地 1、建成区 51、裸地或稀疏植被 6，其余 5 段保留分歧。判读关闭后，各组分别报告可见、无烟、不确定、共同可分析画面和首分钟定位结果。所有分层只用于诊断，不改变原始样本或现场告警。

## 受控复测

使用 Python 3.12。推理环境沿用本地固定权重及 CPU 运行库，PyAV 16.1.0、Pillow 11.3.0、NumPy 2.5.4、OpenCV 5.0.0、ONNX Runtime 1.31.0。封存使用 PyNaCl 1.6.2。地表核对另用 rasterio 1.5.2、pyproj 3.8.0。在独立目录保存资料。原始录像、标签、密钥、模型和预测不进入 Git 仓库。

```sh
umask 077
python -m scripts.fire_cohort_inventory "$ROOT" "$STUDY/版本依据" "$STUDY/版本与候选组.json"
python -m scripts.fire_cohort_land "$ROOT" "$STUDY"
python -m scripts.fire_blind_commit prepare "$SEALED" "$CUSTODY"
python -m scripts.fire_blind_commit run "$ROOT" "$SEALED" --workers 8
```

仅首次准备密钥。保管目录、推理目录、[匿名复核目录](FIRE_MICRO_AND_REVIEW.md)与出分目录分离。保管方独立备份密钥，推理进程只读公钥。每段由工作进程加密至等长文件，失败时沿用原目录和原推理环境续跑。核对权重、程序、解码环境、原录像摘要、逐帧时钟与已完成分片。不得因观察超时重复启动。全部封存后独立保存程序返回的总索引摘要 RECEIPT。校验可在没有私钥、模型和人工意见的环境运行。

```sh
python -m scripts.fire_blind_release "$ROOT" "$SEALED" "$RECEIPT"
```

以下命令仅用于判读及必要裁定全部完成后。输出保存在保管方的私有目录，含复核记录和逐帧诊断，不能作为公开页面。解封不重跑模型。重新核对来源、原始时钟、分片、总回执、每个已提交的判读和分歧处理。导出结果兼容[首分钟及按火场排重](FIRE_INCIDENT_UNITS.md)。图像诊断不证明关联与使用清单已在判读前冻结。独立验收另需独立保管的火场归属和训练、开发、校准来源证据。不得按得分反选登记、机位或权重。

```sh
python -m scripts.fire_blind_release "$ROOT" "$SEALED" "$RECEIPT" --release \
  --state "$STATE" --custody "$CUSTODY" --destination "$RESULT" --land "$STUDY/位置与植被.json"
python -m tests.fire_blind_commit_replay "$ROOT"
```

最后一条为独立流程测试，使用 [FIRESENSE](https://doi.org/10.5281/zenodo.836749) 已开放的负例、受控拍摄间隔与预设判读。检查原图一致、历史配对、单人提交拒绝、恢复及重复执行。无任何现场派单或训练。Grammalidis、Dimitropoulos、Cetin，2017，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。

Data courtesy of HPWREN, University of California San Diego ([HPWREN](https://www.hpwren.ucsd.edu/)). [数据条款](https://www.hpwren.ucsd.edu/cc.html)及 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)。过往录像用于本机非商业研究，不能用于现场决策。

© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。本项目对原图进行了局部取样与统计。
