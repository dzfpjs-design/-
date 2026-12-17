# Sage SmokeyNet 固定监控复测

仅做离线对照。法国陌生场景中，37 张可配对烟羽图中有 22 张触发，但只有 9 张触发区域覆盖人工框中心。加州可配对起烟前画面中有 14/104 张触发。权重授权范围和训练重合尚待核实，不接入现场告警。

## 权重与输入

[Sage 项目固定版本](https://github.com/sagecontinuum/sage-smoke-detection/tree/32273a95912ce62a6300566eb1a236fb2e3e56b5) 的 Dockerfile 指向 [ONNX 文件](https://s3-west.nrp-nautilus.io/smokeynet/model.onnx)，222,140,990 字节，SHA-256 为 `15b1d3759e7859a36f03fd1363ddc7e51a5811d58d6299f2d4b306b42954b8b5`。项目 ecr-meta/ecr-credits-license.txt 标明 Ismael Perez 和 MIT，权重未见独立商用授权。[论文](https://www.mdpi.com/2072-4292/14/4/1007) 使用 FIgLib，[HPWREN 图像许可](https://www.hpwren.ucsd.edu/cc.html) 有非商业限制。没有可绑定该权重的训练清单，加州可能重叠，法国仅作跨域观察。

按固定版本 src/main.py、src/configure.py 和 src/inference.py 还原摄像头路径。每分钟取图，当前帧在前。RGB 先缩至 1856×1392，裁去顶部 352 行，再按行切为 5×9 个 224 像素方格，步长 204。原图顶部约 25% 不在模型视野。输入 double，像素除以 255、减 0.5、再除以 0.5。每格输出经 sigmoid 后严格大于 0.9 即响应。将响应网格映回原图归一化坐标，并检查是否至少有一个覆盖人工框中心。网格不能替代烟羽检测框，这一统计也不能替代 IoU 或误报率。

只取同一机位、朝向、分辨率的不同历史原片。精确 60 秒单列。其余在 48–72 秒内取最近 60 秒者，属于本次探索范围，作者未声明容差。无配对保留空值。法国首批 64 组均缺此历史，追加 50 组中 13 组缺失，37 组实测间距 50–65 秒。

## 冻结结果

|范围|目标帧|可配对|响应|覆盖中心|精确 60 秒组的可配对 / 响应 / 覆盖中心|
|---|---:|---:|---:|---:|---|
|法国追加日期标注正片|50|37|22|9|17 / 12 / 6|
|加州 0–600 秒标注正片|226|221|206|187|198 / 183 / 171|
|其中 0–60 秒标注正片|34|33|22|15|30 / 19 / 15|
|加州起烟前 300 秒|106|104|14|—|95 / 14 / —|

加州共 344 帧，另 12 帧缺有效标注，不计入上表。首分钟按各视角自身零点计算，22 个视角中 20 个有有效标注，19 个有合适历史，其中 16 个响应，11 个覆盖中心。前景无标注不可当阴性。起烟前响应涉及 5 个视角，短时抽样不足以换算台日误报。日期、机位和帧均不代表独立火情。

## 复现

使用 Python 3.12、NumPy 2.5.4、Pillow 12.3.0、onnxruntime 1.31.0。将授权取得的权重单独存入受控目录 OUT，命名为 smokeynet.onnx。FR64 和 FR50 指向两批法国原图与清单目录，CA 指向加州原图根目录，TIMELINE 指向 history/timeline.json。禁止把权重、清单和图片提交到仓库。

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
python -m unittest tests.test_fire_sage
python -m scripts.fire_sage "$OUT" "$FR64" "$FR64/inputs.json" france64
python -m scripts.fire_sage "$OUT" "$FR50" "$FR50/inputs.json" france50 --workers 5
python -m scripts.fire_sage "$OUT" "$CA" "$TIMELINE" first --workers 5
python -m scripts.fire_sage "$OUT" "$CA" "$TIMELINE" window --workers 5
python -m scripts.fire_sage_score "$OUT" "$FR50/inputs.json" france50
python -m scripts.fire_sage_score "$OUT" "$TIMELINE" window
```

只加载固定哈希文件，先检查图结构与标准算子，再启用 CPU，每进程 3 线程。计划、逐对检查点、冻结预测和对标结果分别保存。中断可用原命令续跑，独立复算需另用空目录。加州 42 个首分钟输出与整个窗口共用检查点。两地各取首个精确 60 秒配对重新推理，45 个概率与网格逐项一致。本机五进程同时运行时，加州单对推理中位数 3.15 秒，P95 约 3.25 秒，不含图像解码及预处理。
