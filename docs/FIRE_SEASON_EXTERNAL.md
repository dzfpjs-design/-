# 多季节固定视角背景序列

本批核对了 37 段未标框原片。36 段通过同背景和历史画面检查，其中 12 段达到 8 分钟。**来源为空标签，不能据此认定无火。** 抽看发现五段有烟羽状区域待辨。所有帧的烟雾真值均保留为未知，不能直接作阴性训练标签、无火台日、真实误报或现场事件证据。

## 实际覆盖

| 用途 | 分组站点 | 拍摄日 | 段数 | 画面 | 三档历史齐备的目标帧 | 单段跨度 |
|---|---:|---:|---:|---:|---:|---:|
| 开发对照 | 4 | 11 | 12 | 359 | 232 | 493–2,971 秒 |
| 保留站点对照 | 3 | 13 | 24 | 238 | 32 | 268–291 秒 |
| 排除 | — | 1 | 1 | 23 | — | 570 秒 |

- 开发覆盖法国 Brison、Marguerite、Croix-Augas 及智利 Gupo。法国材料涵盖当地冬、春、夏，Gupo 为南半球夏季。与以往法国及 Gupo 复核存在相同拍摄日和站点。选择时避开既有清单内相同视角与日期的组合，无法排除同一地区不同镜头关联。
- 外部保留智利 Mostazal、Peumo 与 Tetasur，Peumo 两个编号合并为同一站点。覆盖当地秋季。每段不足 8 分钟，按短段单列。两组在本次划分中没有共用站点或日期。这里的未见指项目先前未用这些原片站点作对照。所有保留段均属于发布者的训练划分，无法排除外部模型已接触，不构成独立训练盲测。
- 排除的法国 Brison-110，2024 年 2 月 23 日 09:18:46 起，未能确认全段同背景。保留原片与排除理由，不切取其中表现较好的片段。
- 目标帧来自重叠的历史窗口，统计单位和独立机位、独立事件不同。时间来自原始文件名，时区未核明。这里的跨度是首尾时间差，帧间最大间隔为开发组 121 秒、保留组 120 秒，只能用于离散画面复核。

## 来源和固定方案

