# 森林防火首烟定位复测

## 结论

新模型适合继续研究弱烟位置，尚不能发布。25 组有烟羽标注的日期与视角组合中，现有方案有 11 组定位命中，增加单尺度补查后有 14 组。档案起点前的提示帧也从 12 增至 33。首分钟有框的 5 组中，仅 1 组定位命中。每组多次出现只算一次命中。

### 材料和边界

见[原片与时间核对](FIRE_FRESH.md)。新日期 11 个、机位日期组合 27 组、701 张原始照片。仅 25 组有框。191 张有框，其中 2 张含多个框。档案零点至第 60 秒有 44 张，只有 9 张有框。417 张零点前画面作对照，92 张缺失标注及 1 张跳过画面不作负样本。档案零点与人眼首次能分辨烟雾的时间可能不同。时间不连续，所列提示帧数不能折算为台日误报。

新日期不保证新机位。22 组在历史档案有同视角，预训练模型接触过哪些原片无法完全审计。项目自训方案先确定权重和阈值，再以无标注输入预测，合并结果后才读新批标注。对比器以同一时间顺序输入，按各自原有门限输出，报警、补查、位置和分类单独计数。缺历史帧和配准失败保留在全量分母。另输出限定可用画面和共同可用画面的对照。

### 训练与策略

- 固定视角，按约 1、4、12 分钟向前取不同历史帧，时间容差分别为 90、90、180 秒。对位后构造 1024 × 672 × 12 特征。全卷积网络直接预测位置热图、中心偏移和宽高。检测器没有出框时也可工作。
- 14 个训练站点，另 3 个验证站点。训练包括 76 个首分钟正例帧、258 个后续正例帧及 1,828 个此前的帧。40 轮中验证选择第 24 轮。验证中只有 19 个正例和 155 个前置对照，不能充分覆盖难例。单尺度和多尺度分别按验证结果扩框 1.75 和 2 倍。
- 历史 22 组用来研究相对最近 600 秒背景分数的变化和重复抑制。该批首分钟命中从 1/20 提高到 5/20，前置提示从 13 帧增至 24 帧。迁移到新日期后没有复现首分钟增益。
- 补查方案保留原方案给出的框，仅在没有框时补充。覆盖中心指预测框包含任一标注框中心。定位命中要求交并比至少 0.5，过大的框可能覆盖中心却不合格。

| 新日期方案 | 有响应组 | 覆盖中心组 | 定位命中组 | 首分钟命中组 | 零点前提示帧 |
|---|---:|---:|---:|---:|---:|
| 主检测 YOLO11n | 10 | 10 | 8 | 0 | 4 |
| 辅助检测 YOLOv8s | 15 | 15 | 13 | 0 | 0 |
| PyroNear YOLO11s | 11 | 11 | 9 | 1 | 17 |
| 原双检测方案含补查 | 14 | 14 | 11 | 0 | 12 |
| 单尺度补查 | 24 | 24 | 14 | 1 | 33 |
| 多尺度补查 | 23 | 23 | 13 | 1 | 21 |
| 自适应补查 | 18 | 18 | 11 | 0 | 16 |
| 时序 ViT | 16 | — | — | — | 0 |
| Sage SmokeyNet 网格 | 20 | 19 | — | — | 31 |

未参加本次训练和验证的站点中有 9 组存在标注。原方案命中 3 组，两种尺度均命中 5 组。142 张前置对照的提示帧分别为 0、6 和 4。时序分类不输出精确位置。网格法具备时间配对条件的画面为 621 张，首分钟覆盖中心 2 组。

### 查看结果后进行的诊断

单尺度定位覆盖标注中心时，框面积与最高交并比标注框的比值中位数为 5.77。按验证时的扩框因子反向收缩，组合方案的命中从 14 增至 18，首分钟仍为 1 组，前置提示仍为 33 帧。另一种更简单的方案只由第二检测器补查，命中 15 组，前置提示 12 帧，首分钟未命中。这些结果只用于选择下一次试验，不能更改原始成绩。

下一次优先验证新火情的首分钟，纳入云、雾、逆光、雨后蒸腾、道路扬尘及无火连续窗口。独立核实起烟时间，缺帧与未定标注分别计数。未覆盖真实台日、实地延迟和长期故障恢复前不得启用自动调度。

## 复测顺序

以私有材料根目录 R、独立的特征目录 P 为参数。需要原始档案、[基线模型](FIRE_BENCH.md)、SmokeyNet 及对应运行环境。训练和推理使用 PyTorch、OpenCV、NumPy，参考检测使用项目 ONNX 环境。样本、权重和生成的网页不进入仓库。不同训练环境使用新目录，保留已有权重与决策摘要。

```sh
export R P
python -m scripts.fire_plume_inputs "$R" "$P" valid train timeline --workers 8
python -m scripts.fire_plume_train "$R" "$P" "$P/dense" --device mps
python -m scripts.fire_plume_predict "$R" "$P" "$P/dense" valid --device mps
python -m scripts.fire_plume_predict "$R" "$P" "$P/dense" timeline --device mps
python -m scripts.fire_plume_results "$R" "$P" old
python - <<'PY'
from pathlib import Path
from os import environ
from scripts.fire_onset import read
from scripts.fire_plume_inputs import build
from scripts.fire_plume_policy import INPUTS
src = Path(environ["R"])/"新增序列/hpwren"
build(src, read(src/"inputs.json", INPUTS), Path(environ["P"])/"fresh", 6)
PY
python -m scripts.fire_plume_replay "$R" "$P/reference" detectors --workers 3
python -m scripts.fire_plume_replay "$R" "$P/reference" grid --workers 5
python -m scripts.fire_plume_predict "$R" "$P" "$P/dense" fresh --device mps
python -m scripts.fire_plume_results "$R" "$P" fresh
python -m scripts.fire_plume_check "$R" "$P"
```

完成[过火范围复测](FIRE_PERIMETERS.md)后执行 `python -m scripts.fire_plume_gallery "$R" "$P"`。在本地打开“火情影像复核.html”，可切换逐帧影像、人工标注及两期卫星图层。网页仅查看本机资料，保持原始文件的相对位置。未连接工作区或现场告警。
