"""python tools/make_zips.py：从 build.py 的输出制作一个 Windows x64 便携包。"""
from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.9.2"
SRC_DIR = f"ZZBox v{VERSION}"
SRC = ROOT.parent / f"zz box {VERSION}"
REQUIRED = (
    "ZZBox.exe", "_internal/PySide6/plugins/platforms/qwindows.dll", "README.txt",
    "LICENSE", "THIRD-PARTY-NOTICES.md", "bin/ffmpeg.exe", "bin/ffprobe.exe",
    "bin/ai/esrgan/realesrgan-ncnn-vulkan.exe", "bin/ai/rife/rife-ncnn-vulkan.exe",
    "bin/ai/esrgan/vcomp140.dll", "bin/ai/rife/vcomp140.dll",
    *(f"bin/ai/esrgan/models/{model}.{ext}"
      for model in ("realesr-animevideov3-x2", "realesr-animevideov3-x3",
                    "realesr-animevideov3-x4", "realesrgan-x4plus")
      for ext in ("bin", "param")),
    "bin/ai/rife/rife-v4.6/flownet.bin", "bin/ai/rife/rife-v4.6/flownet.param",
)


def main() -> int:
    missing = [name for name in REQUIRED if not (SRC / name).is_file() or not (SRC / name).stat().st_size]
    if missing:
        print("发行文件缺失或为空：", ", ".join(missing))
        return 1
    out = ROOT / f"ZZBox-v{VERSION}-win64.zip"
    # 从干净的打包目录读取，排除自检产物、用户偏好和日志。
    files = sorted(p for p in SRC.rglob("*") if p.is_file()
                   and "logs" not in p.relative_to(SRC).parts
                   and p.name != "ui.json" and p.suffix.lower() != ".log")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        archive = Path(tmp) / out.name
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for p in files:
                zf.write(p, f"{SRC_DIR}/{p.relative_to(SRC).as_posix()}")
        with zipfile.ZipFile(archive) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"压缩包校验失败：{bad}")
        archive.replace(out)
    print(f"{out}  {out.stat().st_size / 1048576:.1f} MiB  {len(files)} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
