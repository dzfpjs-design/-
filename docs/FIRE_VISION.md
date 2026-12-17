# 首分钟烟羽识别与值班提示复核

2026 年 12 月 17 日。**本轮不发布新模型，不改变工作台的告警顺序。** 候选能多发现一些可能有烟的画面，但难以准确圈定烟羽，增加了值班负担。跨站训练显示的排序收益，在另一批同源图像上未获证实。所有评测均离线，不给摄像头、无人机或值班人员下发指令。

## 最有价值的反例

[同源复测](FIRE_MATCHED.md)使用 Pyro-SDIS v2 新的 428 张单帧。它们不在之前 306 个拍摄日期内。先按原方案产生提示并保存两种排序预测，再读取资料标注。后续另用已经固定的单帧模型复测。配对、剩余样本、标注状态分别保存。以下是这一批的单帧对比。

| 方案 | 有烟图收到提示 /397 | 提示覆盖标注中心 /397 | 定位吻合 /397 | 无烟图收到提示 /31 |
|---|---:|---:|---:|---:|
| 原双模型含补查 | 127 | 116 | 96 | 3 |
| 单帧视觉模型 | 223 | 212 | 20 | 8 |
| 保留原方案，空缺时加单帧补查 | 263 | 245 | 104 | 9 |

补查多提示 136 张有烟图，只多定位 8 张。仍有 134 张有烟图没提示，另有 159 张有烟图出现提示但定位不准。覆盖中心比定位吻合宽松得多。对整体识别的统计不能只看响应数量。单帧视觉分支在本机 MPS 以每批 4 图运行，读图、编码和定位的总耗时按批次平摊，每图中位数 71.1 毫秒、P95 为 81.0 毫秒，不含多路排队、联网、送达或人工处理。

### 定位偏差

用旧法国样本中已有输出且只有一个人工框的 68 张图学习宽高比例中位数，得到约 0.47 和 0.45。保持外框和原有提示，仅检查同中心较小的内框。新一批法国图上，合并方案的定位从 104 张增至 114 张，但加州 22 个机位的命中由 12 降到 9，首分钟由 3 降到 2。此项属于看过结果后的诊断，不能作为独立验证。**不采用全场统一缩框。** 下一轮应在不同观测尺度、烟羽占画面大小与标注规范间分层，先验证实际落点，再决定是否改变定位框。

## 为什么暂不采用新的排序

初次回顾性对照从两个法国资料集选取 114 张有烟图和 681 张发布方确认的无烟误报图。原方案共提示 188 张，其中 71 张有烟、117 张无烟。排序模型只处理已发出的提示。它对提示框内和周围的视觉特征做比较，结合原始分值拟合带正则项的逻辑回归。每次留出一整个站点，并从其他站点去掉与留出提示同日及相邻日的训练记录。图像来源、站点名、时间和答案均不进入特征。

| 查看顺序 | 前 94 张有烟 | 前 94 张定位吻合 | 后半仍有烟 | 看到最后一个有烟样本需要查看 |
|---|---:|---:|---:|---:|
| 原分数 | 40 | 38 | 31 | 188 |
| 跨站复核排序 | 60 | 56 | 11 | 168 |

这是对整批历史画面的离线排序，不能代表实时队列的等待时间，也不能据此延后任何高危告警。两类图的资料来源及入选方式不同，模型有可能学到场景和资料差异。

新的同源试验只训练在上述已有 188 张提示上。主组 8 对采用同一摄像头编号、同方向码和相近钟点，日期全局互斥。原方案在 4 对中只有有烟图发出提示，另 4 对均未提示，没有一对能直接比较两张已触发提示的先后。扩展 23 对中只有 2 对两张均触发。另 366 张未配对图全部为有烟图。全批仅有 3 张触发的无烟图，排序的区分能力估计很不稳定。原分数的曲线下面积为 0.438，复核排序为 0.373，再剔除同站训练图后为 0.365。不能据此证明复核排序稳定优于原分数。

