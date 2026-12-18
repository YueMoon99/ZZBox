"""目录扫描异常和外部拖放的回归测试。"""
import unittest
from unittest.mock import patch

if __package__:
    from . import test_media_queue
else:
    import test_media_queue

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent

from app.core.probe import EnvInfo


class ScanGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_media_queue.QueueTests.setUpClass()

    def setUp(self):
        # 只借用夹具，不继承或重新收集原来的测试。
        queue = test_media_queue.QueueTests()
        self.addCleanup(queue.doCleanups)
        queue.setUp()
        self.app, self.win, self.root = queue.app, queue.win, queue.root
        self.drop, self.add_pair, self.wait_for = queue.drop, queue.add_pair, queue.wait_for

    def test_scan_failure_unblocks_existing_queue(self):
        w = self.win
        paths = self.add_pair()
        w.env = EnvInfo(ffmpeg="ffmpeg")
        with patch("app.ui.main_window.collect_media", side_effect=RuntimeError("目录不可用")), \
             patch.object(w, "_ask_export", return_value=None) as export:
            self.drop(self.root)
            self.assertFalse(w.btn_start.isEnabled())
            w._start()
            export.assert_not_called()
            self.wait_for(lambda: not w._scans)
            self.assertEqual(w.files, paths)
            self.assertTrue(w.btn_start.isEnabled())
            self.assertIn("扫描失败", w.stats_label.text())
            self.assertIn("目录不可用", w.stats_label.text())
            w._start()
            export.assert_called_once()

    def test_scan_failure_in_english_preserves_reason(self):
        from app import i18n

        w = self.win
        with patch.object(i18n, "LANG", i18n.EN), \
             patch("app.ui.main_window.collect_media", side_effect=OSError("access denied")):
            self.drop(self.root)
            self.wait_for(lambda: not w._scans)
            self.assertEqual(w.stats_label.text(), "Folder scan failed: access denied")
            self.assertTrue(w.btn_start.isEnabled())

    def test_cancelled_scan_ignores_late_failure(self):
        w = self.win
        w._set_mode(1)
        received = []
        w.emitter.scan_ready.connect(lambda token, *_: received.append(token), Qt.QueuedConnection)
        with patch("app.ui.main_window.collect_media", side_effect=OSError("读取出错")):
            self.drop(self.root)
            token, = w._scans
            w._img_clear()  # 在 Qt 分发扫描结果前取消
            self.assertFalse(w._scans)
            w.stats_label.setText("已清空")
            self.wait_for(lambda: token in received)
        self.assertEqual(w.stats_label.text(), "已清空")
        self.assertTrue(w.btn_start.isEnabled())
        self.assertFalse(w.img_files)

    def test_external_drag_requires_copy_on_enter_and_drop(self):
        path = self.root / "clip.mp4"
        path.touch()
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path))])
        view = self.win.table.viewport()
        copy, move = Qt.CopyAction, Qt.MoveAction
        for entering, dropping in ((move, move), (copy, move), (copy | move, copy | move)):
            with self.subTest(entering=entering, dropping=dropping), \
                 patch.object(self.win, "_add_paths") as add:
                args = (data, Qt.LeftButton, Qt.ShiftModifier)
                enter = QDragEnterEvent(QPointF(25, 25), entering, *args)
                self.app.sendEvent(view, enter)
                drop = QDropEvent(QPointF(25, 25), dropping, *args)
                self.app.sendEvent(view, drop)
                self.assertEqual(enter.isAccepted(), bool(entering & copy))
                if enter.isAccepted():
                    self.assertEqual(enter.dropAction(), copy)
                if dropping == move:
                    self.assertFalse(drop.isAccepted())
                    add.assert_not_called()
                else:
                    self.assertTrue(drop.isAccepted())
                    self.assertEqual(drop.dropAction(), copy)
                    add.assert_called_once_with([path])

    def test_internal_move_still_reorders_rows(self):
        first, second = self.add_pair()
        table = self.win.table
        table.setCurrentCell(0, 0)

        class RowDrop(QDropEvent):
            def source(self):
                return table

        data = table.model().mimeData(table.selectedIndexes())
        pos = table.visualRect(table.model().index(1, 0)).center()
        event = RowDrop(QPointF(pos), Qt.MoveAction, data, Qt.LeftButton, Qt.NoModifier)
        table.dropEvent(event)
        self.assertTrue(event.isAccepted())
        self.wait_for(lambda: self.win.files == [second, first])


if __name__ == "__main__":
    unittest.main(verbosity=2)
