# 固定热源名录能否区分反复发热与植被火

**固定热源只适合作为复核线索。** 在独立时段的 Suomi NPP 资料中，13 个格日同时存在两类热异常，11 个在同一分钟内就有两类记录。原固定热源名录会标记其中 3 个同分钟冲突。将这些区域直接屏蔽，有丢失植被火线索的风险。新试验的两种跨季规则均未通过预设标准，本次保留原告警及复核方式。

## 新增验证的范围

[上轮时空核对](FIRE_CLUSTER.md)有一格同时出现两类记录。[此前夜间火场试验](FIRE_NEIGHBORHOOD.md)结束于 2020 年 2 月 4 日。本次复用同一 NASA 澳大利亚 MODIS 归档片段内尚未参加该试验的 **2 月 5 日至 5 月 1 日** 数据，另取 [2019 全年 MODIS](https://firms.modaps.eosdis.nasa.gov/data/country/MODIS/Australia/modis_2019_Australia.csv) 建名录和 [2020 年 Suomi NPP VIIRS](https://firms.modaps.eosdis.nasa.gov/data/country/SUOMI_VIIRS_C2/Australia/viirs-snpp_2020_Australia.csv) 同期连续片段做跨仪器复验。资料来自 [NASA FIRMS 年度档案](https://firms.modaps.eosdis.nasa.gov/download/)。

采样方案与比较条件在统计前封存。全取南纬 30° 至 45° 范围内投影至葵花第 4411 至 4940 行的合格记录，不选热响应高的点。使用原葵花 8 号 HSD 导航参数，判断名录是否会在对应位置给出固定源提示。**本次没有把极轨检测当作葵花已检出**，也没有把类型 2 当作经现场确认的无火记录。原始 VIIRS 位置只有取得极轨资料时才可用。

- MODIS 置信度 30 至 100，VIIRS 取标称或高置信度。评价仅取类型 0（推定植被火）和类型 2（其他陆地固定热源）。[MODIS 用户指南第 39 页](https://www.earthdata.nasa.gov/s3fs-public/2023-09/MODIS_C6_C6.1_Fire_User_Guide_1.0.pdf#page=39)将多年资料中的年内重复观测及城市用地用于类型 2 归类。[VIIRS 用户指南](https://www.earthdata.nasa.gov/s3fs-public/2024-07/VIIRS_C2_AF-375m_User_Guide_1.0.pdf)也提供类别。历史类型带有事后编制因素，原有类别规则仅作对照。新规则建名录时不读取类别作为筛选条件。
- 每种仪器按 UTC 日和葵花格去重。一个格日中任一合格位置被标记，即计该格日命中名录。Terra 和 Aqua 同日同格合并。仅有类型 0、仅有类型 2、两类混合分别统计。87 天内，MODIS 有 85 天出现可用记录，VIIRS 有 87 天。无合格记录的日期不作为无火或正常可用的证据。
- 先对当期所有合格置信度的记录生成预测，输入只用位置和固定的历史名录。另按当期类型核对。两种仪器可看到同一地点，各自计数，不可合并成独立火情。一个热源跨天反复出现也会贡献多个格日。

## 复测结果

表中各数是被规则标记的格日。纯固定源列越多越好，纯植被和混合列反映潜在错误标记风险。

| 2019 年历史规则 | MODIS 纯固定源 / 70 | MODIS 纯植被 / 2,726 | VIIRS 纯固定源 / 519 | VIIRS 纯植被 / 6,327 | VIIRS 混合 / 13 |
|---|---:|---:|---:|---:|---:|
| 同格至少两天重复出现类型 0 或 2 | 64 | 148 | 253 | 323 | 6 |
| 原名录规则，同格至少两天出现类型 2 且无类型 0 | 64 | 0 | 232 | 2 | 5 |
| 同格跨季重复 | 46 | 0 | 211 | 1 | 5 |
| 极轨中心 1 公里内跨季重复 | 48 | 0 | 229 | 4 | 6 |

MODIS 无混合格日。历史跨度统一为 2019 全年。两种跨季规则都要求至少三个自然季度各有两个或更多不同日期的记录，不限制历史热异常类型。第一种按葵花格计算，第二种按当次极轨点与历史位置的大圆距离计算。它们都没有用 2020 年的记录更新名录。

预设采用条件要求两种仪器的纯固定源标记均增加，且不新增任何原未标记的纯植被或混合格日。1 公里方案在 VIIRS 的纯固定源中新增 9 个但损失 12 个，涉及的不同格从 6 个扩大到 8 个，同时新增 3 个纯植被格日和 1 个混合格日。只比较总数会掩盖被替换的位置。即便原规则在 MODIS 纯固定源中标记了 64/70，按不同位置仅为 12/18 格。VIIRS 对应为 6/28 格。不能将格日比率用作卫星火点检出率。

## 复核同一分钟的冲突

以下是封存结果后的观察，不用于改变规则。2020 年 3 月 26 日 14:43 UTC，VIIRS 在葵花第 2609 列、第 4424 行内同时给出类型 0（−33.00803，137.57465）和类型 2（−33.00110，137.57771），两点中心约相距 822 米，原名录会标记该格。4 月 11 日同格再次出现同一分钟的两类记录。极轨坐标是像元中心，无法据此确认地面上发生了两种独立的燃烧。作业务提示时应保留各自的位置、时刻与类别。

## 离线复现

在仓库根目录设置 `GA_FIRE_ORBIT` 指向库外的“卫星”资料目录，保留“交叉核验”中的原 HSD 和“邻域评估”中的 [MODIS 2020](https://firms.modaps.eosdis.nasa.gov/data/country/MODIS/Australia/modis_2020_Australia.csv) 字节片段。首次取新增两份年度资料可加 `--download`。默认仅从本机读取。

```sh
export PYTHONPATH=src:.
python -m scripts.fire_orbit_check "$GA_FIRE_ORBIT"
python -m unittest discover -s tests -p test_fire_orbit_check.py
```

“独立复测”中保存方案、原始资料、逐条预测、各仪器的逐格日对照和报告。输入文件逐个校验 SHA-256。封存方案摘要为 `43049b10b23fa8fc26ce184707f103c1619b5c878b975e74125b2074692ad3c1`，报告摘要为 `2f570c532fe8fd57fbcdc244b9dae6ab9ce97a86fda216cb9254865b69113fee`。同一分钟冲突的补充核对可直接用封存预测复算。

```python
import json, os
from collections import defaultdict
from pathlib import Path
from scripts.fire_orbit_check import CROSS, DIRECTORY, _projection, points, source

base = Path(os.environ["GA_FIRE_ORBIT"])
out = base / DIRECTORY
rows = points(source(out, CROSS, False), _projection(base / "交叉核验"), "VIIRS")
predictions = json.loads((out / "VIIRS-predictions.json").read_bytes())
slots = defaultdict(set)
registered = set()
for (p, kind), prediction in zip(rows, predictions, strict=True):
    if kind in {"0", "2"}:
        slots[p.day, p.cell, p.platform, p.clock].add(kind)
        if prediction["marks"]["prior_type"]:
            registered.add((p.day, p.cell))
mixed = {(d, cell) for (d, cell, _, _), kinds in slots.items() if len(kinds) == 2}
print(len(mixed), len(mixed & registered))  # 11, 3
```
