# 第二批森林防火录像的独立复核

从此前待核的 [Project X](https://archive.org/details/smokenet-projectx) 目录中取回 61 段录像。根据设备时间、云台状态和两套登记，选出 9 段共 5,331 帧进入隔离复核。**新增已核实的独立首烟事件为 0 起。** 没有读取原烟雾标注或运行候选检测器。

## 资料和范围

保留[首批复核](FIRE_CAMERA_RESTART.md)的选择规则和分组。第二批只用原优先核对清单中缺同编号火场周界的 49 组。分组、隔离清单、登记编号、初筛日期及目录摘要先于本轮解码确定。原清单中的其余片段仍与本组一起隔离，禁止分到训练侧。时间相同、标题相似或画面来自多个机位都不增加火情数量。

- [UBC 数据说明](https://github.com/Project-X-UBC/smoke-detection-net)列明录像来源。原始压缩包只读取对应成员，逐段核对字节范围、CRC、长度和摘要。58 段为 MP4，3 段虽以 MP4 命名，实际为 Matroska 封装的 VP9。原件和补充登记表留在私有目录。
- 把[跨机构登记](https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0)按州、当地日及相邻日期与[美国林务局火情登记](https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_FireOccurrenceCurrentEdition_01/MapServer/0)的 2,814 条记录核对。49 组中 48 组有同州同日同名候选，31 组未触发冲突检查。两库可能共用原记录。
- 复合火场、共享登记来源、县名不符、位置差超过 1 公里、发现时间缺失或分钟不符、编号或近邻存在其他解释都保留待核。即使没有这些冲突，仍需查明拍摄对象。1 公里为初筛距离。
- [CalOES 公开站表](https://services.arcgis.com/BLN4oKB0N1YSgvY8/arcgis/rest/services/CalOES_California_Webcams/FeatureServer/0)及标题支持 54 段的候选方位计算。单独读取画面上的站名，在 59 段内至少两次得到相同字符串。站名含识别误差和历史别名，当年的镜头身份、方位与遮挡尚未证实。

## 从画面到复核任务

1. 逐帧读设备印在画面上的时钟。114,850 帧中读出 112,718 个时间，留空 2,132 个，排除 10,456 个重复时间上的帧。补充字形仅使用时间文字。按每段时长的十分位预设 9 个抽查位置，共 549 个，其中 16 个无有效读数。对剩余 533 个时钟裁片独立运行 Apple Vision，年月日和百分之一秒全部吻合。这只检验屏幕读数，时区和时钟误差尚未校准。
2. 仅在时间严格递增、相邻间隔不大于 5 秒、三项云台读数相同且持续至少 60 秒的区间内复核。时钟重复、缺测、转向、变焦处切段，倒退时停用该片。52 段有 313 个符合条件的区间。未验证的视角不补齐。相机显示值不能换算成绝对方位。
3. 假定显示时间与登记地钟面相同，22 段首末读数包含登记时刻，15 段有符合条件的连续区间包含该时刻。与跨库初筛取交集后得到 9 段，累计约 3 小时 33 分。其中 8 段的登记时刻前后各有至少 60 秒。3 组完整登记号吻合，1 组机构与编号片段吻合，另 5 组仍缺强编号依据。不同登记组有同名机位。不能把这些数字用于计算检出率、响应时间或误报台日。
4. 先冻结 9 个区间，再按之前的裁切规范去掉底部设备条。浏览器只显示相对时间和画面。逐张保留原片序号、播放时间戳、设备时间、云台读数和图片摘要供授权保管人核对。独立复核人不接触地点、登记时间、已有烟雾标注和模型结果。待复核档案、备份和工作台业务记录相互隔离。
5. 每个身份登录后优先恢复本人最后保存且尚未提交的草稿，保留原队列顺序。两批数据的匿名编号和存储清单分开。服务器重启或更换浏览器后仍可继续，不需要重做已保存的定位。

## 复算

下列变量指向授权保管的原目录。ID 包含首批冻结的 hold.json、index.json 和 official.json，CAT 是 Project X 目录尾部的 catalog.bin，MOV 为第二批原片目录。BANK、REF、PREVIOUS 分别为首批原片、时标及云台核对文件。MATCH 为按上述条件生成的第二批逐组跨库核对表。原件、独立复核结果、身份口令和备份不随代码发布。

```sh
umask 077
mkdir -p "$MOV" "$CLOCKS" "$POSES" "$VIEWS"
python -B -m scripts.fire_projectx_followup "$ID" "$CAT" "$MOV" --download
python -B -m scripts.fire_projectx_followup_clock "$MOV" "$BANK" "$CLOCKS"
python -B -m scripts.fire_projectx_followup_ptz "$MOV" "$CLOCKS" "$BANK" "$REF" "$PREVIOUS" "$POSES"
swiftc -O scripts/fire_projectx_stamp.swift -o "$WORK/reader"
find "$CLOCKS" -type f -name '*.png' | LC_ALL=C sort | "$WORK/reader" > "$WORK/stamps.txt"
python -B -m scripts.fire_projectx_followup_views "$MOV" "$CLOCKS" "$POSES" "$WORK/stamps.txt" "$MATCH" "$VIEWS"
python -B -m scripts.fire_blind_server check --root "$VIEWS" --collection projectx-followup
```

本轮使用 PyAV 16.1.0、NumPy 2.5.3 和 Pillow 11.3.0。首次只在新的私有目录中使用 init。续办使用原目录，备份恢复后使用备份对应的口令。完整性校验失败时停止该批复核，保留原档案。

```sh
python -B -m scripts.fire_blind_server serve --root "$VIEWS" --state "$STATE" --collection projectx-followup
```

独立复核工具只支持判读。后续仍需核实首烟区间、烟羽位置、事件归属和模型训练重叠。不得根据得分筛选复核片段，也不得把本批历史画面作为现场证据。
