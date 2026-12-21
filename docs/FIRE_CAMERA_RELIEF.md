# 森林防火 · 机位、遮挡与同期录像核验

## 对值班和复核的影响

摄像头转动、比对失败或持续无法确认原视野时，保留达到告警线的烟雾画面，单独核查。即使同一林班已有烟感报警，也不凭该画面确认两者位于同一处。画质不足和视野异常可以同时存在。视野未确认的画面不能给原事件补证、延续原位置的重复告警判断或作为训练正负例。历史记录中已有相应异常标记的画面也会复查，缺失的历史标记无法事后还原。初次接入的短暂建参和已有疑点后的重新建参分别处理。

在隔离工作区，用已开放的原始照片构造切换顺序，运行本地模型和真实数据库。先报烟感，再在固定参照形成前切换至出现烟雾的画面，得到两张任务单。重连后可从独立任务读取逐字节相同的原图，研判保留“需补充观测”，训练库没有这帧。已有参照时，原区域补拍和新方向报警在手机及桌面端可分别查看，经另一进程读取仍对应各自证据。另用 FIRESENSE 录像通过本机 RTSP、采集器、处理器和浏览器复测一次值班提示。上述时序均为受控回放，不能推得现场检出率或发现时延。

## 留出资料的用途

原始 113 段录像对应 113 个公开登记编号。登记时刻不能代替首烟时刻，登记点和镜头方向也不能保证能拍到烟。原清单、分组、标签和历史结果均不改写。本次不查看留出画面、不生成模型分数，不依据地形移除难例。补充机位只用于核对时空关系。新增符合独立验收条件的事件为 **0 起**。

用 12 块 Copernicus GLO-30 数字表面模型沿 WGS84 测地线每隔至多 15 米取样，接缝处按像素中心双线性插值。地表分辨率不会随采样加密而提高。机位及登记点分别取中心和四向偏移 30 米、150 米的五个位置，组成 25 对。计入地球曲率，比较有效半径从地球半径至其 4/3 的两端。首次计算假设相机高出表面 5 至 30 米，再放宽到 1 至 60 米复算。以上均为敏感性假设，尚无实测安装高度、精确起火点和当时折射条件。

| 登记点上方的假定高度 | 放宽后各取样组合均受阻的原视线 | 至少另有一个取样组合均通畅的机位所对应的受阻事件 |
|---|---:|---:|
| 地表 | 67 | 0 |
| 50 米 | 56 | 5 |
| 100 米 | 51 | 4 |
| 300 米 | 39 | 4 |

同一登记可跨高度出现。视线受阻不能排除上升或漂移的烟，射线通畅也无法保证能分辨烟。这里的地形筛查不向任何现场摄像头写入可见性结论。

按封存目录中可用的可见光机位，限定距离登记点 1 至 55 公里、与原机位相隔至少 500 米、视场向内余量至少 6 度，得到 460 个候选角度。对同一高度仅在原机位全部受阻、另一机位全部通畅时寻找同期录像。7 个已有登记获得 13 段录像，全部核对文件和时间表并解码至空输出，共 2,340 帧。登记前后 10 分钟内 260 次曝光，其中 96 次与原机位相差不超过 5 秒。每段均存在超过 60 秒的采样间隔，不能交错拼成一条高帧率录像。8 段存在其他潜在火场，3 段同期还有位置不明的登记，二者可重叠。

新视角让两个旧隔离组发生关联。保留原始 41 个组的身份，排重时至少合并为 40 组，其中新合并的一组覆盖 9 段原录像。双审后还须按更正的编号及机位日期继续传播排除，见[跨来源排重](FIRE_OPENED_CROSSCHECK.md)。

## 使用原始授权材料复测

在私有目录运行，使用已锁定的登记快照、机位目录、瓦片与摘要清单、录像和拍摄时刻回执。代码库不分发这些资料。地形计算使用带 rasterio、numpy 和 pyproj 的 Python 环境，时钟复核使用项目 Python 3.12 及 ffmpeg。已有结果仅在摘要一致时可复用。缺失或更改输入会中止。

~~~sh
umask 077
export PYTHONPATH=src:.
PRIVATE="$ROOT/机位通视与同期核验-0212"
HOLDOUT="$ROOT/林区远景细节-1222/同视场分组/holdout.json"
"$GEO_PYTHON" -B -m scripts.fire_camera_relief "$HOLDOUT" "$PRIVATE/高程" "$PRIVATE/通视"
"$GEO_PYTHON" -B -m scripts.fire_relief_views "$HOLDOUT" "$PRIVATE/高程" "$PRIVATE/通视/profiles.json" "$ROOT/新火情留出-1221/sites.js" "$PRIVATE/通视/views.json"
python -B -m scripts.fire_second_angles "$ROOT" "$PRIVATE" --decode
GA_FIRE_RELIEF="$PRIVATE" "$GEO_PYTHON" -B -m unittest -q tests.test_fire_camera_relief
GA_FIRE_OPENED_ROOT="$ROOT" python -B -m unittest -q tests.test_fire_opened_crosscheck tests.test_fire_incident_units tests.test_fire_second_angles
~~~

## 数据来源与边界

Data courtesy of [HPWREN, University of California San Diego](https://www.hpwren.ucsd.edu/). 本次仅在本地研究中使用超过 24 小时的历史资料。有关商业使用及实时接入的条件见[来源方的使用条款](https://www.hpwren.ucsd.edu/cc.html)。HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools.

[Copernicus Digital Elevation Model on AWS](https://copernicus-dem-30m.s3.amazonaws.com/readme.html)，2026 年 12 月 21 日获取。高程衍生结果的来源声明如下。

Produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA. All rights reserved.
