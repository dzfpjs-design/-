# 法国地面相机逐帧框交叉核对

新增 121 张带原始标注文件的画面，其中 109 张有框，共 115 个框。可做逐帧定位对照。**新增能确认独立火情身份的事件为 0 起**。不能用这批画面计算起火后发现时间、日误报率或独立火情检出率。

## 取样和证据

从 [Pyronear 的 Wildfires 2025 视频卷](https://huggingface.co/datasets/pyronear/wildfires2025/tree/1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79/videos) 读取法国相机 JPEG 及同名标注。原作者在[项目仓库](https://github.com/joseg20/wildfires2025)声明 Apache 2.0。智利旧材料见[原始序列说明](FIRE_SEQUENCE_SOURCE.md)，检测目录编号缺少独立事故对应表，未据此扩充事故数。

以既有法国取样、同源复测、新时序和境外背景清单覆盖的 378 个文件日期为排除集。在剩余法国影像中，每个机位、方向、文件日取首个非空标注前后各 60 秒内的所有有标注文件的原片。按相机和文件日分成 34 组，涉及 6 个站点、31 个文件日期。原图和标签共 14,127,874 字节。选择前未使用推理结果。对既有 22,770 个散存 JPEG 逐一扫描尺寸，1280×720 库存有 2,766 个不同文件摘要。新样本的原片和解码像素 SHA-256 在组内、组间及这批旧库存均无重复。未覆盖其他压缩卷、重编码或近似画面。

|文件年份|上游分区|机位日|帧|有框帧|框|
|---|---|---:|---:|---:|---:|
|2023|train|25|72|72|75|
|2023|test|1|3|3|3|
|2024|train|1|6|4|4|
|2024|val|6|34|24|24|
|2024|test|1|6|6|9|

原始文本从左至右依次为类别、中心横纵坐标、宽和高。用左上角为原点的归一化坐标换算边界，保留所有框。早期命名的 2023 组类别为 0，2024 FORCE-06 组为 1，不跨来源硬套类别编号。抽查所有 34 组首张标注的第一个框附近，可见烟羽、低对比目标和雾状画面。缺少每个框为人工首标还是插值的依据。12 个空标签仅表示未标框，另有 1 帧缺失标注文件，排除并保留来源路径。只有 3 组首框前有空标签，最远仅提前 21、5、3 秒，其他组第一张即有框。

## 独立性与外部核验

[Pyro-SDIS v2](https://huggingface.co/datasets/pyronear/pyro-sdis/blob/ebfc02d0cba7f7dfe0623d13bcf0f0aa8a38e3ee/README.md) 的 12,378 条目录记录与 21 张原图同名，其中训练分区 17 张，验证分区 4 张。再按文件名忽略大小写、分隔符和 Pyronear 前缀，与 Wildfires 2025 静态图像卷 Pyro25 和 samples-francia 核对，26 张命中。两类合并有 40 张，涉及 16 组。整组剔除可疑重合后仅余 18 组 53 张，均为 2023 原始视频训练分区。目录同名只能提示重合风险，未同名也无法证明预训练未使用。不可称为全新模型盲测。

按[法国农业部 BDIFF 查询方法](https://bdiff.agriculture.gouv.fr/aide/recherche)在[官方登记库](https://bdiff.agriculture.gouv.fr/incendies)选择法国全境、森林火灾、2023 年 1 月 1 日零时至 2025 年 1 月 1 日零时，下载 CSV 压缩包，保留法律说明。来源及许可见[法国开放数据目录](https://www.data.gouv.fr/datasets/base-de-donnees-sur-les-incendies-de-forets-en-france-bdiff)。4,049 条记录中，2024 年样本的 6 个日期在 06 省均未找到同日报警记录。2023 年按 07 省粗筛仅有 3 个同日日期，且文件名 00 时段出现明显日照。原时区、拍摄时钟、视场对应的起火地点均未核实。同日重合不证明同一事件，未匹配也不等于无烟。

## 离线复核

在项目根目录使用有 Pillow、OpenCV、NumPy 的既有环境。RESEARCH 指向私有模型攻关目录，需保留旧清单、视频卷中央目录、原始数据及本次封存的 prior.json。法国登记表压缩包存为火情原始标注/BDIFF-2023-2024.zip，按其中 Incendies.csv 的 SHA-256 校验。仅补取已选原片或文本时添加 --fetch，需 requests。默认不联网，不调用模型。

```sh
PYTHONPATH=src:. python -m scripts.fire_pyrolabel "$RESEARCH"
PYTHONPATH=src:. python -m unittest discover -s tests -p 'test_fire_pyrolabel.py'
```

推理只读火情原始标注/inputs.json，按 group、stamp 排序。file 为相对路径，size 为宽高，stamp 按无时区文件时间与 1970 年初的秒差计算，仅用于组内排序。预测封存后按 group、stamp、digest 与另两份同序清单连接。labels.json 中 boxes 为归一化左、上、右、下，delta 为距首标的文件秒差。provenance.json 中 pyro_sdis_split 与 other_image_paths 用于目录重合检查，incident_id 全为空。

|文件|SHA-256|
|---|---|
|inputs.json|9dc9c78d806e9d0e961a74f321e27cfceeb75bc6923a4a8f1f6f60a110063426|
|labels.json|574b17c30def3260938957af54b8878b8d19413078961399184a51f72dd2b3bc|
|provenance.json|e67c1f70357df972c8d941c89ae92a309f9b3de88e8e44d6ad1c33b4f091b80a|
