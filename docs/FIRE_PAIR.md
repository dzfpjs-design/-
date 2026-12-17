# 固定机位早期烟羽定位训练与补查评估

2026 年 12 月 17 日。本次只在隔离的本地研究环境运行。**保留现有值守和人工核查，新权重不发布。**

## 实测判断

同一批 16 个跨站留出日期里，双模型原方案定位 3 组，加入第一版模型能定位 7 组，但在更早的 233 对对照画面中，提示会从 2 次升至 54 次。两版新模型都支持同一位置时才补查，定位 5 组，首分钟定位由 1 组增至 3 组，更早对照仍有 14 次提示。额外提示存在明显的机位集中性。

| 方案 | 定位 /16 | 首分钟定位 /13 | 正确定位帧 /95 | 临近起烟前提示 /42 | 更早对照提示 /233 | 短时干扰提示 /84 |
|---|---:|---:|---:|---:|---:|---:|
| 原双模型含补查 | 3 | 1 | 8 | 0 | 2 | 0 |
| 加入第一版单尺度 | 7 | 2 | 17 | 6 | 54 | 7 |
| 多尺度匹配后再补查 | 7 | 2 | 18 | 7 | 46 | 7 |
| 同位置连续两次再补查 | 5 | 2 | 12 | 0 | 20 | 0 |
| 两版新模型同位置共同支持 | 5 | 3 | 16 | 2 | 14 | 0 |

- **定位**按同一帧上预测框和公开标注框的交并比至少 0.5 计算。多视角按日期合并，一组仅计一次。首分钟从同日最早的档案零点开始，其他视角不能重置计时。16 组里 13 组有首分钟标注。档案零点与可辨烟雾出现时刻未做独立人工校正。只触发分值且未定位到烟羽的画面不计为正确定位。
- **提示**按帧统计。相同机位可能连续触发。起烟前时间来自档案，缺少同步现场真值。较早的 233 对是检查固定背景误触发用的额外资料，不能当作 233 起独立事件，也不能计算台日误报率。只有 42 对临近起烟前样本时，连续确认看起来没有误触发。增加十分钟对照后，实际发现了 20 次。
- **同站新日期**单独核对 2019 年 6 月 20 日的两台机位，共 11 对画面。两视角起点相差 171 秒。原系统和两版共同补查都定位到这一天的火情，但均未在首分钟定位。不得将两个视角按两起火情报告。
- **研发边界**是 3 个测试站点、16 个日期的研究结果。各模型训练站点与本次跨站评测分开。以前做过其他实验的画面有重复，原公开模型的预训练数据也不透明。连续确认、局部变化和第二版均属后续回顾性分析。旧资料不能再次宣称为全新的盲测。

## 数据分组与模型

