# 林区历史录像的独立复核

本批新增两段一小时的历史录像，可供独立判读。共 120 个实拍时刻，SmokeyNet、YOLO11n 和双模型时序方案已在相同输入上离线计算并封存。两段都没有人工首烟结论。**新增可验收独立火情为 0**。不将它们加入旧批次的独立事件数、现场警情、无烟台日或训练集。

## 选片和缺口

1. 从 [WFIGS 登记服务](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0) 按编号核对两段时间范围内的 3,959 条登记，含前置核查期。选片限太平洋当地 2026 年 7 月 22 日至 9 月 22 日，以及 12 月 21 至 22 日的 6 时至 19 时前。登记时刻只用于取前后各半小时的影像。
2. 剔除时段外 2,397 条、编号或状态异常 101 条、历史关联 813 条、与既有火点时空接近 3 条、缺少合适机位 380 条。按日优先选择同视野干扰少、初报与制图位置相近、地形遮挡较小且有树木覆盖的候选，另有 234 条未入选。选片先于任何推理。每日一段只是取样约束，不能证明事件独立。
3. 用[机位目录](https://www.hpwren.ucsd.edu/cameras/sites.js)核对两个位置均在视场内，保留边缘余量。用 [ESA WorldCover 2021](https://esa-worldcover.org/en) 统计 250 米范围内的主要地表类别，按[既有地形计算方法](FIRE_CAMERA_RELIEF.md)取 10 米相机假设高度的中心剖面。这些只用于排序，不能代替现场可视性或当年林分核实。
4. 31 个日期共涉及 46 个三小时文件，源站拒绝其中 43 个视频文件的访问。对拒绝记录保留原回执，不换路径重试。已取回 3 个原文件，共 157,334,064 字节。29 个窗口缺少原片，保留缺失状态。其余两段按原始拍摄时钟选取，缺帧、重复分钟或内容校验异常均不能用邻近帧补齐。

## 归属和时效

| 采样月份 | 两位置的主要地表 | 连续间隔超过 60 秒 | 最长间隔 | 30 天内同视野其他待核登记 |
| --- | --- | ---: | ---: | ---: |
| 9 月 | 树木 | 5 / 59 | 62 秒 | 7 |
| 12 月 | 建成区 | 16 / 59 | 61 秒 | 46 |

两段在原有一天窗口内均无同方向其他登记。把回看范围延伸至 30 天，分别用初报点和制图点核查，发现上述登记均缺少可信的扑灭时间。12 月的 46 条中有 11 条也曾列入历史排除清单。它们只代表需要核对的来源，不能据此推断火仍在燃烧。更早的遗留火场和州界外记录仍可能遗漏。登记记录与地表类别均不得展示给初次判读人员。

9 月原片早于 YOLO11n 已核对的公开版本。12 月原片晚于三套权重，但缺少独立烟源证明。不得拿登记时间代替首次可见时刻，也不得把相机取样时差当成实际告警延迟。参见[旧批次的权重时间与确认规则](FIRE_SEALED_COHORT.md)。

## 资料保管与复测

沿用旧批次的 Python 3.12 运行库及固定本地权重。保管人准备独立的私有目录，禁止把归档、复核口令、模型输出或解封材料放进仓库。下例使用仓库外的绝对路径，ROOT 指研究资料根目录，BATCH 指本批目录，CUSTODY 为另行保管的新目录。封存和复核不共用凭据。

```sh
umask 077
mkdir -p "$BATCH/archive" "$BATCH/registry"
# 仅首次取数。动态登记源可能已修订，复测应使用原快照。
python -m scripts.fire_summer_registry "$BATCH/registry"
python -m scripts.fire_summer_intake "$ROOT" "$BATCH/archive"
python -m scripts.fire_summer_intake "$ROOT" "$BATCH/archive" --fetch
python -m scripts.fire_summer_intake "$ROOT" "$BATCH/archive" --catalogue
python -m scripts.fire_summer_audit "$ROOT" "$BATCH"

INVENTORY=7682793436bba292b275da3caedd566244ef777966ad36749ab6e45741f15a42
RECEIPT=deb4244bbd7230b84d9a03bcac76c5c9029e098d0d22ee6e5a339af93e8fa8c2
python -m scripts.fire_summer_review check --root "$BATCH/archive" --inventory-sha256 "$INVENTORY"
python -m scripts.fire_summer_review verify --root "$BATCH/archive" --inventory-sha256 "$INVENTORY" --sealed "$BATCH/三路封存" --receipt "$RECEIPT"
```

登记快照固定为 `4e383e339f61ed3fc31bb409de8bfe8e25a7e386671ea2a9ccc6a1980e2a46d2`，选片计划固定为 `cfb5ab7cca555df9f0b3b93ceeb0fbfb99b5ea26c0939b8f02b6ada4d3e28dc1`。原始回执必须由保管方另行核对。验证使用原封存包。新建隔离试验时，先用 `scripts.fire_blind_commit prepare` 准备新的封存和保管目录，再用 `scripts.fire_summer_review run` 指定输入清单、模型目录、封存目录和工作进程数。新密钥会产生不同回执，不能替代原回执。恢复原计算时保留原目录，程序核对已完成的包，仅处理缺失项。

复核人使用同一个本机服务和各自独立的口令。只在新建时运行 init。恢复时对备份目录运行 serve，并使用备份的新口令。

```sh
python -m scripts.fire_summer_review init --root "$BATCH/archive" --inventory-sha256 "$INVENTORY" --state "$BATCH/独立判读"
python -m scripts.fire_summer_review serve --root "$BATCH/archive" --inventory-sha256 "$INVENTORY" --state "$BATCH/独立判读"
python -m scripts.fire_summer_review backup --root "$BATCH/archive" --inventory-sha256 "$INVENTORY" --state "$BATCH/独立判读" --output "$BACKUP"
```

两名复核人分别判断可见烟雾、未见烟雾或无法判断，标出首次可见时刻和位置。分歧留给第三人裁决。全部完成后才允许保管人在隔离环境运行以下命令。输出按相同画面及时间区间比较三种方案，训练重叠、来源归属及现场验收资格另行核定。

```sh
python -m scripts.fire_summer_score --root "$BATCH/archive" --inventory-sha256 "$INVENTORY" --state "$BATCH/独立判读" --sealed "$BATCH/三路封存" --receipt "$RECEIPT" --custody "$CUSTODY" --target "$RESULTS"
```

已用独立构造录像在 Chromium 中检验跨文件取帧、草稿、刷新、身份隔离、重启及备份恢复。分歧处理和评分使用合成记录。真实两段只验证至拒绝未完成判读的提前评分，未解封。

## 来源和使用边界

Data courtesy of HPWREN, University of California San Diego ([HPWREN](https://www.hpwren.ucsd.edu/)). HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools.

仅使用历史档案开展隔离研究。商业接入、实时取流和资料分发须分别核对[提供方使用条件](https://www.hpwren.ucsd.edu/cc.html)。本次没有对接现场设备或更换在线模型。
