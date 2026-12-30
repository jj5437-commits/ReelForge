"""AI 导演托管：大模型 API 全程调度制作，直到出成品。

像真人导演一样工作：写分镜 → 自审分镜 → 逐阶段生成 → 看抽帧审核
（多模态模型看图）→ 不合格的镜改提示词重跑 → 合成 → 成片终审 →
汇报。调度模型用 OpenAI 兼容接口的工具调用（function calling），
审核看图用多模态模型（火山方舟豆包视觉等）。

配置（config.json 的 agent 一段，缺省复用 llm 一段）：
  agent.model         调度模型（需支持工具调用，如豆包/DeepSeek）
  agent.vision_model  看图审核模型（需多模态，如 doubao-seed-1.6-vision；
                      留空=用 agent.model，纯文本模型看不了图会跳过看图审核）
  agent.max_steps     最多调度步数（默认 40，防死循环烧额度）
  agent.max_fix_rounds 单镜最多重跑轮数（默认 2）

CLI: python -m pipeline.agent <项目目录> --logline "一句话梗概"
     [--characters "橘座:橘猫..."] [--duration 60]
日志逐行写 <项目>/agent_log.jsonl 并打印，网页界面可轮询。
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline.compose import load_shots
from pipeline.config import load_config
from pipeline.llm_client import LLMClient, LLMError
from pipeline.qc import find_output, run_qc
from pipeline.runner import RunnerError, run_project
from pipeline.state import ensure_shot, load_state, save_state
from pipeline.storyboard import StoryboardError, generate_storyboard
from pipeline.validate import normalize_shots, validate_shots

SYSTEM_PROMPT = """你是 AI 短剧导演，负责把一句话梗概做成成品短剧，全程自己调度、自己审核，直到成片通过终审。

工作流程（严格按序）：
1. make_storyboard 生成分镜；然后自己审一遍分镜（台词是否顺、镜头分配是否合理、走路镜是否侧面同景别、开口镜与空镜分配是否对），有问题用 revise_storyboard 改。
2. run_stage 依次跑 keyframes → clips → upscale（每阶段看返回的 failed，有失败先处理：改分镜或单镜重跑）。
3. inspect_frames 看关键帧和各镜抽帧审核：人物脸是否清晰一致、身体有没有拉长扭曲、没台词的镜嘴有没有张开、画面是否符合分镜描述。不合格的镜用 regenerate_shot 写清修改要求重跑（最多 2 轮，实在修不好就接受并在汇报里说明）。
4. run_stage compose 合成，qc_check 机器质检（黑帧/静音/扭曲）。
5. inspect_frames 看成片抽帧终审（字幕有没有挡人、水印位置、整体连贯）。
6. 全部通过后 finish 汇报：成片路径、镜数、时长、修过哪些镜、遗留小瑕疵。

