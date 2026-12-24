# 林火录像跨段取样与独立复核

截至 2026 年 12 月 24 日。此次将[原录像库](FIRE_SEALED_COHORT.md)未覆盖的时间和视角纳入补充研究。只使用归档超过 24 小时的公开历史资料。本批与原先的 113 段分开保存，均未获得独立判读结论。**新增符合首烟验收条件的独立火情 0 起。** 不改变现场模型、阈值、训练数据或处置记录。

## 为什么需要跨段

HPWREN 按当地时间每三小时一个文件。若只在一段里取发现前后的画面，临近整点边界的记录可能被遗漏。按 [NIFC WFIGS](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0) 的发现分钟，从前 30 分钟到后 29 分钟各取一张，以原图文件名的实际秒数连接。登记仅供查找录像。判读人员看到的是相对时间和原始画面，首次可见与最后未见由两人分别判定，有分歧再裁定。

| 处理环节 | 可复核结果 |
| --- | --- |
| 选取 | 1,733 条登记，69 个新候选，涉及 90 个原始分段 |
| 取得原始录像 | 83 段共 5,518,159,497 字节，14,933 帧。4 段来源拒绝访问，3 段时钟不满足条件 |
| 形成完整观察窗口 | 64 个不同登记窗口，来自 27 个当地日期、25 个机位。其中 27 个窗口跨文件。5 个无法取得完整时段的候选保留原因 |
| 避免重复劳动 | 同一相机同一时刻只复核一次。四对窗口有交集，去掉 160 次重复取帧，余 60 段、3,680 张。共用录像的登记线索全部保留 |
| 逐帧复核 | 56 段各 60 张，另四段各 61、77、79、103 张。26 处跨文件衔接的前后两张与直接读取原片得到的 JPEG 均逐字节一致 |
| 时间分辨率 | 3,620 个采样间隔为 55 至 65 秒，其中 1,139 个超过 60 秒。须保留首次可见的时间区间，也要单独测量采集、排队、推理和送达时间 |

