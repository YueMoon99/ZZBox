"""实况图的截取窗口：拖两个把手选一段，逐帧预览。

和「先导出再裁」的做法不同，这里不落任何中间文件 —— 只记两个帧号，真正的
编码推迟到点「生成实况图」的时候。所以来回拖几十次也不会掉一格画质。

播放遵循剪辑软件的老规矩：循环播放 in→out 之间。这样调边界时不用反复
按播放键，画面到出点自己回去，手上的注意力全在把手上。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.media import MediaInfo
from app.ui import style


class RangeSlider(QWidget):
    """双把手时间轴。

    只做这一件事，所以没去引第三方控件：一个能拖 in/out、能点哪跳哪、
    能把当前播放位置画出来的条子，自绘不到一百行。
    """

    valuesChanged = Signal(int, int)
    seekRequested = Signal(int)
    # 拖入点/出点时连续发（kind, frame），松手再发一次 handleReleased
    handleDragged = Signal(str, int)
    handleReleased = Signal(str, int)

    PAD = 12
    HANDLE_W = 7
    HANDLE_H = 20

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumHeight(34)
        self.setMaximumHeight(34)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

        self._min = 0
        self._max = 1
        self._low = 0
        self._high = 1
        self._pos = 0
        self._drag = ""      # "low" | "high" | ""
        self._hover = ""

    # ------------------------------------------------------------------
    def setRange(self, lo: int, hi: int) -> None:  # noqa: N802
        self._min, self._max = int(lo), max(int(lo) + 1, int(hi))
        self._low = max(self._min, min(self._low, self._max))
        self._high = max(self._low, min(self._high, self._max))
        self.update()

    def setValues(self, low: int, high: int) -> None:  # noqa: N802
        self._low = max(self._min, min(int(low), self._max))
        self._high = max(self._low, min(int(high), self._max))
        self.update()

    def values(self) -> tuple[int, int]:
        return self._low, self._high

    def setPosition(self, pos: int) -> None:  # noqa: N802
        self._pos = max(self._min, min(int(pos), self._max))
        self.update()

    def position(self) -> int:
        return self._pos

    def drag_kind(self) -> str:
        """正在拖什么："low" / "high" / "pos" / 空串。"""
        return self._drag

    # ------------------------------------------------------------------
    def _x_of(self, frame: int) -> float:
        span = max(1, self._max - self._min)
        w = max(1, self.width() - 2 * self.PAD)
        return self.PAD + w * (frame - self._min) / span

    def _frame_of(self, x: float) -> int:
        span = max(1, self._max - self._min)
        w = max(1, self.width() - 2 * self.PAD)
        v = (x - self.PAD) / w * span + self._min
        return max(self._min, min(self._max, int(round(v))))

    def _hit(self, x: float, y: float | None = None) -> str:
        dl = abs(x - self._x_of(self._low))
        dh = abs(x - self._x_of(self._high))
        on_head = abs(x - self._x_of(self._pos)) <= 6
        # 播放头顶上的小三角在轨道上方，把手却只占轨道那一段：点到三角上
        # 一律算抓播放头。播放头正好停在某个把手上时，这是唯一能区分
        # 「我要拖画面」和「我要调边界」的抓手。
        if on_head and y is not None and y <= self.height() / 2 - 8:
            return "pos"
        # 把手优先：播放头贴着把手时，抓到的一定得是把手 —— 那是要精调的边界
        if dl <= self.HANDLE_W + 3 and dl <= dh:
            return "low"
        if dh <= self.HANDLE_W + 3:
            return "high"
        if on_head:
            return "pos"
        return ""

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        pos = event.position()
        hit = self._hit(pos.x(), pos.y())
        if hit in ("low", "high"):
            self._drag = hit
            return
        # 点空白处：跳播放头，不动入点出点 —— 想定边界就用把手或下面那两个按钮
        self.seekRequested.emit(self._frame_of(pos.x()))
        # 正好抓住播放头的话，接着拖就跟手走（scrub）
        if hit == "pos":
            self._drag = "pos"

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        x = pos.x()
        if not self._drag:
            h = self._hit(x, pos.y())
            if h != self._hover:
                self._hover = h
                self.setCursor(
                    Qt.SplitHCursor if h in ("low", "high")
                    else Qt.SizeHorCursor if h == "pos"
                    else Qt.PointingHandCursor
                )
                self.update()
            return
        f = self._frame_of(x)
        if self._drag == "pos":
            if f != self._pos:
                self._pos = f
                self.update()
                self.seekRequested.emit(f)
            return
        if self._drag == "low":
            self._low = min(f, self._high - 1)
        else:
            self._high = max(f, self._low + 1)
        self.update()
        self.valuesChanged.emit(self._low, self._high)
        self.handleDragged.emit(self._drag, self._low if self._drag == "low" else self._high)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        kind, self._drag = self._drag, ""
        if kind in ("low", "high"):
            self.handleReleased.emit(kind, self._low if kind == "low" else self._high)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = ""
        self.update()

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cy = self.height() / 2
        x0, x1 = self._x_of(self._min), self._x_of(self._max)
        track = QRectF(x0, cy - 3, max(1.0, x1 - x0), 6)

        path = QPainterPath()
        path.addRoundedRect(track, 3, 3)
        p.fillPath(path, QColor(style.TRACK))

        lx, hx = self._x_of(self._low), self._x_of(self._high)
        sel = QRectF(lx, cy - 3, max(1.0, hx - lx), 6)
        sp = QPainterPath()
        sp.addRoundedRect(sel, 3, 3)
        p.fillPath(sp, QColor(style.ACCENT))

        # 播放头：细线 + 顶部一个小三角，看得出它和把手不是一回事
        px = self._x_of(self._pos)
        p.setPen(QPen(QColor(style.TEXT), 1))
        p.drawLine(QPoint(int(px), int(cy - 11)), QPoint(int(px), int(cy + 11)))
        tri = QPainterPath()
        tri.moveTo(px - 4, cy - 14)
        tri.lineTo(px + 4, cy - 14)
        tri.lineTo(px, cy - 9)
        tri.closeSubpath()
        p.fillPath(tri, QColor(style.TEXT))

        for key, x in (("low", lx), ("high", hx)):
            hot = self._drag == key or self._hover == key
            body = QRectF(
                x - self.HANDLE_W / 2, cy - self.HANDLE_H / 2, self.HANDLE_W, self.HANDLE_H
            )
            hp = QPainterPath()
            hp.addRoundedRect(body, 3, 3)
            p.fillPath(hp, QColor(style.ACCENT_HOVER if hot else style.ACCENT))
            p.setPen(QPen(QColor(style.BG), 1))
            p.drawPath(hp)
        p.end()


class TrimDialog(QDialog):
    """截取区间选择器。确定后返回 (入点帧, 出点帧)。"""

    def __init__(
        self,
        parent,
        media: MediaInfo,
        start_frame: int,
        end_frame: int,
        *,
        mute: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle("截取视频片段")
        self.setModal(True)
        self.setMinimumSize(720, 540)
        self.setStyleSheet(f"background: {style.BG};")

        self.media = media
        self.fps = media.fps if media.fps and media.fps > 0 else 25.0
        self.total = max(1, int(round(media.duration * self.fps)))
        self._result: tuple[int, int] | None = None
        self._seeking = False
        self._mute = mute
        self._primed = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # ---- 预览 ----
        # 帧画在 QLabel 上而不是挂 QVideoWidget：逐帧定位时我们本来就要知道
        # 「现在停在第几帧」，顺手从 QVideoSink 拿帧还能保证画面和 position
        # 是同一时刻的，不会出现字幕式的一帧延迟。
        self.video = QLabel()
        self.video.setMinimumHeight(300)
        self.video.setAlignment(Qt.AlignCenter)
        self.video.setStyleSheet("background: #000; border-radius: 8px;")
        lay.addWidget(self.video, 1)

        self.audio = QAudioOutput()
        # 先静音：加载完会先播几十毫秒来「逼出」第一帧，这时候不该出声
        self.audio.setVolume(0.0)
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.player.setAudioOutput(self.audio)
        self.sink.videoFrameChanged.connect(self._on_frame)
        self.player.setSource(QUrl.fromLocalFile(str(media.path)))
        self.player.positionChanged.connect(self._on_position)
        self.player.mediaStatusChanged.connect(self._on_status)

        # ---- 时间轴 ----
        self.slider = RangeSlider()
        self.slider.setRange(0, self.total - 1)
        a = max(0, min(self.total - 2, int(start_frame)))
        b = int(end_frame) if end_frame > 0 else self.total - 1
        b = max(a + 1, min(self.total - 1, b))
        self.slider.setValues(a, b)
        self.slider.valuesChanged.connect(self._on_values)
        self.slider.seekRequested.connect(self.seek_frame)
        self.slider.handleDragged.connect(self._on_handle_drag)
        self.slider.handleReleased.connect(self._on_handle_release)
        lay.addWidget(self.slider)

        # ---- 时间码 ----
        row = QHBoxLayout()
        row.setSpacing(14)
        self.lab_in = QLabel("")
        self.lab_out = QLabel("")
        self.lab_len = QLabel("")
        self.lab_now = QLabel("")
        for lab, name in (
            (self.lab_in, "入点"),
            (self.lab_out, "出点"),
            (self.lab_len, "时长"),
            (self.lab_now, "当前"),
        ):
            lab.setObjectName("hint")
            lab.setText(f"{name} —")
        row.addWidget(self.lab_in)
        row.addWidget(self.lab_out)
        # 时长与当前帧用亮一点的颜色：调边界时眼睛一直在这两个数上
        self.lab_len.setStyleSheet(f"color: {style.TEXT}; font-size: 11px;")
        self.lab_now.setStyleSheet(f"color: {style.TEXT}; font-size: 11px;")
        row.addWidget(self.lab_len)
        row.addStretch(1)
        row.addWidget(self.lab_now)
        lay.addLayout(row)

        self.hint = QLabel("拖把手定边界 · 点/拖时间轴看画面 · 空格播放 · ←/→ 单帧 · I/O 设为入点出点")
        self.hint.setObjectName("hint")
        lay.addWidget(self.hint)

        # ---- 按钮 ----
        btns = QHBoxLayout()
        btns.setSpacing(8)

        def mk(text: str, tip: str, cb, ghost: bool = False) -> QPushButton:
            b = QPushButton(text)
            b.setObjectName("ghost" if ghost else "")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.clicked.connect(cb)
            return b

        self.btn_play = mk("播放", "循环播放选中的这一段（空格）", self.toggle_play)
        self.btn_prev = mk("◀ 帧", "上一帧（←）", lambda: self.step(-1))
        self.btn_next = mk("帧 ▶", "下一帧（→）", lambda: self.step(1))
        btns.addWidget(self.btn_play)
        btns.addWidget(self.btn_prev)
        btns.addWidget(self.btn_next)
        btns.addSpacing(10)
        btns.addWidget(mk("设为入点", "把当前画面定为入点（I）", lambda: self._set_edge("low")))
        btns.addWidget(mk("设为出点", "把当前画面定为出点（O）", lambda: self._set_edge("high")))
        btns.addStretch(1)
        btns.addWidget(mk("取消", "", self.reject, ghost=True))
        self.btn_ok = mk("确定", "应用这段区间（回车）", self._accept)
        self.btn_ok.setObjectName("primary")
        self.btn_ok.setDefault(True)
        btns.addWidget(self.btn_ok)
        lay.addLayout(btns)

        self._on_values(a, b)
        QTimer.singleShot(0, lambda: self.seek_frame(a))

    # ------------------------------------------------------------------
    def result_frames(self) -> tuple[int, int] | None:
        return self._result

    def _accept(self) -> None:
        self._result = self.slider.values()
        self.player.stop()
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.player.stop()
        self.player.setSource(QUrl())
        super().closeEvent(event)

    # ------------------------------------------------------------------
    def _on_frame(self, frame) -> None:
        """把解码出来的帧贴到预览区，按可用空间等比缩放。"""
        img = frame.toImage()
        if img.isNull():
            return
        area = self.video.size()
        if area.width() > 8 and area.height() > 8:
            img = img.scaled(area, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.video.setPixmap(QPixmap.fromImage(img))
        # 第一帧到手说明解码链路真的通了：这时候才敢 pause + 定位到入点。
        # 之前直接 setPosition 是无效的 —— 媒体还在异步加载，播放器会当没听见。
        if not self._primed:
            self._primed = True
            self.player.pause()
            self.audio.setVolume(0.0 if self._mute else 0.8)
            self.seek_frame(self.slider.values()[0])

    def _ms_of(self, frame: int) -> int:
        return int(round(frame / self.fps * 1000))

    def seek_frame(self, frame: int) -> None:
        frame = max(0, min(self.total - 1, int(frame)))
        self._seeking = True
        self.player.setPosition(self._ms_of(frame))
        self.slider.setPosition(frame)
        self.lab_now.setText(f"当前 {self._tc(frame)}")
        # setPosition 是异步的，REST 一次后立刻清标志会把随后的 positionChanged
        # 当成人手拖动；用单次定时器兜底清，别让状态卡住
        QTimer.singleShot(120, lambda: setattr(self, "_seeking", False))

    def step(self, delta: int) -> None:
        self.player.pause()
        cur = (self.player.position() * self.fps / 1000.0) if self.player.duration() else 0
        self.seek_frame(int(round(cur)) + delta)

    # ---- 把手拖动：拖哪个把手就看哪一帧 ----------------------------------
    def _on_handle_drag(self, which: str, frame: int) -> None:
        """拖入点/出点时实时把那一帧画出来。

        只看「入点 00:01.24」这种数字判断不了到底切在哪一帧，尤其是人眼
        根本分不清相邻两帧；所以拖到哪就显示哪。
        """
        frame = max(0, min(self.total - 1, int(frame)))
        self._seeking = True
        self.player.pause()
        self.player.setPosition(self._ms_of(frame))
        self.lab_now.setText(f"当前 {self._tc(frame)}")
        QTimer.singleShot(120, lambda: setattr(self, "_seeking", False))

    def _on_handle_release(self, which: str, frame: int) -> None:
        """松手回到播放头那一帧 —— 播放头才是「当前画面」的锚。"""
        self.seek_frame(self.slider.position())

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            return
        lo, hi = self.slider.values()
        pos = self.player.position()
        # 停在出点外面就从头放，否则一点播放就立刻被弹回入点，看着像没反应
        if pos < self._ms_of(lo) or pos >= self._ms_of(hi) - 60:
            self._seeking = True
            self.player.setPosition(self._ms_of(lo))
            QTimer.singleShot(120, lambda: setattr(self, "_seeking", False))
        self.player.play()

    def _set_edge(self, which: str) -> None:
        cur = int(round(self.player.position() * self.fps / 1000.0))
        lo, hi = self.slider.values()
        if which == "low":
            lo = max(0, min(cur, hi - 1))
        else:
            hi = max(lo + 1, min(self.total - 1, cur))
        self.slider.setValues(lo, hi)
        self._on_values(lo, hi)

    # ------------------------------------------------------------------
    def _tc(self, frame: int) -> str:
        sec = frame / self.fps
        m, s = divmod(sec, 60)
        return f"{int(m):02d}:{s:05.2f}"

    def _on_values(self, lo: int, hi: int) -> None:
        self.lab_in.setText(f"入点 {self._tc(lo)}")
        self.lab_out.setText(f"出点 {self._tc(hi)}")
        self.lab_len.setText(f"时长 {(hi - lo + 1) / self.fps:.2f} 秒 · {hi - lo + 1} 帧")

    def _on_position(self, ms: int) -> None:
        frame = int(round(ms * self.fps / 1000.0))
        if self.slider.drag_kind() in ("low", "high", "pos"):
            # 拖把手时画面来自把手那一帧，拖播放头时位置以手上的为准；
            # 播放头不该被解码器的取整结果拽回去（会抖 ±1 帧）
            self.lab_now.setText(f"当前 {self._tc(frame)}")
            return
        self.slider.setPosition(frame)
        self.lab_now.setText(f"当前 {self._tc(frame)}")
        lo, hi = self.slider.values()
        if self._seeking:
            return
        # 循环：播放头越过出点就回入点，调边界时不用反复按播放
        if self.player.playbackState() == QMediaPlayer.PlayingState and frame >= hi:
            self._seeking = True
            self.player.setPosition(self._ms_of(lo))
            QTimer.singleShot(120, lambda: setattr(self, "_seeking", False))

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.LoadedMedia and not self._primed:
            # 加载完先静音播一下，把第一帧逼出来；_on_frame 拿到帧后会
            # 自动暂停并定位到入点 —— 停在 Stopped 上反复 setPosition
            # 是拿不到画面的（后端根本不解码）。
            self.player.play()
        self.btn_play.setText(
            "暂停"
            if self.player.playbackState() == QMediaPlayer.PlayingState
            else "播放"
        )

    # ------------------------------------------------------------------
    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key_Space:
            self.toggle_play()
            return
        if key == Qt.Key_Left:
            self.step(-1)
            return
        if key == Qt.Key_Right:
            self.step(1)
            return
        if key == Qt.Key_I:
            self._set_edge("low")
            return
        if key == Qt.Key_O:
            self._set_edge("high")
            return
        super().keyPressEvent(event)
