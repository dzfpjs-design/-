# 葵花卫星热异常判读与回放

## 值班人员如何使用结果

热异常用于提醒值班员核实。先查看采集时间与像元覆盖范围，再调取附近摄像头、巡护记录或其他有效观测。连续三个时次出现热异常时优先补查。即使亮温回落，也不能用这一条记录解除已有火情。疑有遮挡、固定热源重叠或资料不齐时，应保留原线索。

## 运行接口

`generic_agents.fire_thermal.assess_series(samples, fixed_sources=...)` 接收同一葵花八号或九号全圆盘像元的时序资料，按输入顺序逐时输出。只使用当前与之前的帧。接入端先核对来源、观测网格、投影和标定，再按来源及网格分开历史。没有当前图像时不沿用上一图像的时间。

* `ThermalSample` 包含卫星、原生列行号、B07 和 B13 扫描时间、像元中心经纬度、覆盖不确定半径、同次观测网格及掩膜。输入时间须带时区。网格以绝对列行号为键，值是 B07 和 B13 的一对亮温，单位 K。邻域最多需要向外 10 个像元，背景中的水面和已知受云影响部分须事先屏蔽。
* `FixedHeatSource` 为已核实的固定热源经纬度和影响半径。应由工作区按当前有效名录提供。若两者覆盖范围重叠，标记 `fixed_source` 并要求复看。不能自动把重复火情登记为固定热源。
* `attributes(result)` 生成可以存放在观测属性中的平铺字段。使用原始 `observed_at` 作为观测时间，来源记录编号由接入方按卫星、网格、像元与采集时次幂等生成。时序重放必须在隔离工作区使用，禁止改写历史采集时间。
* `quality=usable` 且 `anomaly=true` 表示可用热异常。可用观测的 `false` 只代表该时次未检出。其余质量标记下 `anomaly` 为未知，平铺时省略，禁止默认填入 `false`。用 `needs_observation` 区分是否需要其他观测。`absolute_candidate` 保留旧版命中标记，双波段不齐时不可据此推断未检出。
* 缺失的整次观测不生成记录。单个波段缺失、双波段时差超过 60 秒、冷云或背景不足会中止连续计数。连续计数要求同一像元、相邻时次相差 600 ± 60 秒。重复时间、乱序或混用像元直接拒绝。

## 判读依据和假设

[日本气象厅 AHI 通道表](https://www.data.jma.go.jp/mscweb/ja/info/spsg_ahi.html)与 [HSD 格式手册](https://www.data.jma.go.jp/mscweb/en/himawari89/space_segment/hsd_sample/HS_D_users_guide_en_v13.pdf)用于核对双波段、辐射定标、导航和扫描时间。回放按参考椭球反投影像元中心和四角，以最远角距离向上取整作为覆盖半径。它是像元足迹估计，未包含地形、导航误差和云层视差。外部适配器还须将独立定位误差纳入 `uncertainty_m`，不能把像元中心当作起火点。

昼夜划分使用 [NOAA 太阳位置近似公式](https://gml.noaa.gov/grad/solcalc/solareqns.PDF)。背景窗口和太阳反射筛查参考 [NOAA 火点算法技术说明](https://www.star.nesdis.noaa.gov/goesr/documents/ATBDs/Enterprise/ATBD_Enterprise_Fire_Hot_Spot_v2.7_2020-10-31.pdf) 的方法思路。这里的阈值是项目试用值，须通过当地独立样本重新检验。未实现官方算法的全部通道和掩膜。

1. 太阳天顶角不大于 80° 归入白天，不小于 96° 归入夜间，其余时段需复核。白天若近似镜面反射方向与观测方向夹角不大于 15°，标记反射风险。长波亮温不高于 235 K 标记可能遮挡。
2. 设 (u) 为天顶角余弦与零的较大值。B07 亮温至少为 310 + 25u K，且 B07 与 B13 亮温差至少为 10 + 10u K 时进入背景复核。保留旧版 320 K 和 20 K 绝对阈值标记。
3. 排除中心 3 × 3，按半径 2、3、5、7、10 个像元扩大邻域。冷像元、高温候选及缺失值不参与背景。有效数须至少 12 个且占可选位置 20% 以上。分别计算 B07 和亮温差的中位数与绝对中位偏差，用后者乘 1.4826 估算离散程度。
4. B07 和亮温差相对背景中位数分别至少高出 8 K 和 6 K，且两项均达到各自 3.5 倍离散程度时，前述候选标记热异常。候选未获背景支持时转复核。

## 原档复算

```sh
export PYTHONPATH=src:.
python -m scripts.fire_thermal_replay --archive "$HIMAWARI_SAMPLE_DIRECTORY" --day "$HIMAWARI_DAY_DIRECTORY" --download
python -m scripts.fire_thermal_replay --archive "$HIMAWARI_SAMPLE_DIRECTORY" --day "$HIMAWARI_DAY_DIRECTORY"
python -m pytest -q --noconftest --override-ini=addopts= tests/test_fire_thermal.py
```

先设置并导出两个目录变量。首次加 `--download` 从 [NOAA 葵花公开档案](https://registry.opendata.aws/noaa-himawari/) 下载缺失原件，校验摘要后解压。之后可离线运行。程序仅输出汇总及每个区域最早达到连续要求的一个像元历史，不写业务库。输出中的 `absolute`、`hot`、`persistent` 分别是旧绝对阈值、背景复核后和达到连续要求的逐帧候选像元数。

| 资料范围，均用 UTC | 绝对阈值 | 背景复核后 | 连续三次及以上 |
|---|---|---|---|
| [马拉库塔夜间](https://www.ssec.wisc.edu/jpss-sdoc/posts/2019-australian-wildfires/fires-near-mallacoota-over-31-december-to-1-january/) 2019 年 12 月 30 日 13 时 50 分至 14 时 30 分标称时次 | 26、30、6、0、0 | 15、22、1、0、0 | 0、0、1、0、0 |
| [库马以西白天](https://cimss.ssec.wisc.edu/satellite-blog/archives/35342) 2020 年 1 月 4 日 1 时 50 分至 2 时 30 分标称时次 | 172、187、203、223、244 | 118、123、137、153、156 | 0、0、104、108、109 |

每个区域 51 × 51 个像元，两个区域共十个时次、二十份波段文件。原夜间示例像元第 3128 列、第 4611 行在第三次受背景离散影响转为待复核。相邻第 3129 列、第 4610 行达到连续三次，其后两次疑有遮挡。该差异说明背景筛查也可能损失真正的火点。白天区域第一个持续像元在第 3100 列、第 4537 行。

两组均为公开已知火场，未提供逐像元真值、当地固定热源清单、独立云产品或完整水面掩膜。亮温对应像元辐射，不能解释为地表温度。候选数减少无法证明误报减少，两个区域均有检出也不足以估算火点检出率。固定热源和反射场景另用受控输入验证。生产接入还需验证独立地面真值、稳定时间序列、卫星数据授权和实时服务。
