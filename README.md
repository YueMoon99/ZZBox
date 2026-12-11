<img src="docs/images/icon.png" width="64" align="right" alt="ZZBox">

# 舟舟工具箱 · ZZBox

**作者：舟午YueMoon**

Windows 上用的本地小工具：压视频、转码、AI 超分补帧、压图片、拼 PDF、做手机相册认得的实况照片。
不用装 Python，不用上传文件，双击就能跑。

![Release](https://img.shields.io/badge/release-v0.9.0-2f6fed)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078d4)
![License](https://img.shields.io/badge/license-MIT-3da639)

![视频压缩页](docs/images/ui-video-compress.png)

## 联系作者

用着有问题、有想法，或者单纯想催更，都可以来找我：

- 博客：<http://yuemoon.vip/>
- GitHub：[@YueMoon99](https://github.com/YueMoon99)
- B站：[UID223633562](https://space.bilibili.com/223633562)
- YouTube：[@YueMoon99](https://www.youtube.com/@YueMoon99)

B站 / YouTube 相关视频的评论区我也都看。软件右上角的问号里也有这份信息。

## 下载

到 [Releases](../../releases) 下 `ZZBox-v0.9.0-win64-full.zip`，解压，双击 `ZZBox.exe`。

- `full`：带 FFmpeg 和 AI 引擎，开箱即用，约 200 MB
- `lite`：只带 FFmpeg，AI 增强那一页用不了，约 140 MB

整个文件夹可以拷到 U 盘或别的电脑直接用，不写注册表。

## 怎么用

把文件拖进窗口，右边选参数，点右下角「开始压制」。三步，没有多余的设置项。

1. 拖文件，或者点「添加文件」
2. 参数默认值基本能直接用：HEVC + CRF 22，画质和体积都比较稳
3. 点「开始压制」，队列一个一个跑，进度在底部

输出默认落在源文件旁边，也可以在最底下统一指定目录。关掉窗口不会中断任务，进度挪到托盘图标上，做完弹一条通知。

## 六个页面

下面这些图都是软件的实时截图，不是画的示意图。

<table>
<tr>
<td width="50%" valign="top"><img src="docs/images/ui-video-ai.png" width="100%" alt="AI 增强"><br>
<b>AI 增强</b><br>Real-ESRGAN 超分 2/3/4×，RIFE 补帧 2/4×，可以先把噪点压掉再放大</td>
<td width="50%" valign="top"><img src="docs/images/ui-video-gif.png" width="100%" alt="转为 GIF"><br>
<b>转为 GIF</b><br>抽帧、限色板、缩放，做表情包和教程动图</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/images/ui-image-compress.png" width="100%" alt="图片压缩"><br>
<b>图片压缩</b><br>批量压、转格式、按目标体积压，手机相册导出来的图一次处理完</td>
<td width="50%" valign="top"><img src="docs/images/ui-image-ai.png" width="100%" alt="AI 超分"><br>
<b>AI 超分</b><br>Real-ESRGAN 放大图片，附轻度、较强两档锐化</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/images/ui-pdf.png" width="100%" alt="PDF 处理"><br>
<b>PDF 处理</b><br>图片和 PDF 混着拖进来，拖格子排页序，导出 PDF / 图片 / ZIP</td>
<td width="50%" valign="top"><img src="docs/images/ui-live.png" width="100%" alt="实况照片"><br>
<b>实况照片</b><br>一张照片 + 一段视频，合成 iPhone / 安卓相册认得的实况照片</td>
</tr>
</table>

## 显卡与编码器

软件会自己看机器上有什么：

| 你的显卡 | 后端 | 右上角颜色 |
| --- | --- | --- |
| NVIDIA | NVENC | 绿 |
| AMD | AMF | 红 |
| Intel 独显 / 核显 | QSV | 蓝 |
| 没有独显 | CPU（x264 / x265 / libaom） | 灰 |

三个编码器都能用。**H.264** 到哪都能播；**HEVC（H.265）** 同画质约为 H.264 的 88%，近几年的手机电脑都认；**AV1** 体积最小，但老设备播不了。

某个硬件编码器在你的卡上跑不起来时，会自动退回 CPU 编码：慢一点，但一定出得来片。右上角那块点一下能看到完整自检信息。

## 实况照片

一张照片加一段视频，合成 iPhone / 安卓相册认得的 Motion Photo（JPEG + XMP + 内嵌 MP4）。

- 拖进来的图本身是实况图，会自动把里面的视频接进视频轨
- 实况标记被微信之类抹掉了，软件能认出来并重新写回去
- 只想换图片：删掉图片轨重选一张，视频轨留着，重新合成即可

## 一些实话

- **不联网**。唯一的请求是启动时问一句 GitHub 有没有新版本，3 秒超时，关掉就完全不发。
- **免费、开源（MIT）**。包里带的 FFmpeg 是 GPL 软件，但以独立进程调用，不链接进主程序，所以主程序保持 MIT。许可见 `licenses/`。
- **临时文件要留空间**。AI 增强会先把视频拆成 PNG 序列，4K 素材动辄几十 GB，处理完自动删。
- **HDR 会转 SDR**。在不支持 10bit 的编码器上，HDR 素材会先映射成 SDR，开始前顶部会提示。
- **别强杀进程**。关窗口没事，任务还在后台跑；强杀会留下临时文件。

## 从源码跑

```bash
pip install -r requirements.txt
python main.py            # 直接跑界面
python tools/shot_ui.py   # 重新截上面这些界面图，落到 docs/images
python build.py           # 打包，需要 PyInstaller
```

`bin/` 下放 `ffmpeg.exe`、`ffprobe.exe` 和 AI 引擎（`bin/ai/`），程序启动时自己找。没有 AI 引擎也能用，只是那一页会灰掉。

## 许可

主程序 MIT，见 `LICENSE`。第三方组件与各自的许可见 `THIRD-PARTY-NOTICES.md`。

---

## ZZBox in English

A small Windows toolbox: video compression and transcoding, AI upscaling and frame interpolation,
image compression, PDF assembly, and Motion Photo making. Everything runs locally.

Screenshots above are the real UI, no mockups.

Grab `ZZBox-v0.9.0-win64-full.zip` from Releases, unzip, run `ZZBox.exe`.
NVENC, AMF, QSV and CPU encoding all work — the app picks whichever your GPU supports.

Made by 舟午YueMoon. Blog: <http://yuemoon.vip/> · GitHub: [@YueMoon99](https://github.com/YueMoon99)
