"""实况图工作台：一条图片轨、一条视频轨，加一张参数面板。

为什么不做成表格：另外三个工作台是「一堆文件一条流水线」，这里的输入是固定
的两件素材，而且它们要彼此迁就（比例、时长），并排摆着看比排成两行更像是
一件事。轨道末尾的按钮也只对那一条轨有意义，塞进表格的操作列反而要额外解释。

预览做成悬停气泡而不是常驻预览窗：常驻会让整页变成「上面预览、下面队列」，
一进来就没地方放参数；悬停按需弹出，不看不占地方。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCursor, QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app import i18n
from app.core.image import IMAGE_EXT, ImageInfo, probe_image
from app.core.livephoto import (
    LiveSettings,
    aspect_text,
    canvas_size,
    extract_attached_video,
    inspect_live_photo,
    parse_size,
    repair_motion_photo,
    same_aspect,
    size_text,
    trim_note,
    trim_range_text,
    video_frame_size,
    warnings_for,
)
from app.core.media import MediaInfo, human_size, probe_media
from app.core.probe import _find_tool
from app.ui import style
from app.ui.trim_dialog import TrimDialog
from app.ui.widgets import ChipGroup, OptionPanel

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

THUMB_W, THUMB_H = 96, 54


def _rounded(pm: QPixmap, radius: int = 6) -> QPixmap:
    """给缩略图切圆角。QSS 的 border-radius 管不到 QLabel 里的 pixmap。"""
    if pm.isNull():
        return pm
    out = QPixmap(pm.size())
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, pm.width(), pm.height()), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, pm)
    p.end()
    return out


def _cover(path: str | Path, w: int = THUMB_W, h: int = THUMB_H) -> QPixmap:
    """等比铺满再居中裁切 —— 竖图塞进横框也不变形。"""
    pm = QPixmap(str(path))
    if pm.isNull():
        return pm
    pm = pm.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (pm.width() - w) // 2)
    y = max(0, (pm.height() - h) // 2)
    return _rounded(pm.copy(x, y, w, h))


def _photo_pixmap(path: str | Path, cap: int = 1400) -> QPixmap | None:
    """整张主图（给构图预览用），只留到 1400px —— 4K 图每帧平滑缩放太贵。"""
    pm = QPixmap(str(path))
    if pm.isNull():
        return None
    if max(pm.width(), pm.height()) > cap:
        pm = pm.scaled(cap, cap, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return pm


def _video_poster(src: Path):
    """抽一帧当封面，返回 QImage（可跨线程传）。

    用 ffmpeg 而不是 QMediaPlayer：这里只想要一张图，为它养一个播放器实例、
    还要等异步回调，不划算。返回 QImage 而不是 QPixmap —— QPixmap 只能在
    界面线程碰，后台线程创建它会直接崩。
    """
    ffmpeg = _find_tool("ffmpeg")
    if not ffmpeg:
        return None
    tmp = Path(tempfile.gettempdir()) / f"zzbox_poster_{abs(hash(str(src))) % 10**8}.jpg"
    for ss in ("0.4", "0"):
        try:
            subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
                    "-ss", ss, "-i", str(src), "-frames:v", "1",
                    "-vf", f"scale={THUMB_W}:{THUMB_H}:force_original_aspect_ratio=increase,"
                           f"crop={THUMB_W}:{THUMB_H}",
                    "-q:v", "5", str(tmp),
                ],
                capture_output=True,
                timeout=25,
                creationflags=CREATE_NO_WINDOW,
            )
            if tmp.exists():
                from PySide6.QtGui import QImage

                img = QImage(str(tmp))
                tmp.unlink(missing_ok=True)
                if not img.isNull():
                    return img
        except Exception:  # noqa: BLE001
            break
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    return None


class FitPreview(QFrame):
    """成片构图预览：把主图按当前适配方式画进视频画幅里。

    这一页只有两条轨，下面必然空出一块。与其留白，不如放一张「成片长什么
    样」的图：四种适配的差别（切掉哪条边、黑边多厚、有没有被拉变形）靠文字
    描述永远说不清，画出来一目了然 —— 尤其「裁切」到底切掉多少，用户点下去
    之前最好就看见。

    裁切/铺满时画布放不下的那部分用淡影子画在画布外面，表示「这块会被切掉」；
    黑边模式的画布底色就是黑（跟 ffmpeg pad 出来的底一致），所以看到的就是
    成片的实际样子。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        # 借用队列表格的外观：同一页里两块面板长得一样，不像临时拼的
        self.setObjectName("queue")
        # 下限只留 150：窗口压到最小尺寸时，这条预览不该跟参数面板抢空间
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._pix: QPixmap | None = None
        self._photo = (0, 0)
        self._target = (0, 0)
        self._fit = "keep"

    def set_state(
        self,
        pix: QPixmap | None,
        photo_size: tuple[int, int],
        target: tuple[int, int],
        fit: str,
    ) -> None:
        self._pix = pix
        self._photo = photo_size
        self._target = target
        self._fit = fit
        self.update()

    def clear_state(self) -> None:
        self._pix = None
        self._target = (0, 0)
        self.update()

    def paintEvent(self, ev) -> None:  # noqa: N802
        super().paintEvent(ev)  # 先让样式表把底和边框画出来
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.Antialiasing, True)
        box = self.rect().adjusted(10, 10, -10, -10)

        if self._pix is None or not self._target[0] or not self._target[1]:
            p.setPen(QColor(style.DIM))
            p.drawText(box, Qt.AlignCenter, i18n.tr("选好图片和视频，这里显示成片构图"))
            p.end()
            return

        # 底下那行字先占掉一条，画布只在剩下的带子里等比缩放 ——
        # 不预留的话竖画幅会把画布顶到最下沿，标注被裁掉半行。
        label_h = 18
        area = QRectF(box).adjusted(0, 0, 0, -label_h)
        tw, th = self._target
        k = min(area.width() / tw, area.height() / th)
        cw, ch = max(1.0, tw * k), max(1.0, th * k)
        canvas = QRectF(
            area.x() + (area.width() - cw) / 2.0,
            area.y() + (area.height() - ch) / 2.0,
            cw,
            ch,
        )

        pw, ph = self._photo
        src = QRectF(0, 0, self._pix.width(), self._pix.height())

        # 两套基准尺寸：contain 完整放进去、cover 铺满画布（必然溢出）
        kc = min(cw / pw, ch / ph)
        kw = max(cw / pw, ch / ph)
        contain = QRectF(0, 0, pw * kc, ph * kc)
        contain.moveCenter(canvas.center())
        cover = QRectF(0, 0, pw * kw, ph * kw)
        cover.moveCenter(canvas.center())

        if self._fit == "crop":
            # 裁切要显示「切掉的那块」，所以整幅图（cover）都得装进来：
            # 里面的画布按同一比例缩小、居中，画布外那圈淡影就是被切掉的。
            # 不让 cover 装进来，竖图裁进横画幅时上下被切的部分压根没地方画。
            f = min(1.0, area.width() / cover.width(), area.height() / cover.height())
            if f < 1.0:
                def _shrink(r: QRectF) -> QRectF:
                    out = QRectF(0, 0, max(1.0, r.width() * f), max(1.0, r.height() * f))
                    out.moveCenter(canvas.center())
                    return out

                cover = _shrink(cover)
                contain = _shrink(contain)
                canvas = _shrink(canvas)

        p.fillRect(canvas, QColor("#000000"))

        if self._fit == "crop":
            # 先画整幅（淡）再画铺满后留在画布里的（实）：淡出去的那圈=被切掉的
            p.setOpacity(0.25)
            p.drawPixmap(cover, self._pix, src)
            p.setOpacity(1.0)
            p.save()
            p.setClipRect(canvas)
            p.drawPixmap(cover, self._pix, src)
            p.restore()
        elif self._fit == "pad":
            p.drawPixmap(contain, self._pix, src)
        else:  # keep / stretch
            p.save()
            p.setClipRect(canvas)
            p.drawPixmap(canvas, self._pix, src)
            p.restore()

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(style.BORDER_STRONG), 1))
        p.drawRect(canvas.adjusted(0.5, 0.5, -0.5, -0.5))

        # 画布下方一行小字：这是成片的实际像素
        p.setPen(QColor(style.MUTED))
        p.drawText(
            QRectF(area.x(), area.bottom() + 2, area.width(), label_h),
            Qt.AlignHCenter | Qt.AlignVCenter,
            i18n.tr(f"成片画幅 {tw}×{th}"),
        )
        p.end()