## 同一画面比较

[加州连续档案](FIRE_HISTORY.md)保留每个机位首分钟有标注的全部目标。按同一视角首次标注零点后 0 至 60 秒计时。每帧每种方法只取一个首选位置，与任一烟羽标注框交并比至少 0.5 算定位吻合。原方案有提示时，补查不覆盖原位置。三个时间窗口均为回顾性研究。

| 范围 | 原方案定位 | 双帧参照单独定位 | 单帧模型单独定位 | 原方案加单帧补查定位 |
|---|---:|---:|---:|---:|
| 加州 22 个机位全部有框窗口 | 8 | 3 | 9 | 12 |
| 加州 20 个首分钟有标注机位 | 1 | 0 | 2 | 3 |
| 加州首分钟各方法都具备输入的 17 个机位 | 1 | 0 | 2 | 3 |
| 法国首批 64 张 | 32 | 0 | 4 | 34 |
| 法国新日期 50 张 | 35 | 0 | 3 | 37 |
| 法国新日期各方法都具备输入的 24 张 | 20 | 0 | 1 | 20 |

[Sage SmokeyNet](FIRE_SAGE.md)的输出为粗网格。加州首分钟 20 个有标注机位中，19 个可配对，16 个有响应，10 个的首选网格覆盖标注中心。允许多个网格后是 11 个。法国 50 张追加图中 37 张可配对，22 张有响应，首选网格覆盖中心 5 张，任一网格覆盖中心 9 张。不得将粗网格响应计为框定位。模型源于加州图库，训练重合程度未能证实，跨地区风险较高。

- 加州零点前 867 张中，原方案 13 张发出提示，加单帧补查后 60 张。双帧参照分支在 595 张可用背景中提示 7 张，合并原方案后全部 867 张提示 20 张。Sage 只覆盖零点前五分钟，104 张可配对图中提示 14 张。
- [外部干扰](FIRE_CONTRAST.md)的 681 张法国无烟图中，原方案 117 张提示，单帧分支单独提示 144 张，合并后 207 张。这些资料来自已知误报，不能作为随机无火时段或每台日误报分母。缺历史的时序分支列为不可用。智利 12 组有时间序列但没有确认的逐帧无烟真值，只用于压力测试。
- 两个新增的卫星留出时段见[夜间弱热源补查](FIRE_WEAK.md)。保留原有主告警，没有将补查当作已检出火点。

## 模型与复现

