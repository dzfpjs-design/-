# 烟雾摄影原件与火场身份核对

2026 年 12 月 17 日。核查对象是[首次事故核对](FIRE_INCIDENTS.md)中 34 组名称、时间及方向相符的序列，以及 7 组各有两个同名官方编号的序列。每组只核对样本库中第一张非负偏移原片的机内标记。41 张均能从 [HPWREN FIgLib 目录](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/index.html)及所属目录索引追溯，拍摄方向都与机位后缀一致。没有据此增加 41 起已核实火情。

## 哪些图像可以归到同一事件

| 火场 | 原片与发布方记录 | 判断 |
|---|---|---|
| Palisades，2025 年 1 月 7 日 | [69 Bravo 东向档案](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20250107_PalisadesFire_69bravo-e-mobo-c/index.html)零点画面为当地 10:24:01。[HPWREN 年度回顾](https://www.hpwren.ucsd.edu/news/20260101/index.html)明确标注了当天的[起火拼图](https://cdn.hpwren.ucsd.edu/images/20260101/palisades_start2.jpg)。前后各一帧的时间和画面均与归档相符。 | [CAL FIRE](https://www.fire.ca.gov/incidents/2025/1/7/palisades-fire)列 10:30、23,448 英亩，与 WFIGS 的 2025-CALFD-000738 一致。另一号 000001 记 11:02、面积缺失。摄影序列按同一火灾归组，首选 000738，双编号映射保留待核。 |
| Valley，2020 年 9 月 5 日 | [Lyons Peak 北向档案](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20200905_ValleyFire_lp-n-mobo-c/index.html)零点原图为 14:27:01。同日另有两个机位。 | [CAL FIRE](https://www.fire.ca.gov/incidents/2020/9/5/valley-fire/)与 2020-CACNF-002833 均记 16,390 英亩，但前者起始时间为 16:02，后者发现时间为 14:16。两种记录相差 106 分钟，保留差异。不可将 2024 年同名火场并入。 |
| Bridge，2024 年 9 月 8 日 | [Mount Wilson 东向档案](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20240908_BridgeFire_wilson-e-mobo-c/index.html)首张非负偏移原图为 14:10:56.712。次日另有三个同名镜头。[机构年报](https://www.hpwren.ucsd.edu/news/20250101/index.html)提到 Santiago Peak 全景同时看到多个火场。 | [CAL FIRE](https://www.fire.ca.gov/incidents/2024/9/8/bridge-fire/)与 2024-CAANF-243334 均记 14:12、56,030 英亩。年报所述机位与样本不同，不能单靠全景确认 Wilson 画面的烟柱身份。档案首分钟结论对计时基准敏感。 |

Palisades 年报拼图上排中间、右侧标记 10:23:01 和 10:26:02，机位均为 69 Bravo East。使用 OpenCV 4.11 解码拼图及全部七张归档照片，采用半分辨率彩色解码。上排单格 2304 × 1536，以面积法缩至 1536 × 1024，两侧图像各去掉顶底 50 行后计算三通道峰值信噪比。两格最相似原片分别为档案偏移 −60、+121 秒，均为 48.12 dB，次高分别为 22.47、25.04 dB。图片经重新编码，匹配依据包括水印、时间和内容。此比较只验证摄影对应关系，不能证明烟雾何时首次可辨。

## 机内时间核对

档案时间取文件名 Unix 整秒，画面时间人工按原图水印逐张转录，采用 America/Los_Angeles 当地时区。30 张整秒吻合，2 张水印有小数、整数秒吻合，8 张整数秒不同，另 1 张年份异常。保留原始档案零点与原盲测结果。以下比较仅将首张非负帧的时间替换成机内时间，零点不变，用来检验边界敏感性。

| 序列 | 档案偏移秒 | 机内钟相对档案零点秒 |
|---|---:|---:|
| Navajo | 60 | 61.230 |
| Bridge | 60 | 61.712 |
| Crossing | 59 | 64.900 |
| Cahuilla | 59 | 62.070 |
| Highway | 58 | 67.697 |
| Sorrento | 60 | 61.233 |
| Bahrman | 53 | 58.725 |
| Monte | 55 | 56.841 |

前六组跨过 60 秒界限。另有 [Chia](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20260820_ChiaFire_hp-n-mobo-c/index.html) 首张非负帧文件名指向 2026 年，机内钟却为 2000 年 8 月 20 日，机内 Unix 时间也指向 2000 年。这七组均出自原 34 组。现场时延验收应先统一时间基准、复核首烟，不能以此直接认定超时或达标。

## 私有复核材料

私有目录“事故核对/一手摄影”中的 `clock.json` 逐条记录组名、文件名、原件摘要、索引摘要、方向、原图钟面、UTC 秒与偏移。每张均与原 `manifest.json` 和目录索引逐项核对。按清单顺序复读 `contact-41.png`，含小数的 11 组依次查看 `details.png`。历史序列及所有派生图片仅限离线研究，遵循 [HPWREN 数据条款](https://www.hpwren.ucsd.edu/cc.html)。

- `clock.json` 的 SHA-256 为 `6233eb1e6965de193988a153bf263fb5bf65d85611d10c5af71f8287f3194bce`。
- `evidence.json` 记录年报、图片、原清单及人工复核图摘要、两格与七张原图的 14 项比较结果。SHA-256 为 `f945d8aa712f017665d900998a384640b793f5ef32312c3396d200ffade0c8c9`。
