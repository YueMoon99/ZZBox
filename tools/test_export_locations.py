"""批量导出：真实保存对话框、原目录分流和同名保护。"""
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import test_media_queue as media
else:
    import test_media_queue as media

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QPushButton, QStyle, QStyleOptionButton

from app.ui import style
from app.ui.export_dialog import ExportDialog


class ExportLocations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        media.QueueTests.setUpClass()

    def setUp(self):
        self.q = media.QueueTests()
        self.addCleanup(self.q.doCleanups)
        self.q.setUp()
        self.root = self.q.root
        self.enterContext(patch.object(ExportDialog, '_last_dir', ''))
        self.enterContext(patch.object(ExportDialog, '_last_subdir', False))
        self.enterContext(patch.object(ExportDialog, '_last_fmt', {}))

    def source_option(self, dlg):
        options = [box for box in dlg.findChildren(QCheckBox)
                   if box.text() == '导出到原文件夹' and box.isVisibleTo(dlg)]
        self.assertEqual(len(options), 1, '批量导出缺少原文件夹选项')
        return options[0]

    def test_toggle_source_folder_and_restore_previous_choice(self):
        for mode in ('video', 'image', 'gif'):
            with self.subTest(mode=mode):
                path = self.root / '不应创建'
                dlg = ExportDialog(mode=mode, initial_dir=str(path))
                dlg.set_file_count(3)
                box = self.source_option(dlg)
                browse = next(b for b in dlg.findChildren(QPushButton) if b.text() == '浏览…')
                self.assertFalse(box.isChecked())
                dlg.subdir_check.setChecked(True)
                box.click()
                self.assertFalse(dlg.dir_edit.isEnabled() or browse.isEnabled())
                self.assertFalse(dlg.subdir_check.isEnabled() or dlg.subdir_check.isChecked())
                self.assertIn('原文件夹', dlg.hint.text())
                self.assertNotIn(path.name, dlg.hint.text())
                self.assertTrue(dlg.trash_check.isEnabled())
                self.assertFalse(dlg.trash_check.isChecked())
                box.click()
                self.assertTrue(dlg.dir_edit.isEnabled() and browse.isEnabled())
                self.assertEqual(dlg.dir_edit.text(), str(path))
                self.assertTrue(dlg.subdir_check.isEnabled() and dlg.subdir_check.isChecked())
                box.click()
                dlg._accept()
                choice = dlg.chosen()
                assert choice is not None
                self.assertIsNone(choice.out_dir)
                self.assertFalse(choice.subdir)
                self.assertFalse(path.exists())
                self.assertEqual(ExportDialog._last_dir, '')
                dlg.set_file_count(1)
                self.assertFalse(box.isVisibleTo(dlg) or box.isChecked())
                self.assertTrue(dlg.dir_edit.isEnabled())

    def run_in_source_folders(self, fmt=''):
        w = self.q.win
        unused = self.root / '不应使用的自定义目录'
        w.out_dir.setText(str(unused))

        def confirm(dlg):
            if fmt:
                dlg.fmt_box.setCurrentIndex(dlg.fmt_box.findData(fmt))
            self.source_option(dlg).click()
            dlg._accept()
            return dlg.result()

        with patch.object(ExportDialog, 'exec', confirm):
            w._start()
        self.q.wait_for(lambda: not w._busy(), timeout=25)
        self.assertFalse(unused.exists())
        self.assertEqual(w.out_dir.text(), str(unused))

    def test_same_name_images_in_nested_folders(self):
        self.q.media_env()
        w = self.q.win
        w._set_mode(1)
        folders = (self.root, self.root / '第二层' / '第三层')
        folders[1].mkdir(parents=True)
        sources = [folder / '图.png' for folder in folders]
        before = []
        for i, src in enumerate(sources):
            Image.new('RGB', (80 + 20 * i, 60), 'green').save(src)
            before.append(src.read_bytes())
        self.q.drop(self.root)
        self.q.wait_for(lambda: len(w.img_cache) == 2)
        existing = self.root / '图_压缩.png'
        existing.write_bytes(b'keep')
        self.run_in_source_folders()
        self.assertEqual(existing.read_bytes(), b'keep')
        for i, src in enumerate(sources):
            self.assertEqual(src.read_bytes(), before[i])
            files = [p for p in src.parent.glob('*.png') if p not in (src, existing)]
            self.assertEqual(len(files), 1)
            with Image.open(files[0]) as im:
                self.assertEqual(im.width, 80 + 20 * i)
            self.assertFalse(list(src.parent.glob('.zzbox-*')))

    def test_video_and_gif_go_next_to_each_clip(self):
        ff = self.q.media_env()
        w = self.q.win
        sub = self.root / '子目录'
        sub.mkdir()
        src = self.root / '片.mp4'
        subprocess.run([ff, '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=s=640x360:r=10:d=0.6', '-c:v', 'libx264', str(src)], check=True)
        shutil.copy2(src, sub / src.name)
        self.q.drop(self.root)
        self.q.wait_for(lambda: len(w.media_cache) == 2)
        w.enc_chips.button('h264').click()
        w.table.selectRow(0)
        w.scale_chips.button('50').click()
        self.run_in_source_folders('mkv')
        w.tabs.setCurrentIndex(2)
        self.run_in_source_folders('gif')
        for folder, width in zip((self.root, sub), (320, 640)):
            videos = list(folder.glob('*.mkv'))
            self.assertEqual(len(videos), 1)
            self.assertEqual(media.probe_media(videos[0]).width, width)
            self.assertTrue(media.probe_media(folder / '片_gif.gif').ok)
            self.assertTrue((folder / src.name).is_file())

    def test_ai_plans_reserve_names_per_folder(self):
        w = self.q.win
        w.env = media.EnvInfo(ffmpeg='ffmpeg')
        w.engines = {'esrgan': media.AiEngine('esrgan', '测试', 'engine', models=['realesr-animevideov3'])}
        sources = [self.root / d / '同名.mp4' for d in ('a', 'b')]
        for src in sources:
            src.parent.mkdir()
            src.touch()
        with patch('app.ui.main_window.probe_media', side_effect=lambda p: media.MediaInfo(
                str(p), width=320, height=180, fps=25, duration=1)):
            self.q.drop(self.root)
            self.q.wait_for(lambda: len(w.media_cache) == 2)
        w.tabs.setCurrentIndex(1)
        w.ai_model_chips.button('anime').click()
        unused = self.root / '未选择'
        w.out_dir.setText(str(unused))
        with patch.object(ExportDialog, 'get_choice', return_value=media.ExportChoice(None, '', 'mp4', False)), \
             patch.object(media.QMessageBox, 'question', return_value=media.QMessageBox.Yes), \
             patch.object(w.ai_runner, 'start'):
            w._start()
        try:
            self.assertIsNotNone(w._ai_cur, [st.tip for st in w.states.values()])
            files = [Path(j['plan'].output) for j in (w._ai_cur, *w._ai_jobs)]
            self.assertEqual([f.parent for f in files], [src.parent for src in sources])
            self.assertEqual(files[0].name, files[1].name)
            self.assertFalse(unused.exists())
        finally:
            w._finish_ai()

    def test_checkmarks_are_white_on_blue_and_disabled_field_is_gray(self):
        dlg = ExportDialog(mode='image', initial_dir=str(self.root))
        dlg.setStyleSheet(style.build_qss() + dlg.styleSheet())
        dlg.set_file_count(3)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        self.addCleanup(dlg.reject)
        self.q.app.processEvents()

        def sample():
            return dlg.dir_edit.grab().toImage().pixelColor(5, 5)

        active = sample()
        for box in (dlg.subdir_check, dlg.trash_check, self.source_option(dlg)):
            box.click()
            self.q.app.processEvents()
            option = QStyleOptionButton()
            box.initStyleOption(option)
            rect = box.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, box)
            image = box.grab(rect).toImage()
            colors = [image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height())]
            self.assertGreater(sum(c.blue() - c.red() > 80 for c in colors), len(colors) / 3)
            self.assertGreater(sum(min(c.getRgb()[:3]) > 240 for c in colors), 6)
        gray = sample()
        self.assertGreater(gray.lightness(), active.lightness() + 10)
        self.assertLess(gray.saturation(), 60)

    def test_pdf_batches_use_original_folders_not_staging(self):
        from app.core.pdf import PageRef, probe_pdf
        from app.ui.main_window import PdfItem

        w = self.q.win
        w._set_mode(2)
        stage = self.root / '暂存'
        stage.mkdir()
        originals = [self.root / d / '扫描.png' for d in ('甲', '乙')]
        for i, source in enumerate(originals):
            source.parent.mkdir()
            Image.new('RGB', (100, 80), 'blue').save(source)
            ref = PageRef(str(source), kind='image')
            item = PdfItem(str(i), ref)
            if i == 0:
                tmp = stage / 'temporary.png'
                Image.new('RGB', (100, 80), 'red').save(tmp)
                item.origin_src = ref.src
                ref.src = item.staged = str(tmp)
            w.pdf_items.append(item)
            w.pdf_by_uid[item.uid] = item
        prior = [s.read_bytes() for s in originals]
        self.run_in_source_folders('png')
        for i, src in enumerate(originals):
            self.assertEqual(src.read_bytes(), prior[i])
            with Image.open(src.with_name('扫描(2).png')) as result:
                self.assertEqual(result.convert('RGB').getpixel((5, 5)), ((255, 0, 0), (0, 0, 255))[i])
        self.run_in_source_folders('pdf_many')
        for src in originals:
            docs = list(src.parent.glob('扫描_*.pdf'))
            self.assertEqual(len(docs), 1)
            self.assertEqual(probe_pdf(docs[0]).pages, 1)
        self.assertEqual([p.name for p in stage.iterdir()], ['temporary.png'])

    def test_pdf_merge_restores_shared_directory(self):
        dlg = ExportDialog(mode='pdf', initial_dir=str(self.root))
        dlg.set_file_count(3)
        dlg.fmt_box.setCurrentIndex(dlg.fmt_box.findData('jpg'))
        box = self.source_option(dlg)
        box.click()
        self.assertFalse(dlg.dir_edit.isEnabled())
        dlg.fmt_box.setCurrentIndex(dlg.fmt_box.findData('pdf_one'))
        self.assertFalse(box.isChecked() or box.isVisibleTo(dlg))
        self.assertTrue(dlg.dir_edit.isEnabled())
        dlg._accept()
        choice = dlg.chosen()
        assert choice is not None
        self.assertEqual(choice.out_dir, self.root)

    def test_disabled_blank_location_and_nested_folder_preference(self):
        dlg = ExportDialog(mode='image', initial_dir=str(self.root / 'ZZbox output.2026.01.01.12.00'))
        dlg.set_file_count(2)
        box = self.source_option(dlg)
        self.assertFalse(dlg.subdir_check.isEnabled())
        box.click()
        box.click()
        self.assertFalse(dlg.subdir_check.isEnabled())
        dlg.dir_edit.clear()
        box.click()
        dlg._accept()
        choice = dlg.chosen()
        assert choice is not None
        self.assertIsNone(choice.out_dir)

    def test_unwritable_image_folder_does_not_redirect_or_recycle(self):
        self.q.media_env()
        w = self.q.win
        w._set_mode(1)
        sources = [self.root / d / 'a.png' for d in ('a', 'b')]
        for src in sources:
            src.parent.mkdir()
            Image.new('RGB', (80, 60), 'green').save(src)
        self.q.drop(self.root)
        self.q.wait_for(lambda: len(w.img_cache) == 2)
        from app.core.queue_files import PendingOutput

        def stage(out):
            if out.parent == sources[0].parent:
                raise PermissionError('read only')
            return PendingOutput(out)

        choice = media.ExportChoice(None, '', '', False, True)
        with patch.object(ExportDialog, 'get_choice', return_value=choice), \
             patch('app.ui.main_window.PendingOutput', side_effect=stage), \
             patch.object(media.QFile, 'moveToTrash', return_value=False) as trash:
            w._start()
            self.q.wait_for(lambda: not w._busy(), timeout=25)
        trash.assert_called_once()
        self.assertEqual(Path(trash.call_args.args[0]).parent.parent, sources[1].parent)
        self.assertTrue(all(s.is_file() for s in sources))
        self.assertFalse(list(sources[0].parent.glob('*压缩*')))
        self.assertEqual(len(list(sources[1].parent.glob('*压缩*'))), 1)

    def test_shared_folder_pdf_batch_never_reuses_existing_name(self):
        from app.core.pdf import PageRef

        w = self.q.win
        dest = self.root / '合并目录'
        dest.mkdir()
        existing = dest / '同名_整理_固定.pdf'
        existing.write_bytes(b'keep')
        w.out_dir.setText(str(dest))
        refs = [PageRef(str(self.root / d / '同名.pdf')) for d in ('a', 'b')]
        with patch.object(w, '_pdf_stamp', return_value='固定'), \
             patch.object(w, '_pdf_start_batch_pdf') as start:
            w._pdf_run_pdf_many(refs, prefix='整理')
        files = [job[2] for job in start.call_args.args[0]]
        self.assertNotIn(existing, files)
        self.assertEqual(len(set(files)), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