1. 双帧参照模型将当前画面和同视角约 5、10 分钟前的原图配准。检查时间、尺寸、图像重复、光流分布和整体位移。在 1920×1200 下保留纹理，用局部曝光差和两个时段共同的变化微调烟羽定位网络。393 张有框图、601 张背景图，75 张有框图来自首分钟。28 轮中按独立站点的验证分数选取第 8 轮，按 3 个尺度的候选位置一致性排序。阈值从训练背景 99.8 分位和验证背景上限取得，约 0.6761。
2. 单帧模型用[固定版本 DINOv2-S/14](https://huggingface.co/facebook/dinov2-small/tree/ed25f3a31f01632728cabb09d1542f84ab7b0056)提取视觉特征。校验配置文件和 safetensors 摘要，使用本地 Transformers 内置实现。六块重叠区域拼接为 88×60 特征网格。冻结编码器，只训练小型定位头。419 张有框图、647 张起烟前画面，36 轮中验证选择第 3 轮。单帧阈值约 0.7322，连续两次位置相符的对照分支阈值约 0.6747。所有阈值均为研究分值，不能解释成火灾概率。
3. [基础语料与权重](FIRE_PAIR.md)含非商用限制。图像、特征、标注和权重仅保留于本地私有研究目录。无法核实商用许可的模型不得进入现场发布。所有结果保留可用性分母，缺历史或配准失败时视作未出补查结果。

先准备上一轮的本地资料目录及双 ONNX 视觉环境。训练环境需要 Python 3.12、PyTorch 2.8.0、OpenCV 5.0.0、NumPy 2.5.3、SciPy、Transformers 4.57.6 及 safetensors。根目录下沿用中文资料文件夹名称，以下为本机验证的命令顺序。跨设备浮点结果可能略有不同，核验脚本锁定本轮原始检测结果，其他设备应另存实验，不覆盖本轮结果。

```sh
export PYTHONPATH="$PWD/src:$PWD"
S="$ROOT/样本库"
H="$ROOT/烟羽专用训练/history"
F="$ROOT/烟羽专用训练/fine1"
V="$ROOT/烟羽专用训练/verify1"
A="$ROOT/外部烟羽"
B="$ROOT/追加日期"
C="$ROOT/外部干扰"
U="$ROOT/同源复测"
O="$V/local"

"$TRAIN_PY" -m scripts.fire_fine_external "$A" "$B" --download
# 按外部干扰、同源复测和 Sage 三份说明准备资料并封存 Sage 输出
"$TRAIN_PY" -m scripts.fire_fine_train "$S" "$H" "$F" --device mps
for part in train valid timeline
do
  "$TRAIN_PY" -m scripts.fire_fine_predict "$S" "$H" "$F" "$part" --device mps
done
"$TRAIN_PY" -m scripts.fire_fine_predict "$A" "$H" "$F" external.inputs --device mps
"$TRAIN_PY" -m scripts.fire_fine_predict "$B" "$H" "$F" new --extra "$B/inputs.json" --device mps
"$VISION_PY" -m scripts.fire_history_baseline "$B" "$B/inputs.json" "$F/new.baseline.json" --provider coreml
"$TRAIN_PY" -m scripts.fire_fine_stress "$C" "$F" --device mps
"$VISION_PY" -m scripts.fire_history_baseline "$C" "$F/stress.inputs.json" "$F/stress.baseline.json" --provider coreml
"$VISION_PY" -m scripts.fire_fine_controls "$C" "$F" --provider coreml
"$TRAIN_PY" -m scripts.fire_fine_score "$H" "$F" "$A" "$B" "$C"

"$TRAIN_PY" -m scripts.fire_vision_cache "$ROOT" "$V" --download --device mps
"$TRAIN_PY" -m scripts.fire_vision_train "$ROOT" "$V" --device mps
"$TRAIN_PY" -m scripts.fire_vision_predict "$ROOT" "$V" --device mps
"$TRAIN_PY" -m scripts.fire_vision_compare "$ROOT" "$V"
"$TRAIN_PY" -m scripts.fire_vision_priority "$ROOT" "$V"
"$VISION_PY" -m scripts.fire_priority_holdout "$U" "$U/inputs.json" "$O/matched.primary.json" --provider coreml
"$TRAIN_PY" -m scripts.fire_priority_transfer "$ROOT" "$V" "$U" "$U/inputs.json" "$O/matched.primary.json" "$O/matched.order.json" --device mps
"$TRAIN_PY" -m scripts.fire_priority_result "$U" "$O"
"$TRAIN_PY" -m scripts.fire_priority_audit "$U" "$V" predict --device mps
"$TRAIN_PY" -m scripts.fire_priority_audit "$U" "$V" audit
"$TRAIN_PY" -m scripts.fire_priority_focus "$V"
"$TRAIN_PY" -m scripts.fire_vision_gallery "$ROOT" "$V"
"$TRAIN_PY" -m unittest tests.test_fire_fine
```

复核页“烟羽提示复核.html”由本地原图生成索引。默认打开同源复测，可按漏提示、位置偏差和无烟提示筛选。在“查看顺序”对照同一批影像的前后名次，在“首分钟”切换同帧原始标注和四套模型的首选位置。该页只读取本地文件，不改变值班状态。
