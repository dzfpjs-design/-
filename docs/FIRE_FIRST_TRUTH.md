# 首分钟标注核对及独立存放的补充对照

原批次 701 张中有 44 张位于各自档案首烟零点至第 60 秒，其中 8 张单框、1 张多框、35 张缺框。未找到可按原图精确补齐的公开框。缺框状态继续保留，不让未知位置计入定位命中率或背景误报分母。此次不修改原评价。

## 来源核对

- [HPWREN FIgLib](https://www.hpwren.ucsd.edu/FIgLib/) 给出首烟相对秒。官方 [CSV](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/Miscellaneous/Labels/HPWREN-BB/CSV/index.html) 与 [VOC](https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/Miscellaneous/Labels/HPWREN-BB/VOC/index.html) 标注目录各涉及 9 个早期视角，均没有本批 27 个组。
- 对照 [SmokeyNet](https://www.mdpi.com/2072-4292/14/4/1007) 公布的分组，11 组位于验证集，16 组位于测试集。[中科大补充 XML](https://github.com/WCUSTC/CCPE) 标注仅针对训练集。本地已核验的两版元数据没有这 35 张原图的有效框。
- [PyroNear 独立单图卷](https://huggingface.co/datasets/pyronear/wildfires2025/tree/1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79/Pyro25/labels) 含 1,991 个 HPWREN 标注文件名，对应本批首分钟的只有已标注的 9 帧。
- [AI For Mankind](https://github.com/aiformankind/wildfire-smoke-dataset) 两个发布包分别含 744、2,191 对 JPEG 和 VOC XML。文件名为匿名 ID，无原始时间戳可用于核对。用 35 张原图及 OpenCV 四种缩放至 640×480、JPEG 质量 75 和 95 的组合核对 SHA-256，均无精确匹配。这只排除直接文件对应，不能排除其他转换版本。同一视角的相邻分钟景物高度相似，禁止以近似图片、后续烟羽位置或模型输出代替同秒真值。

## 补充资料

另取 2018 年 7 月 26 日两个视角、7 月 28 日一个视角。原始照片按原文件名和相对秒直接匹配 [多模研究公开标注](https://gitlab.nrp-nautilus.io/mhnguyen/smoke-detection-multimodal-smokeynet/-/tree/e4e10823e55b1cd56d266568ab50220c35c54269/data) 中已静态提取并与 SmokeyNet 原版本核对过的框，坐标按各自原图宽高归一化。每组从 −960 秒到 +600 秒，每 60 秒一帧，共 81 张，其中 48 张起烟前对照，33 张有框，首分钟有框 6 张。原始曝光和位置信息分别存放。

这些日期未进入本项目此前的已核对训练、验证和测试图像清单，原始图片摘要与既有图库及 701 张均无重复。但它们此前已核对过元数据，且紧邻 7 月 25 日训练、7 月 27 日验证资料，可能来自相关火情。外部模型也可能使用过这些原图。仅作为补充对照，不与 701 张合并，不称为新独立事件。

|文件|SHA-256|
|---|---|
|extra/inputs.json|c4c1a92c5a75c804896a6859565e2219aa5e08cd41a54d0ba0917a8c767d8a1a|
|extra/truth/labels.json|207705066e39e6c302e1f621b0c394a27c2b8860cc45a7c1da9c9f2ebba7060d|

## 离线复测

RESEARCH 为已授权的私有研究目录，OUT 为本次补充资料目录。依赖前一轮归档输入及原始图片。audit 使用私有保存的 CSV.html、VOC.html、Pyro25 目录页清单以及 AIM-1.0.tar.gz、AIM-2.0.tar.gz，仅静态读取。预测只读 extra/inputs.json 的 file，路径相对 extra，待预测封存后才连接 truth/labels.json 的 digest。逐帧来源存于 extra/truth/links.json。

```sh
python -m unittest tests.test_fire_first_truth
python -m scripts.fire_first_truth_audit "$RESEARCH" "$OUT"
python -m scripts.fire_first_truth "$RESEARCH" "$OUT"
```

图像署名为 Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/)。遵循 [HPWREN 数据条款](https://www.hpwren.ucsd.edu/cc.html)、Argonne National Laboratory 多模标注和 AI For Mankind 发布包各自的许可。仅限离线非商业研究，仓库不包含图像、标签或权重。