class PreviewPopup(QWidget):
    """悬停气泡：视频正常播放（默认有声），图片直接放大看。

    用 Qt.ToolTip 而不是 Qt.Popup：Popup 会抢鼠标 grab，气泡一弹出就吃掉
    主界面的悬停事件，鼠标一挪整块界面都在闪。

    视频不挂 QVideoWidget，而是把 QVideoSink 的帧画到 QLabel 上：无边框
    ToolTip 窗口里 QVideoWidget 走的是原生 surface，在不激活的浮层里经常
    只剩一块黑，而且圆角、缩放都控制不了。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, False)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(2, 2, 2, 2)
        self._lay.setSpacing(0)
        self.setStyleSheet(
            f"background: {style.BG}; border: 1px solid {style.BORDER_STRONG};"
            "border-radius: 8px;"
        )

        # 视频帧与静帧共用一个 QLabel：切来切去只换像素，不用来回 show/hide
        self.photo = QLabel()
        self.photo.setAlignment(Qt.AlignCenter)
        self.photo.setStyleSheet("background: #000; border: none;")
        self._lay.addWidget(self.photo)

        self.audio = QAudioOutput()
        self.audio.setVolume(0.8)
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.player.setAudioOutput(self.audio)
        self.sink.videoFrameChanged.connect(self._on_frame)
        self.player.positionChanged.connect(self._on_pos)
        self._src = ""
        self._mute = False
        self._video_mode = False
        self._seg: tuple[int, int] | None = None

    # ------------------------------------------------------------------
    def _on_frame(self, frame) -> None:
        if not self._video_mode:
            return
        img = frame.toImage()
        if img.isNull():
            return
        area = self.photo.size()
        if area.width() > 4 and area.height() > 4:
            img = img.scaled(area, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.photo.setPixmap(QPixmap.fromImage(img))

    def _on_pos(self, ms: int) -> None:
        """播到出点就回入点：气泡里循环的只是选中的那一段。"""
        seg = self._seg
        if not self._video_mode or not seg:
            return
        if ms >= seg[1] and seg[1] > seg[0]:
            self.player.setPosition(seg[0])

    def show_video(
        self,
        src: Path,
        mute: bool,
        cap: QPoint,
        seg: tuple[int, int] | None = None,
    ) -> None:
        m = probe_media(src)
        vw, vh = (m.display_width, m.display_height) if m.ok else (16, 9)
        if not (vw and vh):
            vw, vh = 16, 9
        w = 480
        h = max(180, min(380, int(w * vh / vw)))
        if h >= 380:
            w = max(240, int(h * vw / vh))
        self.photo.setFixedSize(w, h)
        self._video_mode = True
        self._seg = seg if seg and seg[1] > seg[0] else None
        self.audio.setVolume(0.0 if mute else 0.8)
        key = str(src)
        if self._src != key:
            self._src = key
            self.player.setSource(QUrl.fromLocalFile(key))
        # 截过就从入点开始播，播到出点跳回入点 —— 气泡里看到的就是成片那一段
        self.player.setPosition(self._seg[0] if self._seg else 0)
        self.player.play()
        self._place(cap, w, h)

    def show_photo(self, src: Path, cap: QPoint) -> None:
        pm = QPixmap(str(src))
        if pm.isNull():
            return
        self.player.pause()
        self._video_mode = False
        self._seg = None
        max_w, max_h = 520, 380
        pm = pm.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.photo.setPixmap(_rounded(pm, 6))
        self.photo.setFixedSize(pm.size())
        self._place(cap, pm.width(), pm.height())

    def _place(self, cap: QPoint, w: int, h: int) -> None:
        """摆在鼠标右侧，右边放不下就翻到左侧，最后再夹进屏幕。"""
        self.adjustSize()
        x, y = cap.x() + 18, cap.y() - h // 3
        screen = QApplication.screenAt(cap) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            if x + w + 8 > geo.right():
                x = cap.x() - w - 18
            x = max(geo.left() + 8, min(x, geo.right() - w - 8))
            y = max(geo.top() + 8, min(y, geo.bottom() - h - 8))
        self.move(x, y)
        self.show()
        self.raise_()

    def hide_popup(self) -> None:
        # pause 不跟着 isVisible() 走：Qt 自己把 ToolTip 窗口收走时窗口已经不
        # 可见了，只 hide 不 pause 的话，画面没了声音还在放。
        self.player.pause()
        if self.isVisible():
            self.hide()


class Toast(QWidget):
    """一次性小气泡：贴着某个控件说一句话，几秒后自己消失。

    不用 QMessageBox —— 「我顺手帮你做了件事」这种通知不该拦着人点确定。
    用 Qt.ToolTip 的窗口标志：不抢焦点、不进任务栏，鼠标不用移过来。

    圆角靠 WA_TranslucentBackground + 内层 QFrame：直接给顶层窗口刷
    border-radius 的话，四个角会露出窗口底色，在深色界面上是四个浅色小方块。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.body = QFrame()
        self.body.setObjectName("toast")
        self.body.setStyleSheet(
            "QFrame#toast {"
            f" background: {style.BG};"
            f" border: 1px solid {style.BORDER_STRONG};"
            " border-radius: 10px; }"
        )
        bl = QHBoxLayout(self.body)
        bl.setContentsMargins(13, 8, 15, 8)
        self.label = QLabel()
        self.label.setStyleSheet("background: transparent; border: none;")
        bl.addWidget(self.label)
        lay.addWidget(self.body)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(3800)
        self._timer.timeout.connect(self.hide)
        self._anchor: QWidget | None = None

    def show_message(self, text: str, anchor: QWidget) -> None:
        self.label.setText(text)
        self._anchor = anchor
        self._place()
        self.show()
        self.raise_()
        self._timer.start()
        # 拖完文件那一瞬间布局可能还没落定，下一轮事件循环再贴一次，
        # 免得气泡贴在半个卡片宽的位置上
        QTimer.singleShot(0, self._place)

    def _place(self) -> None:
        anchor = self._anchor
        if anchor is None or not anchor.isVisible():
            return
        self.adjustSize()
        w, h = self.sizeHint().width(), self.sizeHint().height()
        # 贴在锚点控件下沿、右对齐：不压住文件名和右侧按钮
        base = anchor.mapToGlobal(QPoint(0, 0))
        x = base.x() + anchor.width() - w
        y = base.y() + anchor.height() + 6
        screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 8, min(x, geo.right() - w - 8))
            y = max(geo.top() + 8, min(y, geo.bottom() - h - 8))
        self.move(x, y)


