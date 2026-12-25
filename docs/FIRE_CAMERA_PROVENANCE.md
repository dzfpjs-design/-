# 森林防火录像的来源重合与双机位复核

## 复核顺序

[第二批](FIRE_CAMERA_FOLLOWUP.md)原有 9 段录像，7 段与公开训练目录或本地评测记录重合。补读设备条后恢复了 3 段、243 帧。现在共有 12 段、11 个候选事件组。优先核对尚未发现上述重合的 4 组。**已核定的独立首烟事件仍为 0 起。** 所有录像仅作隔离判读。模型未取得访问权限，现场值守与训练策略没有变化。

| 事件组 | 复核时可用的线索 | 仍需确认 |
|---|---|---|
| Jasper | 两台设备，各 74 帧，显示时间重合约 168 秒。两套登记号与烧毁区编号可互查，两个登记点都落在过火范围内。 | 两台设备的时差、当年朝向和烟羽是否同源。登记后仅余约 27 秒、34 秒。两个机位合计最多一场。 |
| Prater | 一段 667 帧。两套登记都能对应同一烧毁范围。 | 两个登记点在边界外约 9 米和 12 米。地方资料与火情登记给出的面积为 2,816 英亩，制图为 1,575 英亩。保留差异。 |
| Mogul | 一段 334 帧。当地消防记录在 14:08 出动，早于 14:11 的登记时间。 | 录像中的站名与观测方向、实际最早可见时间。公开目录中带 Mogul 的另一段抽帧显示 6 月 6 日，候选事件为 8 月 23 日，不能按地名合并。 |
| Constantia | 补读 95 帧，连续约 227 秒。 | 事件编号仅部分吻合。机位朝向、时区和火场边界仍待核实。 |

登记时间仅用于寻找连续录像。出动、发现、首次可见和模型报警是四个不同时间。不得把画面里的本地时钟直接转换成已校准 UTC。复核员只看匿名画面和相对时间，保管人单独查阅来源关系。资料不得用于判定当前火情。

## 交叉核查

