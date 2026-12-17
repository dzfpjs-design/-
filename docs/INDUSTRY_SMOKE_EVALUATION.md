# 固定机位烟雾识别与补查核验

2026-12-17 对两个本地 ONNX 模型做了逐帧回放。业务判断分三层。主模型达到告警线，保留原告警。低于告警线且有同一位置的历史依据时，提出烟雾补查。画面缺失细节、重复、过时或只有单一弱线索时，单独请求补拍或复看。后两层不抬高主模型分数，不作为独立来源，也不能据此解除已有警情。

## 火情样本

[HPWREN FIgLib](https://www.hpwren.ucsd.edu/FIgLib/) 的四次火情各 31 张。以档案首帧为零点，每分钟一帧，至第 30 分钟。所有判断只用当前和过去的图像。依据[烟羽标注](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/Miscellaneous/Labels/HPWREN-BB/CSV/index.html)，检测框与标注框交并比至少 0.5 算定位命中。表中的补查均指低于告警线的新增线索，首次定位时间取实际采样时刻。

| 火情日期与机位 | 原告警帧 | 新增补查帧 | 定位命中帧，单帧 → 含补查 | 首次定位，单帧 → 含补查 |
| --- | ---: | ---: | ---: | --- |
| 20160604 rm-n | 3 | 2 | 3 → 5 | 1 分 → 1 分 |
| 20160619 om-e | 24 | 1 | 1 → 1 | 30 分 → 30 分 |
| 20160711 ml-n | 0 | 0 | 0 → 0 | 均未发现 |
| 20160718 mw-e | 16 | 7 | 14 → 20 | 10 分 → 3 分 |
| 合计 | 43 | 10 | 18 → 26 | 覆盖 3 起，漏掉 1 起 |

以上增益来自之前已离线验证的连续画面规则，本轮将这些规则接到双模型推理。辅助模型单独反复高分会多产生 25 帧线索，全部来自第一起已告警的事件，按上述标准没有新增定位命中。最终仅建议对这 25 帧补拍复看。另外两起分别有 2 帧单独弱线索。没有将这些采集建议计入新增烟雾补查。

## 干扰样本

美国国家公园管理局的 8 段录像共 179 帧。云海段的 24 帧误报仍然存在，原始告警全部保留并明确标记大范围干扰风险。另有 1 帧历史告警位置持续异常，建议用另一机位复核。没有证据表明原始误报率已下降。

| 公开录像 | 帧数 | 原告警 | 新增烟雾补查 | 仅建议补拍或复看 |
| --- | ---: | ---: | ---: | --- |
| [峡谷云海](https://www.nps.gov/media/video/view.htm?id=3612C173-14C7-44D5-A167-9445A301BE88) | 25 | 24 | 1 | 0 |
| [山顶暮云](https://www.nps.gov/media/video/view.htm?id=4C25871C-EAC7-4E76-84BE-0F77DAC5384F) | 14 | 0 | 0 | 2 帧细节不足 |
| [风雪云层](https://www.nps.gov/media/video/view.htm?id=80FE56DB-7CCB-40A6-9EEA-C9E5DB369E1B) | 35 | 0 | 0 | 0 |
| [林冠逆光](https://www.nps.gov/media/video/view.htm?id=8C7A8FCB-A1F3-787A-8521EC1B84BBA0FA) | 34 | 0 | 0 | 0 |
| [草甸云影](https://www.nps.gov/media/video/view.htm?id=D97D8FF7-B858-D6EF-D2E455EDB395294E) | 24 | 0 | 0 | 0 |
| [红杉林雾](https://www.nps.gov/media/video/view.htm?id=DF2E96F7-C3A9-2CAE-A9ACBB156616B570) | 12 | 0 | 0 | 0 |
| [海岸雾](https://www.nps.gov/media/video/view.htm?id=E15AC08A-A4B0-C708-82080C9ACDE99606) | 15 | 0 | 0 | 0 |
| [林溪瀑布](https://www.nps.gov/media/video/view.htm?id=E248DA0A-AEB5-7693-C969666B6A06E2DF) | 20 | 0 | 0 | 1 帧弱线索 |
| 合计 | 179 | 24 | 1 | 3 |

框面积占比至少 15% 时，对已有告警和烟雾补查增加云雾干扰提示。该阈值参考过这批样本，大火烟羽也可能满足条件。延时录像按播放时间抽样，不能反推真实响应时长。帧间高度相关，以上帧数不能折算成独立事件数或外场准确率。

## 复算

运行脚本需要本地受信的检测模型和既有样本清单。仓库不分发权重、原图或录像。清单为数组，每一项包含 origin、site、view、t（秒）、file（相对于清单的图片文件）、sha256、truth（0 或 1）、width、height。正样本的 bbox 为原图像素左上角和右下角坐标。脚本按来源、机位和时间排序，每组独立，逐张校验哈希并拒绝重复文件。每个机位输出一行汇总，包含定位、首次命中、额外补查、补拍原因和耗时。

在项目根目录，使用配置好 GA_SMOKE_PRIMARY_ONNX、GA_SMOKE_SECONDARY_ONNX 和相应的 GA_SMOKE_PRIMARY_SHA256、GA_SMOKE_SECONDARY_SHA256 的视觉环境。将 MANIFEST 指向本地清单。

```sh
PYTHONPATH=src python -m unittest tests.test_smoke_detector
PYTHONPATH=src python scripts/evaluate_smoke_detector.py "$MANIFEST"
```

- 主模型和辅助模型都是单类烟雾检测器，输入边长分别为 1280 和 1024。主告警线为 0.5。两个模型的原始分数不代表已校准的火灾概率。
- 主权重 SHA-256 为 `a57792ebf357366d93c1ab01f9e9054c306ed2fad6cddf8df5fc2bd2df9005bf`，辅助权重为 `a79cedbe557230f2e16af2a3506cd524dcb6afd2a8fdd9c1c5b9173b5d8c94e6`。
- 303 个文件的 SHA-256 小写十六进制文本按字典序排序，无分隔符拼接后再取 SHA-256，结果为 `d3e094091eccf48bcfc2b98ee285334711c917016d2000d85fe983fc6b9e851f`。
- 本地 arm64 CPU，Python 3.12.14，ONNX Runtime 1.31.0，OpenCV 5.0.0，NumPy 2.5.4，Pillow 12.3.0。每模型 3 个计算线程。303 帧平均每帧 481.5 毫秒，12 组各自的第 95 百分位耗时在 467.6 至 504.1 毫秒之间。计时从解码到当前帧判断，复用模型，不含启动、网络、设备和入库时延。

四起火情不足以评估不同地区、夜间、低能见度和远距离小烟羽的检出水平。20160711 全程漏检，20160619 仅最后一帧满足定位标准。标注在相邻帧可能共用矩形，不能排除基础模型预训练见过公开画面。此次只验证离线视觉链路，仍需用当地连续视频和现场反馈独立评估，不能据此替代人工接警核实。

## 葵花八号公开渲染图复核

仅用于离线查看成片中的颜色和位置变化。视频已叠加地图、文字并经过压缩，红色来自原作者的显示色表。没有读取亮温、经纬度或火点产品，不产生业务观测或告警，不能用像素数估算着火面积。

1. [CIMSS 35283](https://cimss.ssec.wisc.edu/satellite-blog/archives/35283) 的[第一段录像](https://cimss.ssec.wisc.edu/satellite-blog/images/2019/12/191229_himawari8_shortwaveInfrared_longwaveInfrared_Australia_pyroCb_anim.mp4)取上半幅 3.9 微米通道。原图 1282 × 964，分析框为 [10, 65, 1190, 425]。
2. [CIMSS 35342](https://cimss.ssec.wisc.edu/satellite-blog/archives/35342) 的[第一段录像](https://cimss.ssec.wisc.edu/satellite-blog/images/2020/01/200104_himawari8_visible_shortwaveInfrared_Australia_fires_anim.mp4)取右侧 3.9 微米通道。原图 2204 × 962，分析框为 [1112, 62, 2194, 840]。

坐标采用原视频左上角为零点的 [左, 上, 右, 下]，不含右、下边界。裁切排除标题、色条和角标，第二段另外遮蔽 11 个站点文字区。只接受红通道至少 145 且绿蓝通道均不超过 80 的像素，白色与蓝色地图线不匹配。用 3 × 3 开运算去散点，连续三个不同时间字幕的画面中同一像素均为红色，才计入持续色斑。连通区域至少 12 像素且宽高均至少 3 像素。超过分析区五分之一变红时中断计数。两段均未触发该条件。

两段原片均为每秒 4 帧，每段首尾共排除了 4 帧相同时间字幕的停留画面。第一段 111 帧中有 107 个不同时间画面，其中 105 个存在持续红斑。第二段 273 帧中有 269 个不同时间画面，其中 263 个存在持续红斑。下表 UTC 来自人工核对画面左上角时间，帧号从 0 开始。峰值为各连通区域的持续红色像素合计最大值。

| 录像与节点 | 帧号 / 播放秒 | 画面 UTC | 持续红色像素合计 | 最大连通区范围 |
| --- | --- | --- | ---: | --- |
| 35283 首次满足条件 | 4 / 1 | 2019-12-29 06:20:00 | 96 | [477, 78, 491, 85] |
| 35283 峰值 | 63 / 15.75 | 2019-12-29 16:20:00 | 1646 | [456, 78, 506, 128] |
| 35283 最后 | 108 / 27 | 2019-12-29 23:50:00 | 1435 | [477, 78, 512, 127] |
| 35342 首次满足条件 | 8 / 2 | 2020-01-03 22:07:09 | 24 | [1352, 645, 1358, 649] |
| 35342 暗色像素占比最高 | 89 / 22.25 | 2020-01-04 01:29:44 | 903 | [1352, 641, 1374, 657] |
| 35342 峰值 | 174 / 43.5 | 2020-01-04 05:02:15 | 3582 | [1528, 445, 1559, 500] |
| 35342 最后 | 270 / 67.5 | 2020-01-04 09:02:15 | 445 | [1756, 681, 1778, 700] |

**暗色和曝光干扰。** 第二段第 89 帧，三通道均不高于 25 的像素占分析区 35.143%，持续红斑为 903 像素。第 174 帧暗色占比降到 11.103%，持续红斑反而达到 3582 像素。大范围变暗与红斑变化并不同步。算法不把暗色当作火点，也无法从视频判断曝光参数、云层遮挡或地表变化各自的影响。相邻画面共享色斑只说明显示区域重复出现，无法确认同一地面目标。

两段原片按 SHA-256 固定版式。未知文件、裁剪版、缺帧和帧率改变均拒绝分析。将两个变量指向本地存档，使用同一视觉环境运行。带 --frames 可逐帧核对原画面中的检测框和播放时间。

```sh
python -m unittest tests.test_smoke_himawari_render
python scripts/evaluate_himawari_render.py --frames "$VIDEO_35283" "$VIDEO_35342"
```

## 独立视频回放

另取 [Henderson Fire 机位档案](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/20261015_HendersonFire_buff-s-mobo-c/index.html) 的 MP4 摘要和同目录文件列表。该机位事件与上述 303 张样本分开。原片 81 帧，以 4 帧每秒播放，档案采集间隔约一分钟。按原始文件名恢复采集时间，每隔一帧抽取一帧，缩放到 1080 × 720 并以 JPEG 质量 72 编码，再按时间顺序交给本地双模型。时间分组依据档案零点，不能当作逐帧人工真值。

| 段落 | 抽取帧数 | 越过 0.5 | 仅补查 |
| --- | ---: | ---: | ---: |
| 零点前 | 20 | 0 | 0 |
| 零点及以后 | 21 | 11 | 5 |

本次首次达到告警线的是 2026 年 10 月 15 日 20 时 47 分 18 秒 UTC。41 帧推理与解码约 19.36 秒。用已取得使用许可的原始文件复查，视频和模型权重均不进代码仓库。

```sh
PYTHONPATH=src python scripts/evaluate_fire_video.py "$VIDEO" "$DIRECTORY_INDEX"
```

Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/). Copyright © The Regents of the University of California. [数据许可与署名](https://www.hpwren.ucsd.edu/cc.html) · [FIgLib 与 SmokeyNet 论文](https://doi.org/10.3390/rs14041007)。本次归档数据仅用作独立离线评估。生产设备和商业使用需另行核对许可。

## 葵花八号原始影像

使用 [NOAA 公开档案](https://registry.opendata.aws/noaa-himawari/)、[日本气象厅 HSD 数据格式](https://www.data.jma.go.jp/mscweb/en/himawari89/space_segment/hsd_sample/HS_D_users_guide_en_v13.pdf) 和 [NOAA-20 同期火场记录](https://www.ssec.wisc.edu/jpss-sdoc/posts/2019-australian-wildfires/fires-near-mallacoota-over-31-december-to-1-january/)。取澳大利亚马拉库塔附近 2019 年 12 月 30 日 5 个时次，分别读第 7 和第 13 波段的 HSD 文件，共 10 份。脚本核对文件摘要、扫描时间、投影和有效计数。本次已知火场回溯选点，不能外推判别精度。

```sh
python scripts/himawari_fire_sample.py --directory "$DATA" --download
python scripts/himawari_fire_sample.py --directory "$DATA"
HIMAWARI_SAMPLE_DIRECTORY="$DATA" python -m pytest tests/test_himawari_fire_sample.py
```

本案例以 B07 亮温至少 320 K、与 B13 亮温差至少 20 K 筛选，连续三次满足才标记持续热异常。51 × 51 像元范围的候选数量依次为 26、30、6、0、0。同一示例像元的前三次 B07 亮温为 363.241、394.502、328.151 K，后两次因长波低温疑似遮挡，保留无法判断。亮温不能解释成地表实际温度。热异常单独进入火险研判，不能代替摄像头烟雾判读或现场结论。

业务核验在隔离工作区进行。以 2019 年的原始时间接收时，历史记录保留且不进入当前预判。另用标明来源时间的独立回放输入验证异常进入巡护排序，未增加烟雾告警。视频和卫星来自不同地点、不同年份，不互相作证。
