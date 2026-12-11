"""开发用：生成 README 要用的界面截图，落到 docs/images/ui-*.png。

用法（项目根目录）：python tools/shot_ui.py

截图里的视频队列、PDF 页、实况照片都是脚本现造的样例，落在 logs/_shots/，
跑完可以直接删。依赖 bin/ffmpeg（探环境、出视频封面）和 Pillow（造样图）。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.style import build_qss, pick_font  # noqa: E402

SAMPLES = ROOT / "logs" / "_shots"
OUT = ROOT / "docs" / "images"


# ---------------------------------------------------------------- 造素材
def _photo(w: int, h: int, a: tuple, b: tuple, seed: int) -> Image.Image:
    """一张看得出层次的渐变图，比纯色块更像「照片」。"""
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(a[0] + (b[0] - a[0]) * t)
        g = int(a[1] + (b[1] - a[1]) * t)
        bl = int(a[2] + (b[2] - a[2]) * t)
        for x in range(w):
            k = 0.92 + 0.08 * ((x * (seed + 3)) % 97) / 97.0
            px[x, y] = (min(255, int(r * k)), min(255, int(g * k)), min(255, int(bl * k)))

    d = ImageDraw.Draw(img, "RGBA")
    for i in range(5):
        cx = int(w * (0.18 + 0.17 * i))
        cy = int(h * (0.62 - 0.09 * i)) + seed * 7
        rad = int(w * (0.22 - 0.025 * i))
        d.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(255, 255, 255, 18 + i * 6))
    sun = int(h * 0.24)
    d.ellipse((int(w * 0.66), int(h * 0.12), int(w * 0.66) + sun, int(h * 0.12) + sun),
              fill=(255, 236, 190, 210))  # fmt: skip
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    # 掺一点颗粒：平滑的渐变图 JPEG 压得太好，队列里「预计导出大小」会比
    # 原图还大，截图看着像软件算错了。真实照片带噪点，才有正常的压缩比。
    grain = Image.merge("RGB", [Image.effect_noise((w, h), 16)] * 3)
    return Image.blend(img, grain, 0.18)


def _make_pdf(pages: list[Image.Image], out: Path) -> None:
    rgb = [p.convert("RGB") for p in pages]
    rgb[0].save(out, "PDF", save_all=True, append_images=rgb[1:], resolution=150)


def _make_video(out: Path, w: int, h: int, sec: float) -> None:
    ff = ROOT / "bin" / "ffmpeg.exe"
    subprocess.run(
        [
            str(ff), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=30:duration={sec}",
            "-f", "lavfi", "-i", f"sine=frequency=520:duration={sec}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(out),
        ],
        stdin=subprocess.DEVNULL,
        check=True,
    )  # fmt: skip


def _build_samples() -> dict[str, object]:
    """文件名写成中文，截图看起来才像真的在用，不像测试数据。"""
    SAMPLES.mkdir(parents=True, exist_ok=True)
    tone = [
        ((46, 92, 148), (18, 30, 58), 1),
        ((150, 78, 60), (52, 26, 34), 2),
        ((62, 128, 108), (22, 44, 46), 3),
        ((112, 88, 156), (36, 26, 54), 4),
        ((150, 130, 70), (48, 42, 26), 5),
    ]
    names = ["海边.jpg", "老屋.jpg", "山道.jpg", "夜路.jpg", "街角.jpg"]
    photos = []
    for i, (a, b, seed) in enumerate(tone):
        p = SAMPLES / names[i]
        _photo(1600, 1067, a, b, seed).save(p, "JPEG", quality=96)
        photos.append(p)

    wide = SAMPLES / "清晨.jpg"
    if not wide.exists():
        _photo(1280, 720, *tone[0][:2], 6).save(wide, "JPEG", quality=96)

    pdf = SAMPLES / "相册.pdf"
    if not pdf.exists():
        _make_pdf([_photo(900, 1273, a, b, s) for a, b, s in tone[:3]], pdf)

    clips = []
    for name, (w, h, sec) in zip(
        ("城市漫步.mp4", "海边日落.mp4", "夜市小吃.mp4"),
        ((1920, 1080, 4.2), (1280, 720, 2.6), (1080, 1920, 3.4)),
    ):
        out = SAMPLES / name
        if not out.exists():
            _make_video(out, w, h, sec)
        clips.append(out)

    return {"photos": photos, "wide": wide, "pdf": pdf, "clips": clips}


# ---------------------------------------------------------------- 截图
def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont(pick_font().strip('"'), 9))
    app.setStyleSheet(build_qss())

    assets = _build_samples()

    win = MainWindow()
    win.resize(1120, 760)
    win.show()

    def settle(seconds: float) -> None:
        # 环境探测和 ffprobe 都在别的线程里，纯 processEvents 等不到回调
        t0 = time.time()
        while time.time() - t0 < seconds:
            app.processEvents()
            time.sleep(0.03)

    settle(3.0)

    clip = assets["clips"][1]
    win._add_paths(list(assets["clips"]))
    win._img_add_paths(assets["photos"])
    win._pdf_add_paths([assets["pdf"], *assets["photos"][:2]])
    # 质量拉到 70，预计体积才看得出「压下去了」；默认 82 是偏保守的画质档
    win.img_quality_slider.setValue(70)
    settle(3.5)

    # 实况照片页：一张图 + 一段视频，缩略图和参数都出来
    live = win.live_page
    live.set_photo(assets["wide"])
    live.set_video(clip)
    settle(1.5)

    OUT.mkdir(parents=True, exist_ok=True)
    # (工作台, 子页签, 文件名)
    shots = (
        (0, 0, "ui-video-compress.png"),
        (0, 1, "ui-video-ai.png"),
        (0, 2, "ui-video-gif.png"),
        (1, 0, "ui-image-compress.png"),
        (1, 1, "ui-image-ai.png"),
        (2, 0, "ui-pdf.png"),
        (3, 0, "ui-live.png"),
    )
    for mode, idx, name in shots:
        win._set_mode(mode)
        if mode == 0:
            win.tabs.setCurrentIndex(idx)
        elif mode == 1:
            win.img_tabs.setCurrentIndex(idx)
        settle(0.9)
        p = OUT / name
        win.grab().save(str(p))
        print(f"已保存 {p.relative_to(ROOT)}")

    win.hide()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
