# 澳洲历史热源与登记火场的对应关系

## 对值守的影响

在已打开的十个夜间过境时段，葵花八号当次主检可与 72 片极轨热源配对。只看同格连续三次异常会少看到其中 14 片。按当前时次展示要多看 65 个格次，暂时无法把它们判为误报或有效火情。因此[工作台](FIRE_HEAT_REVIEW.md)在葵花九号的前两次异常只展示读数，仍要求连续三次异常才能提交意见。历史补查队列不进入工作台，现场阈值、告警和派单条件均未改动。

同一火场可能跨夜、跨片。十个时段内，能同时满足唯一编号、空间一致和完整日期要求的 63 片热源只对应 14 个登记编号。合并历史补查后能在至少一次过境中匹配 6 个编号，仍有 8 个未匹配。这个样本由极轨热源反查，不能据此估计火灾检出率、可观测火点检出率或首次发现时间。

## 同一批观测的配对结果

| 条件 | 格次 | 匹配的热源片数 / 550 | 其中完整日期片数 / 63 | 跨夜去重编号 / 14 | 各编号首次入样时匹配 / 14 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 当次主检 | 294 | 72 | 11 | 2 | 1 |
| 同格连续至少两次 | 253 | 64 | 11 | 2 | 1 |
| 同格连续三次 | 229 | 58 | 9 | 2 | 1 |
| 近三次任一次异常 | 384 | 80 | 11 | 2 | 1 |
| 主检加历史人工补查候选 | 472 | 165 | 24 | 6 | 5 |

- 每组单独做四邻域分片，再依同格相交进行一对一最大匹配。连续性要求相邻十分钟在同格有异常。近三次并集包含前两次的 90 个额外格次，不能当作当前检出。原[邻域补查](FIRE_NEIGHBORHOOD.md)额度为 178 个位置。
- 14 个编号共有 33 个编号日，其中 8 个编号多次入样。仅 5 个编号至少有一片在保守像元半径下不触及边缘，7 个编号至少有一片无需修复几何。数量少、样本集中，时段内出现过不代表起火时发现。
- 另有 93 片对应 4 个缺失结束日期的编号，主检、三次连续、主检加补查分别匹配 2、1、3 个编号。缺少日期的编号单列。其余 394 片中，复合火场 149、重叠 142、同片混合 71、边界外 29、面积异常 2、日期不符 1。均不强行分派。

## 来源、边界和复测

使用 [JMA 葵花八号在 NOAA 的原始档案](https://registry.opendata.aws/noaa-himawari/)和 [NASA FIRMS 的 MODIS 历史火点](https://firms.modaps.eosdis.nasa.gov/download/)。2020 年 1 月 8 日至 2 月 4 日的十个既有夜间时段，共 1,763 个极轨原始采集点、1,156 个格次、550 片。使用原点经纬度，保留原观测时刻与葵花该行成像时间相差不超过 360 秒的限制，禁止把格网中心当作原点。不使用火场范围筛选算法输出。

边界数据来自澳大利亚[新南威尔士州政府 NPWS](https://mapprod3.environment.nsw.gov.au/arcgis/rest/services/Fire/NPWS_Fire_History/MapServer/0)和[维多利亚州政府 DEECA](https://spatial.planning.vic.gov.au/gis/rest/services/fire_history/MapServer/0)，分别取 2019–20 火季的 51 个要素和 2,046 个片段。数据说明和署名条件见 [NSW 数据目录](https://www.data.nsw.gov.au/data/dataset/fire-history-wildfires-and-prescribed-burns-1e8b)及 [DataVic](https://discover.data.vic.gov.au/dataset/fire-history-scar-records-of-fires-across-victoria-showing-the-fire-scars)。所有加工在库外进行，仓库不分发原始数据。

- 两州按州和登记号去重，保留内部未烧岛。13 个无效几何仅在两种修复方式面积对称差不超过 1e-13 平方度时采用。测地面积与登记值相差超过 5% 排除。按每个原始点的扫描宽度和沿轨长度取半对角线，标记可能跨界的样本。
- 423 个原始点落在多个编号或身份不明确的重叠区。一个片段内所有点必须落入同一唯一野火编号，不能是计划烧除或名称标明的复合火场。以澳大利亚悉尼当地日期判断，起止当天排除。火后周界不能还原当时实际燃烧面。
- 本次重用已打开的[夜间样本](FIRE_NIGHT_SUPPORT.md)，没有新增盲测。美国火场、澳洲过境和本地监测分别核算。

在已保留邻域评估、交叉核验、云量与对照、弱热源实测四个目录的上级目录设置 SAT。OUT 指向独立的私有目录。使用 Python 3.12、NumPy、Shapely 2.1 以上与 pyproj 3.7，按项目方式设置 PYTHONPATH。

```bash
python -m scripts.fire_bushfire_sources "$OUT/source"
python -m scripts.fire_bushfire_replay "$SAT" "$OUT/scans"
python -m scripts.fire_bushfire "$OUT"
GA_BUSHFIRE_ARCHIVE="$OUT" python -m pytest --noconftest --override-ini=addopts= -q tests/test_fire_bushfire.py
```

源服务可能修订历史要素。已下载的分批响应和凭据按请求及摘要复核。若清单变化，应另建目录审查差异，禁止覆盖基准。离线程序仅写私有文件，不访问工作区。assessment.json 保留逐点归属、逐片匹配、逐日编号汇总，基准 SHA-256 为 `849565462d0c47f0214dcbbedce79af5d5836361778774975e476ff686ad012e`。
