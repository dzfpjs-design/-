# 首分钟烟羽定位与山地天气复测

2026-12-19

**保留现有告警和留图策略。两个新模型只供离线研究。** 时序方案能找到少量早期烟羽，但两个成功机位在烟前段已经频繁标出可疑位置。值班人员无法凭这些位置可靠判断起烟时刻。此次工作台更新只使用独立授权的气象站读数。

## 同样的画面交给三种方案

沿用[网关解码复测](FIRE_CODEC_TRAINING.md)的开发档案。两套现用探测器从同一批 7,031 张网关画面取候选框。2,826 张用于训练，220 张用于选轮次和阈值，1,105 张用于复核烟羽及其前序画面，另取两个完整监控日共 2,880 张评估复查负担。同一机位方向的一段录像算一组。日期、组及照片均不能直接换算为独立火情。这里使用了此前分析过的档案，不能计入新盲测。

定位要求同一张图上预测框与人工烟羽框的交并比至少为 0.50。按每组自己的档案零点计时。缺历史、未定位及画面不可用仍保留在相应有标注的分母内。全段共有 226 张带框照片。

| 方案 | 0 至未满 60 秒，命中组 / 17 | 含第 60 秒，命中组 / 20 | 全段命中组 / 22 | 全段命中照片 / 226 | 两天额外标出照片 | 其中原无弱提示 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 现用定位提示 | 0 | 0 | 9 | 44 | 0 | 0 |
| 加单帧局部模型 | 0 | 0 | 9 | 45 | 41 | 16 |
| 加时序局部模型 | 2 | 3 | 11 | 52 | 123 | 114 |

- 现用定位提示是值班员看图时的辅助框。未命中辅助框不代表整图探测器没有告警。计分时仅在画质合格且没有现用定位、告警或跟进的画面尝试新增位置。任何现用告警都保持原状。
- 未满 60 秒共有 18 张标注图。取两个探测器筛出的全部候选，回归前只有 5 张含吻合框。时序方案经位置修正并按阈值过滤后，新增 4 张定位，其中 2 张吻合。包含第 60 秒时，34 张标注图中有 3 张吻合。档案零点与现场首次可辨烟雾的时间差尚未标定。
- 全段时序方案共新增 54 张定位，其中 8 张吻合。638 张早于同日最早档案零点至少五分钟的背景图中，单帧和时序分别额外标出 8 张和 71 张。两个在零点定位成功的机位，在这些背景图里分别有 14 张和 6 张额外标记。这些是前序背景代理，不能直接认定无烟。
- 按同机位相邻间隔不超过五分钟归并，两个监控日的单帧和时序结果分别为 14 段和 39 段。两天未逐帧确认为无烟，123 张是估算复查负担的画面数。没有生成告警任务，不能由此计算误报率。CPU 和 MPS 的新增定位标记及标注命中逐帧相同。

## 如何复测

两个探测器各保留最多 512 个原始候选，每个模型经独立去重筛出最多 40 个。模型读取候选周边 36 × 36 的局部画面和几何信息。时序另取同一机位过去 30 至 150 秒和 180 至 420 秒的画面，优先接近 1 分钟和 5 分钟，并做图像对齐。只有训练集允许围绕标注增加 8 个取样位置。推理时不使用标注框生成候选。验证集的背景最高分作为严格下限，依次按早期命中组数、全段命中组数、命中张数、重叠程度和更早轮次选权重。两组均选第 8 轮。断点恢复后选出的权重摘要一致。

先依照[前轮记录](FIRE_CODEC_TRAINING.md)准备同一版本的原片、解码画面和现用定位结果。设定研究根目录 `ROOT`、解码目录 `ENC` 和可写的隔离输出目录 `OUT`。下面的 `DETECT` 指向能加载两个现用探测器的 Python，`TRAIN` 指向装有 PyTorch 和 OpenCV 的 Python。依次把上一步输出的校验值赋给对应变量，保留原始校验文件。此处没有现场数据库连接。

```sh
export PYTHONPATH="$PWD/src:$PWD"
"$DETECT" -m scripts.fire_ridge_proposals "$ROOT" "$ENC" "$OUT/raw" --provider coreml
"$TRAIN" -m scripts.fire_ridge_views "$ROOT" "$ENC" "$OUT" "$RAW_PIN" train valid timeline days --workers 5
"$TRAIN" -m scripts.fire_ridge_fit "$ROOT" "$OUT" "$TRAIN_PIN" "$VALID_PIN" --device mps
"$TRAIN" -m scripts.fire_ridge_score "$ROOT" "$ENC" "$OUT" "$SELECTION" "$TIMELINE_PIN" "$DAYS_PIN" --device mps
"$TRAIN" -m scripts.fire_ridge_score "$ROOT" "$ENC" "$OUT" "$SELECTION" "$TIMELINE_PIN" "$DAYS_PIN" --device cpu
"$TRAIN" -m unittest tests.test_fire_ridge_model
```

| 复核对象 | 本次 SHA-256 |
| --- | --- |
| 原始候选索引 | `752ef1ef4985362600247556a53a027b7f38764fff5a67dfb49e448002ee3a9c` |
| 已锁定的选模记录 | `29d6dfd4ccfce2731b5b8c2ea12b5377bf2ad550ea1b866907c045c8b8bfe86e` |
| MPS 输出 | `9253da86e16f39700ac60b5387e885285802153349ff736babb9ef70120dce60` |
| CPU 输出 | `869b38e57fae809bbb5b2fa0aebe9894e86941c4b7c24f9513e57887a6d0885c` |

## 有仪器记录的山地干扰

数据来自德国气象局 DWD。使用 [山地摄像头](https://opendata.dwd.de/weather/webcam/)、[十分钟风速](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/10_minutes/wind/)、[温湿度](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/10_minutes/air_temperature/)及[小时能见度](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/visibility/)。拍摄于 2026-12-17 至 18 日，按 UTC 和匹配的气象站逐条连接。三个机位合计 470 张不同的原图，全部匹配风速和湿度。80 张有同时刻能见度，8 张低于 1,000 米。5 张带雾天气记录的画面全部被判为看不清细节，其中 1 张有弱提示。全体 470 张中有 2 张达到报警条件、22 张有弱提示。没有独立火情真值，不能判定两次过线均为误报。气象站的能见度不等于摄像头视线沿途的能见度。

保留 DWD 原始影像、配对表及三站风速归档的本地副本。数据可能后续修订，脚本拒绝摘要不符的输入。将 `DWD_ROOT` 指向含 `DWD/paired.json` 和 `wind` 的隔离档案根目录。

```sh
"$DETECT" -m scripts.fire_mountain_weather "$DWD_ROOT" --provider coreml
```

原图经工作台相同的 JPEG 转换后进入两个现用探测器。照片相隔十分钟，逐张清空历史，禁止将间隔过长的照片互相佐证。输出标记为历史回放。工作台的授权和撤销复测见[弱线索复查](FIRE_HINT_REPORTING.md)。

Data courtesy of HPWREN, University of California San Diego ([HPWREN](https://www.hpwren.ucsd.edu/)). HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools.
