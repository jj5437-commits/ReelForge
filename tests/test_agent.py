"""AI导演托管测试：mock 调度模型按剧本调工具，验证全流程闭环。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import agent


def tool_call(name, args, cid="c1"):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": name,
                                         "arguments": json.dumps(args)}}]}


SHOTS = {"title": "测试剧", "logline": "猫偷鱼干", "characters": [],
         "shots": [{"id": "S01", "duration_sec": 5, "scene": "天台",
                    "dialogue": "", "speaker": "", "first_frame": "橘猫",
                    "last_frame": "橘猫叼鱼干", "model": "h3", "subtitle": "",
                    "mouth": "closed", "notes": ""}],
         "polyphone_check": [], "ending_line": "金句"}


class DirectorLoopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pdir = Path(self.tmp.name) / "proj"
        self.config = {"llm": {"api_key": "k", "model": "m"},
                       "agent": {"max_steps": 10}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_loop_to_finish(self):
        script = [
            tool_call("make_storyboard", {"logline": "猫偷鱼干"}),
            tool_call("run_stage", {"stage": "all"}),
            tool_call("inspect_frames", {"target": "output"}),
            tool_call("qc_check", {}),
            tool_call("finish", {"summary": "成片完成", "success": True}),
        ]
        director = agent.Director(self.pdir, self.config)
        with mock.patch.object(director.client, "chat_raw",
                               side_effect=script), \
                mock.patch.object(agent, "generate_storyboard",
                                  return_value=dict(SHOTS)), \
                mock.patch.object(agent, "run_project",
                                  return_value={"failed": [], "done": ["x"],
                                                "skipped": [],
                                                "output": "/tmp/out.mp4",
                                                "qc": {"passed": True}}), \
                mock.patch.object(director, "tool_inspect_frames",
                                  return_value={"ok": True, "review": {}}), \
                mock.patch.object(agent, "run_qc",
                                  return_value={"passed": True,
                                                "report": "qc/qc_report.md"}):
            result = director.run("猫偷鱼干")
        self.assertTrue(result["success"])
        self.assertEqual(result["summary"], "成片完成")
        self.assertTrue((self.pdir / "shots.json").is_file())
        log = (self.pdir / "agent_log.jsonl").read_text(encoding="utf-8")
        self.assertIn("finish", log)

    def test_fix_round_limit(self):
        director = agent.Director(self.pdir, self.config)
        (self.pdir / "shots.json").write_text(
            json.dumps(SHOTS, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(director, "tool_run_stage",
                               return_value={"ok": True}):
            for _ in range(2):
                r = director.tool_regenerate_shot("S01", "脸糊改近景")
                self.assertTrue(r["ok"])
            r = director.tool_regenerate_shot("S01", "再改")
            self.assertFalse(r["ok"])
            self.assertIn("上限", r["error"])

    def test_agent_config_inherits_llm(self):
        cfg = agent.agent_config(
            {"llm": {"api_key": "k", "base_url": "https://x/v1",
                     "model": "deepseek-chat"},
             "agent": {"vision_model": "doubao-vision"}})
        self.assertEqual(cfg["api_key"], "k")
        self.assertEqual(cfg["model"], "deepseek-chat")
        self.assertEqual(cfg["vision_model"], "doubao-vision")
        self.assertEqual(cfg["max_steps"], 40)


if __name__ == "__main__":
    unittest.main()