选取范围限于 2026-09-23 至 2026-12-20 当地 06 至 19 时前，排除已知开发日期、夏令时切换日和旧批次已选登记。按[机位目录](https://www.hpwren.ucsd.edu/cameras/sites.js)选取 1 至 55 公里、方向距视场边缘至少 6 度的固定彩色机位。与原批有同日资料且登记面积小于 1 英亩或缺值时，只保留 25 公里内的选择。候选必须有唯一调度号，排除已知开发编号、近邻冲突及已占用机位日等。没有依据画面或得分选择。

初查 9 个分段的完整三小时时钟存在缺漏。仅当目标窗口每分钟都有唯一原帧且时钟递增、原片帧数与文件名表一致时才恢复。6 个窗口因此保留。按实际时钟索引查找，不补图，不挪动相邻分钟。恢复时核对下载回执、原片摘要、视频内嵌机位及段号。已拒绝的分段不改路径重试。

## 火场、时间与植被

- 原有 40 组在补充同日、跨视角、邻近登记和共同候选的传递关联后归为 34 组。另有 5 组未与旧批关联，共 39 组。新批内部有 16 组，其中 11 组与旧批相连。仅按旧库分组、登记号或视频数相加都会重复。
- 用已核验的三个权重版本时间筛查，整组最早时刻还包括其他潜在火场及补充视角。39 组中 24 组晚于三个权重的最晚公开时间。新批 60 段里，15 段属于新增且较晚的组，3 段属于与旧批关联且较晚的组，42 段尚不满足该时间条件。仍需核查训练、开发、校准接触史和火场身份。
- 用 [CAL FIRE 年度记录](https://incidents.fire.ca.gov/umbraco/api/IncidentApi/List?inactive=true&year=2026)核对。64 条中 57 条有可比名称。按同名、时差至多 15 分钟和距离至多 2 公里找出两条对应线索。[Pico Fire](https://www.fire.ca.gov/incidents/2026/10/6/pico-fire)两部门记录相差 30 秒、约 172 米。[Carancho Fire](https://www.fire.ca.gov/incidents/2026/10/6/carancho-fire)时间相同，坐标相距约 881 米。保留不同位置，不据此确认相机拍到了该火场。
- 以 WFIGS 初始位置、制图位置为中心，分别统计 100、250、500 米范围的 [ESA WorldCover 2021](https://esa-worldcover.org/en/data-access) 像元。两处 250 米内树木像元都至少一半的登记仅 4 条。历史地类不能代表起火当天的地类。
- 对 60 段录像统一按 250 米范围内最多的像元类别分组。多个候选、未定位干扰、制图点超出视野、位置相差超过统计半径或州记录冲突时单列。45 段存在上述歧义，另 1 段两点主类不同。其余 14 段中树木 2、灌丛 4、草地 2、建成区 6。所有组都保留，结果不外推到漳州林场。

### 复查共用录像与同期其他火场

资料保管员可以按登记检索机位，查看录像重叠的起止时间、同方向其他登记和两个位置的差异。入口和核验条件见[火场归属核对](FIRE_REGISTRY_OVERLAP.md)。双人首烟判读完成后，按每条登记自己的原始时间单独核对查看覆盖。保持原盲测分组和两批独立封存。

### 核对航空测绘火场周界

使用 [CAL FIRE 公共周界图层](https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/CA_Perimeters_NIFC_FIRIS_public_view/FeatureServer/0)中 FIRIS、CAL FIRE INTEL FLIGHT DATA 和 USFS 的历史热周界。按加州当地日期，从 2026 年 9 月 23 日到 12 月 20 日，共 59 个多边形。12 个存在几何异常，保留记录、空间关系记为未知。按同日核对所有候选，保留多条登记竞争、边界点和制图早于登记等情形。

两批共 177 条登记、39 组。174 条在查询期内，93 条同日存在候选周界，3 条出现名称或空间线索。两条州登记位置落在同名航空周界内，但联邦初始点和制图点均在周界外。没有一条同时满足三处位置与同名周界相符。保留分歧，未据此增加可验收独立火情。周界反映测绘时刻的范围，无法确定相机朝向、烟羽来源或可见首烟时刻。

在已具备原始两批登记、分组和跨机构元数据的环境安装 Shapely 和 pyproj，依次执行以下命令。下载只提交固定的历史日期和来源筛选条件。快照变化时中止，保留原始存档，复核后另建版本。

    python -m scripts.fire_firis_perimeters "$SNAPSHOT"
    python -m scripts.fire_perimeter_evidence "$ARCHIVE" "$SNAPSHOT" "$OUT"

第一步使用全新目录。第二步离线读取登记元数据，输出到新文件。全程不读取封存照片、预测或判读记录。

## 封存与核验

SmokeyNet、YOLO11n 与双模型时序方案在相同原帧及相同原始时钟上运行。本批 60 段、3,680 个采样时刻均已计算，缺少合格历史画面时记录为不可判断。8 个 CPU 工作进程，约 32 分钟完成计算及另一个进程的整包核对。未解密、未评分。耗时只反映离线处理。

| 本批材料 | SHA-256 |
| --- | --- |
| 取样计划 | `5c7101a64cfbce32369b6d4bbf849ee6c3fdc52d5f994fab431e34d4922eabc6` |
| 录像及时间窗口 | `33a7e93eb6b4c9f8cfabcdf649a83f434139a77bd8cc4890f05320a9b7162c7f` |
| 去重后联合输入 | `d64ddbac8511a2f3a6029436719c5d67beee26e9bae388a1bae048856aa7a7b8` |
| 位置与植被 | `a6d46747d97ba2cdcce55ac9e6a305bc29d9904cfdcfa60d6164e084ce316884` |
| 联合时钟 | `ab9fc7cbc6f3877682a4794d1f91e03b412655bef2ad75312969d74947d3d42c` |
| 三路推理计划 | `98b918bf45d86d5f375f2747d0b238e1eb33e8b2c0bef48d1560045fc59b818a` |
| 总回执 RECEIPT | `ea1c00158da9729a95fad2605157e5158729842fb7fe4b011ca2cd1cd471d781` |

回执用于核验现存结果。另起一轮会使用新的封存目录、密钥与回执。原始影像、私人判读和保管材料不随代码发布。

## 复测

使用 Python 3.12、FFmpeg 和原批同版的离线工具。需要持有既有来源快照、固定权重、地表栅格和私有档案。仓库不分发原片。远端归档可能失效，未凑齐冻结清单时不能当作同一批复测。以下变量指向受限本机目录，保管目录与计算、复核和结果目录分离。

```sh
umask 077
TARGET="$ROOT/跨段火场原始录像-0223"
PRIOR="$ROOT/独立事件与封存推理-0218"
mkdir -p "$TARGET" "$STUDY" "$STUDY/定位核对"
for step in plan fetch recover verify
do
  python -B -m scripts.fire_boundary_archive "$step" "$ROOT" "$TARGET" || exit 1
done
python -B -m scripts.fire_boundary_review check --root "$ROOT"
python -B -m scripts.fire_cohort_inventory "$ROOT" "$PRIOR/版本依据" "$STUDY/联合时钟.json" --boundary
python -B -m scripts.fire_cohort_land "$ROOT" "$PRIOR" --boundary "$STUDY/定位核对"
```

首次建立独立复核库及封存目录时执行以下两条。已有目录直接恢复。旧批次和新批次的复核目录及密钥不能混用。

```sh
python -B -m scripts.fire_boundary_review init --root "$ROOT" --state "$STATE"
python -B -m scripts.fire_blind_commit prepare "$SEALED" "$CUSTODY"
```

独立复核服务只在本机提供。两名判读人和一名裁定人使用各自的口令。备份时使用新目录，验证后再交接。封存计算可在另一个终端运行。

```sh
python -B -m scripts.fire_boundary_review serve --root "$ROOT" --state "$STATE"
python -B -m scripts.fire_boundary_review backup --root "$ROOT" --state "$STATE" --output "$BACKUP"
python -B -m scripts.fire_blind_commit run "$ROOT" "$SEALED" --workers 8 --boundary
python -B -m scripts.fire_blind_release "$ROOT" "$SEALED" "$RECEIPT" --boundary
```

最后一条只核对输入清单和封存回执。当前批次沿用启动时的第 1 版计划。新建的第 2 版额外校验分段与所属录像的对应关系，在建立总索引前发现错放。两版都在获得完整复核后逐条验证原片、顺序和拍摄时钟。新批每一份提交记录都要覆盖首烟后一分钟内的可用画面，保留未知判断。

仅在所有独立判读和分歧裁定完成后，保管方方可运行以下命令。输出同时保留全量视角、三方案共同可判视角、时间分组和地表分组。按视角的比较不能直接用于火场验收。

```sh
python -B -m scripts.fire_blind_release "$ROOT" "$SEALED" "$RECEIPT" --boundary --release \
  --state "$STATE" --custody "$CUSTODY" --destination "$RESULT" \
  --land "$STUDY/定位核对/位置与植被.json" --timing "$STUDY/联合时钟.json"
```

## 来源及限制

Data courtesy of HPWREN, University of California San Diego ([HPWREN](https://www.hpwren.ucsd.edu/)). © The Regents of the University of California. 归档录像按[数据使用条件](https://www.hpwren.ucsd.edu/cc.html)及 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)用于离线非商业研究。仅提取和合并时间窗口，用于独立比较，不接入生产或识别人员。

© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium. [WorldCover v200](https://zenodo.org/records/7254221)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。仅统计地类。

浏览器恢复和跨文件推理的流程验证使用 Grammalidis、Dimitropoulos、Cetin（2017）的 [FIRESENSE](https://doi.org/10.5281/zenodo.836749)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。开发片段经抽帧、分段和重编码，使用受控时钟和预设判读，未写入独立复核库。
