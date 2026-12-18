# 无人机烟羽定位对照

## 业务判断

保留现有主模型。借用固定机位的多模型交叉确认规则会漏掉部分可以定位的航拍烟羽。不能用这组图片证明飞行确认、首分钟发现、值班送达、误报率或独立事件检出率。本次复测没有向工作区写入事件或改变飞行授权。

## 原图和参考范围

采用 Pesonen 等的 [Boreal Forest Fire 数据集](https://doi.org/10.23729/fd-72c6cf74-b8eb-3687-860d-bf93a1ab94c9) C 组完整测试划分。原片来自芬兰四个受控燃烧地点，Evo 15 张、Heinola 7 张、Karkkila 12 张、Ruokolahti 6 张。40 张航拍图都含烟，26 张分辨率为 2048 × 1080，其余为 1920 × 1080。无可靠连续采集时钟，保留单帧判读。

依据[作者的标注说明](https://doi.org/10.1038/s41597-025-05634-0)，测试图有两套分割参考。这次使用人工框引导 SAM 生成的掩膜。作者另有独立手绘掩膜，公共下载流程需要交互校验，尚未取得。两者分开存储和评分，缺失手绘掩膜时不得回退到自动掩膜。

从 [MultiNatSmoke 公开镜像](https://huggingface.co/datasets/hongjinzhao0615/MultiNatSmoke/tree/5b7a4e0f7a094d7e27381a5154ad71be99f58137) 读取对应文件。对照[官方目录](https://etsin.fairdata.fi/dataset/1dce1023-493a-4d63-a906-f2a44f831898)中的原始文件名、长度和 SHA-256，逐件核对 80 项。未在公开仓库中重发源数据。预训练模型接触过哪些图片尚无法完全排查。

## 同一输入下的单帧结果

每个模型取分值最高的一个框，达到 0.5 记为提示。中心命中要求提示框中心落在白色掩膜内。范围吻合要求提示框与全部烟羽参考像素的最小轴对齐外接矩形交并比达到 0.5。两个判据独立，矩形吻合并不保证烟羽轮廓准确。共同提示仅接受至少两个模型的框交并比达到 0.3 的位置。所有指标按图统计，分母均为 40。

| 方法 | 提示 | 中心命中 | 范围吻合 |
|---|---:|---:|---:|
| 主模型 YOLO11n | 36 | 31 | 34 |
| 辅助模型 YOLOv8s | 33 | 26 | 28 |
| PyroNear Rapid Raccoon 8.1 | 0 | 0 | 0 |
| PyroNear Quick Quokka 8.0 | 0 | 0 | 0 |
| 共同提示 | 33 | 28 | 31 |

主模型分地点范围吻合分别为 11/15、5/7、12/12、6/6。使用四个模型中任意一个已达到提示条件的框作事后检查，范围吻合仍为 34 张。单纯增加这几种检测器没有找回其余六张。

按 [8.1 模型卡](https://huggingface.co/pyronear/yolo11s_rapid-raccoon_v8.1.0)和 [8.0 模型卡](https://huggingface.co/pyronear/yolo11s_quick-quokka_v8.0.0)的单帧 ONNX 输入示例，补测 Pillow RGB 图像转换。另取示例中使用的 0.2 分数线。OpenCV 线性缩放与 Pillow 预处理下，8.1 均提示 1 张，8.0 均提示 3 张，中心命中分别为 1 张与 3 张，范围吻合均为 0。没有在无连续时钟的照片上执行五帧时序推断。结果仅限本次视角和烟羽尺度。

## 隔离和复算

使用现有业务检测器的主辅 ONNX 权重和[两个独立候选](FIRE_CANOPY.md)，先封存 40 张的图像预测，之后才打开配对掩膜。工作台检测代码通过空固定视角逐张读取原件，校验主辅分数、框和主告警判断，检查没有累积固定机位历史。接口所需时间使用固定占位值，不能进入现场时钟、火情归档或延迟统计。没有联调实机图传、飞行、数据库或派单。

准备原作者 Metax 文件目录及相对路径「芬兰无人机原片/subset-C/test/images」和「芬兰无人机原片/subset-C/test/sam_masks」，目录 JSON 命名为 metax-files-00000.json。需要与先前摄像头回放相同的本地 ONNX 环境和权重。模型变更后应创建新试验，避免覆盖本轮结果。

```sh
set -eu
umask 077
P="$GA_SMOKE_PYTHON"
export GA_SMOKE_PROVIDER=cpu
"$P" -m scripts.fire_aerial_boreal "$R"
"$P" -m scripts.fire_aerial_review "$R" --gallery
"$P" -m scripts.fire_aerial_input "$R"
"$P" -m scripts.fire_aerial_input "$R" --compare c73023588ae89e4622e75e3cf0d10de8af99427d2303b012d66f7eb3b1c48f0a
GA_BOREAL_ROOT="$R" GA_BOREAL_RUNTIME="$R" "$P" -m unittest -q tests.test_fire_aerial_boreal
```

独立手绘掩膜齐全后，保持完全相同的原图与预测封存，使用 `fire_aerial_review` 的 `--manual --gallery` 分支。程序要求每个手绘文件与官方清单摘要一致。

原数据作者为 Julius Pesonen、Anna-Maria Raita-Hakola、Jukka Joutsalainen、Teemu Hakala、Waleed Akhtar、Väinö Karjalainen、Niko Koivumäki、Lauri Markelin、Juha Suomalainen、Raquel Alves de Oliveira、Ilkka Pölönen 和 Eija Honkavaara。2025 年发布的 [Boreal Forest Fire](https://doi.org/10.23729/fd-72c6cf74-b8eb-3687-860d-bf93a1ab94c9) 采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。离线对照页在原图上叠加了着色的参考掩膜和检测框。
