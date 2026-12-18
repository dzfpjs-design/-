# 高敏烟雾检测与复核负担

2026 年 12 月 17 日。**保留原告警，暂不启用高敏模型。** 它能找回少量原本没有位置的早期烟羽，却在一台相机的一天内反复提示 224 帧。该日没有独立逐帧真值。不能据此声称有 224 次误报，也不能把没有触发的机位视为安全。

## 先看是否能在首分钟找到烟羽

沿用[首分钟配对核对](FIRE_EVENT_TIMING.md)的图像时间。美国历史档案有 1,887 张火情前后原片及 2,880 张连续观测。首分钟的 49 张有框画面来自 28 组，一组按相机视角和日期划分。每张只用算法选出的一个位置，交并比至少 0.50 才算准确，同组只计一次。组合优先保留原提示的位置。分母没有按推理成功与否缩小。

| 方法 | 0 到 60 秒定位 / 28 | 全段定位 / 50 | 起点前提示 / 1,332 帧 | 两个整日提示帧 / 段 |
| --- | ---: | ---: | ---: | ---: |
| 原双模型提示 | 1 | 20 | 25 | 53 / 9 |
| 高敏单独运行 | 1 | 17 | 8 | 15 / 10 |
| 原提示缺失时补用高敏 | 2 | 22 | 27 | 61 / 12 |
| [交叉核对再时序复核](FIRE_LENS.md) | 5 | 29 | 36 | 77 / 12 |

高敏在 2 组首分钟有响应，其中 1 组位置正确。该组属于原来连弱候选都不足的 22 组。组合命中发生在第 60 秒之前且此前无提示。时序复核的 5 组中有 2 组恰在第 60 秒。实际视频解码、排队、推理和送达还需时间。档案的双模型复核可参考更长的历史，在线读流分批重置历史，两者不等价。以上不能作为独立火情检出率或到达值班端的时延。

## 换机位后会不会反复打扰值班员

使用[不同站点的四个自然日](FIRE_DENSE.md)共 5,758 张。同机位连续两次提示相距不超过 300 秒并为一段，用于估计翻看工作量。此处不评价生产告警合并率。另列 [BLACK 事件附近两个视角](FIRE_SEASON_INCIDENTS.md)各 360 张，仅供定位干扰。

| 样本 | 原双模型帧 / 段 | 高敏帧 / 段 | 交叉核对帧 / 段 | 再经时序复核帧 / 段 |
| --- | ---: | ---: | ---: | ---: |
| ihvy-n 全天 | 1 / 1 | 224 / 10 | 112 / 29 | 1 / 1 |
| chino-n、sedgwick-n、signal-n 各一天 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| near 六小时 | 0 / 0 | 20 / 3 | 35 / 10 | 0 / 0 |
| coast 六小时 | 0 / 0 | 0 / 0 | 2 / 1 | 0 / 0 |

高敏在 ihvy-n 最长一段的首末响应相隔 247 分钟。四日使用原双模型并补充高敏会提示 225 帧。时序复核沿用已冻结的五成员模型，阈值 0.6271416378974914。四日配准可用 5,171 帧，其中 chino-n 仅 908 / 1,440，其他 532 帧历史不足或配准不稳定。sedgwick-n 缺两分钟原片，未插补。时序复核无新增提示不能单独证明效果好。

## 法国原图上的四模型比较

[121 张原始图和标注](FIRE_PYROLABEL.md)统一按整图推理，置信度阈值 0.5。输出有多个候选时只取最高分。原图有 109 张带框，12 张空标注。34 组中 16 组与其他目录可能重合，余下 18 组全来自上游训练分区。空标注可能包含未标注目标。

| 方法 | 有框画面中定位 / 109 | 组内至少定位一次 / 34 | 剔除重合风险组后 / 18 | 空标注中提示 / 12 |
| --- | ---: | ---: | ---: | ---: |
| YOLO11n | 63 | 26 | 13 | 5 |
| YOLOv8s | 69 | 29 | 16 | 3 |
| PyroNear Tenacious Tiger | 77 | 31 | 16 | 6 |
| PyroNear Sensitive Detector | 87 | 30 | 15 | 8 |

高敏逐帧定位数量最多，按组去重后 Tenacious Tiger 多覆盖一组。两者均未证明能提前发现独立火情。另核对的 [6 起有公开身份的火灾](FIRE_ORIGIN.md)也暂不加入计时分母。

## 可复测条件

[PyroNear Sensitive Detector](https://huggingface.co/pyronear/yolo11s_sensitive-detector/tree/3df695158beed0a34e2f5a48245773fd9855ddd6) 采用 1024 输入的 CPU ONNX。只在本地研究目录使用。权重、图片和逐帧输出均未打包。部署前要另行核对模型和数据的许可。11,245 张美国画面的本机九进程并行回放中，单帧模型调用耗时中位数约 705 毫秒，95 分位约 729 毫秒，不含解码。不能外推到项目并发规模。

需要现有的封存研究目录和匹配的视觉环境。先按 [时序复核](FIRE_LENS.md) 准备训练与校准产物，按 [跨站档案](FIRE_DENSE.md) 与 [法国原图](FIRE_PYROLABEL.md) 准备照片和来源清单。将上述版本的 onnx_cpu.tar.gz 存为高敏烟雾/sensitive-cpu.tar.gz。脚本核对长度与摘要，只读指定的 ONNX 成员。以下命令在项目根目录执行。PY_VISION 是带 OpenCV 和 ONNX Runtime 的 Python，PY_MODEL 为时序模型环境，GA_FIRE_RESEARCH 指向私有档案根目录。

```sh
export PYTHONPATH=src:.
sites="ihvy-n chino-n sedgwick-n signal-n near coast"
"$PY_MODEL" -m scripts.fire_shift_lens "$GA_FIRE_RESEARCH" $sites
"$PY_MODEL" -m scripts.fire_shift_verify "$GA_FIRE_RESEARCH"
"$PY_VISION" -m scripts.fire_sensitive "$GA_FIRE_RESEARCH" timeline fresh extra clear watch $sites --workers 9
"$PY_VISION" -m scripts.fire_sensitive_replay "$GA_FIRE_RESEARCH"
"$PY_VISION" -m scripts.fire_sensitive_audit "$GA_FIRE_RESEARCH"
"$PY_VISION" -m unittest tests.test_fire_sensitive
"$PY_MODEL" -m unittest tests.test_fire_shift_lens
```

本批次对照校验绑定了原始账本、运行环境和各帧耗时。断点续跑时会核对计划和已完成结果。重新推理的耗时会变化，需封存为独立批次，逐项比较图像、定位和分组结果。既有审计命令拒绝混用两次账本。下一批优先验证首分钟仍无响应的细小烟羽和大范围云雾变化，固定未见火场与独立连续机位，保留有烟但无检测框的原片。
