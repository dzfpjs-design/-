# 森林防火值守中的第二处疑点

## 值班人员能看到什么

同一台相机上一次拍到轻微疑点，下一轮另一处山坡才出现烟。原来的提醒间隔会吞掉第二张图。现在首次疑点仍待复核、授权一致、原图校验通过且视角稳定时，可以在 2 至 120 秒内补留一张不同位置的照片。值班员可以在工作台分别查看和判断。补图不改变原提醒截止时间，不创建第二起事件，不代填人工结论。

只有自动轮询能触发此分支。上一张主检测分数在 [0.20, 0.50)，辅助检测低于 0.50。新图主检测低于 0.20，辅助检测至少 0.50。两处小框各边不超过对应图边的 15%，至少一个方向的净距达到两框中较小的对应边长。已复核、断流、授权失效、盲采、视角改变、补图位已占用等情形均不放宽限制。既有正式告警优先。

## 为什么暂不增加自动告警

以下是已打开的开发样本复查。R 为首次有可见烟标记的取样帧，L 为其前一观测点。定位要求与人工框的交并比至少为 0.50。各列分别按各自有标注、可计时或可归并的样本统计。

| 方案 | R 有响应 / 109 | R 定位相符 / 102 | 无提前触发且 R 定位相符 | L 到 R ≤60 秒且满足前项 / 50 | 可比事件首次及时定位 / 21 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 既有时序 | 37 | 26 | 17 | 9 | 4 |
| 直接加入辅助检测 | 45 | 32 | 20 | 12 | 4 |
| 辅助区域经局部分类 | 40 | 28 | 18 | 10 | 4 |
| 再比对 120 秒内最多三张历史照片 | 38 | 27 | 17 | 9 | 4 |

10 段无烟对照共 806 张，各方案分别触发 43、45、45、43 张。两天连续对照共 2880 张，以主检测作基线分别触发 63、80、66、63 张，按 120 秒合并为 15、19、16、15 段。两天缺少完整真值，不能换算成单台日误报率。已打开的数据不能充当新的独立盲测。未发布新模型，未修改自动告警阈值。

## 如何复查

沿用[局部语义复核](FIRE_SEMANTIC.md)的私有数据目录和冻结权重。ROOT 为归档根目录，WORK 为上一轮 replay 目录，OUT 使用新的独立目录，WEIGHTS 指向本地 SigLIP2。依次执行下列命令，使用各步打印的摘要填入 REGIONS、INPUT 和 PAST。历史复查还要求区域索引与已冻结版本一致。跨硬件重算若摘要不同，应保留独立结果并排查差异。

```sh
python -m scripts.fire_secondary_capture "$ROOT" "$WORK" "$OUT"
python -m scripts.fire_secondary_regions "$ROOT" "$WORK" "$OUT" "$WEIGHTS"
python -m scripts.fire_secondary_score "$ROOT" "$WORK" "$OUT" --seal "$REGIONS"
python -m scripts.fire_secondary_history "$ROOT" "$WORK" "$OUT" --encode
python -m scripts.fire_secondary_history "$ROOT" "$WORK" "$OUT" --inputs "$INPUT" --weights "$WEIGHTS"
python -m scripts.fire_secondary_history "$ROOT" "$WORK" "$OUT" --seal "$PAST"
python -m scripts.fire_secondary_workbench "$ROOT" "$WORK" "$OUT"
```

常规回归见 `tests/test_fire_secondary_regions.py` 和 `tests/test_fire_weak_retention.py`。带私有数据的浏览器与网关检查见 `tests/test_fire_secondary_browser.py`，需要独立的测试数据库、工作台构建和本地授权的样本。未设置样本路径时跳过的用例不计入已验证范围。

本轮对 8 张原始照片验证了授权访问、人工判断、刷新和独立进程回读。对相隔 60 秒的两张历史照片复查了原始版本、网关压缩版本，以及由这两张照片构造的本机 RTSP 流。两次轮询各解码 5 帧，工作台能同时查看两张图，停用后不能继续读图。该测试只验证照片留存和访问链路，无法证明真实火场时延、连续值守可用率或现场误报率。
