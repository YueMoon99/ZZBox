"""「实际导出大小」列、表头合计与队列滚轮的回归测试。

锁住的承诺：

  1. 视频 / 图片队列都是 7 列，「实际导出大小」排在「预计导出大小」之后、
     「操作」之前
  2. 没跑过 / 正在跑的项显示 -；跑完一遍真实压制后填真实产出文件大小
  3. 「原始大小 / 预计导出大小 / 实际导出大小」三列表头带本列合计（同行
     排在列名右侧、竖线隔开，表头高度不变），且随行状态实时重算（完成、
     重提、删除都会变）；列宽有下限保证竖线和完整合计不被挤掉
  4. 重提 / 新一次任务开始，实际大小回到 -
  5. 运行中（队列冻结、进度不停刷新）滚轮仍能上下翻：事件落到表格、
     操作列单元格、操作列里的按钮上都一样；冻结期间点击不改选中、
     拖拽不影响排序、按键不删队列
  5b. 图片队列共用同一实现，运行中同样可滚
  6. PDF 页面格墙普通滚轮照常滚动（Ctrl+滚轮才是缩放）

跑法：python tools/test_actual_size_totals_wheel.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase, QKeyEvent, QMouseEvent, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import i18n  # noqa: E402
from app.core.image import ImageInfo  # noqa: E402
from app.core.media import MediaInfo, human_size  # noqa: E402
from app.core.probe import probe_environment  # noqa: E402
from app.ui.export_dialog import ExportChoice  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.page_grid import PageGrid  # noqa: E402
from app.ui.style import build_qss, pick_font  # noqa: E402
from app.ui.widgets import (  # noqa: E402
    ACTUAL_PLACEHOLDER,
    COL_ACTUAL,
    COL_EST,
    COL_NAME,
    COL_OPS,
    COL_SIZE,
    QUEUE_COLUMNS,
)

WORK = Path(tempfile.gettempdir()) / "zzbox_actual_wheel_test"
_fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not ok:
        _fails.append(name)


def pump(app, sec: float = 0.05) -> None:
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.005)


def wheel(dy: int = -120, mods=Qt.NoModifier) -> QWheelEvent:
    ev = QWheelEvent(
        QPointF(60, 40),
        QPointF(60, 40),
        QPoint(0, 0),
        QPoint(0, dy),
        Qt.NoButton,
        mods,
        Qt.NoScrollPhase,
        False,
    )
    ev.ignore()     # 和真实滚轮一样：先不接受，等接收者决定
    return ev


def fill_video_queue(w: MainWindow, n: int, size_each: int = 5_000_000) -> list[Path]:
    """不放真文件也能测展示逻辑：直接塞 files / states / 元信息缓存。"""
    files = []
    for i in range(n):
        p = WORK / f"样本_{i:02d}.mp4"
        p.write_bytes(b"\x00" * 8)
        files.append(p)
        w.files.append(p)
        w.states[p] = w.states.get(p) or __import__(
            "app.ui.widgets", fromlist=["RowState"]
        ).RowState()
        w.media_cache[str(p)] = MediaInfo(
            path=str(p), width=1920, height=1080, duration=4.0, fps=30.0,
            vcodec="h264", pix_fmt="yuv420p", size=size_each,
        )
    w._rebuild_list()
    return files


def main() -> int:
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)
    i18n.install()
    app.setStyle("Fusion")
    # offscreen 平台默认没有字体库（families 为空），所有字符都按方块宽度量，
    # 比真机上的微软雅黑宽近一倍，按字宽算的表头列宽就测不准。把系统字体
    # 挂进字体库，量出来的宽度才和真机一致。
    if "Microsoft YaHei UI" not in QFontDatabase.families():
        for fp in (Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/msyhbd.ttc")):
            if fp.is_file():
                QFontDatabase.addApplicationFont(str(fp))
    app.setFont(QFont(pick_font().strip('"'), 9))
    app.setStyleSheet(build_qss())
    w = MainWindow()
    w.resize(1120, 760)
    w.show()
    pump(app, 0.2)

    print("== 列结构 ==")
    t = w.table
    check(
        "队列共 7 列，实际导出大小排在预计导出大小之后",
        t.columnCount() == 7
        and QUEUE_COLUMNS[COL_ACTUAL] == "实际导出大小"
        and COL_SIZE < COL_EST < COL_ACTUAL < COL_OPS,
        str([t.horizontalHeaderItem(i).text() for i in range(t.columnCount())]),
    )
    check("表头文字含实际导出大小", t.horizontalHeaderItem(COL_ACTUAL).text() == "实际导出大小")
    total = sum(t.columnWidth(i) for i in range(t.columnCount()))
    check(
        "1120 宽窗口列宽铺满视口（无横向溢出）",
        total == t.viewport().width(),
        f"{total} vs {t.viewport().width()}",
    )

    print("== 实际导出大小列：未跑 / 完成 ==")
    files = fill_video_queue(w, 3)
    pump(app, 0.1)
    actual_texts = [t.item(r, COL_ACTUAL).text() for r in range(t.rowCount())]
    check("未处理时全部显示 -", actual_texts == [ACTUAL_PLACEHOLDER] * 3, str(actual_texts))

    hdr = t.horizontalHeader()
    totals = hdr.totals()
    expect_src = human_size(3 * 5_000_000)
    est_sum = sum(w._row_data(p)[5] for p in files)
    check("原始大小表头带合计", totals.get(COL_SIZE) == f"共 {expect_src}", str(totals.get(COL_SIZE)))
    check(
        "预计导出大小表头带合计",
        totals.get(COL_EST) == f"共 {human_size(est_sum)}",
        str(totals.get(COL_EST)),
    )
    check("还没有实际大小时该列不显示合计", COL_ACTUAL not in totals, str(totals))
    check(
        "合计与列名同行：表头保持单行高 30px",
        hdr.height() == hdr.ONE_LINE_H == 30 and t.viewport().y() >= hdr.height(),
        f"hdr={hdr.height()} viewport.y={t.viewport().y()}",
    )
    fit = {c: (t.columnWidth(c), hdr.section_width(c)) for c in (COL_SIZE, COL_EST, COL_ACTUAL)}
    check(
        "1120 宽下三列都完整放得下「列名 丨 共 X」",
        all(w >= need for w, need in fit.values()) and t._total() == t.viewport().width(),
        str(fit),
    )
    check(
        "有合计的列都能算出「列名 丨 合计」宽度与下限",
        all(
            hdr.section_width(c) >= hdr.min_section_width(c) > 0
            for c in hdr.totals()
        ),
        str(hdr.totals().keys()),
    )

    # 运行中一行：显示仍是 -
    st0 = w._state(files[0])
    st0.phase = "running"
    st0.status = "压制中 42%"
    w._repaint_row(files[0])
    check(
        "压缩过程中显示 -",
        t.item(0, COL_ACTUAL).text() == ACTUAL_PLACEHOLDER,
        t.item(0, COL_ACTUAL).text(),
    )

    # 完成后：记录真实产出大小
    out_file = WORK / "产出_0.mp4"
    out_file.write_bytes(b"x" * 1_234_567)
    st0.phase = "done"
    w._record_output_size(st0, out_file)
    w._repaint_row(files[0])
    check(
        "完成后填入实际输出文件大小",
        t.item(0, COL_ACTUAL).text() == human_size(1_234_567),
        t.item(0, COL_ACTUAL).text(),
    )
    totals = hdr.totals()
    check(
        "实际导出大小表头合计随完成更新",
        totals.get(COL_ACTUAL) == f"共 {human_size(1_234_567)}",
        str(totals.get(COL_ACTUAL)),
    )

    # 第二行也完成 → 合计相加
    st1 = w._state(files[1])
    out1 = WORK / "产出_1.mp4"
    out1.write_bytes(b"x" * 2_000_000)
    st1.phase = "done"
    w._record_output_size(st1, out1)
    w._repaint_row(files[1])
    check(
        "两行合计 = 两个文件大小之和",
        hdr.totals().get(COL_ACTUAL) == f"共 {human_size(1_234_567 + 2_000_000)}",
        str(hdr.totals().get(COL_ACTUAL)),
    )

    # 重提：回到 -
    w._on_retry(files[0])
    check(
        "重提后实际大小回到 -",
        t.item(0, COL_ACTUAL).text() == ACTUAL_PLACEHOLDER,
        t.item(0, COL_ACTUAL).text(),
    )
    check(
        "重提后表头合计只剩另一行",
        hdr.totals().get(COL_ACTUAL) == f"共 {human_size(2_000_000)}",
        str(hdr.totals().get(COL_ACTUAL)),
    )

    # 英文态：列名与合计都要翻
    i18n.LANG = i18n.EN
    i18n.retranslate_all()
    pump(app, 0.05)
    check(
        "英文态列名 Actual size",
        t.horizontalHeaderItem(COL_ACTUAL).text() == "Actual size",
        t.horizontalHeaderItem(COL_ACTUAL).text(),
    )
    check(
        "英文态合计 Total …",
        hdr.totals().get(COL_ACTUAL) == f"Total {human_size(2_000_000)}",
        str(hdr.totals().get(COL_ACTUAL)),
    )
    fit_en = {c: (t.columnWidth(c), hdr.section_width(c)) for c in (COL_SIZE, COL_EST, COL_ACTUAL)}
    check(
        "英文态三列仍完整放得下「列名 丨 Total …」（仍单行 30px）",
        all(w >= need for w, need in fit_en.values()) and hdr.height() == hdr.ONE_LINE_H,
        str(fit_en),
    )
    i18n.LANG = i18n.ZH
    i18n.retranslate_all()
    pump(app, 0.05)
    check(
        "切回中文合计恢复「共 …」",
        hdr.totals().get(COL_ACTUAL) == f"共 {human_size(2_000_000)}",
        str(hdr.totals().get(COL_ACTUAL)),
    )

    print("== 表头最小宽度：窄窗口下合计不被挤掉 ==")
    w.resize(1020, 760)
    pump(app, 0.15)
    check(
        "1020 最小窗口下三列仍满足合计下限（竖线和合计完整）",
        all(
            t.columnWidth(c) >= hdr.min_section_width(c)
            for c in (COL_SIZE, COL_EST, COL_ACTUAL)
        ),
        str({c: (t.columnWidth(c), hdr.min_section_width(c)) for c in (COL_SIZE, COL_EST, COL_ACTUAL)}),
    )
    check(
        "1020 下无横向溢出且操作列不低于 OPS_MIN",
        t._total() == t.viewport().width() and t.columnWidth(COL_OPS) >= t.OPS_MIN,
        f"sum={t._total()} vw={t.viewport().width()} ops={t.columnWidth(COL_OPS)}",
    )
    w.resize(1120, 760)
    pump(app, 0.15)
    fit_back = {c: (t.columnWidth(c), hdr.section_width(c)) for c in (COL_SIZE, COL_EST, COL_ACTUAL)}
    check(
        "窗口拉回 1120 后三列恢复完整显示「列名 丨 共 X」",
        all(w >= need for w, need in fit_back.values()) and t._total() == t.viewport().width(),
        str(fit_back),
    )

    print("== 图片队列：同一套列与合计 ==")
    w._set_mode(1)
    pump(app, 0.1)
    imgs = []
    for i in range(2):
        p = WORK / f"图片_{i}.png"
        p.write_bytes(b"\x00" * 8)
        imgs.append(p)
        w.img_files.append(p)
        from app.ui.widgets import RowState

        w.img_states[p] = RowState()
        w.img_cache[str(p)] = ImageInfo(path=str(p), width=800, height=600, size=1_000_000, fmt="png")
    w._img_rebuild()
    pump(app, 0.1)
    it = w.img_table
    ih = it.horizontalHeader()
    check("图片队列 7 列", it.columnCount() == 7)
    check(
        "图片未处理时显示 -",
        [it.item(r, COL_ACTUAL).text() for r in range(2)] == [ACTUAL_PLACEHOLDER] * 2,
    )
    check(
        "图片原始大小合计",
        ih.totals().get(COL_SIZE) == f"共 {human_size(2_000_000)}",
        str(ih.totals().get(COL_SIZE)),
    )
    ist = w._img_state(imgs[0])
    iout = WORK / "图产出_0.png"
    iout.write_bytes(b"y" * 700_000)
    ist.phase = "done"
    w._record_output_size(ist, iout)
    w._img_paint_row(imgs[0])
    w._img_refresh_count()
    check(
        "图片完成后填入实际大小",
        it.item(0, COL_ACTUAL).text() == human_size(700_000),
        it.item(0, COL_ACTUAL).text(),
    )
    check(
        "图片实际大小表头合计",
        ih.totals().get(COL_ACTUAL) == f"共 {human_size(700_000)}",
        str(ih.totals().get(COL_ACTUAL)),
    )
    w._set_mode(0)
    pump(app, 0.1)

    print("== 运行中滚轮（表格冻结态） ==")
    # 42 行，模拟压缩中不断刷新进度
    w.files.clear()
    w.states.clear()
    w.media_cache.clear()
    w._row_nums.clear()
    files = fill_video_queue(w, 42)
    pump(app, 0.1)
    bar = t.verticalScrollBar()
    acts = t.cellWidget(0, COL_OPS)
    check("42 行时出现可滚动范围", bar.maximum() > 0, f"max={bar.maximum()}")

    # 真正的运行态：_set_running(True) 冻结队列。以前是把整张表
    # setEnabled(False)，Qt 连同滚轮事件一起丢掉，运行中就翻不动了。
    w._set_running(True)
    pump(app, 0.1)
    check("运行中表格保持启用（不再整表禁用）", t.isEnabled() and w._running)
    check("运行中滚动条仍可用", bar.isEnabled(), str(bar.isEnabled()))
    check(
        "运行中操作列三个按钮置灰（锁定 / 重提 / 删除）",
        not acts.btn_lock.isEnabled()
        and not acts.btn_retry.isEnabled()
        and not acts.btn_del.isEnabled(),
    )
    check("运行中禁止拖拽排序", not t.dragEnabled() and not t.acceptDrops())

    run_st = w._state(files[0])
    run_st.phase = "running"
    bar.setValue(0)
    v0 = bar.value()
    ok_table = True
    for i in range(4):
        run_st.status = f"压制中 {10 + i * 15}%"
        w._repaint_row(files[0])          # 进度回调里的行刷新
        before = bar.value()
        QApplication.sendEvent(t.viewport(), wheel(-120))
        if bar.value() <= before:
            ok_table = False
    check("运行中（进度刷新）滚轮发给表格可滚动", ok_table and bar.value() > v0, f"{v0} -> {bar.value()}")

    before = bar.value()
    QApplication.sendEvent(acts, wheel(-120))
    check("运行中滚轮落在操作列单元格上可滚动", bar.value() > before, f"{before} -> {bar.value()}")

    before = bar.value()
    QApplication.sendEvent(acts.btn_lock, wheel(-120))
    check("运行中滚轮落在置灰的锁定按钮上也能滚", bar.value() > before, f"{before} -> {bar.value()}")

    before = bar.value()
    QApplication.sendEvent(acts.btn_del, wheel(120))
    check("运行中滚轮落在置灰的删除按钮上也能滚（向上）", bar.value() < before, f"{before} -> {bar.value()}")

    before = bar.value()
    QApplication.sendEvent(acts.status, wheel(-120))
    check("运行中滚轮落在状态文字上也能滚", bar.value() > before, f"{before} -> {bar.value()}")

    # 冻结期间：点击不改选中、按钮点了没反应、Delete 不删队列
    bar.setValue(0)
    t.clearSelection()
    pump(app, 0.05)
    pt = QPointF(80, max(4, t.rowViewportPosition(3) + 12))
    for typ in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
        md = QMouseEvent(
            typ, pt, t.viewport().mapToGlobal(pt), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier
        )
        QApplication.sendEvent(t.viewport(), md)
    pump(app, 0.05)
    check("冻结期间点击行不改选中", w._selected_rows() == [], str(w._selected_rows()))

    locked0 = w._state(files[0]).locked
    acts.btn_lock.click()
    acts.btn_del.click()
    pump(app, 0.05)
    check(
        "冻结期间点行内按钮无效（不锁定、不删除）",
        w._state(files[0]).locked == locked0 and len(w.files) == 42,
        f"locked {locked0}->{w._state(files[0]).locked} files={len(w.files)}",
    )

    before_n = len(w.files)
    QApplication.sendEvent(t, QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    pump(app, 0.05)
    check("冻结期间 Delete 键不删队列", len(w.files) == before_n == 42, str(len(w.files)))

    # 任务结束：解冻，按钮与拖拽恢复，滚轮照旧
    w._set_running(False)
    pump(app, 0.1)
    check(
        "任务结束后解冻：按钮可用、可拖拽",
        acts.btn_lock.isEnabled() and acts.btn_del.isEnabled()
        and t.dragEnabled() and t.acceptDrops(),
    )
    bar.setValue(0)
    QApplication.sendEvent(t.viewport(), wheel(-120))
    check("任务结束后滚轮仍然正常", bar.value() > 0, str(bar.value()))

    t.clearSelection()
    pump(app, 0.05)
    pt = QPointF(80, max(4, t.rowViewportPosition(2) + 12))
    for typ in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
        md = QMouseEvent(
            typ, pt, t.viewport().mapToGlobal(pt), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier
        )
        QApplication.sendEvent(t.viewport(), md)
    pump(app, 0.05)
    check("任务结束后点击行能正常选中", w._selected_rows() != [], str(w._selected_rows()))
    t.clearSelection()
    pump(app, 0.05)

    # 图片队列同一实现，同样可滚（先切到图片工作台，隐藏页没有滚动范围）
    w._set_mode(1)
    pump(app, 0.1)
    for i in range(42):
        p = WORK / f"图批量_{i:02d}.png"
        p.write_bytes(b"\x00")
        w.img_files.append(p)
        from app.ui.widgets import RowState as _RS

        w.img_states[p] = _RS()
    w._img_rebuild()
    pump(app, 0.1)
    ibar = w.img_table.verticalScrollBar()
    iacts = w.img_table.cellWidget(0, COL_OPS)
    w._set_running(True)
    pump(app, 0.1)
    check(
        "图片队列运行中同样保持启用、按钮置灰",
        w.img_table.isEnabled() and not iacts.btn_del.isEnabled(),
    )
    ibar.setValue(0)
    ibefore = ibar.value()
    QApplication.sendEvent(w.img_table.viewport(), wheel(-120))
    check("图片队列运行中滚轮发给表格可滚", ibar.value() > ibefore, f"{ibefore} -> {ibar.value()}")
    ibefore = ibar.value()
    QApplication.sendEvent(iacts.status, wheel(-120))
    check("图片队列运行中滚轮落在状态文字上可滚", ibar.value() > ibefore, f"{ibefore} -> {ibar.value()}")
    ibefore = ibar.value()
    QApplication.sendEvent(iacts.btn_retry, wheel(120))
    check("图片队列运行中滚轮落在置灰按钮上也能滚", ibar.value() < ibefore, f"{ibefore} -> {ibar.value()}")
    w._set_running(False)
    pump(app, 0.1)
    w._set_mode(0)
    pump(app, 0.1)

    print("== PDF 格墙滚轮 ==")
    grid = PageGrid()
    grid.resize(420, 320)
    grid.show()
    grid.rebuild([(f"p{i}", f"第 {i} 页") for i in range(60)])
    pump(app, 0.1)
    gbar = grid.verticalScrollBar()
    z0 = grid.zoom()
    gbefore = gbar.value()
    grid.wheelEvent(wheel(-120))
    check("PDF 格墙普通滚轮滚动列表", gbar.value() > gbefore and grid.zoom() == z0,
          f"{gbefore} -> {gbar.value()} zoom {z0}->{grid.zoom()}")
    grid.wheelEvent(wheel(120, Qt.ControlModifier))
    check("PDF 格墙 Ctrl+滚轮仍是缩放", grid.zoom() != z0, f"{z0} -> {grid.zoom()}")
    grid.hide()

    print("== 真实压制一遍：完成后填实际大小 ==")
    env = probe_environment()
    if not env.ffmpeg:
        check("找到 ffmpeg（真实压制用例）", False, "缺少 bin/ffmpeg.exe")
    else:
        w.files.clear()
        w.states.clear()
        w.media_cache.clear()
        w._row_nums.clear()
        w.env = env
        src = WORK / "真视频.mp4"
        subprocess.run(
            [
                env.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15:duration=1",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(src),
            ],
            capture_output=True,
            check=False,
        )
        check("生成测试视频", src.is_file() and src.stat().st_size > 0)
        w._add_paths([src])
        t0 = time.time()
        while time.time() - t0 < 15 and not w.media_cache.get(str(src)):
            pump(app, 0.05)
        pump(app, 0.2)
        # 故意先塞一个假的旧实际大小：新一轮开始必须清掉，不能被沿用
        w._state(src).phase = "ready"
        w._state(src).extra["out_size"] = 999
        w._repaint_row(src)
        check("预置旧实际大小先显示出来", t.item(0, COL_ACTUAL).text() == human_size(999))

        out_dir = WORK / "真输出"
        out_dir.mkdir(exist_ok=True)
        def _fake_ask(*a, **k):
            w.out_dir.setText(str(out_dir))      # 真 _ask_export 会把落点写回这一栏
            return ExportChoice(out_dir=out_dir, filename="", fmt="mp4", subdir=False)

        w._ask_export = _fake_ask
        w._start()
        mid_ok = None
        mid_frozen = None
        t0 = time.time()
        while time.time() - t0 < 40:
            app.processEvents()
            st = w._state(src)
            if st.phase == "running" and mid_ok is None:
                mid_ok = t.item(0, COL_ACTUAL).text() == ACTUAL_PLACEHOLDER
                mid_frozen = (
                    w._running
                    and t.isEnabled()
                    and not t.cellWidget(0, COL_OPS).btn_del.isEnabled()
                )
            if st.phase != "running" and not w._busy():
                # 要么已完成要么失败，退出等真正的 done/failed
                if st.phase in ("done", "failed"):
                    break
            time.sleep(0.01)
        st = w._state(src)
        check("真实压制过程中队列冻结但表格保持启用（滚轮可用）", mid_frozen is True, str(mid_frozen))
        check("真实压制成功完成", st.phase == "done", f"phase={st.phase} tip={st.tip}")
        check(
            "真实压制结束后队列解冻（按钮恢复可用）",
            t.cellWidget(0, COL_OPS).btn_del.isEnabled(),
        )
        check("压制过程中实际大小显示 -（旧值已清）", mid_ok is True, str(mid_ok))
        outs = list(out_dir.rglob("*.mp4"))
        check("产出文件已写盘", bool(outs), str([p.name for p in outs]))
        if outs and st.extra.get("out_size"):
            real = outs[0].stat().st_size
            check(
                "实际导出大小 = 产出文件真实字节数",
                st.extra["out_size"] == real
                and t.item(0, COL_ACTUAL).text() == human_size(real),
                f"{st.extra.get('out_size')} vs {real} / {t.item(0, COL_ACTUAL).text()}",
            )
        else:
            check("实际导出大小已记录", False, str(st.extra))
        check(
            "实际大小表头合计 = 该文件大小",
            t.horizontalHeader().totals().get(COL_ACTUAL)
            == f"共 {human_size(st.extra.get('out_size', -1))}",
            str(t.horizontalHeader().totals().get(COL_ACTUAL)),
        )

    w.hide()
    pump(app, 0.05)
    print()
    if _fails:
        print(f"FAIL {len(_fails)} 项: {_fails}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
