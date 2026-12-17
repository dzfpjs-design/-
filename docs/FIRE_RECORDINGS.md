# FIRESENSE 连续视频回放

这批短片用于检验录像解码、帧间隔处理和回放稳定性。发布者给出的是整段视频的烟雾类别。资料里没有独立林火编号、首个可辨烟时刻、逐帧烟羽位置或实际设备曝光时钟。**计入高频视频输入测试，新增已确认独立林火 0 起。** 不能用于验收起烟后 60 秒告警、每台每日误报数或现场告警合并率。

## 数据来源与许可

Nikos Grammalidis、Kosmas Dimitropoulos、Enis Cetin，2017 年 7 月 31 日，[FIRESENSE database of videos for flame and smoke detection](https://doi.org/10.5281/zenodo.836749)，Zenodo。[官方记录](https://zenodo.org/records/836749) 标明 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。只取烟雾包，保留原 ZIP 与未经转码的 AVI，另行生成技术索引。私有目录中保留原始元数据、署名和许可全文，分别为 `record.json`、`SOURCE.txt`、`CC-BY-4.0.txt`。后续如展示或分发片段，应保留作者、来源、许可及改动说明。含人物或非林地场景的画面不作为现场事件展示。

## 解码核验

对全部 22 段原片逐个核对 ZIP CRC32、文件尺寸与 SHA-256。FFprobe 9.0 从头到尾读取视频帧并提取媒体时钟，OpenCV 5.0.0 的 FFmpeg 后端再次解码，逐片核对帧数和分辨率一致。两者均依赖 FFmpeg，不代表不同硬件解码器均已验证。再次禁止网络请求执行索引生成，输出与封存记录一致。

| 分类 | 片数 | 文件声明帧数 | 解码帧数 | 媒体时长 |
|---|---:|---:|---:|---:|
| 有烟片段 pos | 13 | 10,003 | 9,999 | 530.0014 秒 |
| 干扰片段 neg | 9 | 7,719 | 7,153 | 303.7733 秒 |
| 总计 | 22 | 17,722 | 17,152 | 833.7747 秒 |

优先用于持续超过一分钟的回放测试的原片如下。文件名相对研究根目录内的 `连续视频/FIRESENSE/`。

| 文件 | 分辨率 | 每秒帧数 | 解码帧数 | 媒体时长 |
|---|---:|---:|---:|---:|
| `pos/testpos04.820.avi` | 640×360 | 25 | 1,964 | 78.56 秒 |
| `pos/testpos05.821.avi` | 320×240 | 4.6905 | 514 | 109.58 秒 |
| `pos/testpos07.823.avi` | 320×240 | 10 | 701 | 70.10 秒 |
| `neg/testneg04.810.avi` | 704×576 | 25 | 2,840 | 113.60 秒 |

五段存在声明帧数与实际帧数差异。干扰片 `neg/testneg03.809.avi` 声明 748 帧，实际解码 182 帧。媒体时间戳从 0 到 747，181 个相邻间隔中 177 个大于标称步长。四段有烟片 pos10 至 pos13 的首帧时间戳均为 1，各比文件声明值少一帧。保留原始间隔与起点，不推断设备掉帧，不复制图像凑满声明值。

## 使用方法

环境需提供 Python、requests 和 ffprobe。FIRESENSE_DIR 指向上述私有目录。

```sh
python -B -m unittest tests.test_fire_recordings
python -B -m scripts.fire_recordings "$FIRESENSE_DIR"
```

首次按范围下载，未完成时可续传已校验长度的分段。整包必须通过发布者 MD5 和固定 SHA-256 后才解包。仅提取预定 22 个成员。断网复测复用现有文件，校验失败时停止，不改写已有结果。

- `manifest.json` 为每段一行的记录数组。用 file 和 sha256 核对源片，用 decoded_frames 核对实际帧数。declared_frames 只作排查。检查 frame_count_match、off_cadence_steps、estimated_pts 与 decoder_reported_error。
- pts_file 指向解码顺序的整数时间戳列表，按 pts_sha256 验证。time_base 和 fps 存放有理数字符串。媒体秒数为 `pts[i] × time_base`，从首个解码帧开始回放时使用 `(pts[i] - pts[0]) × time_base`。相邻帧间隔按真实差值计算。
- 处理历史录像时使用独立回放标识，保留源文件身份。整段标签不得写成逐帧结论、真实火灾或学习授权。验收实际监控传输和通知延迟仍需带现场采集时钟的资料。

| 私有文件 | SHA-256 |
|---|---|
| smoke_videos.1407.zip | `876035a132f81119504e9fa53634d56215dd84b29c986d373bff4ee638b37eea` |
| manifest.json | `ec2d72c0e4018efd138420d6070bb8ce71331129fc4c791fe8a3177985ac2829` |
| lock.json | `e422c7dd1b6445acbe5261f65af7f510086871fee26e02c92b35af6796dbce35` |

原始包为 197,589,846 字节，发布者提供的 MD5 为 `5ee6bc867c4a9332b4e75f308c26fc23`。仓库只保留采集、校验代码和本说明。