class TrackCard(QFrame):
    """一条轨道。有内容时显示缩略图 / 规格 / 按钮，空的时候整块就是一个添加按钮。"""

    addRequested = Signal()
    clearRequested = Signal()
    trimRequested = Signal()
    muteToggled = Signal(bool)
    repairRequested = Signal()

    def __init__(self, kind: str, title: str, empty_text: str, parent=None):
        super().__init__(parent)
        self.kind = kind  # "photo" | "video"
        self.setObjectName("optpanel")
        self.setFixedHeight(78)
        self.setCursor(Qt.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)

        self.thumb = QLabel()
        self.thumb.setFixedSize(THUMB_W, THUMB_H)
        self.thumb.setStyleSheet(
            f"background: #111114; border: 1px solid {style.BORDER}; border-radius: 6px;"
        )
        self.thumb.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.thumb)

        text = QVBoxLayout()
        text.setSpacing(2)
        text.setContentsMargins(0, 0, 0, 0)
        self.name = QLabel(empty_text)
        self.name.setObjectName("title")
        self.spec = QLabel(title)
        self.spec.setObjectName("hint")
        text.addStretch(1)
        text.addWidget(self.name)
        text.addWidget(self.spec)
        text.addStretch(1)
        lay.addLayout(text, 1)

        self.buttons = QWidget()
        bl = QHBoxLayout(self.buttons)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        self.btn_mute = QPushButton("静音")
        self.btn_mute.setObjectName("rowbtn")
        self.btn_mute.setCheckable(True)
        self.btn_mute.setCursor(Qt.PointingHandCursor)
        self.btn_mute.setFixedHeight(24)
        self.btn_mute.setToolTip("导出时丢掉这条视频的音轨")
        self.btn_mute.clicked.connect(lambda v: self.muteToggled.emit(bool(v)))
        self.btn_trim = QPushButton("截取")
        self.btn_trim.setObjectName("rowbtn")
        self.btn_trim.setCursor(Qt.PointingHandCursor)
        self.btn_trim.setFixedHeight(24)
        self.btn_trim.setToolTip("选择要放进实况图的那一段（不产生中间文件）")
        self.btn_trim.clicked.connect(self.trimRequested)
        self.btn_clear = QPushButton("删除")
        self.btn_clear.setObjectName("rowbtn")
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.setFixedHeight(24)
        self.btn_clear.clicked.connect(self.clearRequested)
        # 只给图片轨用：拖进来的是一张「实况标记被抹掉」的图时才会露出来
        self.btn_repair = QPushButton("修复实况")
        self.btn_repair.setObjectName("rowbtn")
        self.btn_repair.setCursor(Qt.PointingHandCursor)
        self.btn_repair.setFixedHeight(24)
        self.btn_repair.setToolTip(
            "这张图后面还黏着实况视频，只是声明被抹掉了（多半是微信转过一手）。"
            "把声明写回去，视频原样搬移、画面不重编码"
        )
        self.btn_repair.clicked.connect(self.repairRequested)
        if kind == "video":
            bl.addWidget(self.btn_mute)
            bl.addWidget(self.btn_trim)
        else:
            bl.addWidget(self.btn_repair)
        bl.addWidget(self.btn_clear)
        # 按钮宽度钉在文字宽度上：轨道变窄时布局会把按钮压扁，
        # 英文的 Delete / Repair 比中文长，一压就被裁成「Del」。
        for b in (self.btn_mute, self.btn_trim, self.btn_clear, self.btn_repair):
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.btn_repair.hide()
        self.buttons.hide()
        lay.addWidget(self.buttons)

    # ------------------------------------------------------------------
    def set_content(self, name: str, spec: str, thumb: QPixmap | None) -> None:
        self.name.setText(name)
        self.spec.setText(spec)
        self.thumb.setPixmap(thumb or QPixmap())
        self.buttons.show()
        self.setCursor(Qt.PointingHandCursor)

    def set_empty(self, text: str, tip: str) -> None:
        self.name.setText(text)
        self.spec.setText(tip)
        self.thumb.clear()
        self.buttons.hide()
        self.btn_repair.hide()

    def set_repairable(self, on: bool) -> None:
        """这张图是不是「视频还在、就缺声明」—— 决定要不要露出修复按钮。"""
        self.btn_repair.setVisible(bool(on))

    def set_muted(self, on: bool) -> None:
        self.btn_mute.setChecked(on)
        self.btn_mute.setText("已静音" if on else "静音")

    def set_running(self, running: bool) -> None:
        for b in (self.btn_mute, self.btn_trim, self.btn_clear, self.btn_repair):
            b.setEnabled(not running)

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        # 点空白处 = 添加 / 替换。用户拖进来一张图之后想换一张，不用先删除再说。
        if event.button() == Qt.LeftButton:
            self.addRequested.emit()
        super().mousePressEvent(event)

    def preview_zone(self, global_pos: QPoint) -> bool:
        """这一点是不是落在「左半边预览区」里。

        只认左半边：右边是按钮和轨道留白，鼠标过去多半是要点操作，一碰就
        弹预览会挡住轨道；左半边是缩略图和文件名，本来就是个「看一眼」的地方。
        """
        local = self.mapFromGlobal(global_pos)
        return (
            0 <= local.x() < max(1, self.width() // 2)
            and 0 <= local.y() < self.height()
        )


class LivePage(QWidget):
    """第 4 个工作台。队列两条轨 + 一张参数面板。"""

    changed = Signal()
    # 后台抽完封面帧回传：(视频路径, QImage)。走信号而不是 QTimer ——
    # 从工作线程调 singleShot，回调落不到界面线程，封面就永远出不来。
    poster_ready = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.photo: Path | None = None
        self.video: Path | None = None
        # 视频轨上这条是从图片里取出来的（实况图自带视频），不是用户另挑的：
        # 导出落点和默认文件名要跟着图片走，不能落到临时目录去
        self.video_from_photo = False
        # 图片删掉之后，从它身上取出来的视频是故意留着的（换张图接着合成）。
        # 这条记的是那批素材原来所在的目录，导出默认落点还指着它。
        self._video_dir_hint: Path | None = None
        self.photo_pix: QPixmap | None = None
        self.photo_info: ImageInfo | None = None
        self.video_info: MediaInfo | None = None
        self.settings = LiveSettings()
        self._running = False
        # 当前图片是不是「实况标记被抹掉、但视频还在」的那种（微信转存常见）
        self.live_state: dict = {}
        self.last_repair: Path | None = None
        # 归一化后的长宽比状态。每次换素材都重算，决定「保持」能不能选。
        self._aspect_equal = False
        self._fit_locked = False
        self._auto_fit = "keep"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.track_photo = TrackCard("photo", "图片轨 · 实况图的主图", "还没有图片", self)
        self.track_video = TrackCard("video", "视频轨 · 实况图的动态部分", "还没有视频", self)
        self.track_photo.addRequested.connect(self.pick_photo)
        self.track_video.addRequested.connect(self.pick_video)
        self.track_photo.clearRequested.connect(self.clear_photo)
        self.track_video.clearRequested.connect(self.clear_video)
        self.track_video.trimRequested.connect(self.open_trim)
        self.track_video.muteToggled.connect(self._on_mute)
        self.track_photo.repairRequested.connect(self.repair_photo)

        # 两条轨装进一个框里（和另外三个工作台的队列同一个外观）。
        # 这一页最多只有 2 条轨，框必须「hug」内容高度 —— 让它跟着拉伸的话，
        # 两条轨下面会剩一大片空框，看着像界面没加载完。所以框不吃拉伸因子，
        # 空白交给框外面的弹簧。
        queue = QFrame()
        queue.setObjectName("queue")
        queue.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        ql = QVBoxLayout(queue)
        ql.setContentsMargins(6, 6, 6, 6)
        ql.setSpacing(6)
        ql.addWidget(self.track_photo)
        ql.addWidget(self.track_video)
        lay.addWidget(queue)

        # 构图预览：这一页固定只有两件素材，不画点什么下面就是一块死白
        self.preview = FitPreview(self)
        lay.addWidget(self.preview, 1)

        # ---- 参数面板 ----
        panel = OptionPanel(1)
        self.panel = panel
        self.fit_chips = ChipGroup(
            [
                ("keep", "保持"),
                ("crop", "裁切"),
                ("pad", "黑边"),
                ("stretch", "拉伸"),
            ],
            fill=True,
        )
        self.fit_chips.set_value("keep")
        self.fit_chips.changed.connect(self._on_fit)
        self.fit_chips.button("keep").setToolTip(
            "两者比例本来就一样，直接铺满，画面一个像素都不动"
        )
        self.fit_chips.button("crop").setToolTip(
            "按视频的比例裁掉图片多出来的部分，画面最满，但会切内容"
        )
        self.fit_chips.button("pad").setToolTip(
            "完整保留图片，空的地方补黑边，和电影加遮幅一样"
        )
        self.fit_chips.button("stretch").setToolTip(
            "直接拉成视频的比例，会变形；只适合纯色背景或抽象图"
        )

        self.quality_chips = ChipGroup(
            [
                ("lossless", "几乎无损"),
                ("high", "高"),
                ("standard", "标准"),
            ],
            fill=True,
        )
        self.quality_chips.set_value("lossless")
        self.quality_chips.changed.connect(self._on_quality)
        self.quality_chips.button("lossless").setToolTip(
            "CQ 16，短视频看不出压缩痕迹，体积约为「标准」的 2.4 倍"
        )
        self.quality_chips.button("high").setToolTip("CQ 20，和源片基本看不出差别")
        self.quality_chips.button("standard").setToolTip("CQ 24，体积最小，适合随手发")

        panel.add("长宽比适配", self.fit_chips, tag_w=72)
        panel.add("视频画质", self.quality_chips, tag_w=72)

        # ---- 输出分辨率 ----
        # 主图和视频最后都写成这个尺寸。默认跟着图片走：多数人只是想把照片
        # 塞进手机相册，不希望成片被视频那边的 1080p 削一遍。
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        self.res_edit = QLineEdit()
        self.res_edit.setFixedHeight(28)
        self.res_edit.setMaximumWidth(190)
        self.res_edit.setPlaceholderText("宽×高，如 1440×1920")
        self.res_edit.setToolTip(
            "成片的像素尺寸，默认是图片的分辨率。\n"
            "手动改小可以压体积；改大只会把画面放大，不会变清晰。"
        )
        self.res_edit.editingFinished.connect(self._on_res_edited)
        self.btn_res_auto = QPushButton("跟随图片")
        self.btn_res_auto.setFixedHeight(28)
        self.btn_res_auto.setCursor(Qt.PointingHandCursor)
        self.btn_res_auto.setToolTip("把输出分辨率改回图片本身的分辨率")
        self.btn_res_auto.clicked.connect(self._reset_res)
        self.btn_res_video = QPushButton("跟随视频")
        self.btn_res_video.setFixedHeight(28)
        self.btn_res_video.setCursor(Qt.PointingHandCursor)
        self.btn_res_video.setToolTip(
            "把输出分辨率改成视频画幅：视频不会被放大，动态部分最清楚"
        )
        self.btn_res_video.clicked.connect(self._follow_video)
        rl.addWidget(self.res_edit)
        rl.addWidget(self.btn_res_auto)
        rl.addWidget(self.btn_res_video)
        rl.addStretch(1)
        panel.add("输出分辨率", row, tag_w=72)

        self.note = panel.note
        self.alert = panel.alert
        panel.set_note("两条轨都放好素材后，这里显示成片规格")
        panel.pin_height()
        lay.addWidget(panel)

        # ---- 悬停预览 ----
        self.popup = PreviewPopup(self)
        self.toast = Toast(self)
        self._hover_card: TrackCard | None = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(260)
        self._hover_timer.timeout.connect(self._show_popup)
        # 悬停自己轮询光标，而不是靠 enter/leave 事件：轨道里全是子控件，
        # 鼠标从缩略图移到文件名上就已经算「离开卡片」，一进一出地闪；
        # 而且「只认左半边」这种判定本来就按坐标算最省事。
        self._hover_watch = QTimer(self)
        self._hover_watch.setInterval(90)
        self._hover_watch.timeout.connect(self._watch_hover)
        self._hover_watch.start()
        self.poster_ready.connect(self._on_poster)

    # ------------------------------------------------------------------ 素材
    def has_both(self) -> bool:
        return bool(self.photo and self.video)

    def default_dir(self) -> Path | None:
        """导出默认落点：存到图片旁边。

        图片是这单活的主角（成片就是「这张图 + 一段动态」），用户也是从图片
        所在的地方开始的。视频要是从实况图里取出来的，它本身躺在 %TEMP% 里，
        更不能拿它当落点 —— 点「保存」才发现存进了系统临时目录。
        """
        if self.photo:
            return self.photo.parent
        if self.video:
            if self._video_dir_hint is not None and self._video_dir_hint.is_dir():
                return self._video_dir_hint
            return self.video.parent
        return None

    def default_stem(self) -> str:
        """导出默认文件名的主干：跟着图片走 —— 成片认的就是这张主图。

        实况图那条路（图片自带视频）名字本来就一样；「只换图片」的时候
        换的也是图片，用新图的名字比沿用上一张的名字更讲得通。
        """
        if self.photo:
            stem = self.photo.stem
        elif self.video:
            stem = self.video.stem
        else:
            return ""
        # 名字里已经带「_实况」的话，别导出成「XXX_实况_实况.jpg」
        for tail in ("_实况", "_live"):
            if stem.endswith(tail) and len(stem) > len(tail):
                return stem[: -len(tail)]
        return stem

    def pick_photo(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(IMAGE_EXT))
        f, _ = QFileDialog.getOpenFileName(
            self, "选择图片", "", f"图片文件 ({exts});;所有文件 (*.*)"
        )
        if f:
            self.set_photo(Path(f))

    def pick_video(self) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self,
            "选择视频",
            "",
            "视频文件 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.ts);;所有文件 (*.*)",
        )
        if f:
            self.set_video(Path(f))

    def add_paths(self, paths: list[Path]) -> None:
        """外部拖入：图片进图片轨，视频进视频轨，各留最后一个。

        顺序是先图后视频：拖进来的图如果本身就是实况图，它会顺手把内嵌视频
        放进视频轨 —— 但用户同时拖了视频，那显然是他自己要的那条，得让他赢。
        """
        vids = [p for p in paths if p.suffix.lower() in _VIDEO_EXT]
        pics = [p for p in paths if p.suffix.lower() in IMAGE_EXT]
        if pics:
            self.set_photo(pics[-1])
        if vids:
            self.set_video(vids[-1])

    def set_photo(self, path: Path) -> None:
        if self._running:
            return
        self.photo = path
        self.photo_info = probe_image(path)
        self.photo_pix = _photo_pixmap(path)
        # 微信转过一手的实况图：视频还黏在 EOI 后面，只是声明被抹了。
        # 认出来的话就在图片轨上露出「修复实况」按钮。
        self.live_state = (
            inspect_live_photo(path)
            if path.suffix.lower() in (".jpg", ".jpeg")
            else {}
        )
        # 上一张图带出来的视频跟着那张图一起退休：新图本身没有内嵌视频时
        # 还留着旧片段，用户会以为那是这张图的
        if self.video_from_photo and not self.live_state.get("attached"):
            self.clear_video()
        self.track_photo.set_content(path.name, self._photo_spec(), _cover(path))
        self.track_photo.set_repairable(self.live_state.get("repairable", False))
        adopted = self._adopt_live_video(path)
        # 换了图片就等于换了默认画幅：输出分辨率跟着新图走
        self._reset_res()
        self._sync_aspect()
        self.refresh()
        self.changed.emit()
        if adopted:
            self.toast.show_message(adopted, self.track_video)

    def _adopt_live_video(self, path: Path) -> str:
        """实况图自带视频：直接把它搬到视频轨上，返回要提示的那句话。

        用户拖进来的很可能就是手机拍的那张实况照片 —— 视频本来就在这个文件
        里，没道理再让人去翻一段视频出来。标记完好的和「被微信抹掉标记」的
        都处理：判据只看 EOI 后面是否真的黏着 mp4，不看 XMP。
        """
        if not self.live_state.get("attached"):
            return ""
        try:
            got = extract_attached_video(path)
        except OSError:
            got = None
        if not got:
            return ""
        clip, _meta = got
        old = self.video.name if (self.video and not self.video_from_photo) else ""
        self.set_video(clip, from_photo=True)
        if old:
            return i18n.tr(
                f"该图片已存在实况视频，已自动添加进视频轨道（替换了原来的 {old}）"
            )
        return i18n.tr("该图片已存在实况视频，已自动添加进视频轨道")

    def set_video(self, path: Path, *, from_photo: bool = False) -> None:
        if self._running:
            return
        if not from_photo:
            # 「已自动添加进视频轨道」这句话在用户自己挑了一条视频之后就不成立了
            self.toast.hide()
        self.video = path
        self.video_from_photo = bool(from_photo)
        # 从实况图里取出来的那条：导出落点记着图片所在的目录（图片删了也认）
        self._video_dir_hint = self.photo.parent if (from_photo and self.photo) else None
        self.video_info = probe_media(path)
        self.settings.start_frame = 0
        self.settings.end_frame = 0
        thumb = None
        self.track_video.set_content(path.name, self._video_spec_full(), None)
        threading.Thread(target=self._poster_job, args=(path,), daemon=True).start()
        self._sync_aspect()
        self.refresh()
        self.changed.emit()

    def _poster_job(self, path: Path) -> None:
        img = _video_poster(path)
        if img is not None and self.video == path:
            self.poster_ready.emit(path, img)

    def _on_poster(self, path: object, img: object) -> None:
        if self.video != path or img is None:
            return
        pm = _rounded(QPixmap.fromImage(img))
        self.track_video.set_content(self.video.name, self._video_spec_full(), pm)

    def clear_photo(self) -> None:
        if self._running:
            return
        # 视频是从这张图里取出来的话，**不跟着删**：最常见的场景就是「图不对，
        # 换一张」，动态那段本身没问题，没道理让人再去翻一遍视频。留着的这段
        # 从此算用户自己的，之后拖普通图片进来也不会被清掉。
        kept = bool(self.video_from_photo and self.video)
        if kept:
            self._video_dir_hint = self.photo.parent if self.photo else self._video_dir_hint
            self.video_from_photo = False
        self.photo = None
        self.photo_info = None
        self.photo_pix = None
        self.live_state = {}
        self.settings.out_w = self.settings.out_h = 0
        self.res_edit.clear()
        self._clear_res_error()
        self.track_photo.set_empty("还没有图片", "点击这里或把图片拖进来")
        self._sync_aspect()
        self.refresh()
        self.changed.emit()
        if kept:
            self.toast.show_message(
                i18n.tr("图片已删除，视频轨道保留 —— 换一张图片就能直接再合成"),
                self.track_video,
            )

    def clear_video(self) -> None:
        if self._running:
            return
        self.popup.hide_popup()
        self.toast.hide()
        self.video = None
        self.video_from_photo = False
        self._video_dir_hint = None
        self.video_info = None
        self.settings.start_frame = 0
        self.settings.end_frame = 0
        self.track_video.set_empty("还没有视频", "点击这里或把视频拖进来")
        self.track_video.set_muted(False)
        self._sync_aspect()
        self.refresh()
        self.changed.emit()

    def clear_all(self) -> None:
        self.clear_photo()
        self.clear_video()

    # ------------------------------------------------------------------ 规格文案
    def _photo_spec(self) -> str:
        info = self.photo_info
        if not info or not info.ok:
            return "无法读取这张图片"
        w, h = info.view_size
        # 实况图的总大小 = 主图 + 黏在后面的视频。两条轨各报各的字节数：
        # 图片轨写这里的 primary_len，视频轨写 mp4 的字节数，两个数加起来才是
        # 资源管理器里那个大小。合成一张图时混着看，很容易以为图片本身变大了。
        if self.live_state.get("attached"):
            n = self.live_state.get("primary_len") or info.size
            size = i18n.tr("主图 {}").format(human_size(n))
        else:
            size = human_size(info.size)
        base = f"{w}×{h} · {aspect_text(w, h)} · {info.fmt_text} · {size}"
        if self.live_state.get("repairable"):
            return i18n.tr(f"{base}  ·  实况标记被抹掉了，视频已取出，重新生成即可修复")
        return base

    def _video_spec(self) -> str:
        m = self.video_info
        if not m or not m.ok:
            return "无法读取这条视频"
        parts = [
            m.resolution_text,
            aspect_text(m.display_width, m.display_height),
            m.fps_text,
            f"{m.duration:.1f} 秒",
            "无音轨" if not m.audio else "有音轨",
        ]
        if m.size:
            parts.append(human_size(m.size))
        return " · ".join(parts)

    # ------------------------------------------------------------------ 比例
    def _canvas(self) -> tuple[int, int]:
        """成片画幅：填了输出分辨率用它，否则用视频画幅。"""
        if self.video_info and self.video_info.ok:
            return canvas_size(self.video_info, self.settings)
        if self.settings.out_w >= 2 and self.settings.out_h >= 2:
            return self.settings.out_w, self.settings.out_h
        return 0, 0

    def _sync_aspect(self) -> None:
        """判定图片 / 视频 / 输出分辨率 三者的比例，决定适配选项能不能点。

        规则：
          · 三者比例全一样 —— 只留「保持」，裁切 / 黑边 / 拉伸全部灰掉：
            本来就严丝合缝，没有「多出来的部分」可以处理。
          · 任意一侧不同 —— 「保持」灰掉，其余三个可选，并自动落到「裁切」。
            手改输出分辨率把比例改掉时也算不同，否则用户会发现能选的
            只有「保持」，而画面明显在变形。
        """
        keep = self.fit_chips.button("keep")
        others = {k: self.fit_chips.button(k) for k in ("crop", "pad", "stretch")}
        photo_ok = bool(self.photo_info and self.photo_info.ok)
        video_ok = bool(self.video_info and self.video_info.ok)
        cw, ch = self._canvas()
        if not (photo_ok and video_ok and cw and ch):
            # 素材不齐不下判断，全部放开，免得用户看到灰按钮却不知道为什么
            self._fit_locked = False
            for btn in [keep, *others.values()]:
                if btn is not None:
                    btn.setEnabled(True)
            if keep is not None:
                keep.setToolTip("比例本来就一样时直接铺满，画面一个像素都不动")
            return

        pw, ph = self.photo_info.view_size
        vw, vh = video_frame_size(self.video_info)
        locked = same_aspect(pw, ph, vw, vh) and same_aspect(pw, ph, cw, ch)
        self._fit_locked = locked
        self._aspect_equal = locked

        if keep is not None:
            if locked:
                keep.setEnabled(True)
                keep.setToolTip(
                    f"图片、视频、成片都是 {aspect_text(cw, ch)}，直接铺满，"
                    "画面一个像素都不动"
                )
            else:
                keep.setEnabled(False)
                keep.setToolTip(
                    f"图片 {aspect_text(pw, ph)}、视频 {aspect_text(vw, vh)}、"
                    f"成片 {aspect_text(cw, ch)} —— 比例不一致，保持不了；"
                    "换「裁切 / 黑边 / 拉伸」之一"
                )
        tips = {
            "crop": "按成片比例裁掉多出来的部分，画面最满，但会切内容",
            "pad": "完整保留原画面，空的地方补黑边，和电影加遮幅一样",
            "stretch": "直接拉成成片比例，会变形；只适合纯色背景或抽象图",
        }
        for key, btn in others.items():
            if btn is None:
                continue
            btn.setEnabled(not locked)
            btn.setToolTip("比例已经一致，不需要适配" if locked else tips[key])

        if locked:
            self.fit_chips.set_value("keep")
            self.settings.fit = "keep"
        elif self.settings.fit == "keep":
            # 比例不等时「保持」不可选，自动落到裁切 —— 这是绝大多数人
            # 想要的结果：画面铺满、不变形，只切掉一条边
            self.fit_chips.set_value("crop")
            self.settings.fit = "crop"

    def _on_fit(self, key: str) -> None:
        self.settings.fit = key
        self.refresh()

    # ------------------------------------------------------------------ 输出尺寸
    def _reset_res(self) -> None:
        """跟随图片：把输出分辨率改回图片本身的分辨率。"""
        if self._running:
            return
        info = self.photo_info
        if not info or not info.ok:
            self.res_edit.setText("")
            self.settings.out_w = self.settings.out_h = 0
        else:
            w, h = info.view_size
            self.settings.out_w, self.settings.out_h = w, h
            self.res_edit.setText(size_text(w, h))
        self._clear_res_error()
        self._sync_aspect()
        self.refresh()

    def _follow_video(self) -> None:
        """跟随视频：成片按视频画幅出，视频一个像素都不放大。"""
        if self._running:
            return
        m = self.video_info
        if m and m.ok:
            w, h = video_frame_size(m)
            self.settings.out_w, self.settings.out_h = w, h
            self.res_edit.setText(size_text(w, h))
            self._clear_res_error()
            self._sync_aspect()
            self.refresh()

    def _on_res_edited(self) -> None:
        txt = self.res_edit.text().strip()
        if not txt:
            # 清空 = 回退到视频画幅（老行为），不是错误
            self.settings.out_w = self.settings.out_h = 0
            self._clear_res_error()
            self._sync_aspect()
            self.refresh()
            return
        got = parse_size(txt)
        if got is None:
            # 看不懂就不改设置，只把输入框标红 —— 悄悄改回去会让人以为生效了
            self.res_edit.setStyleSheet(
                f"border: 1px solid {style.ERR_COLOR}; border-radius: 6px;"
            )
            self.res_edit.setToolTip("看不懂这个尺寸，写成 1920×1080 这样")
            return
        self.settings.out_w, self.settings.out_h = got
        self.res_edit.setText(size_text(*got))
        self._clear_res_error()
        self._sync_aspect()
        self.refresh()

    def _clear_res_error(self) -> None:
        self.res_edit.setStyleSheet("")
        self.res_edit.setToolTip(
            "成片的像素尺寸，默认是图片的分辨率。\n"
            "手动改小可以压体积；改大只会把画面放大，不会变清晰。"
        )

    def _on_quality(self, key: str) -> None:
        self.settings.quality = key
        self.refresh()

    def _on_mute(self, on: bool) -> None:
        self.settings.mute = bool(on)
        self.track_video.set_muted(bool(on))
        self.refresh()

    # ------------------------------------------------------------------ 截取
    def open_trim(self) -> None:
        if self._running or not (self.video and self.video_info and self.video_info.ok):
            return
        self.popup.hide_popup()
        dlg = TrimDialog(
            self.window(),
            self.video_info,
            self.settings.start_frame,
            self.settings.end_frame,
            mute=self.settings.mute,
        )
        if dlg.exec() == QDialog.Accepted:
            a, b = dlg.result_frames() or (0, 0)
            self.settings.start_frame, self.settings.end_frame = a, b
        dlg.deleteLater()
        self._refresh_video_spec()
        self.refresh()

    def repair_photo(self) -> None:
        """把被剥掉声明的实况图修回来。

        微信 / QQ 的图片通道会重写 JPEG 头，把声明实况的那段 XMP 扔掉，但
        EOI 后面的视频一个字节都不动 —— 所以文件大小几乎不变，相册却不当
        实况了。这里只把声明写回去，视频原样搬移、主图不重编码。
        """
        if self._running or not self.photo:
            return
        info = self.live_state or inspect_live_photo(self.photo)
        if not info.get("repairable"):
            self.panel.set_alert("这张图后面没有实况视频，没有可修复的东西")
            return
        default = str(self.photo.with_name(self.photo.stem + "修复.jpg"))
        f, _ = QFileDialog.getSaveFileName(self, "修复后存到", default, "实况图 (*.jpg)")
        if not f:
            return
        try:
            target, res = repair_motion_photo(self.photo, f)
        except Exception as exc:  # noqa: BLE001 —— 失败原因直接给用户看
            self.panel.set_alert(i18n.tr(f"修复失败：{exc}"))
            return
        self.last_repair = target
        self.live_state = {**info, "repairable": False, "declared": True, "state": "complete"}
        self.track_photo.set_repairable(False)
        mb = res["video_len"] / 1048576.0
        self.panel.set_alert(
            i18n.tr(
                f"✓ 已修好 → {target.name}（内嵌视频 {mb:.1f} MB 原样搬移，画面没有重编码）"
            )
        )

    def _refresh_video_spec(self) -> None:
        if not (self.video and self.video_info and self.video_info.ok):
            return
        self.track_video.set_content(
            self.video.name, self._video_spec_full(), self.track_video.thumb.pixmap()
        )

    def _video_spec_full(self) -> str:
        """轨道上那行文字：基础规格 + 选用了哪一段。"""
        base = self._video_spec()
        if not (self.video_info and self.video_info.ok):
            return base
        return f"{base}  ·  选用 {trim_note(self.video_info, self.settings)}"

    def mark_done(self, target: Path | None) -> None:
        """出片之后在轨道上留一句「已生成 xxx.jpg」，省得去资源管理器找。"""
        if not (self.video and self.video_info and self.video_info.ok):
            return
        tail = f"  ·  已生成 {target.name}" if target else "  ·  已生成"
        self.track_video.set_content(
            self.video.name,
            self._video_spec_full() + tail,
            self.track_video.thumb.pixmap(),
        )
        # 出片这一刻正是要往外发的时候，顺手说清楚怎么发才不把实况弄丢：
        # 微信 / QQ 的图片通道会重写 JPEG 头，声明实况的 XMP 会被扔掉。
        if target:
            self.panel.set_note(
                i18n.tr(f"已生成 {target.name}  ·  发微信 / QQ 请用「文件」发送")
            )

    # ------------------------------------------------------------------ 预览
    def _hover_card_at(self, pos: QPoint) -> TrackCard | None:
        for card in (self.track_photo, self.track_video):
            if card.isVisible() and card.preview_zone(pos):
                return card
        return None

    def _watch_hover(self) -> None:
        """每 90ms 看一眼光标：落在哪条轨的左半边就准备弹预览，离开就立刻收。

        用轮询而不是 enter/leave，是因为轨道里塞满了子控件：鼠标从缩略图挪到
        文件名上，Qt 就会给卡片发一次 leave，气泡跟着一闪一闪。

        收起这一侧**不能**用「延迟定时器」：轮询本身 90ms 一次，而延时是
        180ms，每次轮询都去 start() 一遍，等于把倒计时一次次清零，定时器
        永远等不到超时 —— 表现就是鼠标移开了气泡还赖在屏幕上。这里改成
        直接收，靠 _popup_near() 留一圈缓冲，从轨道横穿到气泡上才不闪。
        """
        if self._running:
            return
        pos = QCursor.pos()
        card = self._hover_card_at(pos)
        if card is not None:
            win = self.window()
            # 轮询不知道「我们的窗口是不是在最前面」：软件被别的程序挡住时，
            # 光标恰好落在轨道坐标上也会算「悬停」，一弹就是别人脸上一个预览。
            if win is not None and not win.isActiveWindow():
                card = None
        if card is None:
            self._hover_card = None
            self._hover_timer.stop()
            if self.popup.isVisible() and not self._popup_near(pos):
                self.popup.hide_popup()
            return
        if card is not self._hover_card:
            # 换了一条轨（或刚从右半边挪回来）：先把上一个气泡收掉，再重新
            # 计时，别让上一张的预览原地切成新的
            if self.popup.isVisible():
                self.popup.hide_popup()
            self._hover_card = card
            self._hover_timer.start()

    def _popup_near(self, pos: QPoint) -> bool:
        """光标是不是还贴在气泡上（含 24px 缓冲）。

        鼠标从轨道挪到气泡上要跨过中间那道空隙，正好落在缝里时不该立刻收；
        但停在上面看视频时要留着，所以算的是气泡自己的范围。
        """
        return self.popup.isVisible() and self.popup.geometry().adjusted(
            -24, -24, 24, 24
        ).contains(pos)

    def hide_preview(self) -> None:
        """外部要求关预览（开始导出、页面切走、窗口藏起来）。"""
        self._hover_timer.stop()
        self._hover_card = None
        self.popup.hide_popup()

    def hideEvent(self, event) -> None:  # noqa: N802
        # 页面被切走（换到别的板块）时把气泡收掉：它是独立的顶层窗口，
        # 父页面藏了它可不会跟着藏，会浮在别的板块上面继续播。
        self.hide_preview()
        super().hideEvent(event)

    def _show_popup(self) -> None:
        card = self._hover_card
        if card is None or self._hover_card_at(QCursor.pos()) is not card:
            return
        # 锚点是鼠标本身：贴在卡片角上会让气泡跑到屏幕外面去
        anchor = QCursor.pos()
        if card is self.track_video and self.video and self.video_info and self.video_info.ok:
            # 截过的话气泡只播选中的那段：截取结果和眼前看到的不一样，
            # 是最容易导出才发现「多播了两秒」的地方
            self.popup.show_video(
                self.video, self.settings.mute, anchor, self._seg_ms()
            )
        elif card is self.track_photo and self.photo:
            self.popup.show_photo(self.photo, anchor)

    def _seg_ms(self) -> tuple[int, int] | None:
        """选中区间换算成毫秒；整段就直接返回 None（不需要循环）。"""
        m = self.video_info
        if not (m and m.ok) or self.settings.is_whole_clip(m):
            return None
        a, b = self.settings.trim_frames(m)
        fps = m.fps if m.fps and m.fps > 0 else 25.0
        return int(a / fps * 1000), int((b + 1) / fps * 1000)

    # ------------------------------------------------------------------ 状态
    def set_running(self, running: bool) -> None:
        self._running = running
        self.track_photo.set_running(running)
        self.track_video.set_running(running)
        for chips in (self.fit_chips, self.quality_chips):
            chips.setEnabled(not running)
        self.res_edit.setEnabled(not running)
        self.btn_res_auto.setEnabled(not running)
        self.btn_res_video.setEnabled(not running)
        if running:
            self.hide_preview()
            self.toast.hide()
        else:
            # 整组放开会把「比例一致时灰掉的那三个」也点亮，重新判一次
            self._sync_aspect()

    def refresh(self) -> None:
        """面板底部两行：这一下会产出什么规格、有没有坑。"""
        photo = self.photo_info
        media = self.video_info
        if not (photo and photo.ok and media and media.ok):
            missing = []
            if not (photo and photo.ok):
                missing.append("图片")
            if not (media and media.ok):
                missing.append("视频")
            self.panel.set_note(
                f"还缺 {' 和 '.join(missing)}" if missing else "两条轨都放好素材后，这里显示成片规格"
            )
            self.panel.set_alert("")
            self.preview.clear_state()
            return

        pw, ph = photo.view_size
        cw, ch = self._canvas()
        self.preview.set_state(self.photo_pix, (pw, ph), (cw, ch), self.settings.fit)
        start, dur = self.settings.trim_seconds(media)
        fps = media.fps if media.fps and media.fps > 0 else 25.0
        frames = max(1, int(round(dur * fps)))
        fit_label = {"keep": "保持", "crop": "裁切", "pad": "黑边", "stretch": "拉伸"}.get(
            self.settings.fit, self.settings.fit
        )
        self.panel.set_note(
            f"主图 {pw}×{ph} → {cw}×{ch}（{fit_label}） · "
            f"{trim_range_text(media, self.settings)} · {frames} 帧 · "
            f"{'静音' if self.settings.mute else '保留声音'}"
        )
        warns = warnings_for((pw, ph), media, self.settings)
        self.panel.set_alert("⚠ " + " · ".join(warns) if warns else "")

    def settings_now(self) -> LiveSettings:
        s = self.settings
        return LiveSettings(
            fit=s.fit,
            quality=s.quality,
            mute=s.mute,
            start_frame=s.start_frame,
            end_frame=s.end_frame,
            out_w=s.out_w,
            out_h=s.out_h,
            output_dir=s.output_dir,
        )


_VIDEO_EXT = {
    ".mp4", ".mkv", ".mov", ".avi", ".flv", ".wmv", ".webm", ".ts", ".m4v",
    ".mpg", ".mpeg", ".rmvb", ".rm", ".m2ts", ".vob", ".3gp",
}  # fmt: skip
