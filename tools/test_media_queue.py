"""视频和图片工作台集成测试：python tools/test_media_queue.py。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QFile, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.ai import AiEngine
from app.core.image import ImageInfo
from PIL import Image
from app.core.media import MediaInfo, probe_media
from app.core.probe import Encoder, EnvInfo, _find_tool
from app.core.queue_files import RecycleRequest, file_stamp
from app.ui.export_dialog import ExportChoice, ExportDialog
from app.ui.main_window import MainWindow


class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="zzbox_queue_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("_probe_env", "_setup_tray", "_check_update", "_sweep_orphans"):
            self.enterContext(patch.object(MainWindow, name))
        for name in ("information", "warning", "critical"):
            self.enterContext(patch.object(QMessageBox, name, side_effect=lambda *a: self.fail(str(a[1:]))))
        self.win = MainWindow()
        self.win.setAttribute(Qt.WA_DontShowOnScreen)
        self.win.show()
        self.app.processEvents()
        self.addCleanup(self.win.deleteLater)

    def wait_for(self, condition, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(0.01)
        self.fail(f"队列没有按时就绪：{self.win.files}, {self.win.img_files}")

    def drop(self, *paths):
        table = self.win.table if self.win._page == 0 else self.win.img_table
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        args = (Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier)
        enter = QDragEnterEvent(QPointF(25, 25), *args)
        self.app.sendEvent(table.viewport(), enter)
        self.assertTrue(enter.isAccepted())
        event = QDropEvent(QPointF(25, 25), *args)
        self.app.sendEvent(table.viewport(), event)
        self.assertTrue(event.isAccepted())

    def test_drop_folder_into_each_queue(self):
        sub = self.root / "子目录" / "第 3 层" / "素材.pdf"
        sub.mkdir(parents=True)
        videos = [self.root / "短片.MP4", sub.parent / "b.mov", sub / "短片.MP4"]
        images = [self.root / "a.png", sub / "a.png", sub / "B.JpEG"]
        for path in [*videos, *images, sub / "文档.pdf", sub / "note.txt"]:
            path.touch()
        w = self.win
        self.drop(self.root, sub, videos[0])
        self.wait_for(lambda: len(w.media_cache) == len(videos))
        self.assertEqual(w.files, videos)
        self.assertFalse(w.img_files or w.pdf_items)
        self.assertEqual(w._page, 0)
        w._set_mode(1)
        self.drop(self.root, sub)
        self.wait_for(lambda: len(w.img_cache) == len(images))
        self.assertEqual(w.img_files, images)
        self.assertEqual(w._page, 1)
        self.assertFalse(w.pdf_items)
        self.assertEqual(w.table.rowCount(), len(videos))
        self.assertEqual(w.img_table.rowCount(), len(images))

    def add_pair(self, image=False):
        paths = [self.root / f"{i}.{'png' if image else 'mp4'}" for i in (1, 2)]
        for p in paths:
            p.touch()
        w = self.win
        w._set_mode(int(image))
        target = "app.ui.main_window." + ("probe_image" if image else "probe_media")
        info = ImageInfo if image else MediaInfo
        with patch(target, side_effect=lambda p: info(str(p), width=960, height=540)):
            self.drop(*paths)
            self.wait_for(lambda: len(w.img_cache if image else w.media_cache) == 2)
        return paths

    def test_individual_video_settings(self):
        w = self.win
        first, second = self.add_pair()
        w.crf_slider.setValue(24)  # 初次导入后默认仍为批量设置
        w.table.selectRow(0)
        w.crf_slider.setValue(17)
        w.custom_pct.setText("800x460")
        w.enc_chips.button("av1").click()
        w.table.selectRow(1)
        self.assertEqual(w.crf_slider.value(), 24)
        self.assertEqual(w.custom_pct.text(), "")
        self.assertEqual(w.enc_chips.value(), "hevc")
        w.scale_chips.button("50").click()
        w.mode_chips.button("bitrate").click()
        w.br_spin.setValue(4000)
        w.audio_chips.button("none").click()
        self.assertIn("800×460", w._row_texts(first)[1])
        self.assertIn("480×270", w._row_texts(second)[1])
        w._apply_reorder(0, 1)
        self.assertEqual(w.files[1], first)
        self.assertEqual(w.crf_value.text(), "17")
        self.assertEqual(w.custom_pct.text(), "800x460")
        self.assertEqual(w.mode_chips.value(), "crf")
        w.table.selectRow(0)
        self.assertEqual(w.br_spin.value(), 4000)
        self.assertEqual(w.mode_chips.value(), "bitrate")
        self.assertEqual(w.audio_chips.value(), "none")
        w.table.clearSelection()
        self.assertEqual(w.crf_slider.value(), 24)
        w.crf_slider.setValue(30)
        w.table.selectRow(1)
        self.assertEqual(w.crf_slider.value(), 17)
        w.tabs.reset_btn.click()
        self.assertEqual(w.crf_slider.value(), 30)
        w.tabs.apply_btn.click()
        w.table.selectRow(0)
        self.assertEqual(w.mode_chips.value(), "crf")
        self.assertEqual(w.scale_chips.value(), "100")

    def test_image_tabs_and_multiselect(self):
        w = self.win
        a, b = self.add_pair(image=True)
        w.img_fmt_chips.button("jpg").click()
        w.img_table.selectRow(0)
        w.img_quality_slider.setValue(91)
        w.img_side_input.setText("480")
        w.img_meta_chips.button("strip").click()
        w.img_tabs.setCurrentIndex(1)
        w.img_ai_scale.button("3").click()
        w.img_ai_fmt.button("png").click()
        w.img_table.selectRow(1)
        self.assertEqual(w.img_ai_scale.value(), "2")
        self.assertEqual(w.img_ai_fmt.value(), "keep")
        w.img_tabs.setCurrentIndex(0)
        self.assertEqual(w.img_quality_value.text(), "82")
        self.assertEqual(w.img_meta_chips.value(), "keep")
        w.img_fmt_chips.button("webp").click()
        w.img_table.selectAll()
        w.img_quality_slider.setValue(58)
        self.assertEqual(w._img_row_texts(a)[1], "480×270 · JPG")
        self.assertEqual(w._img_row_texts(b)[1], "960×540 · WEBP")
        w.img_table.clearSelection()
        self.assertEqual(w.img_fmt_chips.value(), "jpg")
        self.assertEqual(w.img_quality_slider.value(), 82)
        w.img_table.selectRow(1)
        self.assertEqual(w.img_quality_slider.value(), 58)
        w.img_table.selectRow(0)
        self.assertEqual(w.img_quality_slider.value(), 58)
        w.img_tabs.setCurrentIndex(1)
        self.assertEqual(w._img_row_texts(a)[1], "2880×1620 · PNG")
        w._img_on_delete(a)
        self.assertEqual(w.img_ai_scale.value(), "2")

    def test_gif_and_ai_are_independent(self):
        w = self.win
        a, b = self.add_pair()
        w.table.selectRow(0)
        w.tabs.setCurrentIndex(2)
        w.gif_fps.button("5").click()
        w.gif_scale.button("0.5").click()
        w.tabs.setCurrentIndex(1)
        w.ai_scale_chips.button("3").click()
        w.ai_interp_chips.button("2").click()
        w.ai_model_chips.button("anime").click()
        w.table.selectRow(1)
        self.assertEqual(w.ai_scale_chips.value(), "2")
        self.assertEqual(w.ai_interp_chips.value(), "1")
        self.assertEqual(w._ai_for(a).model, "anime")
        w.tabs.setCurrentIndex(2)
        self.assertEqual(w.gif_fps.value(), "10")
        self.assertIn("480×270 · 5fps", w._row_texts(a)[1])
        self.assertIn("960×540 · 10fps", w._row_texts(b)[1])

    def export_to(self, fmt="", **options):
        out = self.root / "输出"
        out.mkdir(exist_ok=True)
        choice = ExportChoice(out, "测试", fmt, False, **options)
        with patch.object(ExportDialog, "get_choice", return_value=choice) as dialog:
            self.win._start()
        self.assertTrue(dialog.called, str(self.win.img_cache))
        self.wait_for(lambda: self.win.btn_start.isEnabled(), timeout=25)
        return out

    def media_env(self):
        ffmpeg = _find_tool("ffmpeg")
        if not ffmpeg or not _find_tool("ffprobe"):
            self.skipTest("需要 ffmpeg、ffprobe")
        self.win.env = EnvInfo(ffmpeg=ffmpeg)
        return ffmpeg

    def test_export_two_different_video_sizes(self):
        ff = self.media_env()
        a, b = self.root / "a.mp4", self.root / "b.mp4"
        subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=10:duration=0.6", "-c:v", "libx264", str(a)],
                       check=True)
        shutil.copy2(a, b)
        w = self.win
        self.drop(self.root)
        self.wait_for(lambda: len(w.media_cache) == 2)
        w.enc_chips.button("h264").click()
        w.table.selectRow(0)
        w.scale_chips.button("50").click()
        w.table.selectRow(1)
        w.enc_chips.button("hevc").click()
        out = self.export_to("mp4")
        videos = sorted(out.glob("*.mp4"))
        self.assertEqual(len(videos), 2)
        specs = [probe_media(p) for p in videos]
        self.assertEqual([(v.width, v.height, v.vcodec) for v in specs],
                         [(320, 180, "h264"), (640, 360, "hevc")])
        self.assertTrue(a.exists() and b.exists())
        w.tabs.setCurrentIndex(2)
        w.table.selectRow(0)
        w.gif_scale.button("0.5").click()
        palette = out / "a_gif.palette.png"
        palette.write_bytes(b"keep")
        self.export_to("gif")
        self.assertTrue(palette.exists())
        self.assertEqual(palette.read_bytes(), b"keep")
        self.assertEqual([probe_media(p).width for p in sorted(out.glob("*.gif"))], [320, 640])

    def test_export_nested_images_keeps_each_output(self):
        self.media_env()
        w = self.win
        w._set_mode(1)
        for i, color in enumerate(("red", "green", "blue")):
            sub = self.root / str(i)
            sub.mkdir()
            Image.new("RGB", (320, 160), color).save(sub / "同名.png")
        self.drop(self.root)
        self.wait_for(lambda: len(w.img_cache) == 3)
        self.assertTrue(all(p.ok for p in w.img_cache.values()), str(w.img_cache))
        w.img_table.selectRow(0)
        w.img_fmt_chips.button("jpg").click()
        w.img_side_input.setText("240")
        w.img_table.selectRow(1)
        w.img_side_input.setText("160")
        folder = self.root / "输出"
        folder.mkdir()
        old = folder / "同名_压缩.png"
        old.write_bytes(b"existing")
        out = self.export_to()
        self.assertEqual(old.read_bytes(), b"existing")
        results = []
        for f in out.iterdir():
            if f != old:
                with Image.open(f) as im:
                    results.append((im.format, im.width))
        self.assertCountEqual(results, [("JPEG", 240), ("PNG", 160), ("PNG", 320)])
        self.assertTrue(all(p.exists() for p in w.img_files))

    def test_container_uses_all_pending_encoders(self):
        w = self.win
        self.add_pair()
        w.table.selectRow(0)
        w.enc_chips.button("av1").click()
        w.table.selectRow(1)
        with patch.object(ExportDialog, "get_choice", return_value=None) as dialog:
            w._ask_export("video", count=2)
            self.assertEqual([k for k, _ in dialog.call_args.kwargs["formats"]], ["mp4", "mkv"])

    def test_ai_plans_use_individual_settings_and_distinct_names(self):
        w = self.win
        w.env = EnvInfo(ffmpeg="ffmpeg")
        w.engines = {"esrgan": AiEngine("esrgan", "测试", "engine", models=["realesr-animevideov3"]) }
        paths = [self.root / d / "片子.mp4" for d in ("a", "b", "c")]
        for path in paths:
            path.parent.mkdir()
            path.touch()
        with patch("app.ui.main_window.probe_media", side_effect=lambda p: MediaInfo(
                str(p), width=640, height=360, fps=25, duration=1)):
            self.drop(self.root)
            self.wait_for(lambda: len(w.media_cache) == 3)
        w.tabs.setCurrentIndex(1)
        w.ai_model_chips.button("anime").click()
        w.table.selectRow(0)
        w.ai_scale_chips.button("3").click()
        w.table.selectRow(1)
        w.ai_enc_chips.button("h264").click()
        w.table.selectRow(2)
        out = self.root / "output"
        out.mkdir()
        choice = ExportChoice(out, "", "mp4", False)
        with patch.object(ExportDialog, "get_choice", return_value=choice), \
             patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
             patch.object(w.ai_runner, "start"):
            w._start()
        jobs = [w._ai_cur, *w._ai_jobs]
        self.assertEqual([j["plan"].final_w for j in jobs], [1920, 1280, 1280])
        self.assertEqual(len({j["plan"].output for j in jobs}), 3)
        w._finish_ai()

    def test_trash_is_opt_in_for_media_only(self):
        for mode in ("image", "video", "gif", "pdf", "live"):
            dialog = ExportDialog(mode=mode, initial_dir=str(self.root))
            self.assertIsNotNone(getattr(dialog, "trash_check", None), mode)
            self.assertFalse(dialog.trash_check.isChecked())
            supported = mode in ("image", "video", "gif")
            self.assertEqual(dialog.trash_check.isVisibleTo(dialog), supported)
            dialog.set_file_count(3)
            if supported:
                self.assertIn("3", dialog.hint.text())
            dialog.trash_check.setChecked(True)
            dialog._accept()
            choice = dialog.chosen()
            assert choice is not None
            self.assertEqual(choice.trash_original, supported)
            fresh = ExportDialog(mode=mode)
            self.assertFalse(fresh.trash_check.isChecked())

    def test_trash_after_success_only(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        for name in ("ok.png", "locked.png", "failed.png", "empty.png", "changed.png"):
            Image.new("RGB", (60, 40), "teal").save(self.root / name)
        self.drop(self.root)
        self.wait_for(lambda: len(w.img_cache) == 5)
        w._img_on_lock(self.root / "locked.png")
        seen = []

        def process(steps, cleanups):
            cmd = steps[-1]
            source, out = Path(cmd[cmd.index("-i") + 1]), Path(cmd[-1])
            seen.append(source.name)
            if source.name == "empty.png":
                out.touch()
            else:
                shutil.copy2(source, out)
            if source.name == "changed.png":
                source.write_bytes(b"different file")
            w.img_runner.finished.emit(source.name != "failed.png", "failed")

        with patch.object(w.img_runner, "start", side_effect=process), \
             patch.object(QFile, "moveToTrash", return_value=False) as recycle:
            self.export_to(trash_original=True)
        self.assertNotIn("locked.png", seen)
        recycle.assert_called_once()
        staged = Path(recycle.call_args.args[0])
        self.assertEqual(staged.name, "ok.png")
        self.assertEqual(staged.parent.parent, self.root)
        self.assertFalse(staged.parent.exists())
        self.assertTrue(all(p.exists() for p in w.img_files))
        self.assertIn("原文件", w.img_states[self.root / "ok.png"].tip)
        self.assertIn("原文件", w.stats_label.text())

    def test_replacement_during_export_dialog_cannot_authorize_new_source(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        src = self.root / "same.png"
        Image.new("RGB", (121, 77), "blue").save(src)
        self.drop(src)
        self.wait_for(lambda: str(src) in w.img_cache)
        out = self.root / "输出"
        out.mkdir()

        def replace_during_dialog(*args, **kwargs):
            src.rename(self.root / "before.png")
            Image.new("RGB", (80, 40), "red").save(src)
            return ExportChoice(out, "测试", "", False, True)

        with patch.object(ExportDialog, "get_choice", side_effect=replace_during_dialog), \
             patch.object(QFile, "moveToTrash", return_value=False) as recycle:
            w._start()
            self.wait_for(lambda: not w._busy())
        recycle.assert_not_called()
        self.assertEqual(w.img_states[src].phase, "failed")
        self.assertIn("重新添加", w.img_states[src].tip)
        self.assertFalse(list(out.iterdir()))
        with Image.open(src) as pic:
            self.assertEqual(pic.size, (80, 40))

    def test_replaced_queued_video_is_not_encoded_or_recycled(self):
        w = self.win
        ff = self.media_env()
        src = self.root / "one.mp4"
        subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i",
                        "color=size=320x180:rate=10:duration=0.5", "-c:v", "libx264", str(src)],
                       check=True)
        self.drop(src)
        self.wait_for(lambda: str(src) in w.media_cache)
        old = src.rename(self.root / "before.mp4")
        shutil.copy2(old, src)  # 内容、大小、时间相同，但文件身份不同
        w.enc_chips.button("h264").click()
        with patch.object(QFile, "moveToTrash", return_value=False) as recycle:
            out = self.export_to("mp4", trash_original=True)
        recycle.assert_not_called()
        self.assertFalse(list(out.iterdir()))
        self.assertEqual(w.states[src].phase, "failed")
        self.assertTrue(src.is_file())

    def test_video_recycle_tracks_the_successful_source(self):
        w = self.win
        ff = self.media_env()
        a, b = self.root / "one.mp4", self.root / "two.mp4"
        subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i",
                        "color=size=320x180:rate=10:duration=0.5", "-c:v", "libx264", str(a)],
                       check=True)
        shutil.copy2(a, b)
        self.drop(self.root)
        self.wait_for(lambda: len(w.media_cache) == 2)
        w._on_lock(a)
        w.enc_chips.button("h264").click()
        recycled = self.root / "trash" / b.name
        recycled.parent.mkdir()

        def move_to_bin(path):
            Path(path).rename(recycled)
            return True

        with patch.object(QFile, "moveToTrash", side_effect=move_to_bin) as recycle:
            self.export_to("mp4", trash_original=True)
        recycle.assert_called_once()
        self.assertFalse(b.exists())
        self.assertEqual(a.read_bytes(), recycled.read_bytes())
        self.assertEqual(w.states[b].phase, "done")
        self.assertEqual(w.states[a].phase, "ready")

    def test_cancel_does_not_recycle(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        path = self.root / "orig.png"
        Image.new("RGB", (40, 40), "orange").save(path)
        self.drop(path)
        self.wait_for(lambda: bool(w.img_cache))

        def interrupted(steps, cleanups):
            shutil.copy2(path, steps[-1][-1])
            w._stopping = True
            w.img_runner.finished.emit(True, "")

        with patch.object(w.img_runner, "start", side_effect=interrupted), \
             patch.object(QFile, "moveToTrash") as recycle:
            self.export_to(trash_original=True)
        recycle.assert_not_called()
        self.assertTrue(path.exists())
        self.assertNotEqual(w.img_states[path].phase, "running")

    def test_multiselect_can_apply_already_checked_chip(self):
        w = self.win
        first, second = self.add_pair(image=True)
        w.img_table.selectRow(0)
        w.img_fmt_chips.button("jpg").click()
        w.img_table.selectRow(1)
        w.img_quality_slider.setValue(50)
        w.img_table.selectAll()
        w.img_fmt_chips.button("jpg").click()
        self.assertEqual(w._image_for(first).fmt, "jpg")
        self.assertEqual(w._image_for(second).fmt, "jpg")
        self.assertEqual(w._image_for(second).quality, 50)
        # 逐项格式不应成为 PDF 工作台的默认格式。
        self.assertEqual(w._pdf_image_settings().fmt, "keep")

    def test_selected_hdr_does_not_hide_other_rows(self):
        w = self.win
        a, b = self.add_pair()
        w.media_cache[str(a)].color_transfer = "smpte2084"
        w.media_cache[str(a)].pix_fmt = "yuv420p10le"
        w.table.selectRow(0)
        w.enc_chips.button("h264").click()
        w.table.selectRow(1)
        self.assertTrue(w._hdr_notice())
        w._on_env(EnvInfo(ffmpeg="ffmpeg", encoders=[
            Encoder("h264", "libx264", "H.264", available=True),
            Encoder("hevc", "libx265", "HEVC", available=False),
        ]))
        w.table.clearSelection()
        self.assertEqual(w._encode_for(b).encoder, "h264")

    def test_recycled_image_not_automatically_requeued(self):
        w = self.win
        a, b = self.add_pair(image=True)
        w.img_states[a].phase = "done"
        w.img_states[b].phase = "done"
        a.rename(self.root / "moved.png")
        w.img_tabs.setCurrentIndex(1)
        self.assertEqual(w.img_states[a].phase, "done")
        self.assertEqual(w.img_states[b].phase, "ready")

    def test_stale_timer_after_cancel(self):
        w = self.win
        self.add_pair()
        w.env = EnvInfo(ffmpeg="ffmpeg")
        choice = ExportChoice(self.root, "", "mp4", False)
        with patch.object(ExportDialog, "get_choice", return_value=choice), \
             patch.object(w.runner, "start") as start:
            w._start()
            w.runner.finished.emit(True, "")
            w._cancel()  # 两项之间，尚未启动第二个进程
            w._start()
            self.assertEqual(start.call_count, 2)
            QTest.qWait(100)
            self.assertTrue(w._busy(), "旧回调提前结束了刚启动的批次")
            w._cancel()

    def test_recycle_rejects_same_file_and_replaced_output(self):
        src, out = self.root / "source.png", self.root / "output.png"
        Image.new("RGB", (100, 80), "navy").save(src)
        alias = RecycleRequest(src, file_stamp(src), src, 0)
        req = RecycleRequest(src, file_stamp(src), out, 0)
        with patch.object(QFile, "moveToTrash") as recycle:
            self.assertFalse(alias.recycle(file_stamp(src)))
            self.assertFalse(req.recycle(None))
            shutil.copy2(src, out)
            verified = file_stamp(out)
            out.write_bytes(b"replacement")
            self.assertFalse(req.recycle(verified))
        recycle.assert_not_called()

    def test_recycle_does_not_target_replacement_at_original_path(self):
        src, dst = self.root / "original.png", self.root / "result.png"
        Image.new("RGB", (100, 80), "navy").save(src)
        shutil.copy2(src, dst)
        expected = file_stamp(src)
        req = RecycleRequest(src, expected, dst, 0)
        recovered = self.root / "mock-trash.png"

        def race(path):
            # 模拟系统回收站接管路径前，外部程序刚好写入了一个新文件。
            src.write_bytes(b"replacement")
            Path(path).rename(recovered)
            return True

        with patch.object(QFile, "moveToTrash", side_effect=race):
            self.assertTrue(req.recycle(file_stamp(dst)))
        self.assertEqual(file_stamp(recovered), expected)
        self.assertEqual(src.read_bytes(), b"replacement")

    def test_wrong_size_image_cannot_trigger_recycle(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        src = self.root / "source.png"
        Image.new("RGB", (123, 99), "blue").save(src)
        self.drop(src)
        self.wait_for(lambda: bool(w.img_cache))

        def substitute(steps, cleanups):
            Image.new("RGB", (32, 32), "orange").save(steps[-1][-1])
            w.img_runner.finished.emit(True, "")

        with patch.object(w.img_runner, "start", side_effect=substitute), \
             patch.object(QFile, "moveToTrash", return_value=False) as recycle:
            out = self.export_to(trash_original=True)
        recycle.assert_not_called()
        self.assertEqual(w.img_states[src].phase, "failed")
        self.assertFalse(list(out.iterdir()))
        self.assertTrue(src.exists())

    def test_qfile_failure_tuple_does_not_report_success(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        src = self.root / "original.png"
        Image.new("RGB", (80, 64), "red").save(src)
        before = file_stamp(src)
        self.drop(src)
        self.wait_for(lambda: bool(w.img_cache))
        with patch.object(QFile, "moveToTrash", return_value=(False, "")) as recycle:
            out = self.export_to(trash_original=True)
        recycle.assert_called_once()
        self.assertEqual(file_stamp(src), before)
        self.assertTrue((out / "测试.png").exists())
        self.assertEqual(w.img_states[src].phase, "done")
        self.assertIn("已保留原文件", w.img_states[src].tip)
        self.assertIn("已保留 1 个原文件", w.stats_label.text())

    def test_apng_static_export_keeps_animation(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        src = self.root / "animation.png"
        im = Image.new("RGB", (120, 96), "blue")
        im.save(src, save_all=True, append_images=[Image.new("RGB", im.size, "orange")],
                loop=0, duration=600)
        self.drop(src)
        self.wait_for(lambda: bool(w.img_cache))
        with patch.object(QFile, "moveToTrash") as recycle:
            out = self.export_to(trash_original=True)
        recycle.assert_not_called()
        with Image.open(src) as original, Image.open(out / "测试.png") as result:
            self.assertEqual(getattr(original, "n_frames", 1), 2)
            self.assertEqual(getattr(result, "n_frames", 1), 1)
        self.assertIn("已保留", w.img_states[src].tip)

    def test_conflicting_restore_never_deletes_either_file(self):
        src, dst = self.root / "source.png", self.root / "output.png"
        Image.new("RGB", (100, 80), "navy").save(src)
        shutil.copy2(src, dst)
        req = RecycleRequest(src, file_stamp(src), dst, 0)

        def collision(path):
            src.write_bytes(b"new")
            return False

        with patch.object(QFile, "moveToTrash", side_effect=collision) as recycle:
            with self.assertRaises(OSError) as exc:
                req.recycle(file_stamp(dst))
        saved = Path(recycle.call_args.args[0])
        self.assertIn(str(saved), str(exc.exception))
        self.assertEqual(src.read_bytes(), b"new")
        self.assertEqual(saved.read_bytes(), dst.read_bytes())

    def test_swapped_output_before_worker_verification_does_not_recycle(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        src = self.root / "still.png"
        Image.new("RGB", (120, 70), "blue").save(src)
        self.drop(src)
        self.wait_for(lambda: bool(w.img_cache))
        verify = RecycleRequest.verify

        def swap(request):
            request.output.rename(self.root / "first.png")
            Image.new("RGB", (120, 70), "red").save(request.output)
            return verify(request)

        with patch.object(RecycleRequest, "verify", swap), \
             patch.object(QFile, "moveToTrash", return_value=False) as recycle:
            out = self.export_to(trash_original=True)
        recycle.assert_not_called()
        self.assertFalse(list(out.iterdir()))
        self.assertEqual(w.img_states[src].phase, "failed")
        self.assertTrue(src.exists())

    def test_changed_output_is_not_published_after_verification(self):
        from app.core.queue_files import PendingOutput

        target = self.root / "final.png"
        pending = PendingOutput(target)
        self.addCleanup(pending.close)
        Image.new("RGB", (125, 79), "green").save(pending.path)
        verified = file_stamp(pending.path)
        Image.new("RGB", (32, 17), "red").save(pending.path)
        with self.assertRaises(OSError):
            pending.publish(verified)
        self.assertFalse(target.exists())

    def test_mixed_drop_stays_on_target_page_during_scan(self):
        w = self.win
        folder = self.root / "videos"
        folder.mkdir()
        (folder / "a.MOV").touch()
        png = self.root / "pic.png"
        png.touch()
        self.drop(folder, png)
        self.assertEqual(w._page, 0)
        self.wait_for(lambda: bool(w.media_cache and w.img_cache))
        self.assertEqual(w.files, [folder / "a.MOV"])
        self.assertEqual(w.img_files, [png])
        self.drop(png)
        self.assertEqual(w._page, 1)
        self.assertEqual(w.img_files, [png])

    def test_preview_identifies_individual_item(self):
        w = self.win
        self.add_pair(image=True)
        w.img_table.selectRow(1)
        w.img_fmt_chips.button("webp").click()
        self.assertNotIn("共 2 张", w.img_cost_info.text())
        self.assertIn("2.png", w.img_cost_info.text())

    def test_audio_batch_same_name_different_folders(self):
        w = self.win
        ff = self.media_env()
        paths = [self.root / key / "采访.mp4" for key in ("a", "b")]
        for i, p in enumerate(paths):
            p.parent.mkdir()
            subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i", "color=s=320x180:d=0.5",
                            "-f", "lavfi", "-i", f"sine=f={440 + i * 50}:d=0.5",
                            "-c:v", "libx264", "-c:a", "aac", str(p)], check=True)
        self.drop(self.root)
        self.wait_for(lambda: len(w.media_cache) == 2)
        folder = self.root / "audio"
        folder.mkdir()
        w.out_dir.setText(str(folder))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            for kind, ext in (("strip", "mp4"), ("extract", "m4a")):
                w._start_tool(kind)
                self.wait_for(lambda: not w._busy())
                outputs = list(folder.glob(f"*.{ext}"))
                with self.subTest(kind=kind):
                    self.assertEqual(len(outputs), 2)
                    self.assertTrue(all(p.stat().st_size > 0 for p in outputs))
                    if kind == "strip":
                        self.assertTrue(all(not probe_media(p).audio for p in outputs))
                    else:
                        self.assertNotEqual(outputs[0].read_bytes(), outputs[1].read_bytes())

    def test_failed_or_cancelled_export_leaves_no_partial_files(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        path = self.root / "原图.png"
        Image.new("RGB", (40, 40), "teal").save(path)
        self.drop(path)
        self.wait_for(lambda: bool(w.img_cache))

        def failing(steps, cleanups):
            Path(steps[-1][-1]).write_bytes(b"partial")
            w.img_runner.finished.emit(False, "failed")

        with patch.object(w.img_runner, "start", side_effect=failing):
            out = self.export_to()
        self.assertFalse(list(out.iterdir()))
        self.assertTrue(path.exists())

    def test_no_overwrite_if_destination_appears_after_start(self):
        w = self.win
        self.media_env()
        w._set_mode(1)
        src = self.root / "in.png"
        Image.new("RGB", (200, 200), "navy").save(src)
        self.drop(src)
        self.wait_for(lambda: bool(w.img_cache))
        target = self.root / "输出" / "测试.png"

        def competing_write(steps, cleanups):
            target.write_bytes(b"other application")
            shutil.copy2(src, steps[-1][-1])
            w.img_runner.finished.emit(True, "")

        with patch.object(w.img_runner, "start", side_effect=competing_write), \
             patch.object(QFile, "moveToTrash") as recycle:
            self.export_to(trash_original=True)
        self.assertEqual(target.read_bytes(), b"other application")
        self.assertEqual(w.img_states[src].phase, "failed")
        recycle.assert_not_called()

    def test_single_frame_export_keeps_multiframe_and_motion_originals(self):
        from app.core.livephoto import build_motion_photo

        ff = self.media_env()
        w = self.win
        w._set_mode(1)
        photo = self.root / "照片.jpg"
        video = self.root / "视频.mp4"
        im = Image.new("RGB", (160, 120), "navy")
        im.save(photo)
        subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:d=0.4",
                        "-c:v", "libx264", str(video)], check=True)
        motion, _ = build_motion_photo(photo, video, self.root / "实况.jpg")
        pages = self.root / "多页.tiff"
        im.save(pages, save_all=True, append_images=[Image.new("RGB", im.size, "red")])
        self.drop(motion, pages)
        self.wait_for(lambda: len(w.img_cache) == 2)
        w.img_fmt_chips.button("png").click()
        with patch.object(QFile, "moveToTrash", return_value=True) as recycle:
            folder = self.export_to(trash_original=True)
        self.assertEqual(len(list(folder.glob("*.png"))), 2)
        recycle.assert_not_called()
        self.assertIn("原文件", w.stats_label.text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
