"""视频、图片队列共用的文件操作。目录扫描不访问 Qt 控件。"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QFile

from app.core.image import IMAGE_EXT
from app.core.media import CREATE_NO_WINDOW, probe_media
from app.core.probe import _find_tool


def collect_media(paths: list[Path], extensions: set[str]) -> tuple[list[Path], int]:
    """保留拖入顺序；目录内先文件后子目录，跳过链接、联接点和不可读目录。"""
    found: dict[Path, None] = {}
    visited: set[Path] = set()
    skipped = 0

    def failed(_error: OSError) -> None:
        nonlocal skipped
        skipped += 1

    def add(path: Path) -> None:
        if path.suffix.lower() in extensions and path.is_file() and not path.is_symlink():
            found[path] = None

    for path in paths:
        path = Path(os.path.abspath(path))
        if not path.is_dir():
            add(path)
            continue
        if path.is_symlink() or os.path.isjunction(path):
            continue
        for folder, dirs, files in os.walk(path, onerror=failed):
            base = Path(folder)
            if base in visited:
                dirs.clear()
                continue
            visited.add(base)
            dirs[:] = sorted((d for d in dirs if not os.path.isjunction(base / d)), key=str.casefold)
            for name in sorted(files, key=str.casefold):
                add(base / name)
    return list(found), skipped


Stamp = tuple[int, int, int, int]


def file_stamp(path: Path) -> Stamp | None:
    """只识别非空普通文件。文件被替换或改写后不再允许回收。"""
    try:
        st = path.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_size > 0:
            return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns
    except OSError:
        pass
    return None


class PendingOutput:
    """先写到目的盘的独立临时目录。完成后再提交，不覆盖中途出现的同名文件。"""

    def __init__(self, target: Path):
        self.target = target
        self._dir = tempfile.TemporaryDirectory(prefix=".zzbox-", dir=target.parent,
                                                ignore_cleanup_errors=True)
        self.path = Path(self._dir.name) / ("result" + target.suffix)

    def publish(self, verified: Stamp | None = None) -> None:
        stamp = file_stamp(self.path)
        if not stamp:
            raise OSError("导出文件不存在或为空")
        if verified is not None and stamp != verified:
            raise OSError("核验后成品已变更，已保留原文件")
        if os.name == "nt":  # Windows rename 在目标已存在时返回 FileExistsError
            self.path.rename(self.target)
        else:
            os.link(self.path, self.target)

    def close(self) -> None:
        self._dir.cleanup()


@dataclass(frozen=True)
class RecycleRequest:
    source: Path
    original: Stamp | None
    output: Path
    duration: float
    size: tuple[int, int] | None = None
    audio_tracks: int | None = None
    cancelled: threading.Event = field(default_factory=threading.Event, compare=False)

    def verify(self) -> Stamp | None:
        """在后台确认最终成品可读；不把临时帧、空文件或明显截断的视频当成成品。"""
        stamp = file_stamp(self.output)
        if not stamp:
            return None
        info = probe_media(self.output)
        if not info.ok:
            return None
        if self.size and (info.display_width, info.display_height) != self.size:
            return None
        if self.audio_tracks is not None and len(info.audio) != self.audio_tracks:
            return None
        # 允许音频补齐/帧率取整造成的尾差；短片不能直接放宽半秒。
        tolerance = min(0.25, self.duration * 0.1)
        # 容器时长可能由完整音轨决定，不能让它掩盖画面中途截断。
        if self.duration and (info.video_duration or info.duration) + tolerance < self.duration:
            return None
        # ffprobe 能读到容器头不代表每一帧都能解码。仅勾选回收时做完整解码。
        ffmpeg = _find_tool("ffmpeg")
        if not ffmpeg:
            return None
        cmd = [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
               "-i", str(self.output), "-map", "0:V:0", "-map", "0:a?", "-f", "null", "-"]
        try:
            with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=CREATE_NO_WINDOW) as process:
                deadline = time.monotonic() + max(60, self.duration * 3)
                while True:
                    if self.cancelled.is_set() or time.monotonic() >= deadline:
                        process.kill()
                        return None
                    try:
                        return stamp if process.wait(timeout=0.25) == 0 else None
                    except subprocess.TimeoutExpired:
                        continue
        except OSError:
            return None

    def source_is_safe(self) -> bool:
        """静态图导出不会保留动图的其他帧、TIFF 的其他页、实况照片的附加视频。"""
        if not self.original or file_stamp(self.source) != self.original:
            return False
        if self.source.suffix.lower() not in IMAGE_EXT:
            return True
        try:
            from PIL import Image
            from app.core.livephoto import inspect_live_photo

            with Image.open(self.source) as pic:
                if getattr(pic, "n_frames", 1) != 1:
                    return False
                if pic.format == "JPEG" and inspect_live_photo(self.source)["attached"]:
                    return False
            return True
        except Exception:  # 解码库无法判断原图结构时保留它
            return False

    def recycle(self, verified: Stamp | None) -> bool:
        """主线程最后复核身份，只调用系统回收站，不提供永久删除的降级路径。"""
        if self.cancelled.is_set() or not verified or not self.original or verified[:2] == self.original[:2]:
            return False
        try:
            if not QFile.supportsMoveToTrash() or self.source.samefile(self.output):
                return False
            if file_stamp(self.output) != verified or file_stamp(self.source) != self.original:
                return False
            # 单独占用源文件所在卷的随机目录，确保之后同路径写入的新文件不被回收。
            # 不使用 TemporaryDirectory/rmtree：即使回滚遇到重名，也不能删除原件。
            holder = Path(tempfile.mkdtemp(prefix="ZZBox-", dir=self.source.parent))
        except (OSError, RuntimeError):
            return False

        held = holder / self.source.name
        claimed = False
        try:
            self.source.rename(held)
            claimed = True
            if (file_stamp(held) != self.original or file_stamp(self.output) != verified
                    or self.cancelled.is_set()):
                return False
            # Qt 绑定可能返回 bool，也可能附带回收位置；不能把 (False, "") 当成成功。
            result = QFile.moveToTrash(str(held))
            moved = result[0] if isinstance(result, tuple) else result
            return moved is True and not os.path.lexists(held)
        except (OSError, RuntimeError):
            return False
        finally:
            # 回收失败时原路退回。若原路径被占用，两个文件都保留并报告恢复位置。
            if claimed and os.path.lexists(held):
                try:
                    if os.name == "nt":
                        held.rename(self.source)  # Windows 不覆盖已存在的目标
                    elif not QFile.rename(str(held), str(self.source)):
                        raise OSError("cannot restore original")
                except OSError as exc:
                    raise OSError(f"原文件未回收，请从这里取回：{held}") from exc
            try:
                holder.rmdir()  # 只移除空目录
            except OSError:
                pass
