# 小烟羽训练补充资料

使用 AlterMundi 发布的 [SAINetset 第 8 版固定数据卡](https://huggingface.co/datasets/SAINetset/SAINetset_v8.0/blob/ff34e4058939ec6ec5d2024bdaf3e58199494372/README.md)，依 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 署名。原图和原始标注归来源方所有。保留原图字节，把类别 0 的 YOLO 框从归一化中心与宽高换算成归一化左上角和右下角。仅在本机做训练补充。

**保留 122 张。** 包含 50 张单框烟雾图片和 72 张空标注背景。38 张的烟框面积不超过画面千分之一。数据卡说明整卷含监控资料、合成烟雾和投稿图片。纯数字文件名不足以还原真实站点、拍摄日期或成像方式。不得将这批图片统计为新增独立火情、新站点、首分钟片段或现场验收证据。空标注只是训练用的背景代理。

## 选择与去重

1. 使用[既有公开验证卷清单](FIRE_SAI.md)与固定修订号的官方元数据核对图像文件和数据卡。单独固定官方 4,462 项训练卷标注清单。仅选择训练卷中纯 ASCII 数字名的 4,350 个 JPEG，先去掉与官方验证卷原图摘要相同的 38 个，再去掉训练卷内 14 个完全重复项。相同原图的标注摘要不一致时停止。
2. 在余下 4,298 个条目中，4,185 个标签由文件长度和 Git 空文件对象摘要共同确认。另 113 个非空标签分别核对文件长度、Git 对象摘要、类号和边界，全部为单框。下载失败不能当作空标签。
3. 不使用模型分数。保留框面积至多 1% 的 79 个候选，按面积及原图摘要排序，再按原图摘要排序选取相同数量的背景。锁定清单后下载 158 张原图，逐张核对文件长度和 SHA-256。
4. 检查训练补充组内部的解码像素与近似度。将灰度缩略图缩放到 32 × 32 像素，比较低频 DCT 的 63 位指纹。位差不超过 8 且灰度平均绝对差不超过 5 时视为近似。同一张图或近似图涉及正负两个类别时双方都排除，本次排除 2 张。其余同类别重复按原顺序仅保留首次，排除 34 张。跨官方验证卷只检查文件摘要，未证明不同压缩版本、相邻视角、训练权重或其他来源之间完全独立。

## 复测

从项目根目录运行，ROOT 指向已有的公开验证卷目录，内含经过验证的 files.json 与 README.md。OUT 指向私有训练输出目录。使用已有 Requests、Pillow、NumPy 和 OpenCV 的 Python 环境。程序只下载固定 URL 下的图像和标注，不执行上游代码。缓存命中时会重新校验长度和摘要，网络中断可按原参数继续，已有结果不一致时停止。

```sh
set -eu
umask 077
export PYTHONPATH="$PWD/src:$PWD${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$OUT"
rev=ff34e4058939ec6ec5d2024bdaf3e58199494372
curl -fSL "https://huggingface.co/api/datasets/SAINetset/SAINetset_v8.0/revision/$rev?blobs=true" -o "$OUT/catalog.json"
python -B -m scripts.fire_sai_training "$ROOT" "$OUT/catalog.json" "$OUT"
python -B -m unittest -q tests.test_fire_sai_training
```

本批 plan.json 摘要为 `315a93049e3b8a28216ba07c4b17fdab05d76ef7ae2a7862d5629eb0ff586cfb`，images.json 摘要为 `2465bbbc0f976b2f8ddfd1c55b7df48eb5bcadaed31b6690c8341ed71fb58e4b`。训练时只从 images.json 的 rows 读取，不遍历下载缓存。帧路径相对于 OUT。公开仓库不含这些图像、逐帧清单或标注文件。
