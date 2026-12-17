# 固定机位连续值守对照

帕洛马山 Boucher Hill 固定西向机位 `bh-w-mobo-c`，美国太平洋时间 2026 年 12 月 3、4 日连续两天，共 2,880 个实拍分钟。每日 1,440 个不同帧，间隔 58 至 62 秒，跨日间隔 61 秒。机位与过往 FIgLib 样本有重叠，本次日期在已有样本之后。

**两天的真实火情均未知**。此批可检验遮挡、能见度恢复、候选提示和连续回放。不能把全部分钟计作无火负例、把模型提示直接计作误报，或据此宣称台日误报率、60 秒内检出和在线可用率达标。

## 原始时间与影像

- 按 [UC San Diego 归档说明](https://www.hpwren.ucsd.edu/caminst.html)和[摄像头用户指南](https://www.hpwren.ucsd.edu/cameras/help.html)，每个自然日对应 8 段 3 小时视频，每段 180 帧。以逐帧文件名中的 Unix 秒配对，校验 `America/Los_Angeles` 当地日期和分钟序号，不使用视频的加速播放帧率推算现场时刻。每段第 91 帧与独立按时间获取的原始 JPEG 对照，16 个抽查点的灰度平均绝对误差均低于前后相邻帧。未逐张独立核对所有原始 JPEG。
- 16 个 MP4 和对应清单共 669,275,196 字节。保留 3072 × 2048 原视频，等比例缩小到 1536 × 1024，按 JPEG 质量 95 编码。每天各自保存 `source.json`、`clock.json`、`inputs.json`。输入只含 site、group、stamp、digest、file、size，未嵌入标签。12 月 3 日位于私有根目录，12 月 4 日位于 `20261204/`。分别通过 `fire_plume_replay.intake`，独立起算时分别有 1,431 和 1,430 帧满足三段历史时间匹配，未计入配准失败。
- 抽查显示 3 日白昼林线长期不可辨，可能有浓雾或镜面水汽。4 日清晨还有遮挡，10 至 11 时可见山脊附近大片白色云团状物，中午林地清楚，下午明显逆光，傍晚有晚霞。定性观察没有气象仪或现场调查佐证。

## 独立查验的范围

补查 [WFIGS 事件点](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)。本地保留 `WFIGS-query.txt` 与 `WFIGS-snapshot.json`，查询加州 WF 类且 UTC 发现时间为 2026-11-27 至 12-06 前的 55 个点。在两观测日内，最近的新记录距公开机位约 121.3 公里、方位约 297.4°，在西向 90° 名义视场内。11 月 27 日还有距离约 38 公里的记录。事件点不是烟羽位置，发现日不等于持续燃烧时间，登记也不覆盖全部可能烟源。此结果没有给出无火证明。

## 离线复验与使用范围

使用 Python 3.12、OpenCV 5.0.0（FFmpeg 后端）、NumPy 和 requests。仓库根目录运行以下命令，`PRIVATE_DIR` 指向私有的连续值守对照目录。

```sh
umask 077
python -m unittest tests.test_fire_watchday
python -m scripts.fire_watchday "$PRIVATE_DIR"
```

默认离线。首次取回公开归档才增加 `--fetch`，如需单日加 `--day 20261204`。只允许上述两个历史日期，串行限速。归档可能在约 90 天后下线，已缓存原件需保留。摘要不符、缺帧、乱序或解码器产生不同字节时停止，不能补帧替代。私有历史复测与现场告警证据分离。

Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/). 仅在非商业研究评估范围内使用归档数据，禁止人员识别和跟踪。商用前依 [HPWREN 条款](https://www.hpwren.ucsd.edu/cc.html)核实登记、署名、成果回馈和禁止再分发等条件；本次未登记、未发布图像、未取实时资料。
