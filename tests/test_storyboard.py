"""分镜生成 + 校验 + WebUI 冒烟测试（本地 mock LLM，零外网）。

运行（工程根目录）：python -m unittest tests.test_storyboard -v
或：python -m unittest discover -s tests -v
"""

import copy
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.llm_client import LLMClient, LLMError
from pipeline.storyboard import StoryboardError, generate_storyboard, parse_storyboard_json
from pipeline.validate import normalize_shots, validate_shots
from pipeline import webui


def good_shots():
    return {
        "title": "跳跳赔罪记",
        "logline": "跳跳偷吃鱼干被抓包，用小花赔罪",
        "characters": [
            {"name": "跳跳", "desc": "狸花猫，脖子上挂红色小铃铛",
             "voice": "活泼少年音", "ref_image": ""},
            {"name": "花姐", "desc": "玳瑁三花猫，戴红色小围巾",
             "voice": "温柔女声", "ref_image": ""},
        ],
        "shots": [
            {"id": "S01", "duration_sec": 6, "scene": "天台，跳跳蹑手蹑脚走向鱼干碗",
             "dialogue": "", "speaker": "", "first_frame": "跳跳在画面左侧探头",
             "last_frame": "跳跳爪子搭上碗边", "model": "h3", "subtitle": "",
             "subtitle_pos": "bottom", "mouth": "closed", "notes": ""},
            {"id": "S02", "duration_sec": 7, "scene": "花姐近景质问，跳跳低头",
             "dialogue": "我的鱼干，是不是你吃的？", "speaker": "花姐",
             "first_frame": "花姐居中近景，眉头皱起", "last_frame": "花姐盯着跳跳",
             "model": "meitu", "subtitle": "我的鱼干，是不是你吃的？",
             "subtitle_pos": "mid_left", "mouth": "speaking", "notes": ""},
        ],
        "polyphone_check": ["长：zhǎng，长大"],
        "ending_line": "偷吃一时爽，赔罪一朵花。",
    }


def bad_shots():
    """缺 ending_line + 有台词却分配 h3。"""
    data = good_shots()
    del data["ending_line"]
    data["shots"][1]["model"] = "h3"
    return data


class MockLLM:
    """本地 mock OpenAI 兼容服务：按队列返回预设 content，记录请求。"""

    def __init__(self, contents, status=200):
        self.contents = list(contents)
        self.status = status
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({
                    "path": self.path, "body": body,
                    "auth": self.headers.get("Authorization"),
                })
                if outer.status != 200:
                    payload = json.dumps(
                        {"error": {"message": "mock error"}}).encode()
                    self.send_response(outer.status)
                else:
                    content = (outer.contents.pop(0) if outer.contents
                               else json.dumps(good_shots(), ensure_ascii=False))
                    payload = json.dumps({
                        "choices": [{"message": {"role": "assistant",
                                                 "content": content}}]
                    }, ensure_ascii=False).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def config(self, **llm_over):
        llm = {"base_url": self.base_url, "api_key": "test-key",
               "model": "mock-model", "max_rewrite": 3, "temperature": 0.7}
        llm.update(llm_over)
        return {"llm": llm}


