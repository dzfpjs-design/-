# 摄像头烟雾漏检逐帧复核

2026-12-18。值班工作台继续沿用已部署的告警策略。下文的两种补查只用于对照，均未接入现场告警、派单或设备控制。

## 值班员为什么没看到告警

同一批 8 路视频经本机 RTSP 网关回放两轮，使用实际取流处理器、已锁定的两套模型、隔离数据库和浏览器。两轮分别有 2,385 和 2,388 帧能用 JPEG 摘要逐一对应到转码后帧号。对每帧复核两模型分数，容差 0.0001，主模型是否达到 0.5 必须完全一致。对每批核对选图、入库、告警新建或关联。11 和 12 条新告警均有页面显示记录。显示记录只说明页面展示过该告警，签收另计。

- 07 号烟雾片两轮各抽到 274 帧，最高分约 0.488 和 0.451。转码前 701 帧中只有 445、446、448、460 号达标，转码后仅 446、448、460 号。两轮取样均错过全部三帧。此处帧号从 0 开始。
- 13 号片转码前后分别只有 15 和 10 帧达标。转码后达标帧集中于片首半秒。两轮分别出现 2 帧和 6 帧达标，后者落入 5 批，4 条新建、1 条关联。
- 4 路干扰片均无越线。此次回放为短片循环，无法推算每台日误报或重复告警合并率。

## 两种补查的取舍

使用已参与开发的 FIRESENSE 13 段含烟视频和 9 段干扰视频。逐帧核对原片和一次 H.264 转码后的相对时间戳，各 17,152 帧。以 PyAV 解码，最大 1280 × 720，JPEG 质量 72。每个视频取最初 250 毫秒内各帧作为不同起点，后续间隔至少 250 毫秒，再改变每五帧一批的分组位置。各组合大量重复使用相同画面。表中计数为整段至少一次响应的组合数，不能当作独立火灾检出率。

| 画面 | 组合数 | 主模型 | 主模型加连续相邻帧复查 | 相邻帧新增推理次数 / 主采样次数 |
|---|---:|---:|---:|---:|
| 含烟原片 | 380 | 355 | 365 | 1,665 / 49,995 |
| 含烟转码片 | 380 | 345 | 350 | 1,611 / 49,995 |
| 干扰原片 | 310 | 0 | 0 | 85 / 37,295 |
| 干扰转码片 | 310 | 0 | 0 | 95 / 37,295 |

**复查紧邻的上一帧。** 一批画面均未达到告警阈值时，对主模型分数在 [0.4, 0.5) 且有定位的样本，仅检查同一连续读流中未被抽取、相隔最多 250 毫秒的前一帧。要求图像不同、该帧达到 0.5、两框交并比至少 0.30。禁止跨断流或无效时钟借帧。离线按实际两轮取样位置回查，可以从 447 回到 446、从 449 回到 448。两轮原处理器未提交这两张补帧，不能事后记为检出。转码后新增的 5 个组合全部来自 07 号片，05 号片逐帧也无达标响应。

单独使用 07 号每秒 10 帧的 RTSP 流，将取样起点错开一帧，每组每 300 毫秒取样。前后复测的 225、225、224 张主采样画面逐一相同。主模型分别命中 2、1、0 帧。第 447 帧是第三组新一批的第一张。允许在同一连接内跨批保留上一帧后，第三组也识别出 446 号帧。该次从 447 号帧解码计时到本地复查结束约 1.56 秒，没有测量从可见烟雾到值班员收到告警的时间。另一次四路连续回放有 1,140 张主采样和 30 次额外推理，未增加有响应的视频数。以上试验不写业务库。新增推理次数未计入缓存、编码和传输的额外消耗。

**同一张图缩小再识别。** 每批无主告警时最多复查一张候选图，缩至 640 后居中放置。要求复查分数至少 0.5、区域足够小、与候选位置交并比至少 0.30。转码含烟片也只有 07 号增加 5 种组合。两种方法共用主模型，不能作为两个独立证据源。

