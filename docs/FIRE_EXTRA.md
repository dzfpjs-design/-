# 远景首烟能否在一分钟内被发现

## 本轮决定

继续保留现有报警线。新增的小范围疑点只供离线复核。四个新提示中，Lonestar 的提示先于同一位置的报警 61 秒。其余三处均缺少同位置的后续报警，且没有可用的独立烟框确认。20 段干扰视频中，合并相近提示后需要复核的时段从 30 个增加到 51 个。直接发布会增加值班员工作量。

本轮没有更新模型权重或修改工作区。原图、回放、得分和对照页只留在本地，不产生现场记录。

## 证据范围

[FIgLib 目录](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/index.html)还包含日期后使用短横线和点分时刻的序列。补读 69 个旧规则未覆盖的目录，排除非目标类型和黑白画面，得到 46 个彩色候选。每个机位每天保留首组，得到 30 天、21 个站点、30 个机位方向、42 组、952 张原图。保留缺帧。与原有摄像头资料按日期和原图摘要核对。只有 10 组来自未见过的 9 个方向，只有两个站点是新站。无法排除公开模型预训练重叠、跨日同一火场或其他来源的日期重合。下一轮调参不能再把本轮数据算成新盲测。

[档案说明](https://www.hpwren.ucsd.edu/FIgLib/)以可见烟羽出现时刻编制文件名。以该时刻为零，取前 730 秒至后 610 秒，5 组缺少恰好在零秒的照片。起点前 494 张早于负一秒，另有 1 张落在负一秒，按既有一秒误差带单列。0 到 60 秒共 62 张，包含两端。没有独立逐帧裁定的首个可辨时刻。下表只统计出现响应的组数，不能据此估计真实火情检出率。

用[机位表](https://www.hpwren.ucsd.edu/cameras/sites.js)、[WFIGS 事件记录](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)、[加州历史火场边界](https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/California_Historic_Fire_Perimeters/FeatureServer/0)与州公开通报交叉核对。联邦查询返回 4,262 条，18 组可关联 12 个候选事件。3 起、4 个视角的州与联邦事件身份字段相符。Lonestar 缺少对应公开通报，[Border 32](https://www.fire.ca.gov/incidents/2022/8/31/border-32/) 和 [Bunnie](https://www.fire.ca.gov/incidents/2023/8/9/bunnie-fire/) 的记录时刻有差异。三起初始点均在记录的火场边界之外。全部保留冲突。本轮没有新增通过严格核验的独立首烟事件。既有卫星火灾记录不计入视频事件。

## 同一画面上各方案的表现

检测器按原图经 H.264 独立关键帧解码、网关等比缩图和 JPEG 编码后的同一画面评测。常规画面的外框上限为 1280 × 720。YOLO 独立检测线为 0.5。PyroNear 时序方案使用最多 20 张截至当前的画面及 YOLO11s 候选。每个视角清空历史，按时间递增推理，分块重启时回读至多 32 张。事件名称、零点与交叉核对结果只用于评分。

| 方案 | 0 至 60 秒 | 排除该方案提前响应后 | 0 至 600 秒 | 起点前已有响应 |
|---|---:|---:|---:|---:|
| 主模型 YOLO11n 报警 | 1 | 0 | 14 | 2 |
| YOLOv8s 独立检测 | 0 | 0 | 24 | 0 |
| YOLO11s 独立检测 | 0 | 0 | 20 | 0 |
| PyroNear 时序响应 | 0 | 0 | 25 | 1 |
| 现有报警及各类复核提示 | 5 | 0 | 28 | 8 |
| 新增小范围疑点 | 4 | 4 | 9 | 2 |
| 现有及新增合计 | 9 | 4 | 30 | 10 |

按 12 个候选事件合并机位，采用最早档案起点。较晚机位不能重置计时，其自身起点前的提示也不能算命中。排除之前已有响应后，主模型首分钟为 0 个，合并提示为 1 个。10 组新机位方向中，主模型十分钟内均无报警，新增提示在首分钟出现 1 组。

- Lonestar 第 59 秒出现小范围疑点，主模型得分 9.1%，辅助得分 3.7%。第 120 秒报警框覆盖此前疑点中心。
- Bunnie 零秒主模型已有报警，起点前另有 12 张报警。辅助模型关注的另一处位置不能据此确认。第二机位的零点晚 74 秒。
- Border 32 主模型首次报警在第 480 秒。

本机双检测器及画质处理耗时中位数为 39 毫秒，第 95 百分位为 55 毫秒。40 张触发第二尺度，额外耗时中位数约 26 毫秒。YOLO11s 和时序模型顺序运行合计中位数为 358 毫秒。此处不含采集、排队、转码、通信和人工响应，不能外推并发能力。

## 疑点筛选与干扰负担

旧开发集 26 张早期可见帧中有 5 张通过两种尺度的空间筛选，5 张中心在标注框内，仅 2 张交并比达到 0.5。该结果用于形成假设。新样本推理前已固定以下规则。

1. 只处理细节可用、无既有报警和提示的画面。两模型均须给出占画面不超过 0.25% 的框，交并比至少 0.25。
2. 从同一解码帧等比缩至 1280 × 1280 范围内。两个模型在较大画面也要重合，各模型跨尺度之间同样要重合。不同尺度来自同一帧，不能作为独立观测。
3. 若过去 2 至 12 分钟已两次在同一位置出现小框重合，则不额外提示。整个过程不增删既有报警。
4. 成绩冻结后，另查其后 300 秒的同机位报警框是否覆盖原疑点中心。只用于回看，不回填报警时刻，未使用未来画面作预测。未校正云台移动和烟羽漂移。

| 资料 | 画面数 | 主模型报警帧 | 新增提示帧 | 原复核时段 | 合并后时段 |
|---|---:|---:|---:|---:|---:|
| Boucher Hill 连续两天 | 2,880 | 67 | 4 | 22 | 24 |
| 雾天 10 段 | 1,800 | 8 | 18 | 13 | 25 |
| 其他无火对照 10 段 | 1,800 | 19 | 16 | 17 | 26 |

同段相邻提示间隔大于 300 秒另计一段。连续两天使用真实采样时钟，有 1 处新增提示在 240 秒后被报警框覆盖。该机位出现在开发资料中，两天内是否发生火情未逐一确认。[GWFP v4](https://www.kaggle.com/datasets/emadeldeenhamdan/wildfire/versions/4) 沿用[干扰片段选择规则](FIRE_PATCH_VISIBILITY.md)，片内每帧按相对 60 秒重放。34 处新增提示中没有同位置后续报警。不能用这些时段换算每台日误报数。

旧干扰记录早于画面下部局部清晰判定。按原始图像复算该判定，单独调整可用性及可见提示框。原报警、弱提示标记、跟进结果和分数逐帧比对，任何不一致都会停止。270 张第二尺度画面已复查源视频时间戳、常规画面和大图摘要。

## 本地复核

打开生成的「首烟核对.html」。可切换 42 个视角、循环查看 4 处早期疑点和 4 处值守对照。点选主图固定位置，右侧显示前一帧、当前帧和后一帧。点击模型名可改用相应检测框中心。同位置出现后续报警时可以直接跳转。所有秒数按当前机位计算，事件合并计时另见评分文件。此页只读，刷新保留所选机位、时刻和位置。

### 复测条件

沿用已有私有归档、公开数据快照、本地权重和已核验的时序模型软件包。运行目录为平台根目录，Python 搜索路径包含项目和 src。解码环境使用 PyAV 16.1、Pillow 11.3，推理环境使用可运行 CoreML、ONNX Runtime 和时序模型的 Python。两个环境的依赖分别加载。联网取数需要显式选择下载参数。目录、权重、模型代码或上游快照变化时建立新版本。

```sh
out="$root/独立首烟时序-1219"
clips="$root/早期烟羽白化-1218"
fog="$out/fog_v2"
"$decode" -m scripts.fire_extra_source "$root" "$out" --fetch
"$decode" -m scripts.fire_extra_incidents "$root" --download
for part in new days
do
  "$decode" -m scripts.fire_extra_inputs "$root" "$out" "$part"
  "$infer" -m scripts.fire_extra_replay "$root" "$out" "$part"
done
"$infer" -m scripts.fire_extra_fog normal "$clips" "$fog"
"$decode" -m scripts.fire_extra_fog export "$clips" "$fog"
"$infer" -m scripts.fire_extra_fog report "$clips" "$fog"
new_pin=$(shasum -a 256 "$out/runs/new/index.json" | cut -d' ' -f1)
days_pin=$(shasum -a 256 "$out/runs/days/index.json" | cut -d' ' -f1)
fog_pin=$(shasum -a 256 "$fog/result.json" | cut -d' ' -f1)
"$decode" -m scripts.fire_extra_audit "$root" "$out" "$new_pin" "$days_pin"
"$decode" -m scripts.fire_extra_view "$out" "$new_pin" "$days_pin" --fog "$fog" --fog-pin "$fog_pin"
"$browser" tests/fire_extra_browser.py "$out/首烟核对.html"
```

推理耗时保存在分块内，新运行的摘要会变化。复查本次归档时使用以下固定摘要，先校验再读取。测试文件中的三个可选环境变量分别指向原始归档根、干扰片段目录和本次结果目录。缺少这些数据时，合成样例只能验证规则。

| 记录 | SHA-256 |
|---|---|
| 42 组分数索引 | `a602b2b891fb9f085c29c23776452ee1dd04aec9ef746ecd18fcf02b5a580c12` |
| 两日分数索引 | `1e6297c2d1a2042017692600b236fd668323ee5356c6198c810a466143bd9479` |
| 干扰片段 | `e1907c4b68f803b912dfb601c7c0d111d964d6a626d5eaddef813f140811192e` |
| 结果 | `744ee1c12f66bdeb62b12989fa8aa12aa7d269683404fa72a064a3ef158f7b4c` |
| 逐位置后续比对 | `75dd5726a226cdf9e6a463d36a7f9895e71158ceeba5a5cac5a44ba6224c3205` |

### 资料署名

Data courtesy of HPWREN, University of California San Diego ([HPWREN](https://www.hpwren.ucsd.edu/)). [数据使用及署名](https://www.hpwren.ucsd.edu/cc.html)。FIgLib 来源见 Dewangan 等，2022，[FIgLib & SmokeyNet](https://doi.org/10.3390/rs14041007)，Remote Sensing 14(4), 1007。

> HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools.
