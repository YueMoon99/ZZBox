"""AE 式「导出保存」对话框。

上方选路径、下方输文件名、再选保存类型 —— 和 After Effects / 媒体编码器
的导出排版一致。底部「保存至子文件夹」勾上后，文件落进所选目录下新建的
`ZZbox output.年.月.日.时.分` 文件夹；不勾就直接输出到所选目录。

三个工作台共用一个对话框，只是「保存类型」下拉的内容不同：
  · 视频 → 按当前编码器裁（H.264 / HEVC：MP4 / MOV / MKV；AV1：MP4 / MKV）
  · 图片 → 没有这一项。格式在面板上已经选过了，导出只决定落点
  · PDF  → 合并为 1 个 / 按来源分别导出 / 每页一张 PNG / 每页一张 JPG
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
)

from app import i18n
from app.core.encoder import containers_for
from app.ui import style

# 各工作台的保存类型下拉：(key, 显示文字)
EXPORT_FORMATS: dict[str, list[tuple[str, str]]] = {
    "video": [
        ("mp4", "MP4 视频 (*.mp4)"),
        ("mkv", "MKV 视频 (*.mkv)"),
        ("mov", "MOV 视频 (*.mov)"),
    ],
    "image": [],   # 图片不在这里选格式：面板上选过了，导出只决定落点
    # GIF 同理：面板上没有格式选项，输出只可能是 .gif，列出来纯属占地方
    "gif": [("gif", "GIF 动图 (*.gif)")],
    "pdf": [
        ("pdf_one", "PDF（合并为 1 个）"),
        ("pdf_many", "PDF（按来源分别导出）"),
        ("png", "PNG 图片（每页一张）"),
        ("jpg", "JPG 图片（每页一张）"),
    ],
}

# 保存类型 key → 落盘扩展名（pdf_one/pdf_many 都是 .pdf）
FMT_EXT = {
    "mp4": ".mp4",
    "mkv": ".mkv",
    "mov": ".mov",
    "png": ".png",
    "jpg": ".jpg",
    "webp": ".webp",
    "gif": ".gif",
    "pdf": ".pdf",
    "pdf_one": ".pdf",
    "pdf_many": ".pdf",
}

_ILLEGAL = re.compile(r'[\\/:*?"<>|]')


def video_formats(encoder: str) -> list[tuple[str, str]]:
    """视频导出能选的容器：只留当前编码器封得出来的那几个。

    面板上选 H.264，导出就只给 MP4 / MOV / MKV；换成 AV1，MOV 直接消失 ——
    ffmpeg 会拿 "av1 only supported in MP4, IPMP, and AVIF" 怼回来，还是
    在压了几分钟之后。顺序按 encoder.containers_for 给的来。
    """
    allow = containers_for(encoder)
    by_key = {key: label for key, label in EXPORT_FORMATS["video"]}
    out = [(key, by_key[key]) for key in allow if key in by_key]
    return out or list(EXPORT_FORMATS["video"])


def safe_name(text: str, fallback: str = "导出") -> str:
    """文件名去掉路径非法字符，别让一个斜杠把保存路径搞坏。"""
    text = _ILLEGAL.sub("_", (text or "").strip()).strip(". ")
    return text or fallback


@dataclass
class ExportChoice:
    """用户在对话框里确认的结果。"""

    out_dir: Path | None   # 指定目录（含可选子文件夹）；None 表示逐项使用原文件夹
    filename: str          # 文件名（不含扩展名）；多文件导出时调用方忽略
    fmt: str               # 保存类型 key，见 EXPORT_FORMATS
    subdir: bool           # 是否勾了「保存至子文件夹」
    trash_original: bool = False  # 只对本次成功的媒体导出生效，不记忆

    def folder_for(self, source: Path) -> Path:
        return self.out_dir if self.out_dir is not None else source.parent


class _ExportCheckBox(QCheckBox):
    """深色窗口中保留原生键盘、焦点和点击行为，单独绘制高对比度勾号。"""

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.isChecked():
            return
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        rect = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, opt, self)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.translate(rect.topLeft())
            painter.scale(rect.width() / 16, rect.height() / 16)
            painter.setPen(QPen(Qt.white, 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            mark = QPainterPath()
            mark.moveTo(3.5, 8)
            mark.lineTo(6.7, 11.3)
            mark.lineTo(12.6, 4.9)
            painter.drawPath(mark)


class ExportDialog(QDialog):
    """一次导出的落点决策。构造后 exec()，取 chosen()。"""

    # 记住上一次的目录 / 类型 / 子文件夹开关，和 AE 一样省得每次重选
    _last_dir = ""
    _last_fmt: dict[str, str] = {}
    _last_subdir = False

    def __init__(
        self,
        parent=None,
        *,
        title: str = "导出",
        mode: str = "video",
        default_name: str = "",
        initial_dir: str = "",
        formats: list[tuple[str, str]] | None = None,
        show_format: bool = True,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(460)
        self.setStyleSheet(f"""
            QLineEdit:disabled, QPushButton:disabled {{
                background: #303036; color: #a7a7b0; border-color: #404047;
            }}
            QCheckBox {{ spacing: 7px; }}
            QCheckBox:disabled {{ color: {style.DIM}; }}
            QCheckBox::indicator {{
                width: 14px; height: 14px; border: 1px solid #85858e;
                border-radius: 4px; background: {style.SURFACE};
            }}
            QCheckBox::indicator:checked {{ background: #176bc1; border-color: #4c9bea; }}
            QCheckBox::indicator:enabled:hover, QCheckBox::indicator:focus {{
                border-color: {style.BLUE_LIGHT};
            }}
            QCheckBox::indicator:disabled {{ background: #303036; border-color: #53535c; }}
            QLabel#hint {{ color: {style.MUTED}; }}
        """)
        self._mode = mode
        self._file_count = 1
        self._default_name = safe_name(default_name)
        self._single_name = self._default_name
        self._choice: ExportChoice | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(8)

        # ---- 上：保存位置 ----
        lay.addWidget(self._label("保存位置"))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.dir_edit = QLineEdit()
        self.dir_edit.setPlaceholderText("选择一个文件夹作为输出位置")
        self.dir_edit.setText(initial_dir or self._last_dir)
        row.addWidget(self.dir_edit, 1)
        self.browse = QPushButton("浏览…")
        self.browse.setFixedWidth(72)
        self.browse.setCursor(Qt.PointingHandCursor)
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.browse)
        lay.addLayout(row)
        self.source_check = _ExportCheckBox("导出到原文件夹")
        self.source_check.hide()
        lay.addWidget(self.source_check)

        # ---- 中：文件名 ----
        lay.addWidget(self._label("文件名"))
        self.name_edit = QLineEdit()
        self.name_edit.setText(self._default_name)
        self.name_edit.setPlaceholderText(self._default_name or "输入文件名")
        lay.addWidget(self.name_edit)

        # ---- 保存类型 ----
        self.fmt_box = QComboBox()
        # 容器列表按编码器裁剪：AV1 在 MOV 里根本封装不了（ffmpeg 直接报
        # "av1 only supported in MP4 and AVIF"），列出来就是给用户挖坑。
        # 图片工作台没有这一栏 —— 格式在面板上选，导出只管保存到哪。
        items = formats if formats is not None else EXPORT_FORMATS.get(mode, [])
        self._show_format = show_format and bool(items)
        # 不管上不上屏都先把条目填进控件：不上屏时 currentData() 仍要能取到，
        # 否则导出结果的 fmt 是空串，文件名就丢了扩展名。
        for key, label in items:
            self.fmt_box.addItem(label, key)
        if self._show_format:
            lay.addWidget(self._label("保存类型"))
            saved = self._last_fmt.get(mode)
            if saved:
                idx = self.fmt_box.findData(saved)
                if idx >= 0:
                    self.fmt_box.setCurrentIndex(idx)
            lay.addWidget(self.fmt_box)
        else:
            self.fmt_box.setVisible(False)

        # ---- 子文件夹开关 ----
        self.subdir_check = _ExportCheckBox("保存至子文件夹（ZZbox output.年.月.日.时.分）")
        self.subdir_check.setChecked(self._last_subdir)
        # 已经站在输出子文件夹里了就别再套一层
        cur = (initial_dir or self._last_dir).rstrip("\\/")
        if cur and Path(cur).name.startswith("ZZbox output."):
            self.subdir_check.setChecked(False)
            self.subdir_check.setEnabled(False)
            self.subdir_check.setToolTip("当前目录已经是输出子文件夹，不再嵌套")
        lay.addWidget(self.subdir_check)

        self.trash_check = _ExportCheckBox("导出成功后将原文件移入回收站（仅本次）")
        self.trash_check.setToolTip("逐项检查导出结果。失败、取消或无法回收时保留原文件。")
        self.trash_check.setVisible(mode in ("video", "gif", "image"))
        lay.addWidget(self.trash_check)

        # ---- 实时预览最终落点 ----
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

        # ---- 按钮 ----
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.setObjectName("primary")
        ok.setCursor(Qt.PointingHandCursor)
        ok.setDefault(True)
        ok.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)

        self.dir_edit.textChanged.connect(self._refresh_hint)
        self.name_edit.textChanged.connect(self._refresh_hint)
        self.fmt_box.currentIndexChanged.connect(self._sync_batch)
        self.subdir_check.toggled.connect(self._refresh_hint)
        self.source_check.toggled.connect(self._toggle_source_folder)
        self._refresh_hint()

    def _toggle_source_folder(self, checked: bool) -> None:
        self.dir_edit.setDisabled(checked)
        self.browse.setDisabled(checked)
        if checked:
            # 原目录和统一子目录互斥。取消后恢复此前的选择，包括禁止嵌套的状态。
            self._subdir_before_source = self.subdir_check.isEnabled(), self.subdir_check.isChecked()
            self.subdir_check.setChecked(False)
            self.subdir_check.setEnabled(False)
        else:
            enabled, selected = self._subdir_before_source
            self.subdir_check.setEnabled(enabled)
            self.subdir_check.setChecked(selected)
        self._refresh_hint()

    # ------------------------------------------------------------------
    @staticmethod
    def _label(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setStyleSheet(f"font-size: 11px; color: {style.MUTED};")
        return lab

    def _browse(self) -> None:
        start = self.dir_edit.text().strip() or str(Path.home())
        d = QFileDialog.getExistingDirectory(self, "选择输出目录", start)
        if d:
            self.dir_edit.setText(d)

    def _target_dir(self) -> Path:
        """最终目录：勾了子文件夹就在所选目录下开一个带时间戳的文件夹。"""
        base = Path(self.dir_edit.text().strip() or ".")
        if self.subdir_check.isEnabled() and self.subdir_check.isChecked():
            stamp = time.strftime("%Y.%m.%d.%H.%M")
            return base / f"ZZbox output.{stamp}"
        return base

    def _refresh_hint(self) -> None:
        n = self._file_count
        if self.source_check.isChecked():
            self.hint.setText(i18n.tr("分别保存到各自的原文件夹（共 {} 项，同名自动编号）").format(n))
            return
        # GIF / 实况图没有下拉框，扩展名固定，从 mode 兜一下
        key = self.fmt_box.currentData() or (
            "gif" if self._mode == "gif" else ("jpg" if self._mode == "live" else "")
        )
        ext = FMT_EXT.get(key, "")
        name = safe_name(self.name_edit.text()) or self._default_name or "文件"
        target = self._target_dir()
        if self.source_check.isVisibleTo(self):
            self.hint.setText(f"输出到：{target}（共 {n} 项，同名自动编号）")
            return
        tail = f"{name}{ext}"
        if self._show_format or self._mode in ("gif", "live"):
            self.hint.setText(f"输出到：{target}\\{tail}")
        else:
            # 后缀由处理时的格式决定（面板上可能选的是「保持原样」），
            # 这里只报目录和文件名，别假装知道扩展名
            self.hint.setText(f"输出到：{target}\\{tail}（格式按面板所选）")

    def set_file_count(self, n: int) -> None:
        """批量导出按实际就绪项数决定是否提供原目录选项。"""
        self._file_count = max(1, n)
        self._sync_batch()

    def _sync_batch(self) -> None:
        split_pdf = self._mode == "pdf" and self.fmt_box.currentData() in ("pdf_many", "png", "jpg")
        batch = self._file_count > 1 and (self._mode in ("video", "gif", "image") or split_pdf)
        if not batch:
            self.source_check.setChecked(False)
        self.source_check.setVisible(batch)
        if batch and self.name_edit.isEnabled():
            self._single_name = self.name_edit.text()
            self.name_edit.setDisabled(True)
            self.name_edit.setText(i18n.tr("按各自原文件名自动命名"))
        elif not batch and not self.name_edit.isEnabled():
            self.name_edit.setEnabled(True)
            self.name_edit.setText(self._single_name)
        self._refresh_hint()

    def chosen(self) -> ExportChoice | None:
        return self._choice

    def _accept(self) -> None:
        out = None
        if not self.source_check.isChecked():
            raw = self.dir_edit.text().strip()
            if not raw:
                QMessageBox.warning(self, "还没选位置", "先选一个输出文件夹。")
                return
            out = self._target_dir()
            try:
                out.mkdir(parents=True, exist_ok=True)
            except OSError:
                QMessageBox.warning(self, "位置无效", f"这个文件夹无法创建：\n{out}")
                return
            type(self)._last_dir = str(Path(raw))

        fmt = self.fmt_box.currentData() or ""
        name = safe_name(self.name_edit.text()) or self._default_name or "导出"
        self._choice = ExportChoice(
            out_dir=out,
            filename=name,
            fmt=fmt,
            subdir=self.subdir_check.isEnabled() and self.subdir_check.isChecked(),
            trash_original=self.trash_check.isVisibleTo(self) and self.trash_check.isChecked(),
        )
        if self._show_format and fmt:
            type(self)._last_fmt[self._mode] = fmt
        if out is not None:
            type(self)._last_subdir = self._choice.subdir
        self.accept()

    # ------------------------------------------------------------------
    @classmethod
    def get_choice(
        cls,
        parent=None,
        *,
        title: str = "导出",
        mode: str = "video",
        default_name: str = "",
        initial_dir: str = "",
        formats: list[tuple[str, str]] | None = None,
        show_format: bool = True,
        count: int = 1,
    ) -> ExportChoice | None:
        dlg = cls(
            parent,
            title=title,
            mode=mode,
            default_name=default_name,
            initial_dir=initial_dir,
            formats=formats,
            show_format=show_format,
        )
        dlg.set_file_count(count)
        if dlg.exec() == QDialog.Accepted:
            return dlg.chosen()
        return None