另取 12,685 张历史画面，按单张预测并封存后再关联标注。以与人工烟羽框交并比至少 0.50 为定位命中。450 张有标注画面覆盖 50 组，主模型命中 11 组，缩图新增 4 组。记录起点后 0 至 60 秒内有标注的 49 张画面覆盖 28 组，主模型有 1 张响应但定位未命中，缩图仅补到 1 组。其余事件画面中，起点前 1,332 张有 1 张主响应，105 张无明确标注的画面无响应。

10,798 张对照图有 72 张主响应及 151 张缩图补充线索。其中 146 张补充线索集中在同一机位相近位置。该处仍需独立核实，不能将所有对照图视为无烟，也不能把 146 张画面记为 146 次误报。详见[原图微小烟羽定位](FIRE_SPROUT.md)。优先改进真实林区早期小烟羽的定位与固定背景辨别，再在未参与开发的事件上复测。

## 复测

沿用[摄像头运行环境](FIRE_RUNTIME.md)，配置模型文件和摘要、推理及解码解释器、FFmpeg、MediaMTX，使用 Core ML。ROOT 是私有数据根目录，包含历史原图及连续视频。D 必须与 FIRESENSE 同级。原始媒体、数据库及工作台截图均不提交。以下分组和顺序对应本次封存结果。

```sh
export GA_SMOKE_PROVIDER=coreml
export GA_FIRE_TEMPORAL="$ROOT/连续视频"
A="$GA_FIRE_TEMPORAL/FIRESENSE"
D="$GA_FIRE_TEMPORAL/网关逐帧复核"
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_probe probe "$A" "$D" 3 pos07 pos13 neg07
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_probe probe "$A" "$D" 3 neg01 neg06 pos02 pos04 neg04 pos01 pos03 pos05 pos06 pos08 pos09 pos10 pos11 pos12 neg02 neg05 neg08 neg09
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_probe probe "$A" "$D" 1 neg03
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_compare "$A" "$D" lock-6607a138e43c.json lock-6a6f57e0e29a.json lock-f3ad335103fb.json
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_stills "$ROOT" "$D/stills"
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_score "$ROOT" "$D/stills" "$STILLS_SHA"
```

STILLS_SHA 取封存预测时输出的摘要。旧版 OpenCV 采样在 neg03 不规则时间戳上与本次 43 张均不一致，保留独立记录。以下命令需要配置一次性本地 PostgreSQL 测试库、私有存储、已构建前端与 Chromium。两次输出目录都必须是新目录。重新采集时分别记录 matched.json 的摘要 TRACE1 和 TRACE2。PLAN_SHA 对应 compare 文件。RESULT_SHA 对应当前 results.json。只使用核准过的输入摘要。

```sh
export GA_FIRE_WIRE_ARCHIVE="$D"
for run in aligned aligned-2; do
  GA_VIDEO_WATCH_READERS=8 GA_FIRE_RTSP_TRIAL=trace GA_FIRE_RTSP_OUTPUT="$D/$run" \
    "$UX_PY" -m pytest -q tests/test_fire_rtsp_duty.py || exit 1
done
"$GA_SMOKE_PYTHON" -m scripts.fire_wire_neighbors "$D" compare-34fc79aedf08.json "$PLAN_SHA" "aligned=$TRACE1" "aligned-2=$TRACE2"
"$UX_PY" -m scripts.fire_wire_live "$A" "$D/pair"
"$UX_PY" -m scripts.fire_wire_live "$A" "$D/grid-continuous" grid
"$UX_PY" -m scripts.fire_wire_live verify "$D" "$D/compare-34fc79aedf08.json" "$PLAN_SHA" "$D/grid-continuous/results.json" "$RESULT_SHA"
"$UX_PY" -m pytest -q tests/test_fire_wire.py
```

本次 PLAN_SHA 为 `7f3ae3e35b5b5ca41ff1e96a70ae0027bc739ed97e918f0d829c4fb99f8e134b`。输入锁、包含实测耗时的输出、实时取帧结果分别保留摘要。档案回归测试绑定这次封存数据。其他环境重测时单独留存并复核，不覆盖旧档案，也不要求两次实测耗时相同。