class TestGenerateStoryboard(unittest.TestCase):
    def test_ok_first_try(self):
        with MockLLM([json.dumps(good_shots(), ensure_ascii=False)]) as mock:
            data = generate_storyboard(
                "跳跳偷吃鱼干被抓包", good_shots()["characters"], mock.config())
        self.assertEqual(data["title"], "跳跳赔罪记")
        self.assertEqual(validate_shots(data), [])
        self.assertEqual(len(mock.requests), 1)
        req = mock.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["auth"], "Bearer test-key")
        self.assertEqual(req["body"]["response_format"], {"type": "json_object"})
        system = req["body"]["messages"][0]["content"]
        self.assertIn("meitu", system)          # 模型分配规则
        self.assertIn("一家人", system)          # 金句禁套模板
        self.assertIn("跳跳", system)            # 角色设定注入

    def test_rewrite_with_errors_then_ok(self):
        # 第一次不合格（缺字段+model 分配错），第二次合格（带 markdown 包裹）
        good = "```json\n" + json.dumps(good_shots(), ensure_ascii=False) + "\n```"
        with MockLLM([json.dumps(bad_shots(), ensure_ascii=False), good]) as mock:
            data = generate_storyboard("梗概", [], mock.config())
        self.assertEqual(data["ending_line"], "偷吃一时爽，赔罪一朵花。")
        self.assertEqual(len(mock.requests), 2)
        second_msgs = mock.requests[1]["body"]["messages"]
        joined = "\n".join(m["content"] for m in second_msgs)
        self.assertIn("ending_line", joined)     # 重写带错误清单
        self.assertIn("meitu", joined)

    def test_always_bad_raises_after_max_rewrite(self):
        bad = json.dumps(bad_shots(), ensure_ascii=False)
        with MockLLM([bad] * 10) as mock:
            with self.assertRaises(StoryboardError) as ctx:
                generate_storyboard("梗概", [], mock.config(max_rewrite=2))
        self.assertEqual(len(mock.requests), 3)  # 首次 + 2 次重写
        self.assertTrue(ctx.exception.errors)
        self.assertIn("转人工", str(ctx.exception))
        self.assertEqual(ctx.exception.raw_output, bad)

    def test_parse_tolerates_fence_and_noise(self):
        text = "好的，这是分镜：\n```json\n{\"a\": 1}\n```\n以上。"
        self.assertEqual(parse_storyboard_json(text), {"a": 1})
        with self.assertRaises(ValueError):
            parse_storyboard_json("完全没有 JSON")

    def test_401_clear_message_no_key_leak(self):
        with MockLLM([], status=401) as mock:
            client = LLMClient(mock.config())
            with self.assertRaises(LLMError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
        self.assertIn("401", str(ctx.exception))
        self.assertIn("config.json", str(ctx.exception))
        self.assertNotIn("test-key", str(ctx.exception))

    def test_no_key_message(self):
        client = LLMClient({"llm": {"base_url": "http://127.0.0.1:1/v1",
                                    "api_key": "", "model": "m"}})
        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        self.assertIn("手动粘贴", str(ctx.exception))


class TestValidate(unittest.TestCase):
    def assert_has_error(self, mutate, keyword):
        data = copy.deepcopy(good_shots())
        mutate(data)
        errors = validate_shots(data)
        self.assertTrue(any(keyword in e for e in errors),
                        f"期望含「{keyword}」的错误，实际：{errors}")

    def test_good_passes(self):
        self.assertEqual(validate_shots(good_shots()), [])

    def test_rules(self):
        cases = [
            (lambda d: d.pop("title"), "title"),
            (lambda d: d.update(shots=[]), "shots"),
            (lambda d: d["shots"][1].update(id="S01"), "重复"),
            (lambda d: d["shots"][0].update(id="X1"), "id 格式"),
            (lambda d: d["shots"].reverse(), "递增"),
            (lambda d: d["shots"][0].update(duration_sec=2), "duration_sec"),
            (lambda d: d["shots"][0].update(duration_sec=20), "duration_sec"),
            (lambda d: d["shots"][0].update(model="sora"), "model"),
            (lambda d: d["shots"][1].update(model="h3"), "meitu"),
            (lambda d: d["shots"][1].update(mouth="closed"), "mouth"),
            (lambda d: d["shots"][0].update(mouth="speaking"), "mouth"),
            (lambda d: d["shots"][0].update(subtitle_pos="top"), "subtitle_pos"),
            (lambda d: d["shots"][0].update(first_frame=""), "first_frame"),
            (lambda d: d["shots"][0].update(last_frame=""), "last_frame"),
            (lambda d: d["shots"][1].update(speaker="不存在的人"), "speaker"),
            (lambda d: d.update(polyphone_check="长"), "polyphone_check"),
            (lambda d: d.update(ending_line=""), "ending_line"),
            (lambda d: d["shots"][0].pop("scene"), "缺少字段 scene"),
        ]
        for mutate, keyword in cases:
            with self.subTest(keyword=keyword):
                self.assert_has_error(mutate, keyword)

    def test_offscreen_dialogue_may_use_h3(self):
        data = copy.deepcopy(good_shots())
        data["shots"][0].update(dialogue="那天，风很大。", speaker="",
                                model="h3", mouth="closed", notes="画外音旁白")
        self.assertEqual(validate_shots(data), [])

    def test_normalize_fills_defaults(self):
        data = normalize_shots({"title": "片", "shots": [
            {"scene": "空镜", "first_frame": "a", "last_frame": "b"},
            {"scene": "说话", "first_frame": "a", "last_frame": "b",
             "dialogue": "你好", "speaker": "甲"}],
            "characters": [{"name": "甲"}]})
        self.assertEqual(data["shots"][0]["id"], "S01")
        self.assertEqual(data["shots"][0]["model"], "h3")
        self.assertEqual(data["shots"][0]["mouth"], "closed")
        self.assertEqual(data["shots"][1]["model"], "meitu")
        self.assertEqual(data["shots"][1]["subtitle"], "你好")
        self.assertEqual(data["characters"][0]["ref_image"], "")
        self.assertEqual(data["polyphone_check"], [])


class TestWebUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = {"llm": {"base_url": "http://127.0.0.1:1/v1", "api_key": "",
                          "model": "m"},
                  "projects_dir": self.tmp.name}
        self.server = webui.make_server("127.0.0.1", 0, config=config)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None):
        from urllib.parse import quote
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}" + quote(path, safe="/?=&"), method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_smoke_save_state_run(self):
        # 首页与无 Key 提示状态
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=10) as resp:
            html = resp.read().decode()
        self.assertIn("手动粘贴分镜 JSON", html)
        status, body = self.call("GET", "/api/config-status")
        self.assertEqual((status, body["has_key"]), (200, False))
        # 无 Key 生成分镜 -> 明确提示填 Key + 手动入口
        status, body = self.call("POST", "/api/storyboard", {"logline": "梗概"})
        self.assertEqual(status, 400)
        self.assertIn("config.json", body["error"])
        # 保存分镜
        status, body = self.call("POST", "/api/project/save",
                                 {"project": "测试项目", "data": good_shots()})
        self.assertEqual(status, 200, body)
        shots_file = Path(self.tmp.name) / "测试项目" / "shots.json"
        self.assertTrue(shots_file.exists())
        self.assertEqual(json.loads(shots_file.read_text(encoding="utf-8"))["title"],
                         "跳跳赔罪记")
        # 项目列表 + 读回
        status, body = self.call("GET", "/api/projects")
        self.assertEqual([p["name"] for p in body["projects"]], ["测试项目"])
        # state 不存在 -> 未开始
        status, body = self.call("GET", "/api/state?project=测试项目")
        self.assertEqual((status, body["started"]), (200, False))
        # 一键生成 -> 写 run_request.json（runner 不存在时 started=False）
        status, body = self.call("POST", "/api/run",
                                 {"project": "测试项目", "mode": "full",
                                  "shot_id": None})
        self.assertEqual(status, 200, body)
        req = json.loads((shots_file.parent / "run_request.json")
                         .read_text(encoding="utf-8"))
        self.assertEqual(req["mode"], "full")
        self.assertIsNone(req["shot_id"])
        self.assertIn("requested_at", req)
        # 校验不合格不保存
        status, body = self.call("POST", "/api/project/save",
                                 {"project": "坏项目", "data": bad_shots()})
        self.assertEqual(status, 400)
        self.assertTrue(body["errors"])
        self.assertFalse((Path(self.tmp.name) / "坏项目" / "shots.json").exists())


if __name__ == "__main__":
    unittest.main()
