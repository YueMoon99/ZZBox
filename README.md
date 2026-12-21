<img src="docs/images/icon.png" width="64" align="right" alt="ZZBox">

# 舟舟工具箱 · ZZBox

**作者：舟午YueMoon**

Windows 上用的本地小工具：压视频、转码、AI 超分补帧、压图片、拼 PDF、做手机相册认得的实况照片。
不用装 Python，不用上传文件，双击就能跑。

![Release](https://img.shields.io/badge/release-v0.9.2-2f6fed)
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

下载 [ZZBox-v0.9.2-win64.zip](https://github.com/YueMoon99/ZZBox/releases/download/v0.9.2/ZZBox-v0.9.2-win64.zip)（Windows x64，约 200 MB），完整解压到新目录，双击 `ZZBox.exe`。已包含 FFmpeg、FFprobe、Real-ESRGAN 和 RIFE。

从 v0.9.0 升级：联网启动后，点击绿色版本提示打开下载页。若未显示，右键版本号选择「立即检查更新」，或者直接前往 [Releases](https://github.com/YueMoon99/ZZBox/releases/latest)。

整个文件夹可以拷到 U 盘或别的电脑直接用，不写注册表。

## 怎么用

1. 在「视频处理」或「图片处理」拖入文件或文件夹。拖入文件夹时会遍历全部子目录，只导入当前页面支持的类型。同一路径只加入一次。
2. 不选文件时调整默认参数；选中一行或多行后只调整所选文件，蓝色文件名表示本页已有独立设置。「恢复默认」让所选文件重新跟随默认值，「应用到全部」用当前参数覆盖本页整队设置。
3. 点开始，选输出目录。批量导出时也可以勾选「导出到原文件夹」，让每个成品保存在对应原件旁边，即使文件来自不同子目录。此时保存位置、浏览和子文件夹选项会变灰，取消勾选即可恢复。
4. 队列按顺序处理未锁定的就绪文件，同名成品自动编号，不覆盖已有文件。视频容器只列出本批编码器共同支持的类型。

**原文件默认保留。** 视频、GIF 和图片的导出窗口可勾选「导出成功后将原文件移入回收站」，仅对本次导出有效。逐项检查成品后才回收；失败、取消、跳过或无法回收的原文件保留。导出为静态图片时，检测到多页、多帧或实况视频会保留原件。

文件在排队期间发生变化时，请移除该项后重新添加。回收前先在原目录的独立子目录内复核文件身份，避免误回收同名新文件。如需恢复，请将原件从回收站拖回原目录；使用系统「还原」可能重建以 `ZZBox-` 开头的子目录。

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
python tools/make_zips.py  # 校验依赖并生成一个 Windows x64 ZIP
```

`bin/` 下放 `ffmpeg.exe`、`ffprobe.exe` 和 AI 引擎（`bin/ai/`），程序启动时自己找。没有 AI 引擎也能用，只是那一页会灰掉。

## 许可

主程序 MIT，见 `LICENSE`。第三方组件与各自的许可见 `THIRD-PARTY-NOTICES.md`。

---

## ZZBox in English

A small Windows toolbox: video compression and transcoding, AI upscaling and frame interpolation,
image compression, PDF assembly, and Motion Photo making. Everything runs locally.

Screenshots above are the real UI, no mockups.

Download [ZZBox-v0.9.2-win64.zip](https://github.com/YueMoon99/ZZBox/releases/download/v0.9.2/ZZBox-v0.9.2-win64.zip), extract the entire archive to a new folder and run `ZZBox.exe`. FFmpeg and both AI engines are included.

Drop a folder onto Video or Images to search all subfolders. Select rows to customize settings or clear the selection to edit defaults. For batch exports, select **Save to each file’s original folder** to place results beside their sources. Existing files are never overwritten. Moving originals to the Recycle Bin is opt-in per export, after each successful output is checked.

NVENC, AMF, QSV and CPU encoding all work — the app picks whichever your GPU supports.

Made by 舟午YueMoon. Blog: <http://yuemoon.vip/> · GitHub: [@YueMoon99](https://github.com/YueMoon99)
