"""实况图（Motion Photo）：一张静态照片 + 一段视频，合成一个文件。

「实况照片」在手机上有两种包装，选错了发出去就是两张不相干的东西：

  · iOS Live Photo —— JPEG/HEIC 主图 + 同名 MOV，靠两边的 asset identifier
    配对。少一个文件就散架，Windows 上也没法保证两个文件一起到对方手机。
  · Motion Photo —— **单个 JPEG**：视频字节直接追加在 JPEG 的 EOI 之后，
    再在 JPEG 的 XMP 里写明「后面那段 mp4 有多长」。安卓原生相册、Google
    相册、微信/QQ 的「实况照片」都按这个解析。

这里做后者：一个文件，发得出去，也放得回来。代价是 iOS 的「照片」App 不认
—— 那是格式边界，不是没做到。

合成是固定三步：

  1. 按视频的画面比例把图片裁切 / 加黑边 / 拉伸成同一个尺寸；
  2. 把选中的片段重编码成 H.264 MP4（实况图的视频轨只认这个）；
  3. 把 mp4 字节追加到 jpeg 尾部，并写 XMP 声明两段的长度。

第 3 步一个像素都不动，所以主图的画质只由第 1 步的缩放决定；视频的画质只由
第 2 步的 CQ 决定 —— 截取本身不产生任何中间文件，选中的区间留到导出时才落盘。
"""

from __future__ import annotations

import re
import struct
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.core.encoder import EncCaps, tonemap_chain
from app.core.media import MediaInfo
from app.core.runner import EncodeRunner

# 长宽比适配的四种办法。keep 只在两者比例本来就相等时可选 —— 比例不等时
# 「保持」等于让主图和视频各占一个比例，相册播放时画面会跳一下。
FIT_MODES = ("keep", "crop", "pad", "stretch")

# 画质档位 → NVENC 的 CQ。实况图只有几秒，体积本来就不敏感，默认给最高档：
# 短视频压缩痕迹在相册里反复播放时特别显眼（尤其是人脸和天空渐变）。
QUALITY_CQ = {"lossless": 16, "high": 20, "standard": 24}

# 每秒每像素的比特数，用于体积预估。按 1080p25 实拍切片实测：
# cq16 ≈ 9.8 Mbps（bpp 0.19）、cq20 ≈ 6.2 Mbps（0.12）、cq24 ≈ 4.1 Mbps（0.079）。
_QUALITY_BPP = {"lossless": 0.19, "high": 0.12, "standard": 0.079}
# 主图 JPEG 每像素字节。高质量（-q:v 2）实拍 1080p 约 0.32 B/px，
# 纯色/文字图会低一个数量级，宁可略高估。
_PHOTO_BPP = 0.32
# XMP 段与 mp4 的封装开销
_XMP_OVERHEAD = 1200

# 实况图视频的常见长度。超过这个数大部分相册会当成普通视频，不再显示「实况」
LONG_CLIP = 10.0
NICE_CLIP = (1.5, 3.0)


@dataclass
class LiveSettings:
    """实况图页的全部参数。"""

    fit: str = "keep"          # keep | crop | pad | stretch
    quality: str = "lossless"  # lossless | high | standard
    mute: bool = False         # 视频轨静音
    start_frame: int = 0       # 截取入点（帧号，按源帧率换算成秒）
    end_frame: int = 0         # 截取出点；0 表示到片尾
    out_w: int = 0             # 输出分辨率；0 表示用视频画幅（老行为）
    out_h: int = 0
    output_dir: str = ""

    # ------------------------------------------------------------------
    def trim_seconds(self, media: MediaInfo) -> tuple[float, float]:
        """把帧号换成 (起点秒, 时长秒)。

        用帧号而不是秒：拖动出来的位置在界面上是「第 N 帧」，导出时按
        N/fps 换算，同一个位置来回换算几次也不会漂。
        """
        fps = media.fps if media.fps and media.fps > 0 else 25.0
        total = max(media.duration, 0.0)
        if total <= 0:
            return 0.0, 0.0
        start = max(0.0, min(total, self.start_frame / fps))
        end = self.end_frame / fps if self.end_frame > 0 else total
        end = max(start, min(total, end))
        if end - start < 1.0 / fps:
            # 入点出点被拖到同一帧：至少留一帧，否则 ffmpeg 出空文件
            end = min(total, start + 1.0 / fps)
        return start, max(0.0, end - start)

    def trim_frames(self, media: MediaInfo) -> tuple[int, int]:
        """界面用的帧区间（含端点，便于显示「第 12–74 帧」）。"""
        fps = media.fps if media.fps and media.fps > 0 else 25.0
        total_frames = max(1, int(round(media.duration * fps)))
        a = max(0, min(total_frames - 1, int(self.start_frame)))
        b = int(self.end_frame) if self.end_frame > 0 else total_frames - 1
        b = max(a, min(total_frames - 1, b))
        return a, b

    def is_whole_clip(self, media: MediaInfo) -> bool:
        a, b = self.trim_frames(media)
        fps = media.fps if media.fps and media.fps > 0 else 25.0
        total = max(1, int(round(media.duration * fps)))
        return a == 0 and b >= total - 1


