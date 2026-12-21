# 卫星火场复核中的云况与时效

## 值守结论

保留原有告警。不能把有云直接作为排除火情的条件，也不能等云图生成才发出提示。复核页支持按云况筛选、查看同次云概率和云图生成用时。历史图像与掩膜仅在离线复核页相遇，工作台的现场事件、训练、阈值、调度及派单均未改变。

对[已有火场复测](FIRE_NSW.md)后两个火季的 387 个位置与扫描时次组合，逐点核对 129 份[NOAA 葵花八号、九号云产品](https://registry.opendata.aws/noaa-himawari/)。319 个原本可评的观测点全部找到同次同格资料。另 68 个点仍无法评分。云况采用产品的四档分类，见[算法说明](https://www.star.nesdis.noaa.gov/goesr/documents/ATBDs/Enterprise/ATBD_Enterprise_Cloud_Mask_v1.2_2020_10_01.pdf)。云图与热红外资料都来自同一台仪器，不构成独立地面结论。

| 类别 | 总数 | 可评分 | 现行提示 | 连续偏热提示 | 无法评分 |
|---|---:|---:|---:|---:|---:|
| 登记野火 | 116 | 91 | 5 | 19 | 25 |
| 计划烧除 | 92 | 80 | 1 | 29 | 12 |
| 周边对照 | 179 | 148 | 0 | 1 | 31 |

- 72 个连续偏热规则没有提示的野火点中，57 个晴、4 个可能晴、4 个可能有云、7 个有云。有提示的 19 个点也有 2 个被判有云。25 个无法评分的点没有从分母中删除。
- 61 个晴或可能晴的未提示点中，56 个本次中波亮温相对背景的增量和双波段温差相对背景的增量至少一项不够。白天为 31/34，夜间为 25/27。沿用原判据的 4 K 和 2.5 K 门槛。未调整阈值。
- 其中 46 个点有同一火场、同一卫星和扫描、同一昼夜且同为晴或可能晴的邻近对照。取上述两项增量的较小值相减，35 个野火点高于对照，11 个低于对照，中位差仅 0.986 K。白天为 1.671 K，夜间为 0.642 K。仍需区分背景地表、静态热源、水面、反射、定位与扫描时间偏差。对照未经现场排火，不能套用台日误报率。
- 从中波扫描行到文件名中的云产品生成时刻，逐点向上取整后最短 301 秒，中位 544 秒，71 个点超过 10 分钟，最长 52,534 秒。该值包含同一扫描的多个点，不能解释为现场投递延迟。实时判断不可使用当时尚未生成的云图。

## 复算与恢复

先按本项目原有火场资料摘要核对登记编号、火季、替补卫星及实测像元。公开目录逐个限定卫星、日期、时次、文件名、长度和对象版本，只取需要的文件分块，保留摘要。文件名的开始和结束时间精确到十分之一秒，产品内部时间为整秒。内部时间不得晚于文件名，允许精度差最多 1 秒。只使用两个区间的交集，两个红外通道的扫描行都须在交集内。原生格经纬度各自偏差不得超过 0.0001 度。缺少来源、重复、摘要损坏、错星、错格、时钟不合或无效观测均阻止生成报告。断线时重跑同一命令，核对并复用已有文件分块。历史资料不拼接邻近时次。

HSD 是与原有研究相同的私有扫描档案，PRIOR 是先前已冻结的分段目录。MASK 是新的私有云产品目录，PAGE 是新 HTML 文件路径。需要 Python 3.12、h5py、Shapely 及项目依赖。

~~~sh
umask 077
export PYTHONPATH=src:.
python -B -m scripts.fire_nsw_mask_source "$HSD" "$MASK" --download
python -B -m scripts.fire_nsw_mask "$HSD" "$MASK" --download
# 去掉网络参数，再次从本机校验原始分块和全部结果。
python -B -m scripts.fire_nsw_mask "$HSD" "$MASK"
python -B -m scripts.fire_nsw_conditions "$HSD" "$MASK"
PIN=05474d6bb2607f1d70d318ce90b84e45bca9467105614063a82f8c542fe39362
python -B -m scripts.fire_nsw_review "$HSD" "$PAGE" "$MASK/masks.json" "$PIN"
GA_FIRE_NSW="$HSD" GA_NSW_PREVIOUS="$PRIOR" GA_NSW_HSD="$HSD" GA_NSW_MASK="$MASK" python -B -m unittest -q tests.test_fire_nsw_mask tests.test_fire_nsw_cloud_review tests.test_fire_nsw_review tests.test_fire_nsw_events tests.test_fire_nsw_handover
~~~

复核页支持原两参数形式。未附带云图时不显示云况筛选。未评分的位置在“无法评分”中保留，首个火季无云图附加信息。已知极轨火点和事后周界用于选取复核点，故这些结果不代表连续全域搜索能力或正式验收。

## 水体与固定热源的补查

可在有云况资料的历史观测上开启「叠加地表参照」，筛选中心水体、邻近固定热源、资料不足和背景有变化的记录。颜色与形状同时区分来源。底图中的红外观测和原有提示保留。打开图层后另示过滤背景的复测结果。排除相应背景后无法计算的点保持未知。

历史水体来自 [JRC Global Surface Water v1.4](https://developers.google.com/earth-engine/datasets/catalog/JRC_GSW1_4_GlobalSurfaceWater)，使用 [1984–2021 年出现频率图](https://global-surface-water.appspot.com/download)。Source: EC JRC/Google。参见 [Pekel 等，Nature，2016](https://doi.org/10.1038/nature20584)。按葵花原生像元四角在经纬度网格上投影，用落入多边形的栅格中心计数，未作面积校正。0–100 是可用频率，255 不作为陆地。历史水体频率至少 90% 的栅格占有效格至少一半时标为水体为主，有效格不足九成时标为资料不足。固定热源仅筛选 [NASA VIIRS 的其他静态陆地来源](https://firms.modaps.eosdis.nasa.gov/content/descriptions/FIRMS_VIIRS_Firehotspots.html)，取 2023 年在同一葵花像元中至少两个不同 UTC 日期出现的记录。以上是离线对照条件。不能据此推断 2024–2025 年某一时刻的真实水线或设施运行状态，也不能排除新出现的热源。

319 个点位时次对应 317 个不同中心，每个中心复算 21 × 21 格。只从候选背景中排除水体为主、资料不足和固定热源格，中心及紧邻 8 格始终保留。核对原 HSD 双波段、坐标、时钟、未过滤背景和原规则，使用同一调整复算前一时次，不借用未来扫描。野火 91 点的主提示仍为 5 点，连续偏热提示仍为 19 点。5 点本次的背景统计改变，其中 4 点属于 61 个晴或可能晴的未提示点。计划烧除的 29 个连续偏热提示均不变。周边对照原有的一次提示仍然存在，另有一个原未提示点变为背景不足。上述变动不支持将此规则投入自动告警。

需安装 rasterio 和 NumPy。SURFACE 为权限 0700 的本机地表资料目录。已有源文件时省略联网参数。使用新输出路径可保留早期版本。

~~~sh
python -B -m scripts.fire_nsw_surface "$HSD" "$MASK" "$SURFACE" --download
python -B -m scripts.fire_nsw_surface_replay "$HSD" "$MASK" "$SURFACE"
python -B -m scripts.fire_nsw_review "$HSD" "$NEW_PAGE" "$MASK/masks.json" "$PIN" "$SURFACE"
GA_NSW_SURFACE="$SURFACE" python -B -m unittest -q tests.test_fire_nsw_surface
~~~
