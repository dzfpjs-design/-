# 美国林区固定机位整日留出

仅评估历史提示负担。HPWREN 的 [Black Mountain Lookout 北向固定相机](https://www.hpwren.ucsd.edu/cameras/sites.js) 位于圣哈辛托山脉。此次封存当地 2026 年 12 月 11 日完整自然日的 1,440 张画面。**没有逐帧火情标注**，无法据此计算真实误报率、可见烟雾检出率或监测系统可用率。这个机位日不参与训练、阈值调整或样本挑选。

## 入选与质量

- 旧库存包含训练、验证、历史、增补和两份整日清单，加上季节值守的 42 份分段帧清单、50 份时钟文件。共核对 15,371 个图像记录、28 个站点、92 个太平洋当地日期。未发现站点 blkrc、目标日期或新 JPEG 的 SHA-256 出现在这些旧记录中。该检查仅覆盖项目已有输入，不能排除第三方预训练曾使用相同站点或近似场景。
- 依据[影像归档说明](https://www.hpwren.ucsd.edu/caminst.html)，读取[北向相机当日目录](https://cdn.hpwren.ucsd.edu/hpwren-cameras/blkrc-n-mobo-c/2026/20261211/)的 8 个三小时 MP4 和对应的帧名表，共 471,832,188 字节。用帧名中的 Unix 秒确定采集时刻。当地首帧 00:00:13，末帧 23:59:12，相邻间隔 59 至 61 秒，缺失分钟为 0。程序保留时钟缺口，拒绝跨段、错序及重复分钟。
- 原视频 3072 × 2048。使用与既有季节值守相同的 OpenCV 5.0.0 解码方法，等比缩至 1536 × 1024，以 JPEG 质量 95 保存，共 501,256,050 字节。未额外锐化、补帧、标框。每段抽看第 91 张，白天可见近处树林和远处山脊，傍晚有云带和较大的明暗反差，夜间可见谷地灯光，画面边缘有暗角。仅作质量观察。
- 未读取模型权重及推理结果。首轮逐分钟处理从当天首张开始，禁止借用其他机位、其他日期或未来画面补历史。

## 读取与复核

私有根目录 RESEARCH 下保留原始时序留出目录。调用方执行以下代码可获得经校验的目录和有序输入。每条记录只含 group、site、stamp、size、file、digest。路径为相对目录，size 为宽高，stamp 为 Unix 秒。

```python
from pathlib import Path
from scripts.fire_raw_day import dataset

folder, rows = dataset(Path(RESEARCH))
```

默认只读归档核对，不联网。若需重建缺失的原片和分段，额外指定 --fetch，网络访问限于该机位该日。请求计入预留预算，已完成的片段按摘要复用。清单或旧库存变化会中止复核。

```sh
PYTHONPATH=src:. python -m scripts.fire_raw_day "$RESEARCH"
GA_FIRE_RESEARCH="$RESEARCH" PYTHONPATH=src:. python -m unittest discover -s tests -p 'test_fire_raw_day.py'
```

|文件|SHA-256|
|---|---|
|inputs.json|87c957e7f2c20d3ab505ade9fde656c616531dc9083bfa477ca94836ddb0f3de|
|receipt.json|39652aff977e4c08e5663579ed69d7d6073f07b6af947fb28b48b85a76e7adbc|
|inventory.json|53d42b55a4e31acfa97e5e91dd617177101d5513ac14b6b73f9595c11b7deb7f|

## 授权

Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/).

HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools.

© The Regents of the University of California. 本次仅使用超过 24 小时的归档资料开展离线非商业研究，遵循 [HPWREN 使用条件](https://www.hpwren.ucsd.edu/cc.html)及 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)。不用于人员识别、跟踪或人体研究。未获取实时数据，未发布影像，未办理商用登记。任何商业使用前须按原站条款另行登记并履行授权义务。