# ---------------------------------------------------------------- 比例计算
def same_aspect(a_w: int, a_h: int, b_w: int, b_h: int, tol: float = 0.004) -> bool:
    """两者比例是否相等。tol 给 0.4%：1920×1080 与 1280×720 算相等，
    1920×1080 与 1080×1920 差了整整一个方向，必须算不等。"""
    if not (a_w and a_h and b_w and b_h):
        return False
    base = b_w / b_h
    if base <= 0:
        return False
    return abs(a_w / a_h - base) / base <= tol


def aspect_text(w: int, h: int) -> str:
    """把 1920×1080 说成 16:9，用户对比例数字比对数像素更有感觉。"""
    if not (w and h):
        return "—"
    from math import gcd

    g = gcd(int(w), int(h)) or 1
    a, b = int(w) // g, int(h) // g
    # 1920×1088（编码补边）会算出 30:17 这种没人认识的比例，退回小数点
    if a > 40 or b > 40:
        return f"{w / h:.3f}:1"
    return f"{a}:{b}"


def _even(v: float) -> int:
    """对齐到偶数。奇数一律向上取偶 —— 4:2:0 的 H.264 要求宽高是偶数，
    手输 1079×1349 时收缩到 1078×1348 会显得「少了一个像素」。"""
    return max(2, int((v + 1) // 2) * 2)


def video_frame_size(media: MediaInfo) -> tuple[int, int]:
    """视频轨实际会编码成的尺寸（显示尺寸、偶数化）。

    用 display 而不是存储：竖拍素材是横着存的加一个旋转标记，ffmpeg 一解码
    就先转正，按存储宽高去算适配会把整张照片压扁。
    """
    w, h = media.display_width, media.display_height
    if not w or not h:
        return 0, 0
    return _even(w), _even(h)


def canvas_size(media: MediaInfo, s: LiveSettings) -> tuple[int, int]:
    """成片画幅：主图与视频最终都写成这个尺寸。

    用户填了「输出分辨率」就用它（偶数化，H.264 的 4:2:0 要求宽高是偶数），
    没填则退回视频画幅 —— 也就是 0.8.0 之前的行为。两侧必须是同一个尺寸：
    相册播放时视频直接盖在主图上，差一个像素都会露边。
    """
    if s.out_w >= 2 and s.out_h >= 2:
        return _even(s.out_w), _even(s.out_h)
    return video_frame_size(media)


# ---------------------------------------------------------------- 命令构造
def _fit_chain(w: int, h: int, fit: str, extra: str = "") -> str:
    """缩放 + 适配链，主图和视频共用一套。

    ``extra`` 插在 scale 的参数位上，用来顺带做全范围→电视范围换算
    （``:in_range=full:out_range=tv``），省掉第二个 scale 滤镜。

    四种办法的差别只在「多出来的那部分怎么处理」：裁掉、补黑边、还是干脆
    拉变形。keep 只在三者比例本来就相等时可选，这时铺满不会变形。
    """
    base = f"scale={w}:{h}{extra}"
    if fit == "crop":
        # 先按短边撑满，再把溢出的两边居中裁掉 —— 画面最满，但会切内容
        return f"{base}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    if fit == "pad":
        # 完整装进画幅，空的地方补黑，和电影加遮幅一个观感
        return (
            f"{base}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    # keep / stretch 都是直接铺满
    return f"{base}:flags=lanczos"


def build_photo_cmd(
    image_path: str | Path,
    cw: int,
    ch: int,
    fit: str,
    ffmpeg: str,
    output: Path | None = None,
) -> tuple[list[str], Path]:
    """主图 → 成片画幅的 JPEG。

    输出固定 JPEG（实况图的主图只能是被广泛支持的 JPEG，PNG/WebP 主图在
    部分相册里直接不认），质量用 mjpeg 的最高档 -q:v 2。
    """
    src = Path(image_path)
    out = output or src.with_name(src.stem + ".zzbox_live.jpg")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
    cmd += ["-i", str(src)]
    cmd += ["-vf", _fit_chain(cw, ch, fit)]
    cmd += ["-frames:v", "1", "-update", "1", "-q:v", "2", "-pix_fmt", "yuvj420p"]
    cmd += [str(out)]
    return cmd, out


def _needs_tonemap(media: MediaInfo) -> bool:
    """实况图的视频永远按 8bit SDR 写，HDR 素材必须先落地。

    回退到 SDR 之后不映射，画面会整片发灰 —— 相册里看特别明显。
    """
    return media.is_hdr


def build_video_cmd(
    media: MediaInfo,
    s: LiveSettings,
    ffmpeg: str,
    output: Path | None = None,
    *,
    nvenc: bool = True,
    caps: EncCaps | None = None,
) -> tuple[list[str], Path, list[str]]:
    """截取区间 → H.264 MP4（实况图唯一认的编码）。

    默认不加 scale、不加 fps 滤镜：分辨率和帧率跟着源走，所以「截取」这一步
    对画面唯一的改动就是重新编码本身。只有用户填了「输出分辨率」、且和视频
    原本的画幅不一样时，才按同一个适配方式缩放 —— 那时主图和视频都得进同
    一个画幅，否则相册里播放会露边。
    """
    caps = caps or EncCaps()
    src = Path(media.path)
    out = output or src.with_name(src.stem + ".zzbox_live.mp4")
    start, dur = s.trim_seconds(media)
    cq = QUALITY_CQ.get(s.quality, 16)
    warnings: list[str] = []

    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
    # -ss 放 -i 前面：先跳到最近的关键帧再解码丢弃到入点，比从头解码快得多。
    # ffmpeg 默认开 accurate_seek，切出来的第一帧就是入点那一帧。
    if start > 0.001:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    cmd += ["-t", f"{dur:.3f}"]

    cmd += ["-map", "0:V:0", "-map_metadata", "-1"]

    if nvenc:
        cmd += ["-c:v", "h264_nvenc"]
        if caps.advanced:
            cmd += ["-preset", "p6", "-tune", "hq"]
        cmd += ["-rc", "vbr", "-cq", str(cq), "-b:v", "0"]
        if caps.advanced:
            cmd += ["-spatial-aq", "1", "-aq-strength", "8", "-multipass", "qres"]
    else:
        # 没有 NVENC 的机器也得能出片：x264 的 crf 与上面的 cq 大致对应，
        # 短视频用 veryfast 就够，画质几乎一样
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(max(12, cq - 2))]

    filters: list[str] = []
    cw, ch = canvas_size(media, s)
    nw, nh = video_frame_size(media)
    rescale = bool(cw and ch and (cw, ch) != (nw, nh))
    full_range = media.color_range in ("pc", "jpeg", "full")
    if _needs_tonemap(media) and caps.tonemap:
        filters.append(tonemap_chain(media))
        # 色调映射之后还要缩到成片画幅，否则主图和视频尺寸对不上
        if rescale:
            filters.append(_fit_chain(cw, ch, s.fit, ":out_range=tv"))
    elif rescale:
        # 缩放与范围换算一次做完：手机相册普遍按 tv 解释 YUV，全范围
        # （yuvj420p，多为 JPEG/老式相机产出）直接塞进去会发灰。顺手把
        # 范围标记写成 tv，免得解码器各自猜。
        extra = ":in_range=full:out_range=tv" if full_range else ":out_range=tv"
        filters.append(_fit_chain(cw, ch, s.fit, extra))
    elif full_range:
        # 不带尺寸参数的 scale 只做范围换算，不动分辨率
        filters.append("scale=in_range=full:out_range=tv")
    if filters:
        cmd += ["-vf", ",".join(filters)]
        cmd += ["-color_range", "tv"]

    # 10bit / 4:2:2 源一律降到 8bit 4:2:0：实况图在手机上是硬件直解的，
    # HEVC Rext 或 10bit 流在不少机型上直接黑屏
    cmd += ["-pix_fmt", "yuv420p"]

    if s.mute or not media.audio:
        cmd += ["-an"]
    else:
        cmd += ["-map", "0:a:0?"]
        if any(a.layout_unknown for a in media.audio):
            cmd += ["-af", "aformat=channel_layouts=mono|stereo|5.1|7.1"]
        cmd += ["-c:a", "aac", "-b:a", "128k"]

    # 手机从文件尾读起会卡住，moov 必须在前
    cmd += ["-movflags", "+faststart"]
    # 重编码已经把画面转正了，源的旋转标记必须清掉，否则播放器再转一次
    cmd += ["-metadata:s:v:0", "rotate=0"]
    cmd += ["-progress", "pipe:1", "-nostats", str(out)]

    if media.is_hdr and not caps.tonemap:
        warnings.append("HDR 素材未能色调映射，实况图视频会偏灰")
    if media.bit_depth > 8:
        warnings.append("10bit 素材已降为 8bit 4:2:0（手机兼容需要）")
    return cmd, out, warnings


# ---------------------------------------------------------------- XMP 与合并
# Motion Photo 同时写两套标记：
#   GCamera:MotionPhoto —— Google 相册与安卓新标准（Container Directory 描述分段）
#   GCamera:MicroVideo  —— 小米 / OPPO / vivo / 三星的老字段，只认「偏移量」
# 只写一套的话，另一半机型认不出来，图能打开但没有「实况」角标。
_XMP_TEMPLATE = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="ZZBox">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"
    xmlns:Container="http://ns.google.com/photos/1.0/container/"
    xmlns:Item="http://ns.google.com/photos/1.0/container/item/"
    GCamera:MotionPhoto="1"
    GCamera:MotionPhotoVersion="1"
    GCamera:MotionPhotoPresentationTimestampUs="0"
    GCamera:MicroVideo="1"
    GCamera:MicroVideoVersion="1"
    GCamera:MicroVideoOffset="{mp4_len}"
    GCamera:MicroVideoPresentationTimestampUs="0">
   <Container:Directory>
    <rdf:Seq>
     <rdf:li rdf:parseType="Resource">
      <Container:Item Item:Mime="image/jpeg" Item:Semantic="Primary"
        Item:Length="{jpeg_len}" Item:Padding="0"/>
     </rdf:li>
     <rdf:li rdf:parseType="Resource">
      <Container:Item Item:Mime="video/mp4" Item:Semantic="MotionPhoto"
        Item:Length="{mp4_len}" Item:Padding="0"/>
     </rdf:li>
    </rdf:Seq>
   </Container:Directory>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""

_XMP_NS = b"http://ns.adobe.com/xap/1.0/\x00"
_EXIF_NS = b"Exif\x00\x00"
_SOS = b"\xff\xda"

# JPEG 段里没有长度字段的标记：TEM 与 RST0-7
_STANDALONE = {0x01} | set(range(0xD0, 0xD8))


def _segments(jpeg: bytes):
    """逐段走一遍 JPEG，产出 (起始偏移, 标记, 段字节)。

    只走到 SOS 为止 —— 那之后是熵编码数据，里面大量 0xFF 字节，按段解析会
    走飞。实况图要插入的 XMP 段必须落在 SOS 之前。
    """
    if jpeg[:2] != b"\xff\xd8":
        raise ValueError("不是 JPEG 文件")
    pos, n = 2, len(jpeg)
    while pos + 1 < n:
        if jpeg[pos] != 0xFF:
            return
        marker = jpeg[pos + 1]
        if marker == 0xD9:  # EOI
            return
        if marker in _STANDALONE:
            yield pos, marker, jpeg[pos : pos + 2]
            pos += 2
            continue
        seglen = struct.unpack(">H", jpeg[pos + 2 : pos + 4])[0]
        yield pos, marker, jpeg[pos : pos + 2 + seglen]
        if marker == 0xDA:  # SOS：后面全是压缩数据
            return
        pos += 2 + seglen


def xmp_segment(jpeg_len: int, mp4_len: int) -> bytes:
    """构造一个 APP1 XMP 段（含 0xFFE1 / 长度 / 命名空间头）。"""
    xml = _XMP_TEMPLATE.format(jpeg_len=jpeg_len, mp4_len=mp4_len)
    payload = _XMP_NS + xml.encode("utf-8")
    if len(payload) + 2 > 0xFFFF:
        raise ValueError("XMP 超出 JPEG 单段上限")
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def _insert_xmp(jpeg: bytes, seg: bytes) -> bytes:
    """把 XMP 段插到 SOS 之前，顺手丢掉旧的 XMP（否则相册读到的是旧长度）。"""
    out = bytearray(jpeg[:2])
    for pos, marker, raw in _segments(jpeg):
        if marker == 0xDA:
            out += seg
            out += raw
            # 剩下的熵编码数据从「原文件」的偏移往后取 —— 不能拿 len(out) 当
            # 偏移，那里面已经混进了刚插入的 XMP，会把尾部截短一整段。
            out += jpeg[pos + len(raw) :]
            return bytes(out)
        if marker == 0xE1 and raw[4 : 4 + len(_XMP_NS)] == _XMP_NS:
            continue  # 旧的 XMP，跳过
        out += raw
    raise ValueError("JPEG 结构异常：找不到 SOS")


def _merge_bytes(jpeg: bytes, mp4: bytes) -> bytes:
    """把 XMP 注进 JPEG，再把 MP4 原样接在 EOI 后面。"""
    guess = len(jpeg) + _XMP_OVERHEAD
    merged = jpeg
    for _ in range(4):
        seg = xmp_segment(guess, len(mp4))
        merged = _insert_xmp(jpeg, seg)
        if len(merged) == guess:
            break
        guess = len(merged)
    return merged + mp4


def build_motion_photo(
    jpeg_path: str | Path, mp4_path: str | Path, out_path: str | Path
) -> tuple[Path, dict]:
    """把 JPEG 与 MP4 粘成一个实况图，返回 (输出路径, 结构摘要)。

    XMP 里的 Primary 长度必须等于「写完之后整个 JPEG 有多长」，而写多长又取决
    于 XMP 里那几个数字占几位 —— 这是个先有鸡还是先有蛋的循环。这里用迭代收敛：
    先按估算长度生成一份，量出真实长度，位数变了就再生成一份，最多四轮。
    """
    jpeg = Path(jpeg_path).read_bytes()
    mp4 = Path(mp4_path).read_bytes()
    if not jpeg or not mp4:
        raise ValueError("主图或视频为空，无法合成")
    out = Path(out_path)

    merged = _merge_bytes(jpeg, mp4)
    with open(out, "wb") as fh:
        fh.write(merged)
    return out, {
        "jpeg_len": len(merged) - len(mp4),
        "mp4_len": len(mp4),
        "total": len(merged),
    }


def _parse_motion_photo(data: bytes) -> dict:
    info: dict = {"ok": False, "size": len(data)}
    start = data.find(_XMP_NS)
    if start < 0:
        info["error"] = "没有找到 XMP"
        return info
    tail = data[start : start + 8192].decode("utf-8", "replace")
    info["motion_photo"] = bool(re.search(r'GCamera:MotionPhoto="1"', tail))
    info["micro_video"] = bool(re.search(r'GCamera:MicroVideo="1"', tail))
    off = re.search(r'GCamera:MicroVideoOffset="(\d+)"', tail)
    plen = re.search(r'Item:Mime="image/jpeg" Item:Semantic="Primary"\s+Item:Length="(\d+)"', tail)
    mlen = re.search(r'Item:Mime="video/mp4" Item:Semantic="MotionPhoto"\s+Item:Length="(\d+)"', tail)
    for key, m in (("offset", off), ("primary_len", plen), ("video_len", mlen)):
        info[key] = int(m.group(1)) if m else -1
    info["ok"] = (
        info["motion_photo"]
        and info["offset"] == info["video_len"]
        and info["primary_len"] > 0
        and info["primary_len"] + info["video_len"] == len(data)
    )
    return info


def read_motion_photo(path: str | Path) -> dict:
    """读回实况图的结构，用于自检与测试。

    不依赖任何外部库：XMP 在文件里就是明文，长度信息直接正则取。
    """
    return _parse_motion_photo(Path(path).read_bytes())


# ------------------------------------------------------------ 被剥掉标记的图
# 微信（及部分 QQ / 网盘转存）在图片通道里会重写 JPEG 头：把 APP1 里那段声明
# 实况的 XMP 扔掉，但像素数据不动、EOI 后面黏着的视频也不动。于是文件只小
# 一两千字节（六七个 MB 的图显示到小数点后两位完全看不出差别），相册却因为
# 读不到 GCamera:MotionPhoto 而当成普通照片 —— 「尺寸没变，实况没了」。
#
# 这几件事就是围着这个现象做的：认出来、把视频捞出来、把标记写回去。
_MP4_BOXES = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"styp"}


def _jpeg_eoi(data: bytes) -> int:
    """主图 EOI 之后的偏移（= JPEG 部分的长度）。

    SOS 之后第一个 FF D9 一定是 EOI：熵编码里 0xFF 后面只会跟 0x00（填充）
    或 0xD0–0xD7（重启标记），不可能出现 D9。
    """
    s = data.find(_SOS)
    if s < 0:
        return -1
    e = data.find(b"\xff\xd9", s)
    return e + 2 if e >= 0 else -1


def split_attached(data: bytes) -> tuple[bytes, bytes] | None:
    """把「主图」和「黏在它后面的视频」拆开；尾部不是视频就返回 None。"""
    end = _jpeg_eoi(data)
    if end <= 0 or len(data) - end < 64:
        return None
    tail = data[end:]
    if tail[4:8] not in _MP4_BOXES and b"ftyp" not in tail[:2048]:
        return None
    return data[:end], tail


def _has_attached(path: str | Path) -> bool:
    """只读尾部两字节的快速预判：正常 JPEG 以 FF D9 收尾。"""
    p = Path(path)
    try:
        with open(p, "rb") as fh:
            fh.seek(0, 2)
            n = fh.tell()
            if n < 1024:
                return False
            fh.seek(n - 2)
            return fh.read(2) != b"\xff\xd9"
    except OSError:
        return False


def inspect_live_photo(path: str | Path) -> dict:
    """看清这张图到底怎么了：完整实况 / 标记被抹 / 普通图片。

    返回里的 repairable 才是关键 —— 视频还黏在后面、只是声明丢了，就能原地
    修好，一个像素都不重编码。
    """
    info: dict = {
        "declared": False,   # XMP 里有完整的实况声明
        "attached": False,   # EOI 后面黏着视频
        "primary_len": 0,
        "video_len": 0,
        "repairable": False,
        "state": "plain",    # complete | stripped | plain
    }
    if not _has_attached(path):
        return info

    data = Path(path).read_bytes()
    parts = split_attached(data)
    if not parts:
        return info
    primary, video = parts
    info["attached"] = True
    info["primary_len"] = len(primary)
    info["video_len"] = len(video)

    decl = _parse_motion_photo(data)
    if decl.get("ok") and decl.get("primary_len") == len(primary):
        info["declared"] = True
        info["state"] = "complete"
    else:
        # 视频还在、声明不在（或被改写坏了）：这正是微信转一手的后果
        info["state"] = "stripped"
        info["repairable"] = True
    return info


def _unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    n = 1
    while True:
        cand = p.with_name(f"{p.stem}_{n}{p.suffix}")
        if not cand.exists():
            return cand
        n += 1


def repair_motion_photo(
    path: str | Path, out: str | Path | None = None
) -> tuple[Path, dict]:
    """给被剥掉标记的实况图把声明写回去。

    原始视频字节原样搬移，主图一个像素都不重编码 —— 修完的画质和原片完全
    一致，只是多了约 1.2 KB 的 XMP。
    """
    src = Path(path)
    data = src.read_bytes()
    parts = split_attached(data)
    if not parts:
        raise ValueError("这张图后面没有黏着视频，修不了")
    primary, video = parts
    if len(primary) < 128:
        raise ValueError("主图数据不完整，修不了")

    target = Path(out) if out else _unique_path(src.with_name(f"{src.stem}_修复.jpg"))
    target.write_bytes(_merge_bytes(primary, video))
    result = read_motion_photo(target)
    if not result.get("ok"):
        target.unlink(missing_ok=True)
        raise ValueError("写回标记后结构校验没过，已放弃")
    return target, result


def extract_video(path: str | Path, out: str | Path, primary_len: int) -> Path:
    """按 XMP 声明的长度把内嵌的 mp4 切出来（自检用：验证它是可解的 MP4）。"""
    data = Path(path).read_bytes()
    p = Path(out)
    p.write_bytes(data[primary_len:])
    return p


def extract_attached_video(
    path: str | Path, out_dir: str | Path | None = None
) -> tuple[Path, dict] | None:
    """把黏在 JPEG 后面的实况视频倒出来，存成能直接播放的 mp4。

    和上面的 extract_video 不同，这里不信 XMP —— 微信转过一手的图声明已经没了，
    只有 EOI 之后那段字节是可靠的。所以判据就是「EOI 后面还有没有 mp4」。

    派生文件落在系统临时目录（IMG_1234.jpg → IMG_1234.mp4），不丢到用户素材
    旁边：它只是给视频轨用的一份拷贝，混进相册目录反而碍事。
    尾部没有视频时返回 None，由调用方按普通图片处理。
    """
    src = Path(path)
    try:
        parts = split_attached(src.read_bytes())
    except OSError:
        return None
    if not parts:
        return None
    _, video = parts
    if len(video) < 1024:  # 少于 1 KB 不可能是能播的视频
        return None

    root = Path(out_dir) if out_dir else Path(tempfile.gettempdir()) / "zzbox_live"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    target = root / f"{src.stem}.mp4"
    try:
        target.write_bytes(video)
    except OSError:
        # 上一份同名文件还可能被播放器句柄占着（用户反复拖同一张图），
        # 换个名字写，别让「自动添加」因为这点事失败
        target = _unique_path(root / f"{src.stem}.mp4")
        try:
            target.write_bytes(video)
        except OSError:
            return None
    return target, {
        "source": str(src),
        "video_len": len(video),
        "primary_len": len(Path(src).read_bytes()) - len(video),
    }


# ---------------------------------------------------------------- 输出与预估
def make_output_path(video: Path, s: LiveSettings) -> Path:
    out_dir = Path(s.output_dir) if s.output_dir else video.parent
    base = f"{video.stem}_实况"
    candidate = out_dir / f"{base}.jpg"
    n = 1
    while candidate.exists():
        candidate = out_dir / f"{base}_{n}.jpg"
        n += 1
    return candidate


def estimate_bytes(
    photo: tuple[int, int], media: MediaInfo, s: LiveSettings
) -> tuple[int, int]:
    """预估 (主图字节, 视频字节)。只用于界面提示，粗到几十个百分点都正常。"""
    if not (media.ok and media.duration > 0):
        return 0, 0
    cw, ch = canvas_size(media, s)
    photo_bytes = int(cw * ch * _PHOTO_BPP) + 4096
    _, dur = s.trim_seconds(media)
    fps = media.fps if media.fps and media.fps > 0 else 25.0
    bpp = _QUALITY_BPP.get(s.quality, 0.19)
    video_bytes = int(dur * cw * ch * fps * bpp / 8) + 1024
    if s.mute or not media.audio:
        pass
    else:
        video_bytes += int(dur * 128000 / 8)
    return photo_bytes, video_bytes


def warnings_for(
    photo: tuple[int, int], media: MediaInfo, s: LiveSettings
) -> list[str]:
    """返回给面板黄色行用的提醒。顺序即优先级，最多显示两条。"""
    out: list[str] = []
    if not media.ok or not photo[0] or not photo[1]:
        return out
    pw, ph = photo
    vw, vh = video_frame_size(media)
    cw, ch = canvas_size(media, s)
    if not same_aspect(pw, ph, cw, ch):
        if pw > ph != cw > ch:
            out.append("图片与成片画幅方向不同（一横一竖），裁切会切掉大半画面，建议换素材")
    if s.fit == "keep" and not same_aspect(pw, ph, cw, ch):
        out.append("比例不同，不能选「保持」")
    if s.fit == "stretch" and not same_aspect(pw, ph, cw, ch):
        out.append("拉伸会让画面变形，只适合纯色背景或抽象图")
    if s.fit == "crop" and not same_aspect(pw, ph, cw, ch):
        long_a, short_a = max(pw, ph), min(pw, ph)
        long_b, short_b = max(cw, ch), min(cw, ch)
        if (long_a / short_a) > (long_b / short_b) * 1.05:
            out.append("裁切会去掉两边一条边，主体贴边的图要留意")
    if pw and cw and pw < cw * 0.9:
        out.append(f"主图 {pw}×{ph} 小于成片 {cw}×{ch}，会被放大后变糊")
    if vw and cw and (cw, ch) != (vw, vh) and (cw > vw or ch > vh):
        out.append(f"视频会被放大到 {cw}×{ch}，画质不会变好，可把分辨率改成 {vw}×{vh}")
    _, dur = s.trim_seconds(media)
    if dur > LONG_CLIP:
        out.append(f"片段 {dur:.1f} 秒偏长，实况照片一般在 1.5–3 秒")
    return out[:2]


_SIZE_RE = re.compile(r"^\s*(\d{2,5})\s*[x×*X,，\s]\s*(\d{2,5})\s*$")


def parse_size(text: str) -> tuple[int, int] | None:
    """把「1920×1080 / 1920x1080 / 1920 1080」解析成 (宽, 高)。

    手输的东西必须宽容：中文全角乘号、大写 X、逗号、空格都算分隔符；
    解析不出来返回 None，由界面把旧值放回去，别让人以为输入生效了。
    """
    m = _SIZE_RE.match(text or "")
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if not (16 <= w <= 20000 and 16 <= h <= 20000):
        return None
    return w, h


def size_text(w: int, h: int) -> str:
    return f"{w}×{h}" if w and h else "—"


def trim_note(media: MediaInfo, s: LiveSettings) -> str:
    """「选取 00:01.24 → 00:03.68 · 61 帧」这类一句话摘要。"""
    if not media.ok:
        return ""
    a, b = s.trim_frames(media)
    fps = media.fps if media.fps and media.fps > 0 else 25.0
    total = max(1, int(round(media.duration * fps)))
    if a == 0 and b >= total - 1:
        return f"整段 · 共 {total} 帧"
    return f"第 {a}–{b} 帧 · {(b - a + 1) / fps:.2f} 秒"


def _tc(sec: float) -> str:
    m, s = divmod(max(0.0, sec), 60)
    return f"{int(m):02d}:{s:05.2f}"


def trim_range_text(media: MediaInfo, s: LiveSettings) -> str:
    start, dur = s.trim_seconds(media)
    return f"{_tc(start)} → {_tc(start + dur)}（{dur:.2f} 秒）"


# ---------------------------------------------------------------- 执行器
class LiveRunner(QObject):
    """两阶段执行器：主图适配 → 视频重编码 → 合并。

    对外签名与 EncodeRunner 一致，所以进度条、完成回调、托盘通知全部复用。
    前两段是真正的 ffmpeg 进程，占 0–30% 与 30–100%；合并只是几次文件读写，
    用最后那一帧进度顶住就行。
    """

    progress = Signal(int, float, str)
    finished = Signal(bool, str)
    log = Signal(str)

    PHOTO_SHARE = 0.30

    def __init__(self, parent=None):
        super().__init__(parent)
        self._r = EncodeRunner(self)
        self._r.progress.connect(self._on_progress)
        self._r.finished.connect(self._on_finished)
        self._r.log.connect(self.log.emit)
        self._video_cmd: list[str] = []
        self._duration = 0.0
        self._stage = 1
        self._t0 = 0.0
        self._speed = 1.0
        self._photo_out: Path | None = None
        self._video_out: Path | None = None
        self._target: Path | None = None

    # ------------------------------------------------------------------
    def busy(self) -> bool:
        return self._r.busy()

    def start(
        self,
        photo_cmd: list[str],
        video_cmd: list[str],
        duration: float,
        *,
        photo_out: Path,
        video_out: Path,
        target: Path,
    ) -> None:
        self._video_cmd = list(video_cmd)
        self._duration = max(duration, 0.01)
        self._photo_out = photo_out
        self._video_out = video_out
        self._target = target
        self._stage = 1
        self._t0 = time.monotonic()
        self._speed = 1.0
        # 主图是一帧，进度用极短的时长顶过去，反正实际只花几十毫秒
        self._r.start(photo_cmd, 0.4)

    def cancel(self) -> None:
        if self._r.busy():
            self._r.cancel()
        self._drop_temps()

    # ------------------------------------------------------------------
    def _drop_temps(self) -> None:
        for p in (self._photo_out, self._video_out):
            if p is None:
                continue
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass

    def _on_progress(self, pct: int, speed: float, _remaining: str) -> None:
        if speed:
            self._speed = speed
        if self._stage == 1:
            overall = pct * self.PHOTO_SHARE
        else:
            overall = self.PHOTO_SHARE * 100 + pct * (100 - self.PHOTO_SHARE * 100)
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
            self._drop_temps()
            self.finished.emit(False, msg)
            return
        if self._stage == 1:
            self._stage = 2
            self._r.start(self._video_cmd, self._duration)
            return
        # 两段素材都落盘了，最后一步只是拼接，失败原因基本只剩磁盘
        try:
            if self._photo_out is None or self._video_out is None or self._target is None:
                raise RuntimeError("合成参数不完整")
            build_motion_photo(self._photo_out, self._video_out, self._target)
        except Exception as exc:  # noqa: BLE001
            self._drop_temps()
            self.finished.emit(False, f"合成实况图失败：{exc}")
            return
        finally:
            self._drop_temps()
        self.progress.emit(100, self._speed, "完成")
        self.finished.emit(True, "")


def png_has_alpha(path: str | Path) -> bool:
    """判断图片是否带透明通道，仅用于界面提示（JPG 会把透明处变成黑）。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(26)
    except OSError:
        return False
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 26:
        # PNG IHDR 的颜色类型：4/6 带 alpha
        return head[25] in (4, 6)
    return False


__all__ = [
    "FIT_MODES",
    "LONG_CLIP",
    "LiveRunner",
    "LiveSettings",
    "NICE_CLIP",
    "QUALITY_CQ",
    "aspect_text",
    "build_motion_photo",
    "build_photo_cmd",
    "build_video_cmd",
    "canvas_size",
    "estimate_bytes",
    "extract_attached_video",
    "extract_video",
    "inspect_live_photo",
    "make_output_path",
    "parse_size",
    "png_has_alpha",
    "read_motion_photo",
    "repair_motion_photo",
    "same_aspect",
    "size_text",
    "trim_note",
    "trim_range_text",
    "video_frame_size",
    "warnings_for",
    "xmp_segment",
]