采用 [PyroNear Wildfires2025 数据集](https://huggingface.co/datasets/pyronear/wildfires2025/blob/1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79/README.md)的[视频卷](https://huggingface.co/datasets/pyronear/wildfires2025/blob/1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79/videos/README.md)。数据卡和[作者项目](https://github.com/joseg20/wildfires2025)将数据集标为 [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0)。保留法国 PyroNear、PyroNear-SDIS 和智利 fAIrefighter 归属。代码仓库不分发原图、标注或私有清单。

1. 先查固定视频卷目录，按同一方向、同日、原标签文件存在且为零字节筛选。智利只用来源标为 `_fp` 的目录，转动相机还需方向前缀一致。上游有清空该类标签的工具，此类空标签不等同经逐帧人工核实。只依据文件名、日期、来源分组、拍摄间隔、既有清单和重复检查选择，不以模型分数选点。
2. 在获取原片前将 37 个连续区间、全部成员及分组封存。原始图片连同标签实取 84,992,101 字节，共 620 对。检查了成员长度、CRC 和逐文件 SHA-256。封存时从既有 14,592 个散存 JPEG 中提取同分辨率的 2,146 张，核对文件及解码像素摘要。所取 620 张均为 1280 × 720，无相同画面或既有原图匹配。该检查不能排除重编码等近重复。
3. 以每段第一帧为参照，使用[固定机位背景匹配](../src/generic_agents/smoke_fixed_view.py)逐帧核对，保留整段匹配且末张有完整历史的组。对每个目标，在其前 20–122、123–240、241–440 秒分别找最接近 60、180、300 秒且与目标背景相符的实拍图。只允许不同的既往帧，未补帧、未跨段拼接。
4. 固定清单后，按各段开头、中间、末尾抽看画面，另存逆光或镜头反光、低云雾、树影、道路建筑等视觉提示。Gupo 1 月 27 日、Mostazal 4 月 7 日、Peumo 4 月 8 日和 12 日、Brison 1 月 12 日各有一段需优先辨别烟羽状区域。未据此改分组或标注正负，也没有跟踪人物。采集与核对未运行烟雾模型。

## 私有复核

`GA_FIRE_SEASON_EXTERNAL` 指向已封存目录。使用具备项目 OpenCV、NumPy、Pillow 依赖的环境，默认离线复核。

```sh
export PYTHONPATH="$PWD/src:$PWD"
python -m scripts.fire_season_external "$GA_FIRE_SEASON_EXTERNAL"
python -m unittest tests.test_fire_season_external
```

原始成员缺失时，向第一条核对命令补充 `--archive-root "$EXTERNAL"`，使用既有 [Wildfires2025 视频卷目录](FIRE_EXTERNAL.md)仅恢复缺失成员。已有数据摘要不符时停止，保留原件核查。历史去重快照随私有目录保存，不用新增图片重算旧快照。

`manifest.json` 的 `groups` 存合格段，`excluded` 存排除段。每组 `target_indices` 指向可作目标的 `rows`。目标行的 `history_indices` 依分档由近到远给出同组帧索引。所有索引从零开始。视觉提示以 `key` 和 `start` 关联，只供核查排序。

| 私有清单 | SHA-256 |
|---|---|
| 预选方案 plan.json | `e68c5809709d374da32ad3fadf762eaed11c3dcc8a18175a60048dbb0a602d8f` |
| 原片 files.json | `4d357d64805609e7e6cb33816f0a4034fc2c71d25f34f9ab6ed0bcfce36946ef` |
| 历史去重 prior.json | `a74e4678e54a3db65f87aa09cde21cd936129077c624b3df9c1e5c6cf2bce491` |
| 核对清单 manifest.json | `b2f7d558d0629d974aadae084f47d8934d98a6affda95ba46d67a2c951c86c5d` |
| 视觉提示 visual_notes.json | `5d41c45f9827577753a08374c1c7b95450032d1477891835fb4e1a430f520659` |

## 原权重的离线时序对照

仅对上表中通过背景核对的 36 段运行本地计算。采集库和复算目录相互独立，新结果不修改原始资料、原模型和业务告警。切分、目标及历史索引复用预先核定的清单。每个目标仅能引用该段中时间更早的三个已核对画面。不从目标之后选取背景，也不跨镜头、日期或段落。未审核的响应不能计为误报，未响应不能计为正确排除。

原双模型按各段文件名顺序运行。基线响应按 `follow_up_box` 非空统计，含需跟进的线索。时序方案使用原有 `temporal` 权重、阈值 −0.7169448303222656 与 `spread` 定位。并集保留基线，只有缺少基线框时才增加时序候选。额外候选只在离线结果中计数。没有完整历史的 333 张画面仍计算基线和缓存，但不进入时序对照分母。

| 对照组 | 同一批可比较帧 | 双模型需跟进 | 时序过线 | 并集需跟进 | 额外候选 |
|---|---:|---:|---:|---:|---:|
| 开发 | 232 | 6 | 83 | 83 | 77 |
| 保留站点 | 32 | 4 | 11 | 11 | 7 |
| 合计 | 264 | 10 | 94 | 94 | 84 |

在相同的 264 个目标上，时序补查将待复核帧从 10 个增加到 94 个。84 个新增候选中，20 个来自抽看时标了烟羽状区域待辨的档案，另外 64 个来自其他档案。抽看只覆盖了每段的三个时刻，不能代替逐帧审核。法国三个开发站点合计 111 张目标帧，原基线均未触发，时序新增 52 张。没有对应烟雾真值，当前只可判断复核工作量上升，不能据此开启生产告警。

在包括历史参照在内的全部 597 张画面上，双模型共返回 39 个跟进框，其中 20 帧有告警标志。这里统计的是历史图像上的单帧输出，未发送通知或创建业务事件。

### 数据复用及恢复

- `inputs.json` 包含按段和顺序排列的 `frames`、按组区分的 `split` 和历史引用摘要。每帧保留 `group`、`site`、`digest`、`file`、`stamp`、`size`。时钟只供同段计算相对间隔，不推断时区。原片文件名相对于采集目录。
- `refs.json` 按相同次序保存 `key` 与 `refs`。有历史时，引用为近、中、远三个原片摘要。缺少历史时保留空列表。复用时必须直接读取这些引用，避免按默认时间中心重新选帧。
- `cache/<digest>.npy` 以原有 [特征提取程序](../scripts/fire_feature_maps.py)生成，形状为 21 × 33,600，精度 float16，含 4 个位置通道、1 个分类分值和 16 个特征通道。`cache/<digest>.json` 记录特征摘要、几何和本次方案摘要。历史差分使用 3 个原始缓存即时计算，不把未来画面写入特征。
- `reference.json` 保留原双模型输出，`predictions.json` 保留历史引用、时序候选与原基线，`report.json` 按分组和段落汇总。恢复时重新运行同一阶段。单帧特征和整段检测各有检查点，尚未封存的段从该段首帧重放以恢复时序状态，已存在的不同结果拒绝覆盖。

在原图、已固定模型目录和独立输出目录可用时，分别使用 ONNX 及 Torch 环境复核。原始权重与前述私有清单由既有环境提供，单阶段最多使用 4 个计算线程。

```sh
export PYTHONPATH="$PWD/src:$PWD"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 MKL_NUM_THREADS=1
"$GA_SMOKE_PYTHON" -m scripts.fire_season_transfer capture "$GA_FIRE_SEASON_EXTERNAL" "$FEATURE_MODELS" "$GA_FIRE_SEASON_TRANSFER"
"$TORCH_PYTHON" -m scripts.fire_season_transfer predict "$GA_FIRE_SEASON_EXTERNAL" "$FEATURE_MODELS" "$GA_FIRE_SEASON_TRANSFER"
"$TORCH_PYTHON" -m unittest tests.test_fire_season_transfer
```

按本批环境重启采集阶段后，36 个段落的检查点均能恢复，基线结果摘要相同。六项测试覆盖不采用未来帧、跨组引用拒绝、输出防覆盖、597 份缓存及汇总复算。

| 复算产物 | SHA-256 |
|---|---|
| 图像和方案 inputs.json | `f1a8abc67521ee4d91c1f96fcf106c98a3f2a8adcff32b8b308ffaba5a7844cc` |
| 历史引用 refs.json | `2682c4d0b1ba5cb72c5db2b8b26a73f43d874a0dd0e3b6abe54734dc4298124c` |
| 双模型 reference.json | `84a39d7d440e437beea4a3b63f7bd1a006e35ed7c35c5d2e7b346fdf87aa407a` |
| 时序候选 predictions.json | `a87f4903083414e284c63f49d9a3f2084f8aeeee47f1e1ea3b0e3dc243fa2691` |
| 汇总 report.json | `a2ccd77e2ea1816036b2ba4a05d2b7a46800dba33a8fd093122efc3f4b7bd674` |
