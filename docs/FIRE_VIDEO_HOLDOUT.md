# 森林防火视频留出核对

本批封存 6 段公开原片，共 4,591 帧，287,955,587 字节。新增经确认的首烟事件为 **0 起**。封存期间未运行模型，不用于训练、调参、现场告警或验收。后续若用于分析，须将用过的片段及同一火场的其他素材移出盲测集。

| 来源与署名 | 来源页日期 | 媒体时长（秒） | 保留用途及限制 | 来源页授权 |
|---|---|---:|---|---|
| [Pika Fire，G. Edward Johnson](https://commons.wikimedia.org/wiki/File:Pika_Fire_from_Glacier_Point_Yosemite_CA_2023-07-15_18-46-56_1.webm) | 2023-07-15 | 15.423 | 林火烟羽背景。无首烟真值，8K 原片，仅供离线核查 | [CC BY 4.0][by] |
| [Kaiser Canyon，U.S. Forest Service](https://commons.wikimedia.org/wiki/File:Kaiser_Canyon_Fire_extreme_behavior.webm) | 2026-07-23 | 24.284 | 历史火场边界目录有同名同年事件，隔离 | [美国公有领域][us] |
| [Garnet Fire，Region 5 Photography，John McGraw Kilburn](<https://commons.wikimedia.org/wiki/File:VIDEO_20250831_FS_Sierra_GarnetFire_JMK_(54767768961).webm>) | 2025-08-31 | 29.966 | 火场黑线作业延时画面，不能当作独立自然起火 | [美国公有领域][us] |
| [山雾，Athulvis](https://commons.wikimedia.org/wiki/File:Fog_covering_mountain_time_lapse.webm) | 2023-11-21 | 45.733 | 延时干扰候选 | [CC BY-SA 4.0][sa] |
| [科布伦茨雾散，Renepick](<https://commons.wikimedia.org/wiki/File:Fog_disappears_over_Koblenz_(in_Germany)_in_September_2016_(time_laps).webm>) | 2016-09-24 | 25.685 | 约 90 分钟压缩，延时干扰候选 | [CC BY-SA 4.0][sa] |
| [奥尔南云层，madlag](https://commons.wikimedia.org/wiki/File:Clouds_Time_Lapse.webm) | 2009-10-12 | 19.600 | 延时干扰候选 | [CC BY-SA 2.0][sa2] |

日期只记录来源页信息，未推断时区。原片的呈现时间戳（PTS）只代表播放时间。固定监控机位、观测起止、可辨烟雾首帧和无烟真值均未核定。雾云片不能折算为无火台日，也不能作为正式阴性样本。

## 复核

私有目录保留来源页、未转码视频、逐帧摘要、历史视频摘要和清单。公开仓库只包含核对工具和出处。清单 SHA-256 固定为 `43a47713e4e2959f49a38cdb45e2d9237d075b4cdec5b2491373fef5b6e28c5d`。

```sh
python3 scripts/fire_video_holdout.py "$GA_FIRE_VIDEO_HOLDOUT"
python3 scripts/fire_video_holdout.py "$GA_FIRE_VIDEO_HOLDOUT" --redecode
python3 -m unittest tests.test_fire_video_holdout
```

将 `GA_FIRE_VIDEO_HOLDOUT` 指向清单所在目录。首条命令校验原片、来源页和摘要，核对原始时基、帧数、首尾 PTS、单调性和重复帧。第二条使用 FFmpeg 从原片复算。封存环境为 FFmpeg 8.1.2，若版本引起结果差异需单独核查。第三条包含私有目录联测，未设置变量时只运行通用检查。

Garnet 黑线作业原片在读取时产生 112 字节包截至 111 字节的警告。再次下载的 2,478,043 字节文件与封存文件逐字节相同，文件长度和摘要也匹配来源响应，899 帧摘要可复现。该片保留作原始资料，隔离于评分和训练之外。

与封存时另外 63 个历史视频比对的是原片字节摘要。6 段内部及相互之间还比对了解码后的逐帧 SHA-256，未发现完全相同帧。该检查无法排除历史片段的裁剪、转码、同一事件不同视角或公开预训练集重叠。不得据此声称跨事件独立盲测通过。

[by]: https://creativecommons.org/licenses/by/4.0/
[sa]: https://creativecommons.org/licenses/by-sa/4.0/
[sa2]: https://creativecommons.org/licenses/by-sa/2.0/
[us]: https://commons.wikimedia.org/wiki/Template:PD-USGov-USDA-FS
