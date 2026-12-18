"""真实 FFmpeg 文件级回归。只在独立的临时目录里生成、修改测试素材。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import ai, encoder, image
from app.core.media import probe_media
from app.core.queue_files import RecycleRequest, file_stamp
from app.core.probe import _find_tool


class Integrity(unittest.TestCase):
    def setUp(self):
        self.ff = _find_tool("ffmpeg")
        if not self.ff or not _find_tool("ffprobe"):
            self.skipTest("需要 FFmpeg 与 ffprobe")
        temp = tempfile.TemporaryDirectory(prefix="ZZBox 媒体 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def execute(self, cmd):
        result = subprocess.run(cmd, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace")[-600:])

    def convert(self, src, fmt, **options):
        info = image.probe_image(src)
        self.assertTrue(info.ok, info.error)
        settings = image.ImageSettings(fmt=fmt, scale=0, **options)
        steps, out, error = image.build_compress_steps(self.ff, src, settings, info)
        self.assertFalse(error)
        for cmd in steps:
            self.execute(cmd)
        with Image.open(out) as result:
            result.load()
            return result.copy()

    def test_transparent_png_to_white_jpeg(self):
        src = self.root / "透明.png"
        im = Image.new("RGBA", (120, 60), (0, 0, 0, 0))
        im.paste((255, 0, 0, 128), (40, 0, 80, 60))
        im.paste((0, 255, 0, 255), (80, 0, 120, 60))
        im.save(src)
        result = self.convert(src, "jpg", quality=100)
        for x, expected in ((20, (255, 255, 255)), (60, (255, 127, 127)), (100, (0, 255, 0))):
            actual = result.getpixel((x, 30))
            self.assertLess(max(abs(a-b) for a, b in zip(actual, expected)), 7, actual)

    def test_image_dimensions_and_alpha(self):
        for size in ((81, 55), (1, 1), (2, 3)):
            with self.subTest(size=size):
                src = self.root / "奇数宽高.png"
                Image.new("RGBA", size, (34, 120, 220, 128)).save(src)
                result = self.convert(src, "keep")
                self.assertEqual(result.size, size)
                self.assertEqual(result.getpixel((0, 0)), (34, 120, 220, 128))

    def test_phone_exif_orientation(self):
        src = self.root / "手机照片.jpg"
        im = Image.new("RGB", (100, 60), "blue")
        im.paste("red", (0, 0, 50, 60))
        exif = Image.Exif()
        exif[274] = 6
        im.save(src, exif=exif, quality=97)
        info = image.probe_image(src)
        result = self.convert(src, "png")
        self.assertEqual((info.view_size, result.size), ((60, 100), (60, 100)))
        self.assertGreater(result.getpixel((30, 15))[0], 225)

    def make_movie(self, name="素材.mp4", *, audio=True):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        cmd = [self.ff, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=12:d=1"]
        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=480:duration=1", "-c:a", "aac"]
        self.execute(cmd + ["-c:v", "libx264", "-preset", "ultrafast", str(p)])
        return p

    def test_rotated_video_size_and_custom_aspect(self):
        src = self.make_movie()
        rotated = self.root / "竖屏.mp4"
        self.execute([self.ff, "-v", "error", "-display_rotation:v:0", "90", "-i", str(src),
                      "-c", "copy", str(rotated)])
        info = probe_media(rotated)
        self.assertEqual((info.display_width, info.display_height), (360, 640))
        opts = encoder.EncodeSettings(backend="cpu", encoder="h264", scale_percent=0,
                                      custom_w=300, custom_h=300)
        built = encoder.build_command(info, opts, self.ff)
        self.execute(built.cmd)
        got = probe_media(built.output)
        self.assertTrue(got.audio)
        self.assertEqual((got.display_width, got.display_height), (300, 300))
        with self.subTest("显示宽高比"):
            sar = subprocess.check_output([_find_tool("ffprobe"), "-v", "error", "-select_streams",
                "V:0", "-show_entries", "stream=sample_aspect_ratio", "-of", "csv=p=0", built.output])
            self.assertEqual(sar.strip(), b"1:1")
        with self.subTest("AI 竖屏"):
            self.assertEqual(ai.output_size(info, ai.AiSettings(scale=2)), (720, 1280))

    def test_ai_cleanup_skips_unrelated_output_folders(self):
        folder = self.root / "zzbox_ai_20250928"
        folder.mkdir()
        src = folder / "keep.png"
        Image.new("RGB", (17, 19), "green").save(src)
        os.utime(folder, (1, 1))
        ai.sweep_stale(self.root)
        self.assertTrue(src.exists())

    def test_ai_cleanup_only_after_release(self):
        folder = self.root / "zzbox_ai_sample"
        folder.mkdir()
        lock = ai.lock_workspace(folder)
        self.assertIsNotNone(lock)
        try:
            os.utime(folder, (1, 1))
            self.assertEqual(ai.sweep_stale(self.root), 0)
            self.assertTrue(folder.exists())
        finally:
            lock.unlock()
        os.utime(folder, (1, 1))
        self.assertEqual(ai.sweep_stale(self.root), 1)
        self.assertFalse(folder.exists())

    def test_no_recycle_for_corrupt_or_much_shorter_output(self):
        src = self.make_movie()
        short = self.root / "truncated.mp4"
        self.execute([self.ff, "-v", "error", "-i", str(src), "-t", "0.5", "-c:v", "libx264", str(short)])
        with self.subTest("短片也不能少了一半"):
            self.assertIsNone(RecycleRequest(src, file_stamp(src), short, 1).verify())
        damaged = self.root / "damaged.mp4"
        data = bytearray(src.read_bytes())
        pos = data.index(b"mdat") + 4
        data[pos:pos+2000] = bytes(2000)
        damaged.write_bytes(data)
        self.assertTrue(probe_media(damaged).ok, "损坏帧仍有合法的容器头")
        with self.subTest("损坏帧"):
            self.assertIsNone(RecycleRequest(src, file_stamp(src), damaged, 1).verify())

    def test_audio_cannot_mask_missing_video_frames(self):
        src = self.make_movie()
        for ext in ("mp4", "mov", "mkv"):
            with self.subTest(ext=ext):
                out = self.root / f"missing-video-tail.{ext}"
                self.execute([self.ff, "-v", "error", "-i", str(src), "-vf", "trim=end=0.25",
                              "-c:v", "libx264", "-c:a", "copy", str(out)])
                self.assertGreaterEqual(probe_media(out).duration, 1)
                self.assertIsNone(RecycleRequest(src, file_stamp(src), out, 1).verify())

    def test_complete_video_and_audio_accepted_in_each_container(self):
        src = self.make_movie()
        for ext in ("mp4", "mov", "mkv"):
            with self.subTest(ext=ext):
                out = self.root / f"complete.{ext}"
                self.execute([self.ff, "-v", "error", "-i", str(src), "-c", "copy", str(out)])
                req = RecycleRequest(src, file_stamp(src), out, 1, (640, 360), 1)
                self.assertEqual(req.verify(), file_stamp(out))

    def test_missing_audio_prevents_video_recycle(self):
        src = self.make_movie()
        out = self.root / "silent.mp4"
        self.execute([self.ff, "-v", "error", "-i", str(src), "-an", "-c:v", "copy", str(out)])
        self.assertIsNone(RecycleRequest(src, file_stamp(src), out, 1, (640, 360), 1).verify())
        self.assertEqual(RecycleRequest(src, file_stamp(src), out, 1, (640, 360), 0).verify(), file_stamp(out))

    def test_ai_interpolation_label_is_factor_not_fps(self):
        src = self.root / "片子.mp4"
        opts = ai.AiSettings(interp=2, scale=2)
        out = ai.make_output_path(src, opts, out_size=(1280, 720))
        self.assertIn("720p", out.stem)
        self.assertIn("fps2x", out.stem)


if __name__ == "__main__":
    unittest.main(verbosity=2)
