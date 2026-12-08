"""实况图（Motion Photo）的回归测试。

实况图这个格式，错了不会报错 —— 相册里就是一张普通照片，或者干脆打不开。
所以这里把每条会「安静地坏掉」的地方都钉住：

  1. 比例判定：1920×1080 与 1280×720 必须算相等，横竖之别必须算不等
  2. 四种适配都输出视频画幅的尺寸，pad 真的补出黑边
  3. 帧号 ↔ 秒的换算是可逆的，入点出点贴在一起时至少留一帧
  4. XMP 里的两段长度必须和真实文件大小对得上（这条错了相册就读不出视频）
  5. 插入 XMP 不能碰坏 JPEG 本体（熵编码数据一个字节都不能少）
  6. 静音开关直接决定命令里有没有音轨

跑法：python tools/test_livephoto.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.livephoto import (  # noqa: E402
    LiveSettings,
    aspect_text,
    build_motion_photo,
    build_photo_cmd,
    build_video_cmd,
    canvas_size,
    extract_attached_video,
    inspect_live_photo,
    parse_size,
    read_motion_photo,
    repair_motion_photo,
    same_aspect,
    split_attached,
    trim_note,
    video_frame_size,
)
from app.core.livephoto import _XMP_NS, _segments  # noqa: E402
from app.core.media import AudioTrack, MediaInfo  # noqa: E402
from app.core.probe import _find_tool  # noqa: E402

PASS, FAIL = "PASS", "FAIL"
_fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{PASS if ok else FAIL}] {name}{(' — ' + detail) if detail else ''}")
    if not ok:
        _fails.append(name)


def _media(**kw) -> MediaInfo:
    base = dict(
        path="X:/fake.mp4",
        width=1920,
        height=1080,
        duration=6.0,
        fps=25.0,
        vcodec="h264",
        pix_fmt="yuv420p",
    )
    base.update(kw)
    return MediaInfo(**base)


def test_aspect() -> None:
    print("\n== 长宽比判定 ==")
    check("1920×1080 与 1280×720 相等", same_aspect(1920, 1080, 1280, 720))
    check("横竖之别判为不等", not same_aspect(1080, 1920, 1920, 1080))
    check("16:9 与 4:3 判为不等", not same_aspect(1440, 1080, 1920, 1080))
    check("缺尺寸时判为不等", not same_aspect(0, 0, 1920, 1080))
    check("比例说人话", aspect_text(1920, 1080) == "16:9", aspect_text(1920, 1080))
    check("竖图比例", aspect_text(1080, 1920) == "9:16", aspect_text(1080, 1920))

    # 竖拍素材：存储是横的，加了旋转标记，画幅要按转正后算
    rot = _media(width=1920, height=1080, rotation=90)
    check("旋转 90° 后画幅取反", video_frame_size(rot) == (1080, 1920),
          str(video_frame_size(rot)))


def test_trim() -> None:
    print("\n== 帧号与秒 ==")
    m = _media(duration=6.0, fps=25.0)
    s = LiveSettings(start_frame=0, end_frame=0)
    check("默认整段", s.trim_seconds(m) == (0.0, 6.0), str(s.trim_seconds(m)))
    check("整段摘要", trim_note(m, s) == "整段 · 共 150 帧", trim_note(m, s))

    s = LiveSettings(start_frame=25, end_frame=75)
    start, dur = s.trim_seconds(m)
    check("第 25–75 帧 = 1.0s 起 2.0s", abs(start - 1.0) < 1e-6 and abs(dur - 2.0) < 1e-6,
          f"{start:.3f}/{dur:.3f}")
    check("区间摘要", trim_note(m, s) == "第 25–75 帧 · 2.04 秒", trim_note(m, s))

    # 入点出点被拖到同一帧：至少留一帧，否则 ffmpeg 出的是 0 字节文件
    s = LiveSettings(start_frame=40, end_frame=40)
    _, dur = s.trim_seconds(m)
    check("同帧时至少留一帧", abs(dur - 0.04) < 1e-6, f"{dur:.3f}")

    # 出点超出片长：收敛到片尾，不要给出超出文件的 -t
    s = LiveSettings(start_frame=140, end_frame=99999)
    start, dur = s.trim_seconds(m)
    check("出点越界收敛到片尾", abs(start + dur - 6.0) < 1e-6, f"{start:.2f}+{dur:.2f}")

    s = LiveSettings(start_frame=0, end_frame=40)
    check("短片段摘要", "第 0–40 帧" in trim_note(m, s), trim_note(m, s))


def test_commands() -> None:
    print("\n== 命令构造 ==")
    m = _media()
    ff = "ffmpeg.exe"

    for fit in ("keep", "crop", "pad", "stretch"):
        cmd, _ = build_photo_cmd("X:/a.jpg", 1920, 1080, fit, ff)
        vf = cmd[cmd.index("-vf") + 1]
        check(f"{fit} 输出 1920×1080", "1920:1080" in vf, vf)
        if fit == "pad":
            check("pad 补黑边", "pad=" in vf and "color=black" in vf, vf)
        if fit == "crop":
            check("crop 撑满再裁", "force_original_aspect_ratio=increase" in vf and "crop=" in vf)
        if fit == "stretch":
            check("stretch 不加裁切/补边", "pad=" not in vf and "crop=" not in vf, vf)

    s = LiveSettings(start_frame=25, end_frame=75)
    cmd, _out, _w = build_video_cmd(m, s, ff, Path("X:/o.mp4"), nvenc=True)
    joined = " ".join(cmd)
    check("H.264 NVENC", "h264_nvenc" in joined)
    check("-ss 放在 -i 之前（快速精确 seek）",
          cmd.index("-ss") < cmd.index("-i"), str(cmd[:8]))
    check("-t 等于区间时长", cmd[cmd.index("-t") + 1] == "2.000", cmd[cmd.index("-t") + 1])
    check("不缩放、不改帧率", "-vf" not in cmd and "-r" not in cmd, joined[:80])
    check("强制 8bit 4:2:0", "yuv420p" in joined)
    check("清掉源的旋转标记", "rotate=0" in joined)
    check("moov 前置", "+faststart" in joined)

    muted = LiveSettings(mute=True)
    cmd_m, _, _ = build_video_cmd(m, muted, ff, Path("X:/o.mp4"), nvenc=True)
    check("静音 → 不带音轨", "-an" in cmd_m)
    with_audio = _media(
        audio=[AudioTrack(index=1, codec="aac", channels=2, bit_rate=128000, layout="stereo")]
    )
    cmd_a, _, _ = build_video_cmd(
        with_audio, LiveSettings(mute=False), ff, Path("X:/o.mp4"), nvenc=True
    )
    check("不静音且有音轨 → AAC", "-c:a" in cmd_a and "aac" in cmd_a)
    cmd_none, _, _ = build_video_cmd(
        with_audio, LiveSettings(mute=True), ff, Path("X:/o.mp4"), nvenc=True
    )
    check("有音轨但选了静音 → 仍然 -an", "-an" in cmd_none)

    # 全范围（JPEG 系）源要转电视范围，否则手机按 tv 解释会发灰
    full = _media(color_range="pc")
    cmd_f, _, _ = build_video_cmd(full, LiveSettings(), ff, Path("X:/o.mp4"), nvenc=True)
    check("全范围源转 tv", "in_range=full" in " ".join(cmd_f) and "out_range=tv" in " ".join(cmd_f))

    # 没 NVENC 也要出得来片
    cmd_x, _, _ = build_video_cmd(m, LiveSettings(), ff, Path("X:/o.mp4"), nvenc=False)
    check("无 NVENC 退回 x264", "libx264" in " ".join(cmd_x))


def test_output_size() -> None:
    print("\n== 输出分辨率 ==")
    m = _media()  # 1280×720
    ff = "ffmpeg.exe"

    check("没填 → 用视频画幅", canvas_size(m, LiveSettings()) == video_frame_size(m),
          str(canvas_size(m, LiveSettings())))
    check("填了 → 用它", canvas_size(m, LiveSettings(out_w=1080, out_h=1350)) == (1080, 1350),
          str(canvas_size(m, LiveSettings(out_w=1080, out_h=1350))))
    # 4:2:0 要求偶数：奇数值收敛到偶数，不然编码直接失败
    check("奇数宽高向上取偶", canvas_size(m, LiveSettings(out_w=1079, out_h=1349)) == (1080, 1350),
          str(canvas_size(m, LiveSettings(out_w=1079, out_h=1349))))

    for text, want in (
        ("1920×1080", (1920, 1080)),
        ("1920x1080", (1920, 1080)),
        ("1920 1080", (1920, 1080)),
        (" 1440,1080 ", (1440, 1080)),
        ("1080X1920", (1080, 1920)),
    ):
        check(f"解析「{text}」", parse_size(text) == want, str(parse_size(text)))
    for bad in ("", "abc", "1920", "1920×", "0×1080", "99999×1080"):
        check(f"拒绝「{bad}」", parse_size(bad) is None, str(parse_size(bad)))

    # 成片画幅和视频不一样时，视频也得跟着缩放，否则两段尺寸对不上
    sq = LiveSettings(fit="crop", out_w=1080, out_h=1080)
    cmd, _, _ = build_video_cmd(m, sq, ff, Path("X:/o.mp4"), nvenc=True)
    vf = cmd[cmd.index("-vf") + 1]
    check("改画幅 → 视频跟着缩", "scale=1080:1080" in vf and "crop=1080:1080" in vf, vf)
    check("改画幅时不重复加范围滤镜", vf.count("scale=") == 1, vf)

    same = LiveSettings(fit="keep", out_w=1920, out_h=1080)
    cmd_s, _, _ = build_video_cmd(m, same, ff, Path("X:/o.mp4"), nvenc=True)
    check("画幅一样 → 视频不动", "-vf" not in cmd_s, " ".join(cmd_s[:14]))


def test_motion_photo(tmp: Path) -> None:
    print("\n== 合成与结构 ==")
    from PIL import Image

    ffmpeg = _find_tool("ffmpeg")
    if not ffmpeg:
        print("  [SKIP] 没有 ffmpeg，跳过真实合成")
        return

    jpg = tmp / "photo.jpg"
    Image.new("RGB", (160, 90), (120, 160, 200)).save(jpg, quality=90)
    mp4 = tmp / "clip.mp4"
    r = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(mp4),
        ],
        capture_output=True,
    )  # fmt: skip
    if r.returncode != 0 or not mp4.exists():
        print("  [SKIP] 生成测试视频失败")
        return

    out, meta = build_motion_photo(jpg, mp4, tmp / "live.jpg")
    info = read_motion_photo(out)
    check("合成文件写出来了", out.exists() and out.stat().st_size > 0)
    check("XMP 的 MotionPhoto 标记", info.get("motion_photo") is True, str(info))
    check("XMP 的 MicroVideo 兼容标记", info.get("micro_video") is True)
    check("两段长度之和等于文件大小",
          info.get("primary_len", 0) + info.get("video_len", 0) == out.stat().st_size,
          f"{info.get('primary_len')}+{info.get('video_len')} vs {out.stat().st_size}")
    check("偏移量等于视频长度", info.get("offset") == info.get("video_len"))
    check("结构自检通过", info.get("ok") is True, str(info))

    # 主图必须仍是完整可打开的 JPEG —— 插 XMP 时把扫描数据截断是这里最容易犯的错
    primary = tmp / "primary.jpg"
    primary.write_bytes(out.read_bytes()[: info["primary_len"]])
    try:
        im = Image.open(primary)
        im.load()
        check("主图完整可解码", im.size == (160, 90), str(im.size))
    except Exception as exc:  # noqa: BLE001
        check("主图完整可解码", False, f"{type(exc).__name__}: {exc}")

    # 内嵌视频按声明长度切出来，应当是一个能解析的 MP4
    inner = tmp / "inner.mp4"
    inner.write_bytes(out.read_bytes()[info["primary_len"]:])
    check("内嵌视频长度一致", inner.stat().st_size == info["video_len"])
    probe = subprocess.run(
        [ffmpeg.replace("ffmpeg", "ffprobe"), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(inner)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )  # fmt: skip
    check("内嵌视频可被 ffprobe 解析", "h264" in (probe.stdout or ""), (probe.stdout or "").strip())

    # ---- 微信转一手之后的图：视频还在，声明没了 ----
    print("\n== 被剥标记与修复 ==")
    check("正常实况图被认成 complete", inspect_live_photo(out)["state"] == "complete",
          str(inspect_live_photo(out)))
    check("普通图片是 plain", inspect_live_photo(jpg)["state"] == "plain")

    data = out.read_bytes()
    stripped = tmp / "stripped.jpg"
    stripped.write_bytes(_strip_xmp(data[: info["primary_len"]]) + data[info["primary_len"]:])

    st = inspect_live_photo(stripped)
    check("剥掉 XMP 后认成 stripped", st["state"] == "stripped", str(st))
    check("并且标记为可修复", st["repairable"] is True)
    check("体积几乎没变（只少一段 XMP）",
          0 < out.stat().st_size - stripped.stat().st_size < 2048,
          f"{out.stat().st_size - stripped.stat().st_size} 字节")

    fixed, finfo = repair_motion_photo(stripped, tmp / "fixed.jpg")
    check("修复后结构合法", finfo.get("ok") is True, str(finfo))
    check("修复后大小与原始完全一致", fixed.stat().st_size == out.stat().st_size,
          f"{fixed.stat().st_size} vs {out.stat().st_size}")
    a = split_attached(stripped.read_bytes())
    b = split_attached(fixed.read_bytes())
    check("视频字节原样搬移", a is not None and b is not None and a[1] == b[1])
    check("主图去掉新 XMP 后与原图字节一致",
          b is not None and _strip_xmp(b[0]) == a[0])
    check("修复后不再提示可修复", inspect_live_photo(fixed)["repairable"] is False)

    # ---- 内嵌视频要能直接取出来塞进视频轨 ----
    print("\n== 内嵌视频导出 ==")
    got = extract_attached_video(out, tmp / "extract")
    check("完整实况图能取出视频", got is not None and got[0].exists(), str(got))
    if got:
        clip, meta = got
        check("取出的字节与原始 mp4 一致", clip.read_bytes() == mp4.read_bytes(),
              f"{clip.stat().st_size} vs {mp4.stat().st_size}")
        check("摘要里的长度对得上", meta["video_len"] == mp4.stat().st_size)
        pr = subprocess.run(
            [ffmpeg.replace("ffmpeg", "ffprobe"), "-v", "error", "-show_entries",
             "stream=codec_name,width,height", "-of", "csv=p=0", str(clip)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )  # fmt: skip
        check("取出的视频能被 ffprobe 解析", "h264" in (pr.stdout or ""),
              (pr.stdout or "").strip())

    # 标记被抹掉的图也得能取 —— 判据只看 EOI 后面有没有 mp4，不看 XMP
    got2 = extract_attached_video(stripped, tmp / "extract")
    check("标记被抹掉的图照样能取出视频",
          got2 is not None and got2[0].read_bytes() == mp4.read_bytes())
    check("普通图片取不出视频", extract_attached_video(jpg, tmp / "extract") is None)


def _strip_xmp(jpeg: bytes) -> bytes:
    """模拟微信：只把 APP1 里的 XMP 段拿掉，其余字节原样。"""
    out = bytearray(jpeg[:2])
    for pos, marker, raw in _segments(jpeg):
        if marker == 0xDA:
            out += raw
            out += jpeg[pos + len(raw) :]
            return bytes(out)
        if marker == 0xE1 and raw[4 : 4 + len(_XMP_NS)] == _XMP_NS:
            continue
        out += raw
    raise ValueError("找不到 SOS")


def main() -> int:
    test_aspect()
    test_trim()
    test_commands()
    test_output_size()
    with tempfile.TemporaryDirectory() as td:
        test_motion_photo(Path(td))

    print()
    if _fails:
        print("RESULT = FAIL ->", ", ".join(_fails))
        return 1
    print("RESULT = PASS（全部检查项通过）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
