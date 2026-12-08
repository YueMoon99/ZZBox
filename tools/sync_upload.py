"""开发用：把「要传 GitHub 的东西」同步到 ../zz box upload。

三个目录的分工（用户定的）：
    zz box {版本}  打包好的软件，给人下载跑的
    zz box code    工作区，改代码、跑测试、打包都在这儿
    zz box upload  只放要上传 GitHub 的内容 —— 本脚本负责同步

upload 里的结构：
    根目录          仓库源码树，直接覆盖到 clone 里就能 commit；
                    只放仓库里该有的东西（bin/ 是 GPL 二进制、走 Release，
                    日志/缓存/截图一律不进来）
    _release-zips/  两个 zip，传 GitHub Release 页面的附件，**不要**提交进仓库

用法（项目根目录）：python tools/sync_upload.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPLOAD = ROOT.parent / "zz box upload"
RELEASE = UPLOAD / "_release-zips"

# 仓库根上要带过去的文件/目录（bin/ 不在里面：.gitignore 里就是排除掉的）
ITEMS = [
    ".gitignore",
    "LICENSE",
    "README.md",
    "README.txt",
    "THIRD-PARTY-NOTICES.md",
    "requirements.txt",
    "main.py",
    "build.py",
    "启动.bat",
    "启动源码版.bat",
    "app",
    "assets",
    "docs",
    "licenses",
    "tools",
]
SKIP_DIRS = {"__pycache__", "_probe_tmp", "_shots", ".pytest_cache"}
SKIP_SUFFIX = {".pyc", ".pyo"}
SKIP_GLOB = ("_dbg_*", "*.log")


def _keep(p: Path, root: Path) -> bool:
    """这个文件该不该进 upload。"""
    rel = p.relative_to(root)
    if any(part in SKIP_DIRS for part in rel.parts[:-1]):
        return False
    if p.suffix.lower() in SKIP_SUFFIX:
        return False
    if any(p.match(g) for g in SKIP_GLOB):
        return False
    return True


def _files(root: Path) -> set[Path]:
    """root 下要同步的文件集合（相对路径）。"""
    out: set[Path] = set()
    for item in ITEMS:
        src = root / item
        if src.is_file():
            if _keep(src, root):
                out.add(Path(item))
        elif src.is_dir():
            out |= {p.relative_to(root) for p in src.rglob("*") if p.is_file() and _keep(p, root)}
    return out


def main() -> int:
    if not ROOT.is_dir():
        print(f"找不到源码目录 {ROOT}")
        return 1
    UPLOAD.mkdir(parents=True, exist_ok=True)
    RELEASE.mkdir(parents=True, exist_ok=True)

    # 版本号以 make_zips.py 为准：附件只带当前版本那一对，别把历史包也塞进来
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from make_zips import VERSION  # noqa: PLC0415 —— 同目录的小工具，晚点导入无妨

    want = _files(ROOT)
    have = {
        p.relative_to(UPLOAD)
        for p in UPLOAD.rglob("*")
        if p.is_file() and p.relative_to(UPLOAD).parts[0] != "_release-zips"
    }

    # 先删掉源里已经没有的（仓库删文件、改了名，upload 里不该留着）
    stale = sorted(have - want)
    for rel in stale:
        try:
            (UPLOAD / rel).unlink()
        except OSError as exc:
            print(f"  删不掉 {rel}：{exc}")
    # 顺手清掉空目录
    for d in sorted((p for p in UPLOAD.rglob("*") if p.is_dir()), reverse=True):
        if d == RELEASE or RELEASE in d.parents:
            continue
        try:
            if not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass

    # 再按源覆盖一遍：比逐文件比对 mtime 省事，也不会漏掉改过的文件
    copied = 0
    for rel in sorted(want):
        dst = UPLOAD / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dst)
        copied += 1

    # Release 附件：有 zip 就带过去，没有就跳过（不是每次都需要重打包）
    zips = sorted(ROOT.glob(f"ZZBox-v{VERSION}-win64-*.zip"))
    keep = {z.name for z in zips}
    for old in RELEASE.glob("ZZBox-v*-win64-*.zip"):
        if old.name not in keep:
            try:
                old.unlink()
            except OSError:
                pass
    for z in zips:
        shutil.copy2(z, RELEASE / z.name)

    print(f"同步完成：{copied} 个源码文件 → {UPLOAD}")
    if stale:
        print(f"  清掉 {len(stale)} 个已不在仓库里的文件")
    if zips:
        print(f"  Release 附件 {len(zips)} 个 → {RELEASE}")
    else:
        print("  没有 zip 可带（要发布就先跑 tools/make_zips.py）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
