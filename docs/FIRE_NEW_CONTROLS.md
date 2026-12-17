# 森林防火短时干扰盲测资料

## 用途和边界

这批资料用于检查烟雾识别是否会把晨雾、低云、山谷阴影、日落或倒影误作烟雾。12 段公开录像来自不同的固定视角，每段 8 张，共 96 张。未选用 NPS 录像、景区监控或设备私有画面。按原始文件说明和画面检查未见明确火烟。没有同时段的现场核查，无法排除远处或被遮挡的火情。标签只适用于离线干扰测试。

首尾帧相隔 11.63 至 90.66 播放秒，全部短于 255 至 345 秒的配对背景窗口。9 段注明延时摄影，另 3 段没有采用延时换算。不能从播放时间推算真实值守时长、发现延迟或每台每日误报率。不可拼接不同机位或重复使用同帧补齐窗口。每个原片算一个观察组，避免把相邻帧当作独立事件。同一作者的两个加拿大山地视角仍可能共享区域特征。保留盲测用途，勿据此调节阈值或训练。

## 取样与复核

先按来源、授权和视角筛选录像。候选视频共下载 508,505,969 字节。排除转场、明显运镜、许可待审核或不适合林区观察的片段。使用作者公开原片核对 Wikimedia Commons 的文件大小与 SHA-1，再固定入选 12 段的 SHA-256，共 377,844,391 字节。以首末可显示帧之间的播放时长分为八等份，各取最近于区间中点的一帧。保留原分辨率和原比例，视频帧转为 JPEG，无音轨，无模型筛选。入选帧逐组看图并核验解码。首次建库与原有五份清单 1,444 帧按 SHA-256 比对，无字节级重复。

清单为 UTF-8 JSON 数组，按 `group` 和 `time` 排序。每行含相对图像路径 `file`、机位 `site`、场景 `scene`、显示帧序号 `frame`、播放秒 `time`、是否标为延时摄影 `time_lapse`、帧及原片摘要、原始页面、下载地址、署名和许可链接。`truth=0` 对应画面中未见明确火烟的弱标签，`uncertainty` 记录局限。希库蒂米的 8 帧为 3240×2160，超过在线推理每帧 1 MiB 上限。需要验证在线入口时应另行按现场解码规则生成派生输入，保持原始索引不变。

## 重建和核验

准备 Python 3.9 或更高版本、Pillow、FFmpeg 和 FFprobe。首次锁定使用 FFmpeg 8.1.2。解码或 JPEG 编码版本改变可能导致字节摘要不同。核验失败时保留原清单，使用相同版本在新目录重建。下面的目录变量都指向仓库外的私有研究目录。

```sh
python3 -m scripts.fire_new_controls "$NEW" --prepare --download
python3 -m scripts.fire_new_controls "$NEW" \
  --exclude "$PRIOR/manifest.json" --exclude "$PRIOR/development.json" \
  --exclude "$PRIOR/holdout.json" --exclude "$PRIOR/negative.json" \
  --exclude "$PRIOR/holdout_negative.json"
```

仅首条命令请求固定来源。仅有原片时可省略 `--download`。离线验证会检查原片、图像文件、顺序、来源和锁定摘要。脚本不调用模型，不连接摄像机。目录中的原片、帧和清单不写入 Git。

## 原始录像与署名

各链接指向原始文件页和该文件的许可标识。抽帧与格式转换会改变媒体表现形式。分发任何派生画面前需保留对应作者、来源、许可及修改说明，并核对适用的相同方式共享条款。

| 机位及原片 | 画面内容 | 首尾跨度（播放秒） | 作者 | 文件页所列许可 |
| --- | --- | ---: | --- | --- |
| [bellevue](https://commons.wikimedia.org/wiki/File:Timelapse_of_Clouds_over_Bellevue_Canyon.webm) | 贝尔维尤峡谷高位林地，层云与坡面阴影 | 26.23 | Extemporalist | [CC0](https://creativecommons.org/publicdomain/zero/1.0/) |
| [chelia](https://commons.wikimedia.org/wiki/File:La_montagne_de_Chelia_en_Alg%C3%A9rie.webm) | 谢利亚山林坡，积云与山谷阴影交替 | 23.04 | Reda Kerbush | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [chicoutimi](https://commons.wikimedia.org/wiki/File:2016-10_time-lapse_Chicoutimi_Rivi%C3%A8re_du_Moulin.webm) | 希库蒂米秋林，日出光斑与水面倒影 | 11.63 | 0x010C | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [lases](https://commons.wikimedia.org/wiki/File:Lago_di_Lases_-_Bruma_mattutina.webm) | 拉塞斯湖水面晨雾与林缘倒影 | 20.50 | Syrio | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [longs-peak](https://commons.wikimedia.org/wiki/File:Lenticular_cloud_over_Longs_Peak%2C_Colorado_%28time_lapse%29.ogv) | 朗斯峰背风侧荚状云与山脊高反差 | 25.63 | Stepleton | [CC0](https://creativecommons.org/publicdomain/zero/1.0/) |
| [millstatt](https://commons.wikimedia.org/wiki/File:Millst%C3%A4tter_Berg_Unwetter_2009_0822.ogv) | 米尔施塔特山脊低垂暴雨云，前景树木逆光 | 28.93 | Joadl | [CC BY-SA 3.0 AT](https://creativecommons.org/licenses/by-sa/3.0/at/) |
| [obudu](https://commons.wikimedia.org/wiki/File:Fog.ogv) | 奥布杜高原晨雾穿过草坡与林缘 | 13.21 | Dotun55 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [okanagan](https://commons.wikimedia.org/wiki/File:Dying_Light_on_Okanagan_Mountain.webm) | 奥肯那根山旧火烧迹地，暮色中枯树和暗云 | 18.50 | Extemporalist | [CC0](https://creativecommons.org/publicdomain/zero/1.0/) |
| [pico-sacro](https://commons.wikimedia.org/wiki/File:Pico_Sacro_-_02_-_Time-lapse_-_Mirando_hacia_Vedra.ogv) | 皮科萨克罗山顶俯瞰林谷，多层云开合 | 29.60 | Xosema | [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) |
| [pinkney-lake](https://commons.wikimedia.org/wiki/File:Time_Lapse_Lake_v2.ogv) | 湖岸树冠上方白云快速变化与水面反光 | 12.95 | S J Pinkney (Stuart Pinkney) | [CC BY 2.0](https://creativecommons.org/licenses/by/2.0/) |
| [swabian-jura](https://commons.wikimedia.org/wiki/File:Falling-fog-hillslope.ogv) | 施瓦本山北坡，雾层沿山坡下泄 | 90.66 | Kreuzschnabel | [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) |
| [wilson](https://commons.wikimedia.org/wiki/File:Angeles_National_Forest_from_Mount_Wilson.webm) | 威尔逊山俯瞰林谷，急变暗云与山谷云影 | 29.00 | Tom Hawkins | [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) |
