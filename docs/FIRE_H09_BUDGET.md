# 葵花九号跨火季核对与太阳光干扰恢复

**保持原补查量。** 在 36 个有效过境时段中，原名单末位共占 33 个位置，13 个有极轨火点同格支持。每期再给一个名额，18 个时段有合格候选，仅 2 个新增位置有同格支持。固定时段还会增加 6 个补查位置，均未获得同格支持。未获支持的位置不能据此判为误报。没有把补查候选转成现场告警。

## 现场接收行为

[日本气象厅 HSD 1.3 手册第 14 页](https://www.data.jma.go.jp/mscweb/en/himawari89/space_segment/hsd_sample/HS_D_users_guide_en_v13.pdf)规定，第一个质量字节从最高位数第二位表示可能有太阳相关干扰。归档中有 6 个分段只置了这一位。出现于 2024 年 2 月 22 日 15 时 10 分、15 时 20 分及 3 月 10 日 15 时 20 分 UTC，各影响两个波段。

- 只在其他身份、时钟、几何和校准检查通过后，对该标记单独提示。其他不支持的组合仍按无效资料处理。
- 工作台在「智能体管理」的「监测来源」显示受影响时次和下次接收时间。受影响影像不产生接收凭据、无火结论或连续热异常证据，保留之前独立有效的记录。到下一接收时次继续采集。
- 3 月 10 日原片在独立 PostgreSQL 工作区复测。改用存档文件和回放时钟，经过正式解码器、采集进程、授权和分析服务。807 和 390 像素宽的浏览器重新登录仍能读到同一状态。下一时次之前无重复请求，下一时次接收和分析了一条新记录。归档没有写入现场工作区。

## 比较结果

按预先固定的[抽样方案](FIRE_H09_BUDGET_PROTOCOL.md)，从 2023 年 7 月到 2024 年 6 月共锁定 50 个时段，用 300 个[日本气象厅葵花九号全圆盘影像分段](https://registry.opendata.aws/noaa-himawari/)。覆盖与之前相同的澳大利亚东南部网格。新火季的预测与 2019–20 年开发资料分开。先按 [NASA FIRMS MODIS 年档](https://firms.modaps.eosdis.nasa.gov/download/)抽样，再单独封存预测，最后配对。模型输入不含当期火点、火场边界和当期云产品。

38 个有极轨火点的时段中，前述两个时段的历史影像受干扰，未做三时次比较，未替换样本。其余 36 个时段中，有 2 条原始记录超过实际成像时间窗。135 个合格极轨火点归入 103 个格次，按四邻域得到 72 片。沿用同格相交与一对一最大配对。

| 方案 | 补查位置 | 补查与极轨同格 | 主检及补查共匹配的片数 |
| --- | ---: | ---: | ---: |
| 仅同格连续三次主检异常 | 0 | 0 | 4 |
| 当次主检 | 0 | 0 | 4 |
| 每期少一处，最低为零 | 49 | 19 | 23 |
| 原补查量 | 82 | 32 | 36 |
| 每期最多多一处 | 100 | 34 | 38 |

- 保留原队列为空的 3 个时段及从旧候选补位的 2 个时段。先保留实际补查名单，再尝试增加一处。已有候选和主检位置周边不得重复推荐。新增 2 片来自两个不同过境时段，未丢失原有匹配。
- 12 个固定时段均有效，主检没有异常。补查量从 5 增到 11。固定时段按日历选取，不能当作已核实无火。两类时段的海面区域合计 65,712 个有效格次，未产生主检或补查候选。
- 辅助分析另查提前展示的作用。23 个当次主检异常格次中有 15 个同格连续三次，另 8 个只出现一两次。其中 1 个有极轨同格支持，但与已有位置属于同一片，按片核算未增加覆盖。没有据此降低正式复核条件。

## 火场编号单独核算

州级数据来自[新南威尔士州政府 NPWS](https://mapprod3.environment.nsw.gov.au/arcgis/rest/services/Fire/NPWS_Fire_History/MapServer/0)与[维多利亚州政府 DEECA](https://spatial.planning.vic.gov.au/gis/rest/services/fire_history/MapServer/0)。保留 214 和 107 个要素及内部未烧区。维州 48 个片段无编号，另 12 个片段属于两个起始日期冲突的编号，保留其空间范围但不分配编号。数据说明和署名条件见 [NSW 数据目录](https://www.data.nsw.gov.au/data/dataset/fire-history-wildfires-and-prescribed-burns-1e8b)及 [DataVic](https://discover.data.vic.gov.au/dataset/fire-history-scar-records-of-fires-across-victoria-showing-the-fire-scars)。

72 片中，59 片在所查州级周界外，5 片归属混合，2 片属于计划烧除，1 片重叠，1 片缺编号，2 片对应缺结束日期的同一编号。仅 2 片能在完整日期内归到两个不同的野火编号。两者按保守像元半径都有跨界风险。两者均未被主检或补查匹配。

从对应极轨经纬度用工作台解码器重读，末次中红外亮温分别为 287.081 和 284.589 K，两波段温差仅 0.719 和 1.769 K。两个原本因历史影像受干扰而缺席的时段另有 3 个极轨点，末次可单独解码，但均没有主检异常。未把单次观测补进三次时序对比。

完整编号很少，不能将 36/72 解释成独立火情检出率，也无法从中证明卫星可观测火点检出率达到 90%。本轮没有发布模型或更改现场阈值。

## 复测

使用 Python 3.12、NumPy、Shapely 2.1 以上、pyproj 和 pytest。SAT 指向保留原开发资料的卫星目录，OUT 指向新的私有目录。历史依赖见[邻域评估](FIRE_NEIGHBORHOOD.md)。不要将原片或私有工作区数据放入代码仓库。

```bash
export PYTHONPATH="src:."
python -m scripts.fire_h09_budget_data polar "$OUT"
python -m scripts.fire_h09_budget_data draw "$OUT"
python -m scripts.fire_h09_budget_data hsd "$OUT"
python -m scripts.fire_h09_budget_states "$OUT/states"
python -m scripts.fire_h09_budget_predict "$OUT" --train-from "$SAT"
python -m scripts.fire_h09_budget_predict "$OUT"
python -m scripts.fire_h09_budget_eval "$OUT"
GA_FIRE_H09_BUDGET="$OUT" GA_FIRE_H09_BUDGET_STATES="$OUT/states" python -m pytest --noconftest --override-ini=addopts= -q tests/test_fire_h09_budget*.py
```

脚本按归档摘要与逐时段文件恢复，源站更新会中止原基准复测。预测清单摘要为 `43cae5c2c0d9b963d1a078497a05ae407f5d5a4741a9510d4d758bd189149482`。评分摘要为 `275354e4d35bfb520bf74a961550e98f2cd2ca2ee199e7267fb65b3bdcfaea7c`。接收恢复用例另需独立 PostgreSQL 测试库、工作台构建产物和 Chromium，配置 GA_FIRE_H09_BUDGET、GA_SETUP_BUILD_DIR 与 GA_PLAYWRIGHT_PYTHON 后执行 tests/test_fire_himawari_browser.py 中的 test_sun_interference_recovers_at_next_slot。
