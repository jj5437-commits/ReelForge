"""真跑测试：ffmpeg 合成素材 → compose + qc；mock ComfyUI；断点续跑；dry-run。

运行：python -m unittest discover -s tests -v   （在工程根）
不连接台式机 8188/8189，ComfyUI 一律本地 mock。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.comfy_client import ComfyClient, fill_workflow  # noqa: E402
from pipeline.compose import compose_project, detect_cjk_font, probe_duration  # noqa: E402
from pipeline.config import load_config  # noqa: E402
from pipeline.qc import detect_black, detect_silence, run_qc  # noqa: E402
from pipeline.runner import run_project  # noqa: E402
from pipeline.state import ensure_shot, load_state, save_state  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
HAS_CJK = bool(detect_cjk_font(load_config(quiet=True))[0])


def make_clip(path: Path, dur: float = 2.0, freq: int = 440,
              black: bool = False, silent: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    video = f"color=c=black:s=640x360:r=25:d={dur}" if black \
        else f"testsrc=size=640x360:rate=25:duration={dur}"
    audio = "anullsrc=channel_layout=stereo:sample_rate=44100" if silent \
        else f"sine=frequency={freq}:sample_rate=44100"
    subprocess.run(
        [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", video,
         "-f", "lavfi", "-i", audio, "-t", str(dur),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        check=True, capture_output=True, text=True)


def make_project(base: Path) -> Path:
    pdir = base / "demo"
    (pdir / "assets").mkdir(parents=True)
    sub2 = "中文子幕测试" if HAS_CJK else "Chinese subtitle fallback"
    shots = {
        "title": "测试短剧", "logline": "demo",
        "characters": [{"name": "阿橘", "desc": "橘猫", "voice": "A",
                        "ref_image": "assets/aju.png"}],
        "shots": [
            {"id": "S01", "duration_sec": 2, "scene": "天台", "dialogue": "hi",
             "speaker": "阿橘", "first_frame": "cat on roof", "last_frame": "",
             "model": "meitu", "subtitle": "Hello rooftop",
             "subtitle_pos": "bottom", "mouth": "speaking", "notes": ""},
            {"id": "S02", "duration_sec": 2, "scene": "远景", "dialogue": "",
             "speaker": "", "first_frame": "wide shot", "last_frame": "",
             "model": "h3", "subtitle": sub2,
             "subtitle_pos": "mid_right", "mouth": "none", "notes": ""},
            {"id": "S03", "duration_sec": 2, "scene": "收尾", "dialogue": "bye",
             "speaker": "阿橘", "first_frame": "cat waves", "last_frame": "",
             "model": "meitu", "subtitle": "Bye now",
             "subtitle_pos": "bottom_left", "mouth": "speaking", "notes": ""},
        ],
        "polyphone_check": [], "ending_line": "明天见",
    }
    (pdir / "shots.json").write_text(json.dumps(shots, ensure_ascii=False),
                                     encoding="utf-8")
    for i, sid in enumerate(("S01", "S02", "S03")):
        make_clip(pdir / "clips" / f"{sid}.mp4", freq=440 + i * 110)
    return pdir


def test_config(base: Path) -> dict:
    cfg = load_config(quiet=True)
    cfg.update({"output_width": 640, "output_height": 360, "fps": 25,
                "workflows_dir": str(base / "workflows")})
    (base / "workflows").mkdir(exist_ok=True)
    return cfg


@unittest.skipUnless(FFMPEG, "需要 ffmpeg")
class ComposeQcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pipeline-test-"))
        self.pdir = make_project(self.tmp)
        self.cfg = test_config(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_compose_and_qc(self):
        out = compose_project(self.pdir, self.cfg)
        self.assertTrue(out.is_file())
        self.assertEqual(out.name, "测试短剧.mp4")
        dur = probe_duration(out)
        self.assertIsNotNone(dur)
        self.assertAlmostEqual(dur, 6.0, delta=1.0)
        # 修复版不覆盖旧名
        out2 = compose_project(self.pdir, self.cfg)
        self.assertEqual(out2.name, "测试短剧-v2.mp4")

        state = load_state(self.pdir)
        state["output"] = str(out2)
        save_state(self.pdir, state)
        result = run_qc(self.pdir, self.cfg)
        self.assertTrue(Path(result["report"]).is_file())
        self.assertTrue(Path(result["contact_sheet"]).is_file())
        by_name = {c["name"]: c["status"] for c in result["checks"]}
        self.assertEqual(by_name["时长核对"], "PASS")
        self.assertEqual(by_name["逐镜联系表"], "PASS")
        self.assertEqual(by_name["黑帧扫描"], "PASS")

    def test_black_and_silence_detection(self):
        bad = self.tmp / "bad.mp4"
        make_clip(bad, dur=3.0, black=True, silent=True)
        self.assertTrue(detect_black(bad), "应检出故意插入的黑帧段")
        self.assertTrue(detect_silence(bad), "应检出故意插入的静音段")

    def test_upscale_fallback_and_resume(self):
        # 无 seedvr2 模板 → ffmpeg lanczos 降级 + state 标注
        summary = run_project(self.pdir, self.cfg, stage="upscale")
        self.assertEqual(summary["failed"], [])
        for sid in ("S01", "S02", "S03"):
            self.assertTrue((self.pdir / "clips_up" / f"{sid}.mp4").is_file())
        state = load_state(self.pdir)
        self.assertIn("非SeedVR2降级",
                      state["shots"]["S01"].get("upscale_note", ""))
        # 断点续跑：done 镜全部跳过
        summary2 = run_project(self.pdir, self.cfg, stage="upscale")
        self.assertEqual(len(summary2["skipped"]), 3)
        self.assertEqual(summary2["done"], [])

    def test_keyframe_resume_skips_done_without_service(self):
        kf = self.pdir / "keyframes" / "S01_first.png"
        kf.parent.mkdir(parents=True)
        kf.write_bytes(b"\x89PNG fake")
        state = load_state(self.pdir)
        ensure_shot(state, "S01")["keyframe"] = "done"
        save_state(self.pdir, state)
        summary = run_project(self.pdir, self.cfg, stage="keyframes",
                              shot_filter="S01")
        self.assertEqual(summary["skipped"], ["keyframes:S01"])
        self.assertEqual(summary["failed"], [])

    def test_keyframe_missing_ref_errors_clearly(self):
        # 无定妆照文件 → 明确报错提示补定妆照，不编造文生图
        summary = run_project(self.pdir, self.cfg, stage="keyframes",
                              shot_filter="S02")
        self.assertTrue(summary["failed"])
        self.assertIn("定妆照", summary["failed"][0])
        state = load_state(self.pdir)
        self.assertEqual(state["shots"]["S02"]["keyframe"], "failed")

    def test_dry_run_cli(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        proc = subprocess.run(
            [sys.executable, "-m", "pipeline.runner", str(self.pdir),
             "--stage", "all", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[dry-run]", proc.stdout)
        self.assertIn("S01", proc.stdout)
        self.assertFalse((self.pdir / "state.json").exists(),
                         "dry-run 不应写 state")


class FillWorkflowTest(unittest.TestCase):
    def test_typed_and_embedded(self):
        template = {"1": {"inputs": {"seed": "{{SEED}}", "w": "{{WIDTH}}",
                                     "text": "a {{PROMPT}} b",
                                     "img": "{{REF_IMAGE}}"}},
                    "2": {"inputs": {"frames": "{{FRAMES}}"}}}
        filled = fill_workflow(template, {"SEED": 42, "WIDTH": 1280,
                                          "PROMPT": "cat", "FRAMES": 150,
                                          "REF_IMAGE": "aju.png"})
        self.assertEqual(filled["1"]["inputs"]["seed"], 42)
        self.assertIsInstance(filled["1"]["inputs"]["w"], int)
        self.assertEqual(filled["1"]["inputs"]["text"], "a cat b")
        self.assertEqual(filled["2"]["inputs"]["frames"], 150)
        self.assertEqual(template["1"]["inputs"]["seed"], "{{SEED}}",
                         "原模板不被修改")


class MockComfyTest(unittest.TestCase):
    """本地 mock HTTP 模拟 /upload/image /prompt /history /view。"""

    def test_upload_submit_wait_download(self):
        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # 静音
                pass

            def _send(self, body: bytes, ctype="application/json"):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                if self.path == "/upload/image":
                    seen["upload"] = body
                    self._send(json.dumps(
                        {"name": "aju.png", "subfolder": "", "type": "input"}
                    ).encode())
                elif self.path == "/prompt":
                    seen["prompt"] = json.loads(body)
                    self._send(json.dumps({"prompt_id": "pid-1"}).encode())
                else:
                    self.send_error(404)

            def do_GET(self):
                if self.path == "/history/pid-1":
                    self._send(json.dumps({"pid-1": {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {"9": {"images": [
                            {"filename": "out_0001.png", "subfolder": "",
                             "type": "output"}]}},
                    }}).encode())
                elif self.path.startswith("/view?"):
                    self._send(b"\x89PNG mock-bytes", "image/png")
                else:
                    self.send_error(404)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            tmp = Path(tempfile.mkdtemp(prefix="mock-comfy-"))
            ref = tmp / "aju.png"
            ref.write_bytes(b"\x89PNG fake")
            client = ComfyClient(f"http://127.0.0.1:{server.server_port}")
            self.assertEqual(client.upload_image(ref), "aju.png")
            saved = client.run_workflow({"1": {"class_type": "X"}},
                                        tmp / "out", prefix="S01_first",
                                        timeout_sec=10, poll_sec=0.05)
            self.assertEqual(saved[0].name, "S01_first.png")
            self.assertIn(b"mock-bytes", saved[0].read_bytes())
            self.assertIn("prompt", seen["prompt"])
        finally:
            server.shutdown()

    def test_unreachable_error_hint(self):
        client = ComfyClient("http://127.0.0.1:8188", http_timeout=2)
        # 本机 8188 无服务时应给清晰提示；若恰好有服务则跳过断言
        try:
            client.submit({"1": {}})
        except Exception as exc:  # noqa: BLE001
            self.assertIn("8188", str(exc))


if __name__ == "__main__":
    unittest.main(verbosity=2)