- [Project X](https://archive.org/details/smokenet-projectx) 的 490 段目录记录沿用既有 330 个分组。与 [NeMo 论文](https://www.mdpi.com/2072-4292/14/16/3979)对应的[公开目录](https://www.kaggle.com/datasets/werus23/nevada-smoke-detection-data)第 1 版逐组比对，移除帧编号、大小写与标点差异。同组任何一段同标题都保留风险。330 组中 206 组命中，第二批 49 组中 33 组命中。不同标题仍可能来自同一火情。
- 根据事先固定的标题范围核对 47 张图片的设备时间。两种读法均得到相同显示值。40 张能在同标题录像中唯一匹配到百分之一秒。其余 7 张属于另一个日期的同地名对照。图片文件名的帧号与原片索引可差一帧，本次不按帧号或近邻时间补配。
- 5 段与公开训练目录同标题同时刻，共 33 张，15 张时间落在复核区间。James Loop 10 张、Rifle 4 张、Indie 1 张。另两段 Raven、Haystack 的重合时刻处于区间外，仍按事件组隔离。不能据此断言某个模型使用了这批图片训练。
- Coleman 和 Old 395 共 7 张同标题同时刻的图片曾在本地使用当前两份检测权重进行开发评测。原评测摘要逐批核对，分数不参与选样。未发现重合时仍需核对所有外部权重的完整训练来源。
- [美国林务局火情档案](https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_FireOccurrenceCurrentEdition_01/MapServer/0)中 2,814 条候选记录与 2017 至 2020 年三州 487 条 [MTBS 过火范围](https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MTBS_01/MapServer/63)核对。49 组中 9 组可按 IRWIN 和 MTBS 两个编号关联，6 组两个点都在范围内，3 组都在范围外。所用档案可能共享上游数据。制图时的边界不能当成起火瞬间范围，保留原有时间、位置、复合火场等冲突。
- 使用 [CalOES 站表](https://services.arcgis.com/BLN4oKB0N1YSgvY8/arcgis/rest/services/CalOES_California_Webcams/FeatureServer/0)的候选位置及 [Copernicus 地表高程](https://copernicus-dem-30m.s3.amazonaws.com/readme.html)，按[既有方法](FIRE_CAMERA_RELIEF.md)沿线计算。机位水平偏移 30 米、事件位置偏移 150 米、架高 5 至 30 米等均为敏感性试算。相机显示的 X、Y、Z 只用于识别位置变化。Slide 山顶[当年有两台相机](https://www.unr.edu/nevada-today/news/2017/alerttahoe-readies-for-2017)，同一坐标不能推定镜头相同。地形结果不阻断烟雾告警。
- [消防月报第 27 页](https://tmfpd.us/wp-content/uploads/2020/07/2017-12-05-bofc-agenda-backup.pdf#page=27)和 [Sparks 灾害减缓计划](https://www.washoecounty.gov/em/files/PDFs/Hazard%20Mitigation%202020/Sparks_Jurisdiction%20Annex.pdf#page=17)只供事件归属核查。

Produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA. All rights reserved.

## 离线复算

保管人使用已校验的历史资料。BASE 为第二批私有目录，ID 和 BANK 沿用第二批定义。NEMO 为原验证图片目录及评测存档，AUDIT 为本轮私有核对目录。时标目录内保留来源清单、收件摘要与校验图片。高程、火场子目录保留原始瓦片和登记页、几何及其摘要清单。缺少或改变任何必需输入时停止该步。仅首次取得相应 40 张公开图片时对 prepare 使用 --download。未取得商业训练和再分发许可。本轮使用 PyAV 16.1.0、Pillow 11.3.0、NumPy 2.5.3、rasterio 1.4.3、pyproj 3.7.2、Shapely 2.1.2 和 Apple Vision。

~~~sh
umask 077
export PYTHONPATH=src:.
swiftc -O scripts/fire_projectx_stamp.swift -o "$WORK/reader"
set -- "$ID" "$NEMO" "$BASE/独立判读/plan.json" "$BANK" "$BASE/核定时标" "$AUDIT/时标"
python -B -m scripts.fire_projectx_exposure prepare "$@"
find "$AUDIT/时标/cells" -name '*.png' | LC_ALL=C sort | "$WORK/reader" > "$WORK/read.txt"
cmp "$WORK/read.txt" "$AUDIT/时标/read.txt"
python -B -m scripts.fire_projectx_exposure audit "$@"
python -B -m scripts.fire_projectx_burned "$AUDIT/火场" "$BASE/跨库" "$AUDIT/过火范围.json"
python -B -m scripts.fire_projectx_relief "$BASE" "$AUDIT/高程" "$AUDIT/地形核对.json"
python -B -m scripts.fire_projectx_supplement extract "$BASE" "$AUDIT"
find "$AUDIT/补读" -name '*.png' | LC_ALL=C sort | "$WORK/reader" > "$WORK/补读.txt"
printf '%s\n' "$AUDIT/重读.png" | "$WORK/reader" > "$WORK/重读.txt"
cmp "$WORK/补读.txt" "$AUDIT/补读.txt"
cmp "$WORK/重读.txt" "$AUDIT/重读.txt"
python -B -m scripts.fire_projectx_supplement verify "$BASE" "$AUDIT"
python -B -m scripts.fire_projectx_supplement prepare "$BASE" "$AUDIT"
python -B -m scripts.fire_projectx_relief "$BASE" "$AUDIT/高程" "$AUDIT/补录地形核对.json" --supplement "$AUDIT/补录计划.json"
~~~

补录保持原第二批的时间筛选条件，排除同组已入选或有标题重合的记录。逐帧核对设备文字和两种亮度下的变化。一次时钟识别把小数点读成冒号，另行放大该时间格复读。有效时间有矛盾时拒绝入队。原件的设备条不进入审核画面。已保存的原两批复核记录不会重排。

~~~sh
python -B -m scripts.fire_blind_server check --root "$AUDIT/补充判读" --collection projectx-supplement
python -B -m scripts.fire_blind_server export --collection projectx-supplement --root "$AUDIT/补充判读" --state "$STATE" --provenance "$AUDIT" --output "$NEW_FILE"
~~~

第二批使用 projectx-followup 和对应的原库。补录使用单独的复核库、密钥和备份。仅保管人导出时可关联来源。普通导出、登录、草稿和复核员的工作顺序不变。未做逐图比对的补录保持未知，禁止将空值转为零。
