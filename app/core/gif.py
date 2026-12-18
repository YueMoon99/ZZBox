"""把视频转成 GIF。

GIF 只有 256 色调色板，所以「导出成动图」本质是三件事：

  1. 按目标尺寸和帧率重采样（缩放 + 抽帧）；
  2. 统计整段画面的颜色分布，量化出一张 ≤256 色的调色板；
  3. 拿这张调色板逐帧映射（抖动）成索引色。

第 2 步必须看完整个片子才能定稿，第 3 步才能开始 —— 所以这里是**真两遍**：
先落一张 palette.png，再把它当第二路输入去编码。单命令 split 写法
（palettegen 和 paletteuse 串在同一个 filter_complex 里）看着省事，代价是
另一支要被缓存在内存里等调色板，10 秒 1080p 就能吃掉几 GB，长片直接 OOM。

调色板算法与 Photoshop「导出为 Web 所用格式」同源：都是先做颜色聚类、再把
画面映射到 N 色调色板，颜色数越少，渐变越容易出现色带，需要靠有序抖动补。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.core.encoder import tonemap_chain
from app.core.media import MediaInfo
from app.core.runner import EncodeRunner

# GIF89a 的调色板是 8 位索引，硬上限 256 色。界面上仍保留 512 与「保留原本」
# 两档 —— 用户会照着自己的直觉点，程序要做的是把结果说清楚，而不是把选项抹掉。
GIF_MAX_COLORS = 256

# 每像素字节，在 1280×720、10fps、bayer 抖动的实拍切片上标定：
#   256 色 0.71 / 128 色 0.71 / 64 色 0.69 / 32 色 0.57。
# 这组数字比视频编码的 bpp 高一个数量级，是 GIF 的格式本质而不是参数没调好 ——
# 抖动把平滑区域换成棋盘格噪点，LZW 对这种高频图案几乎没有压缩余地。实测把
# dither 换成 none 或把 diff_mode 打开，体积也只降一两成，所以模型就按这个量级走。
# 颜色数的影响同样有限（256→32 只小两成），曲线给得比直觉平。
_COLOR_BPP = {256: 0.62, 128: 0.58, 64: 0.52, 32: 0.42}
_GIF_OVERHEAD = 1024  # 文件头 + 全局色表 + 帧控制块


@dataclass
class GifSettings:
    """GIF 页的三个参数。key 直接来自胶囊按钮的 value，便于原样存取。"""

    scale: str = "1"        # 0.25 | 0.5 | 1 | 2
    colors: str = "256"     # 32 | 64 | 128 | 256 | 512 | keep
    fps: str = "10"         # 5 | 10 | 24 | 25 | 50 | 60 | keep
    output_dir: str = ""

    # ------------------------------------------------------------------
    def scale_ratio(self) -> float:
        try:
            v = float(self.scale)
        except (TypeError, ValueError):
            return 1.0
        return v if v > 0 else 1.0

    def color_count(self) -> int:
        """实际写进 ffmpeg 的调色板色数，永远 ≤256。"""
        if self.colors in ("keep", "512"):
            return GIF_MAX_COLORS
        try:
            n = int(self.colors)
        except (TypeError, ValueError):
            return GIF_MAX_COLORS
        return max(4, min(GIF_MAX_COLORS, n))

    def color_note(self) -> str:
        """颜色数在界面上怎么念：512 和「保留原本」都得说清是 256。"""
        n = self.color_count()
        if self.colors in ("keep", "512"):
            return f"{n} 色（GIF 上限）"
        return f"{n} 色"

    def fps_value(self, media: MediaInfo) -> float:
        if self.fps in ("", "keep"):
            return media.fps or 25.0
        try:
            return max(1.0, float(self.fps))
        except (TypeError, ValueError):
            return 10.0

    def fps_kept(self) -> bool:
        return self.fps in ("", "keep")


def gif_target(media: MediaInfo, s: GifSettings) -> tuple[int, int]:
    """按倍率算目标尺寸。

    用「显示尺寸」而不是存储尺寸：手机竖拍是横着存的加一个旋转标记，
    ffmpeg 一上滤镜就先转正，拿存储宽高去乘倍率会把画面压扁。
    """
    sw, sh = media.display_width, media.display_height
    if not sw or not sh:
        return 0, 0
    r = s.scale_ratio()
    w = max(2, int(round(sw * r)))
    h = max(2, int(round(sh * r)))
    # GIF 不要求偶数，但奇数宽高被部分播放器线性放大时边缘会发虚
    if w > 2:
        w -= w % 2
    if h > 2:
        h -= h % 2
    return w, h


def _fps_text(v: float) -> str:
    return f"{v:g}"


def _chain(media: MediaInfo, s: GifSettings, tonemap: bool) -> str:
    """重采样链：色调映射 → 抽帧 → 缩放。

    顺序不能反：HDR 必须先落到 SDR 再做量化，否则调色板统计的是 PQ 编码的
    数值，出图整片发灰发暗。
    """
    parts: list[str] = []
    if tonemap and media.is_hdr:
        parts.append(tonemap_chain(media))
    if not s.fps_kept():
        parts.append(f"fps={_fps_text(s.fps_value(media))}")
    tw, th = gif_target(media, s)
    sw, sh = media.display_width, media.display_height
    if tw and th and (tw, th) != (sw, sh):
        parts.append(f"scale={tw}:{th}:flags=lanczos")
    return ",".join(parts)


def palette_path(out: Path) -> Path:
    """调色板临时文件落在输出目录旁边。

    不放系统临时目录：输出到机械盘/网络盘时，跨盘写一个 PNG 再读回来
    纯属自找麻烦，而且中途失败留下的垃圾也没人清。
    """
    return out.with_name(out.stem + ".palette.png")


def build_gif_commands(
    media: MediaInfo,
    s: GifSettings,
    ffmpeg: str,
    output: Path,
    tonemap: bool = True,
    palette: Path | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """返回 (第一遍 palettegen, 第二遍 paletteuse, 警告)。"""
    src = Path(media.path)
    pal = palette or palette_path(output)
    chain = _chain(media, s, tonemap)
    n = s.color_count()
    warnings: list[str] = []

    head = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin"]

    # ---- 第一遍：只统计颜色，不产出画面 ----
    # stats_mode=diff 让直方图偏向「帧间发生变化」的区域 —— 动图里大片静止的
    # 背景不该占掉调色板配额，否则主体颜色会被挤掉。
    gen = f"palettegen=max_colors={n}:stats_mode=diff"
    cmd1 = head + ["-i", str(src)]
    cmd1 += ["-vf", f"{chain},{gen}" if chain else gen]
    # palettegen 只出一帧 PNG；-update 1 阻止 image2 按序号找上一张图
    cmd1 += ["-frames:v", "1", "-update", "1"]
    cmd1 += ["-progress", "pipe:1", "-nostats", str(pal)]

    # ---- 第二遍：按调色板映射 ----
    # bayer 是有序抖动：图案固定、逐帧一致，LZW 压得动；换成 sierra 这类
    # 误差扩散，噪点是随机的，体积会翻一倍，动图还容易「沙沙」地闪。
    # bayer_scale 3 是肉眼与体积的平衡点（0 太细、5 出现明显网格）。
    use = "paletteuse=dither=bayer:bayer_scale=3"
    graph = f"[0:v]{chain}[v];[v][1:v]{use}" if chain else f"[0:v][1:v]{use}"
    cmd2 = head + ["-i", str(src), "-i", str(pal)]
    cmd2 += ["-filter_complex", graph]
    cmd2 += ["-an", "-sn", "-dn"]
    cmd2 += ["-loop", "0"]  # 无限循环，动图不循环等于 Gif 幻灯片
    cmd2 += ["-progress", "pipe:1", "-nostats", str(output)]

    if s.colors == "512":
        warnings.append("GIF 调色板上限 256 色，512 档按 256 输出")
    elif s.colors == "keep":
        warnings.append("GIF 格式最高 256 色，「保留原本」按 256 输出")
    if media.is_hdr and not tonemap:
        warnings.append("HDR 素材未能色调映射，GIF 颜色会偏暗")
    return cmd1, cmd2, warnings


def _bpp_for(n: int) -> float:
    """按颜色数取每像素字节，落在档位之间就线性插值。"""
    keys = sorted(_COLOR_BPP)
    if n <= keys[0]:
        return _COLOR_BPP[keys[0]]
    if n >= keys[-1]:
        return _COLOR_BPP[keys[-1]]
    for lo, hi in zip(keys, keys[1:]):
        if lo <= n <= hi:
            t = (n - lo) / (hi - lo)
            return _COLOR_BPP[lo] * (1 - t) + _COLOR_BPP[hi] * t
    return _COLOR_BPP[GIF_MAX_COLORS]


def estimate_gif_bytes(media: MediaInfo, s: GifSettings) -> int:
    """预估 GIF 体积，仅用于队列展示。

    体积几乎只由「像素总量 × 颜色数」决定，和源视频码率关系很弱 —— 实测
    3 Mbps 的实拍片和 60 Mbps 的噪点片，GIF 后都是 0.6-0.9 B/px；反倒是
    大片纯色的合成画面能低到 0.03。所以这里用固定基准，不拿源码率做修正，
    宁可对纯色动画高估，也别让用户以为 5 MB 结果出来 50 MB。
    """
    if not media.ok or media.duration <= 0:
        return 0
    w, h = gif_target(media, s)
    if not w or not h:
        return 0
    fps = s.fps_value(media)
    frames = max(1, int(round(media.duration * fps)))
    return int(frames * w * h * _bpp_for(s.color_count()) + _GIF_OVERHEAD)


def make_gif_output_path(src: Path, s: GifSettings) -> Path:
    out_dir = Path(s.output_dir) if s.output_dir else src.parent
    base = f"{src.stem}_gif"
    candidate = out_dir / f"{base}.gif"
    n = 1
    while candidate.exists():
        candidate = out_dir / f"{base}_{n}.gif"
        n += 1
    return candidate


class GifRunner(QObject):
    """两遍 GIF 编码的执行器，对外和 EncodeRunner 同构。

    进度按阶段加权：第一遍（统计颜色）占 0-45%，第二遍（映射编码）占
    45-100%。两遍都要解码全片，所以要给用户一条连续的进度条，而不是
    「卡在 100% 十几秒」。
    """

    progress = Signal(int, float, str)   # 百分比, 速度倍率, 剩余时间文本
    finished = Signal(bool, str)
    log = Signal(str)

    STAGE1_SHARE = 0.45

    def __init__(self, parent=None):
        super().__init__(parent)
        self._r = EncodeRunner(self)
        self._r.progress.connect(self._on_progress)
        self._r.finished.connect(self._on_finished)
        self._r.log.connect(self.log.emit)
        self._cmd2: list[str] = []
        self._duration = 0.0
        self._stage = 1
        self._palette: Path | None = None
        self._t0 = 0.0
        self._speed = 1.0

    # ------------------------------------------------------------------
    def busy(self) -> bool:
        return self._r.busy()

    def start(
        self, cmd1: list[str], cmd2: list[str], duration: float, palette: Path
    ) -> None:
        self._cmd2 = list(cmd2)
        self._duration = max(duration, 0.01)
        self._palette = palette
        self._stage = 1
        self._t0 = time.monotonic()
        self._speed = 1.0
        self._r.start(cmd1, self._duration)

    def cancel(self) -> None:
        if self._r.busy():
            self._r.cancel()
        self._drop_palette()

    # ------------------------------------------------------------------
    def _drop_palette(self) -> None:
        p, self._palette = self._palette, None
        if p is None:
            return
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass  # 被占用也无所谓，下次同名会覆盖

    def _on_progress(self, pct: int, speed: float, _remaining: str) -> None:
        if speed:
            self._speed = speed
        if self._stage == 1:
            overall = pct * self.STAGE1_SHARE
        else:
            overall = self.STAGE1_SHARE * 100 + pct * (100 - self.STAGE1_SHARE * 100)
        # 两遍的瞬时速度差得远（第二遍还要真编码），按整体平均速度反推
        # 剩余时间比信单遍的 speed 靠谱
        left = ""
        elapsed = time.monotonic() - self._t0
        if overall >= 4 and elapsed > 0.5:
            total = elapsed * 100.0 / overall
            rest = total - elapsed
            if rest >= 1:
                m, s = divmod(int(rest), 60)
                left = f"剩余 {m:02d}:{s:02d}"
        self.progress.emit(int(max(0, min(100, overall))), self._speed, left)

    def _on_finished(self, ok: bool, msg: str) -> None:
        if not ok:
            self._drop_palette()
            self.finished.emit(False, msg)
            return
        if self._stage == 1:
            self._stage = 2
            self._r.start(self._cmd2, self._duration)
            return
        self._drop_palette()
        self.progress.emit(100, self._speed, "完成")
        self.finished.emit(True, "")