纪律：
- 每步只调一个工具，看清返回再决定下一步，不要盲目连跑。
- 审核要挑剔：脸糊、扭曲、嘴乱动、角色换脸都算不合格。
- 同一镜重跑超过 2 次还不行就接受，不要死循环。
- 工具报错先想办法（改分镜、换参数、单镜重跑），不要直接放弃；实在无解才 finish 说明卡在哪。
"""

TOOLS = [
    {"type": "function", "function": {
        "name": "make_storyboard",
        "description": "根据梗概生成分镜表并保存 shots.json（已有分镜会被覆盖）",
        "parameters": {"type": "object", "properties": {
            "logline": {"type": "string", "description": "一句话梗概"},
            "duration_hint": {"type": "number", "description": "目标时长秒数，可选"},
        }, "required": ["logline"]}}},
    {"type": "function", "function": {
        "name": "read_storyboard",
        "description": "读取当前分镜表全文，用于审核",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "revise_storyboard",
        "description": "按修改要求重写分镜表（大模型改写后校验保存）",
        "parameters": {"type": "object", "properties": {
            "instruction": {"type": "string", "description": "具体修改要求"},
        }, "required": ["instruction"]}}},
    {"type": "function", "function": {
        "name": "run_stage",
        "description": "运行生成阶段：keyframes/clips/upscale/compose/qc/all，可指定单镜",
        "parameters": {"type": "object", "properties": {
            "stage": {"type": "string",
                      "enum": ["keyframes", "clips", "upscale", "compose", "qc", "all"]},
            "shot_id": {"type": "string", "description": "只跑这一镜，如 S02，可选"},
        }, "required": ["stage"]}}},
    {"type": "function", "function": {
        "name": "inspect_frames",
        "description": "抽帧并用多模态模型审核画面（脸/扭曲/嘴/字幕/一致性）",
        "parameters": {"type": "object", "properties": {
            "target": {"type": "string", "enum": ["keyframes", "clips", "output"],
                       "description": "审核对象：关键帧/各镜片段/成片"},
            "focus": {"type": "string", "description": "重点看什么，可选"},
        }, "required": ["target"]}}},
    {"type": "function", "function": {
        "name": "regenerate_shot",
        "description": "某镜不合格时：把修改要求写进分镜并重跑该镜（关键帧+片段+超分）",
        "parameters": {"type": "object", "properties": {
            "shot_id": {"type": "string"},
            "fix_note": {"type": "string",
                         "description": "问题与修改要求，如：脸糊，改近景半身"},
            "redo_keyframe": {"type": "boolean",
                              "description": "是否连关键帧一起重做，默认 true"},
        }, "required": ["shot_id", "fix_note"]}}},
    {"type": "function", "function": {
        "name": "qc_check",
        "description": "机器质检：黑帧/静音/扭曲扫描成片",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": "制作结束（成功或实在无解），提交最终汇报",
        "parameters": {"type": "object", "properties": {
            "summary": {"type": "string", "description": "最终汇报全文"},
            "success": {"type": "boolean"},
        }, "required": ["summary", "success"]}}},
]


def agent_config(config: dict) -> dict:
    llm = dict(config.get("llm") or {})
    ag = dict(config.get("agent") or {})
    merged = dict(llm)
    for key in ("base_url", "api_key", "temperature", "timeout"):
        if ag.get(key):
            merged[key] = ag[key]
    merged["model"] = ag.get("model") or llm.get("model") or "deepseek-chat"
    merged["vision_model"] = ag.get("vision_model") or ""
    merged["max_steps"] = int(ag.get("max_steps") or 40)
    merged["max_fix_rounds"] = int(ag.get("max_fix_rounds") or 2)
    return merged


class Director:
    def __init__(self, pdir: Path, config: dict, characters=None):
        self.pdir = Path(pdir)
        self.pdir.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.ag = agent_config(config)
        self.client = LLMClient(self.ag)
        self.characters = characters or []
        self.fix_rounds: dict[str, int] = {}
        self.log_path = self.pdir / "agent_log.jsonl"

    # ---------------- 日志 ----------------
    def log(self, kind: str, text: str) -> None:
        entry = {"time": datetime.now(timezone.utc).astimezone().isoformat(),
                 "kind": kind, "text": text}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"[导演:{kind}] {text}", flush=True)

    # ---------------- 工具实现 ----------------
    def _save_shots(self, data: dict) -> dict:
        data = normalize_shots(data)
        errors = validate_shots(data)
        if errors:
            return {"ok": False, "errors": errors}
        (self.pdir / "shots.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "title": data.get("title"),
                "shots": len(data["shots"]),
                "shot_ids": [s["id"] for s in data["shots"]]}

    def tool_make_storyboard(self, logline, duration_hint=None):
        data = generate_storyboard(logline, self.characters, self.config,
                                   duration_hint=duration_hint)
        return self._save_shots(data)

    def tool_read_storyboard(self):
        return {"ok": True, "data": load_shots(self.pdir)}

    def tool_revise_storyboard(self, instruction):
        current = load_shots(self.pdir)
        prompt = (
            "下面是短剧分镜 JSON。按修改要求改写，输出完整的新 JSON"
            "（结构与字段保持不变，只改需要改的地方）。\n"
            f"修改要求：{instruction}\n\n当前分镜：\n"
            + json.dumps(current, ensure_ascii=False))
        text = self.client.chat(
            [{"role": "system", "content": "你是短剧编剧，只输出 JSON。"},
             {"role": "user", "content": prompt}])
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return {"ok": False, "error": "大模型改写结果不是 JSON"}
        return self._save_shots(json.loads(text[start:end + 1]))

    def tool_run_stage(self, stage, shot_id=None):
        try:
            summary = run_project(self.pdir, self.config, stage=stage,
                                  shot_filter=shot_id)
        except (RunnerError, Exception) as exc:  # 阶段错误回给导演处理
            return {"ok": False, "error": str(exc)}
        return {"ok": not summary["failed"], "done": summary["done"],
                "skipped": summary["skipped"], "failed": summary["failed"],
                "output": summary["output"],
                "qc_passed": (summary["qc"] or {}).get("passed")}

    def _frames_for(self, target: str) -> list[tuple[str, Path]]:
        ffmpeg = str(self.config.get("ffmpeg") or "ffmpeg")
        qc_dir = self.pdir / "qc" / "agent_frames"
        qc_dir.mkdir(parents=True, exist_ok=True)
        frames: list[tuple[str, Path]] = []
        if target == "keyframes":
            for p in sorted((self.pdir / "keyframes").glob("*_first.png")):
                frames.append((p.stem, p))
            return frames[:12]
        videos: list[tuple[str, Path]] = []
        if target == "clips":
            src = self.pdir / "clips_up"
            if not src.is_dir() or not list(src.glob("*.mp4")):
                src = self.pdir / "clips"
            videos = [(p.stem, p) for p in sorted(src.glob("*.mp4"))]
        else:
            out = find_output(self.pdir, load_state(self.pdir))
            if out is None:
                cands = sorted((self.pdir / "output").glob("*.mp4"))
                out = cands[-1] if cands else None
            if out is None:
                return []
            videos = [("成片", out)]
        for label, video in videos[:12]:
            for tag, ss in (("a", "1"), ("b", "3")):
                frame = qc_dir / f"{label}_{tag}.jpg"
                subprocess.run(
                    [ffmpeg, "-y", "-v", "error", "-ss", ss, "-i", str(video),
                     "-frames:v", "1", "-vf", "scale=640:-2", str(frame)],
                    capture_output=True, timeout=60)
                if frame.is_file():
                    frames.append((f"{label}@{ss}s", frame))
        return frames

    def tool_inspect_frames(self, target, focus=""):
        frames = self._frames_for(target)
        if not frames:
            return {"ok": False, "error": f"{target} 还没有可审核的画面，"
                                          "先跑对应生成阶段"}
        model = self.ag["vision_model"] or self.ag["model"]
        content = [{"type": "text", "text": (
            "你是短剧质检员。逐张审核这些画面（标注在图前），检查："
            "1) 人物/动物脸是否清晰、同一角色前后是否一致；"
            "2) 身体比例是否正常，有没有拉长、扭曲、多腿；"
            "3) 没说话的画面嘴是否张开；4) 字幕是否挡住主体；"
            "5) 画面是否合理、有无明显穿帮。"
            + (f"重点看：{focus}。" if focus else "")
            + "输出 JSON：{\"verdicts\":[{\"label\":\"标注\",\"pass\":true/false,"
              "\"problems\":\"问题描述，通过则空\"}],\"overall\":\"总评\"}，"
              "只输出 JSON。")}]
        for label, path in frames:
            mime = "image/png" if path.suffix == ".png" else "image/jpeg"
            b64 = base64.b64encode(path.read_bytes()).decode()
            content.append({"type": "text", "text": f"[{label}]"})
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}"}})
        try:
            msg = self.client.chat_raw(
                [{"role": "user", "content": content}], model=model)
        except LLMError as exc:
            return {"ok": False,
                    "error": f"看图审核失败（模型 {model} 可能不支持图片，"
                             f"请在 config.json 的 agent.vision_model 填多模态"
                             f"模型如豆包视觉）：{exc}"}
        text = str(msg.get("content") or "")
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return {"ok": True, "review": json.loads(text[start:end + 1])}
            except ValueError:
                pass
        return {"ok": True, "review_text": text}

    def tool_regenerate_shot(self, shot_id, fix_note, redo_keyframe=True):
        rounds = self.fix_rounds.get(shot_id, 0)
        if rounds >= self.ag["max_fix_rounds"]:
            return {"ok": False,
                    "error": f"{shot_id} 已重跑 {rounds} 轮到上限，接受现状"}
        self.fix_rounds[shot_id] = rounds + 1
        data = load_shots(self.pdir)
        shot = next((s for s in data["shots"] if s["id"] == shot_id), None)
        if shot is None:
            return {"ok": False, "error": f"没有 {shot_id} 这镜"}
        note = f"（导演修改要求：{fix_note}）"
        for field in ("first_frame", "scene"):
            if shot.get(field):
                shot[field] = str(shot[field]) + note
        saved = self._save_shots(data)
        if not saved["ok"]:
            return saved
        state = load_state(self.pdir)
        entry = ensure_shot(state, shot_id)
        for field in ("keyframe", "clip", "upscale"):
            entry[field] = "pending"
        save_state(self.pdir, state)
        stages = (["keyframes"] if redo_keyframe else []) + ["clips", "upscale"]
        results = {}
        for stage in stages:
            results[stage] = self.tool_run_stage(stage, shot_id)
            if not results[stage]["ok"]:
                break
        return {"ok": all(r["ok"] for r in results.values()),
                "round": self.fix_rounds[shot_id], "stages": results}

    def tool_qc_check(self):
        result = run_qc(self.pdir, self.config)
        return {"ok": True, "passed": result["passed"],
                "report": result["report"]}

    # ---------------- 主循环 ----------------
    def run(self, logline: str, duration_hint=None) -> dict:
        self.log("start", f"托管开始：{logline}")
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content":
                f"梗概：{logline}\n"
                + (f"目标时长约 {duration_hint} 秒。\n" if duration_hint else "")
                + (f"角色设定：{json.dumps(self.characters, ensure_ascii=False)}\n"
                   if self.characters else "")
                + "开始制作，直到成片通过终审。"},
        ]
        dispatch = {
            "make_storyboard": self.tool_make_storyboard,
            "read_storyboard": self.tool_read_storyboard,
            "revise_storyboard": self.tool_revise_storyboard,
            "run_stage": self.tool_run_stage,
            "inspect_frames": self.tool_inspect_frames,
            "regenerate_shot": self.tool_regenerate_shot,
            "qc_check": self.tool_qc_check,
        }
        for step in range(1, self.ag["max_steps"] + 1):
            msg = self.client.chat_raw(messages, tools=TOOLS)
            messages.append(msg)
            calls = msg.get("tool_calls") or []
            if msg.get("content"):
                self.log("think", str(msg["content"])[:500])
            if not calls:
                messages.append({"role": "user", "content":
                                 "请继续调用工具推进制作，或 finish 汇报。"})
                continue
            for call in calls:
                fn = (call.get("function") or {})
                name = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                self.log("tool", f"{name} {json.dumps(args, ensure_ascii=False)[:300]}")
                if name == "finish":
                    summary = str(args.get("summary") or "")
                    success = bool(args.get("success"))
                    self.log("finish", summary)
                    return {"success": success, "summary": summary,
                            "steps": step}
                handler = dispatch.get(name)
                if handler is None:
                    result = {"ok": False, "error": f"未知工具 {name}"}
                else:
                    try:
                        result = handler(**args)
                    except (StoryboardError, LLMError, RunnerError,
                            OSError, ValueError, TypeError) as exc:
                        result = {"ok": False, "error": str(exc)}
                self.log("result",
                         json.dumps(result, ensure_ascii=False)[:500])
                messages.append({
                    "role": "tool", "tool_call_id": call.get("id") or name,
                    "content": json.dumps(result, ensure_ascii=False)[:6000]})
        self.log("finish", f"达到最大步数 {self.ag['max_steps']}，托管停止")
        return {"success": False, "steps": self.ag["max_steps"],
                "summary": "达到最大调度步数仍未完成，见 agent_log.jsonl"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="pipeline.agent", description="AI 导演托管：全程调度直到出成品")
    parser.add_argument("project_dir", help="项目目录")
    parser.add_argument("--logline", required=True, help="一句话梗概")
    parser.add_argument("--characters", default="",
                        help="角色设定，每行「名字:描述」")
    parser.add_argument("--duration", type=float, default=None,
                        help="目标时长秒数")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    characters = []
    for line in args.characters.splitlines():
        line = line.strip()
        if not line:
            continue
        name, _, desc = line.partition(":")
        characters.append({"name": name.strip(), "desc": desc.strip(),
                           "voice": "", "ref_image": ""})
    config = load_config(args.config)
    director = Director(Path(args.project_dir), config, characters)
    try:
        result = director.run(args.logline, duration_hint=args.duration)
    except LLMError as exc:
        print(f"[agent] 错误：{exc}", file=sys.stderr)
        return 2
    print(f"[agent] {'完成' if result['success'] else '未完成'}："
          f"{result['summary']}")
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
