# 从首分钟原图到无人机连续画面的烟雾定位对照

结论是保留现有主报警，暂不发布候选。研究样本已经开放，未用于独立验收，也没有写入现场证据或用于训练。本次没有增加通过验收的独立火情。

## 固定相机

对照含 4,767 张原始照片和 462 张网关处理后的照片。两套照片的整体构成不同。首分钟可逐张配对的有 49 张，覆盖 52 组中的 28 组，含第 60 秒。另有 43 张缺位置标注，不算无烟。4 组缺起点标注。主模型在其中 27 组的已标注原图上没有提示。

首分钟定位按组计，只要一张过线且与标注框交并比达到 0.5 即计入。首条正确还要求按拍摄时刻回看该组所有提示，第一条就满足上述条件。两列均以 28 组为分母。最后两列按提示帧计，未逐张裁定误报。

| 方法 | 首分钟定位 | 首条正确 | 全部标注原图定位 / 450 | 起烟前提示 / 1,332 | 两天提示 / 2,880 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 主模型 | 1 | 1 | 43 | 4 | 41 |
| 双模型 | 1 | 1 | 70 | 25 | 53 |
| 增加四帧精修 | 5 | 1 | 104 | 68 | 72 |
| 精修并交换前后帧复核 | 5 | 2 | 96 | 57 | 71 |
| 另要求补充框与 RT-DETR 位置相符 | 3 | 2 | 88 | 33 | 56 |
| RT-DETR v2 默认 0.10 | 0 | 0 | 0 | 0 | 0 |
| RT-DETR v2 对照 0.02 | 0 | 0 | 52 | 1 | 105 |

- 交换对照保留原有双模型结果，逆序只检验补充框。两组首条正确中仅一组严格早于 60 秒。低分位置相符是看过结果后的探索，要求补充框交并比至少 0.25 且 RT-DETR 框面积小于全图的 15%，不能独立触发报警。
- 同一张起点原图的主模型分数为 0.520，网关版为 0.126，两者与标注框的交并比分别约为 0.560、0.548。该组导致首分钟定位从原图 1 组降为网关 0 组。须分别控制缩放、视频编码及图片转存后再判断成因。
- LiteRT 运行时 2.5.0，CPU 14 个进程，每进程 2 线程，原图单次推理耗时中位数约 2.26 秒，P95 约 2.52 秒。该结果没有覆盖现场接入和排队延时，不能外推可研规模并发。

后续[逐级复算与无人机测温](FIRE_RADIOMETRY.md)把解码、缩图和 JPEG 转存分开，补测了同一张弱烟图在网关链路中被漏过的原因及补查代价。

## 无人机连续画面

[FireMan-UAV-RGBT](https://zenodo.org/records/13732947) 的 34 段可见光序列中，30 段从首帧就有烟，2 段无烟。保留另两段各 16 张起烟前画面及 48 张有烟画面。32 张前置画面上四个模型均未提示。96 张有烟画面中 19 张没有烟雾定位框，只评价有框的 77 张。

| 原始序列 | 首个有烟标注 | 首个框 | YOLO11n | YOLOv8s | YOLO11s | RT-DETR v2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| train_013 | 188 | 207 | 0/29 | 16/29，最早 216 帧 | 0/29 | 0/29 |
| val_003 | 176 | 176 | 6/48，最早 180 帧 | 0/48 | 1/48 | 0/48 |

两段存在互补。第二段若要求主模型相邻两帧一致，首次定位推迟至第 185 帧。样本来自芬兰受控烧除，缺逐帧时刻、独立火场归属及可核对的红外配对标识。帧差不能换算成发现秒数。

## 私有资料复算

使用已授权的历史研究目录 `ROOT`，内含相机原始资料、网关图片和烟羽边界精修记录。另备仅自己可访问的新目录 `OUT`、本地模型目录 `MODEL`（含 model.tflite 和 android_model_config.json）、平台双模型及第三个权重文件 `THIRD`。模型包、原图和生成的网页均留在本地。相机和无人机两条路径可独立运行。

```sh
umask 077
export PYTHONPATH=src:.
python -m scripts.fire_swap_check "$ROOT" "$OUT/swap"
python -m scripts.fire_rtdetr_private "$ROOT" "$MODEL" "$OUT/rt" --workers 14
# INDEX 与 EARLY 分别取上一步 complete 与 early 行的摘要
python -m scripts.fire_rtdetr_score "$ROOT" "$OUT" "$INDEX" --early "$EARLY"

python -m scripts.fire_fireman_source "$OUT/fireman" --fetch
python -m scripts.fire_fireman_bench "$OUT/fireman" "$MODEL" "$THIRD" "$OUT/transitions" ccd6ccebeec981aadbee37851ed49da0415d2e8dd079c109a464f209efb9ef13
# SCORE 取上一步输出的摘要
python -m scripts.fire_fireman_view "$OUT" --score "$SCORE"
python -m tests.fire_fireman_view_browser "$OUT"
```

首次读取公开压缩包仅按指定范围取数据，已有缓存时去掉 `--fetch`。浏览器测试需要 Playwright 和 Chromium。相机对照还需匹配已有的交换对照预测摘要，不能把不同版本的推理混用。自动化测试使用本地固定回执时可指定 `GA_FIREMAN_ROOT`，独立重跑使用本次输出摘要。

## 来源及使用范围

- Data courtesy of HPWREN, University of California San Diego ([HPWREN](https://www.hpwren.ucsd.edu/)). HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools. 遵守[使用条件](https://www.hpwren.ucsd.edu/cc.html)。
- S.D.M.W. Kularatne 等，[FireMan-UAV-RGBT](https://doi.org/10.5281/zenodo.13732947)，CC BY 4.0。选择两个窗口并在原图上叠加标注与模型输出。
- Fire/smoke detection model by [FireViewer](https://huggingface.co/fireviewer/litert-models/tree/5ccbb45646be10023fe0e5d9928f2f06955f7e5a/models/fireviewer_rtdetr_v2_r50_learning)。仅在本地评估该 LiteRT 版本，未确认原始检查点等价性、训练集重叠或商用授权，未分发权重。
