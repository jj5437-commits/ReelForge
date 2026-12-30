"""水印可设置：自定义文字 / 留空无水印 / 界面保存写入 config.json。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.compose import compose_project  # noqa: E402
from pipeline.webui import _App  # noqa: E402
from tests.test_runner import make_project, test_config  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


@unittest.skipUnless(FFMPEG, "需要 ffmpeg")
class WatermarkComposeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wm-test-"))
        self.pdir = make_project(self.tmp)
        self.cfg = test_config(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_custom_watermark(self):
        self.cfg["watermark_text"] = "我的频道·2026"
        out = compose_project(self.pdir, self.cfg)
        self.assertTrue(out.is_file())

    def test_empty_watermark_means_none(self):
        self.cfg["watermark_text"] = ""
        out = compose_project(self.pdir, self.cfg)
        self.assertTrue(out.is_file())


class WatermarkSaveTest(unittest.TestCase):
    def test_save_preserves_other_config(self):
        tmp = Path(tempfile.mkdtemp(prefix="wm-cfg-"))
        try:
            cfg_path = tmp / "config.json"
            cfg_path.write_text(json.dumps(
                {"llm": {"api_key": "keep-me"}, "watermark_text": "旧水印"},
                ensure_ascii=False), encoding="utf-8")
            app = _App(config={"_config_path": str(cfg_path),
                               "projects_dir": "projects",
                               "watermark_text": "旧水印"}, root=tmp)
            self.assertEqual(app.save_watermark(" 新水印 "), "新水印")
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["watermark_text"], "新水印")
            self.assertEqual(data["llm"]["api_key"], "keep-me")
            self.assertEqual(app.save_watermark(""), "")
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["watermark_text"], "")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
