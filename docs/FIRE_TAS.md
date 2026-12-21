# 葵花卫星跨地区复测与水体背景核对

## 结论

保留工作台原判据。塔斯马尼亚两批资料中，满足时钟和质量要求的野火候选分别有 6 起和 5 起。原主规则均未提示。连续偏热复核提示 1 起，剔除部分背景后多提示 1 起。两次提示均在夜间。没有改动生产模型、阈值或派单。火场周界与极轨热点的交集不能单独证明该时刻葵花能看清火点，也不能把周边对照当作确定无火。

## 入选依据

- [塔州 Fire History All](https://services.thelist.tas.gov.au/arcgis/rest/services/Public/EmergencyManagementPublic/MapServer/1) 来源为 Department of Natural Resources and Environment Tasmania, Fire History，[元数据](https://data.thelist.tas.gov.au/datagn/srv/eng/metadata.show?currTab=simple&id=963)，[CC BY 3.0 AU](https://creativecommons.org/licenses/by/3.0/au/)。按 2023–24 火季起的 Bushfire 登记提取并转换为经纬度，核对原始属性、边界和洞。460 条登记有 450 个非空不同事件编号。436 条通过编号与日期检查，排除可能相邻或重叠的登记后剩 418 条。日期粒度为当地日，边界可能由事后制图补绘。
- 使用已封存的 [NASA FIRMS](https://firms.modaps.eosdis.nasa.gov/) 2023 至 2025 年澳洲 Suomi NPP VIIRS 资料，按霍巴特日期筛查有效期内、唯一周界内部、一般或高置信植被热源，不选最热像元。按最早分钟和 CSV 行号取样。51 个候选中，排除已使用的 804 个扫描时次涉及的记录和周边热源冲突。第一组对相邻三天排查，第二组只查同次过境前后各 15 分钟的其他热源。两组编号、当前和前一时次均无交叉。两组分开报告。
- 独立固定名单后按[新州既有规则](FIRE_NSW.md)复测 [JMA 葵花八号和九号 HSD](https://registry.opendata.aws/noaa-himawari/)。以已知极轨地理位置对应的同一原生格读取 B07、B13 和前十分钟画面，禁止找附近最高值或按预测改时次。八号代班期按原有时间表处理。共需 52 份分段，取得 50 份，另有同一前序时次双波段缺档。模型收到格心和时间，不接收火场编号、角色、极轨辐射功率或分类。先封存结果，再与标签相接。
- 两个波段的真实扫描行时间均须距极轨记录分钟起点在 −300 至 +360 秒范围内。两起超出允许范围约 5 至 6 秒，单列为时间不符。前一时次碰巧能对时也不回填。用于及时性诊断的另一列只看极轨分钟开始时已采集的最近有效双波段，不能替代数据实际到达工作台的时间。

| 组别 | 登记候选 | 过时间与质量检查 | 日间 / 夜间 | 主规则提示 | 连续偏热提示 | 剔除背景后连续偏热 |
|---|---:|---:|---:|---:|---:|---:|
| 相邻三日排查 | 7 | 6 | 5 / 1 | 0 | 0 | 0 |
| 同次过境补充 | 6 | 5 | 2 / 3 | 0 | 1 | 2 |

仅 2 起的葵花像元中心落入野火周界。两组没有组成新的摄像头首烟盲测，也没有覆盖巡扫全域未知位置的假阳性。上表不计算验收检出率。

## 复核结果

1. 13 个时次共 25 个点读取同次云产品。检查产品名、平台、时段、地理网格、像元和云概率。云图生成晚于实际扫描 294 至 565 秒，留作事后复核。11 个通过时间与质量检查的野火点中，8 个晴空、1 个可能晴空、2 个有云。没有按云况重选。
2. [JRC 1984–2021 历史水体频率](https://global-surface-water.appspot.com/download)，Source EC JRC/Google，[Pekel 等](https://doi.org/10.1038/nature20584)。使用 140°E、40°S 图幅，位置由完整的投影角点确定。沿用[水体与固定热源判据](FIRE_NSW_CLOUD.md)，逐格计数。固定热源只用前一时次之前已结束的 UTC 日，向前最多 365 天。档案从 2023 年开始，部分时段不足一年，未发现重复登记的静态热源不能证明绝对不存在。
3. 用同样的方法复算目标和前次的 21 × 21 背景，保留中心和紧邻八格。25 个点中 6 个背景统计发生变化。补充组的 Homestead Road 原无提示，剔除背景后满足连续偏热。此变化仅为离线候选。原有数据不回写。
4. 原 12 个邻近对照中 5 个以水面为主。另建事后陆地对照，不按热信号筛选，按相同行、无登记周界或其他热点干扰、历史水体栅格全可读、无高频水体且无同格静态热源日选点。选得 12 个位置，其中原位置保留 6 个。各组 5 个通过时间与质量检查，原主规则与原连续偏热均未提示。其余未匹配或时间不符单列。不能据此估计现场每台每日误报次数。

## 复算和隔离

ROOT 为已有的私有档案根目录，OUT 为本批输出根目录。使用 Python 3.12 和已有分析环境，需 NumPy、Shapely、rasterio、h5py 和项目依赖。以下命令读取固定来源。首次建立独立副本应另建 0700 目录。新抓登记使用 collect，原始查询回执含采集时刻，重新抓取不能覆盖冻结批次。公开数据不得写入业务工作区。核对页面仅在本地打开，不上传带坐标的资料、照片、归档数据或输出结果。

~~~sh
set -eu
umask 077
export PYTHONPATH=src:.
R="$OUT/塔州档案"
A="$OUT/塔州极轨"
B="$OUT/塔州同次"
N="$ROOT/独立事件与预警核验-0129/卫星火场"
python -B -m scripts.fire_tas_registry verify "$R"
python -B -m scripts.fire_tas_polar "$ROOT" "$R" "$A"
python -B -m scripts.fire_tas_polar "$ROOT" "$R" "$B" "$A"
python -B -m scripts.fire_tas_cloud "$A" "$B" "$OUT/塔州云图"
python -B -m scripts.fire_tas_surface "$N" "$A" "$B" "$OUT/塔州云图" "$OUT/历史地表"
python -B -m scripts.fire_tas_controls "$N" "$R" "$A" "$B" "$OUT/陆地对照" "$OUT/历史地表"
python -B -m scripts.fire_tas_controls "$N" "$R" "$A" "$B" "$OUT/陆地对照" "$OUT/历史地表" 0c054401ae49c1d027df38feca0ded1ba1566cbc5ddaadb3b4195dc76373673f
python -B -m scripts.fire_tas_review "$ROOT/首烟与连续值守实测-0130/人工核验" "$OUT"
GA_FIRE_TAS_REGISTRY="$R" GA_TAS_POLAR_ROOT="$ROOT" python -B -m unittest tests.test_fire_tas_registry tests.test_fire_tas_polar tests.test_fire_tas_replay
~~~

在生成极轨计划之后、查云图之前，首次 HSD 复算按下列顺序逐阶段确认各份摘要。两组分别使用自己的目录和摘要。抓取缺档共用 NOAA 公开归档，已有固定分段时直接校验。云图首次获取可在上面的云图命令末尾加 `--fetch`。最后一页需先生成[摄像头火场关联](FIRE_CITE_INCIDENTS.md)。

~~~sh
python -B -m scripts.fire_tas_replay "$PANEL" "$PLAN" plan
python -B -m scripts.fire_tas_replay "$PANEL" "$PLAN" fetch "$PROTOCOL"
python -B -m scripts.fire_tas_replay "$PANEL" "$PLAN" predict "$PROTOCOL" "$SCANS"
python -B -m scripts.fire_tas_replay "$PANEL" "$PLAN" score "$PROTOCOL" "$SCANS" "$PREDICTIONS"
~~~

| 摘要 | 相邻三日组 | 同次过境组 |
|---|---|---|
| PLAN | `612cbeb33c8d0c2e2dbe416ed43c5c2bf6a33368f302b2af8359936831768213` | `fa3864f1117e2807a7f69f1e9326df77891d5cc997ba346ad855cd56d5cf0edb` |
| PROTOCOL | `06a0da6e93944ee7678a5e4ce090566d9ac43c18912b9ce6c0ae31def7defca8` | `3b2c3ff9cdf0dc16f37968ab5ba8eba253fd382689395d212d57998e0c554703` |
| SCANS | `5fe1bf9e802f6d47c3caf3ed01b8247354a46e8146fb849f8a38b1bc0ef5a64c` | `e182a4d71ea52e12e59afae20d5a9ce269ff112fb8021d78198b26d2503d9fd5` |
| PREDICTIONS | `7a0f6e0083b506d72e5657571d8e0f58d8331ba644a48a1a251c214662829ffc` | `b83e1760660cf30def8a3bc725d2578e8a20bd4a2e8aac8a32298231bc99ce35` |