使用 [HPWREN FIgLib](https://www.hpwren.ucsd.edu/FIgLib/) 画面和 [SmokeyNet 标注](https://gitlab.nrp-nautilus.io/mhnguyen/smoke-detection-multimodal-smokeynet/-/blob/master/README.md)。Data courtesy of HPWREN, University of California San Diego. 标注随附 CC BY-NC-SA 4.0 说明，本轮限制在本机非商业研究环境。代码库不包含原图、标注或权重。交付前须换用具备相应用途授权的数据和权重。

| 用途 | 站点 | 日期 | 视角序列 | 画面对 | 当前帧有框 | 当前帧在零点前 |
|---|---:|---:|---:|---:|---:|---:|
| 训练 | 14 | 42 | 65 | 546 | 419 | 127 |
| 选权重及分值门槛 | 3 | 3 | 5 | 35 | 24 | 10 |
| 跨站评测 | 3 | 16 | 22 | 147 | 95 | 42 |
| 同站新日期 | 2 | 1 | 2 | 11 | 9 | 2 |
| 跨站评测序列的更早时段 | 3 | 16 | 22 | 233 | 0 | 233 |

剔除勘误、演习、住宅及植被管理画面，留出至少两个自然日且至少 36 小时的跨组间隔，逐一检查当前及背景文件摘要。额外对照抽取零点前 25 至 15 分钟，341 张不同原图与前四份资料的 1,224 张原图没有摘要交集。实际配对间隔 295 至 305 秒。另用[独立干扰录像](FIRE_NEW_CONTROLS.md)检查 12 个短时场景，共 96 帧，首帧只作背景，各余七帧都和更早画面配对，实际间隔约 1.67 至 90.66 播放秒，其中九段是延时录像。这一组只验证短时敏感性。

两版卷积网络均从随机初始化开始，各 548,365 个参数。第一版输入当前颜色和前后差值。第二版只保留差值及其绝对值。训练时对两幅图做相同空间裁剪，取 384 像素方形训练，推理使用 1024 × 640 整图，按步长 4 预测中心、偏移和大小。模型不读取日期、位置、起火时刻或标签。在 44 轮训练中每四轮评估一次，按验证框重叠及定位达标情况选择，分值门槛至少 0.2 且高于验证集中起火前的最大分值。本轮两版均在第 40 轮入选，分值门槛分别约 0.363、0.453。验证集中只有十帧起火前画面，这个校准不具备现场代表性。

补查始终保留原系统的告警和提示。重复确认只使用此前一张的结果，时间间隔 1 至 90 秒，交并比至少 0.2。局部变化实验用框外区域校正曝光和微小偏移，对框内灰度变化打分。用 419 张训练正例框确定下限后，233 对更早样本中重复确认仍触发 20 次。两版共同支持要求模型框交并比至少 0.3。14 次提示里 10 次集中在同一视角。固定天线、塔架、山脊和缓慢移动的云层仍需针对性检查。

## 离线重现

使用私有研究目录和 Python 3.12，项目根目录加入模块搜索路径。训练环境为 PyTorch 2.8.0、NumPy 2.5.3、OpenCV 5.0.0 和 Pillow。准备[原始样本库与标注](FIRE_CORPUS.md)，包括 labels 下的 all_boxes.json 和勘误清单，核对代码内的摘要。另准备[短时干扰目录](FIRE_NEW_CONTROLS.md)。每次独立实验指定新目录，进程中断时用原目录恢复。以下命令中的 TRAIN_PY 和 VISION_PY 是两个解释器，后者使用[已校验的双模型环境](FIRE_RUNTIME.md)。下载原档只在明确指定下载选项时执行。

```sh
export PYTHONPATH=src:.
RUN="$EXP/net1"
"$TRAIN_PY" -m scripts.fire_pair_data "$CORPUS" "$EXP" --download
"$TRAIN_PY" -m scripts.fire_pair_background "$CORPUS" "$EXP" --download
"$TRAIN_PY" -m scripts.fire_pair_train "$CORPUS" "$EXP" "$RUN" --device mps
"$VISION_PY" -m scripts.fire_pair_eval "$CORPUS" "$EXP" "$RUN" --extras "$CONTROL" --mode baseline --backend coreml
"$TRAIN_PY" -m scripts.fire_pair_eval "$CORPUS" "$EXP" "$RUN" --extras "$CONTROL" --mode candidate --device mps
"$TRAIN_PY" -m scripts.fire_pair_eval "$CORPUS" "$EXP" "$RUN" --extras "$CONTROL" --mode report
"$TRAIN_PY" -m scripts.fire_pair_consistency "$CORPUS" "$EXP" "$RUN" "$CONTROL" --mode initial --device mps
"$VISION_PY" -m scripts.fire_pair_consistency "$CORPUS" "$EXP" "$RUN" "$CONTROL" --mode background-base
"$TRAIN_PY" -m scripts.fire_pair_consistency "$CORPUS" "$EXP" "$RUN" "$CONTROL" --mode background --device mps
"$TRAIN_PY" -m scripts.fire_pair_change "$CORPUS" "$EXP" "$RUN" "$CONTROL" --fit
"$TRAIN_PY" -m scripts.fire_pair_change "$CORPUS" "$EXP" "$RUN" "$CONTROL"
"$TRAIN_PY" -m scripts.fire_pair_motion "$CORPUS" "$EXP" "$RUN" "$CONTROL" --device mps
"$TRAIN_PY" -m unittest tests.test_fire_pair_model tests.test_fire_pair_protocol
```

本次原双模型基线使用 Apple Core ML，额外对照的基线复测也要求本机具备该能力。训练运行保留每轮优化器和模型断点，固定随机种子和输入摘要，独立运行仍可能受硬件差异影响。已在隔离目录用第 44 轮断点恢复第一版，仍选第 40 轮，用 CPU 重算跨站、同站新日期和短时干扰合计 242 对画面，触发决定与原 MPS 结果一致。检查权重和原始数据摘要，只接受受控机器产生的研究文件。

## 下一次验收

优先从其他站点、未使用日期和真实长时段获取可训练的干扰片段。需要在预先锁定的新站点复测首分钟定位、告警及时性和机位误报负担，分别记录起烟前真实可见烟雾和误提示。用新采集资料验证固定背景变化、云台转动、遮挡、背景帧缺失等情况后，才能考虑在值守端以旁路方式接入。不得将这些归档样本、研究结果或值班记录相互混用。
