"""一句话梗概 → 结构化 JSON 分镜表（调大模型 + 校验 + 不合格自动重写）。

generate_storyboard(logline, characters, config, duration_hint=None) -> dict
- characters: [{"name","desc","voice","ref_image"}, ...]，可为空列表/None，
  非空时注入提示词并要求原样保留在输出 characters 里。
- config: 完整 config dict（读 llm 子项）或 llm 子 dict。
- duration_hint: 目标总时长（秒），可选。
校验不合格时把错误清单发回模型重写，至多重写 llm.max_rewrite 次
（默认 3，即最多调用 1+3 次）；超限抛 StoryboardError 转人工。
"""

import json
import re

try:
    from .llm_client import LLMClient, LLMError
    from .validate import normalize_shots, validate_shots
except ImportError:  # 直接以脚本方式运行时
    from llm_client import LLMClient, LLMError
    from validate import normalize_shots, validate_shots


class StoryboardError(Exception):
    """分镜生成失败（超限未通过校验）。errors=最后错误清单，
    raw_output=模型最后一次原始输出，供转人工处理。"""

    def __init__(self, message, errors=None, raw_output=""):
        super().__init__(message)
        self.errors = errors or []
        self.raw_output = raw_output


_SYSTEM_PROMPT = """你是一位短剧分镜师。把用户给的一句话梗概扩写成可直接进入视频生成流水线的结构化分镜表，只输出一个 JSON 对象，不要输出任何解释文字，不要用 markdown 代码块包裹。

## 输出格式（字段一个不能少）
{
  "title": "片名",
  "logline": "梗概原文",
  "characters": [{"name": "角色名", "desc": "形象锁定词：外貌+服装+标志特征，写死", "voice": "配音说明", "ref_image": ""}],
  "shots": [{
    "id": "S01",
    "duration_sec": 6,
    "scene": "画面描述：谁在做什么、镜头怎么动",
    "dialogue": "台词，无台词填空字符串",
    "speaker": "说话角色名，无填空字符串",
    "first_frame": "首帧画面描述（具体到站位、表情、光线）",
    "last_frame": "尾帧画面描述（动作落点）",
    "model": "meitu 或 h3",
    "subtitle": "字幕文本（通常同台词，无台词可填空或旁白字幕）",
    "subtitle_pos": "bottom/bottom_left/bottom_right/mid_left/mid_right 之一",
    "mouth": "speaking/closed/none 之一",
    "notes": "备注，如画外音、转场方式"
  }],
  "polyphone_check": ["多音字预检条目"],
  "ending_line": "结尾金句"
}

## 分镜规范
- 每镜 5-10 秒，一镜只讲一件事；台词长度与 duration_sec 匹配（中文约每秒 3-4 字，留气口）。
- id 从 S01 起严格递增。
- first_frame/last_frame 必须具体可画：人物站位、朝向、表情、关键道具、光线；尾帧是动作落点，与下一镜首帧衔接。
- 开头 3 秒内要有钩子（冲突/悬念/反差），结尾落在 ending_line 金句上。
- speaker 必须是 characters 里已有的角色名。

## 模型分配规则（model 字段）
- 人物对白、演唱、近景半身说话 → "meitu"（音频驱动对口型）。
- 空镜、背影、远景、舞蹈走秀、环境动态、转场 → "h3"。
- 拿不准 → "meitu"。
- 有台词的镜头 model 必须是 "meitu"；唯一例外：画外音/旁白（人物不在画面说话），此时 notes 必须注明「画外音」，model 可为 "h3"。

## 站立规矩（硬性）
- 没台词的镜头 mouth 必须是 "closed"（人物在画面中）或 "none"（画面无人）；有台词且人物出镜 mouth 必须是 "speaking"。
- 人物不能定格：没台词的镜头也要给人物明确动作（走动、转身、抬手、表情变化等），写进 scene 和 last_frame，不许静止摆拍。
- 防身体扭曲（2026-12-30小样教训：走路镜身体被拉长变形）：走动镜头一律侧面平行移动、镜头跟拍，人物在画面中大小首尾一致，不许朝镜头走近或远离、不许首帧远景尾帧近景；first_frame与last_frame的景别、人物占比、朝向必须接近，只差动作落点；单镜移动距离不超过画面宽度一半，长距离移动拆成两镜。
- 判间奏必须先对歌词时间轴：有歌词覆盖的时段就是演唱段，绝不许当间奏静音或写闭嘴；只有确认无歌词的时段才能安排闭嘴镜头。
- 字幕避人：根据人物在画面中的位置选 subtitle_pos，字幕不能压在人物脸上/身上；人物居中偏下时选 mid_left/mid_right 或 bottom_left/bottom_right。
- 结尾金句 ending_line 每集换花样，结合本集剧情写，禁止套「一家人」模板句式。
- 虚构人物一律中国人外形（黑头发、黑眼睛的东亚面孔）；真实人物按本人实际情况写。
- 服装外貌锁定：每个角色的 desc 锁定词在每一镜 scene/first_frame/last_frame 中逐镜原样带上，同一角色全片外貌服装完全一致，不许各镜自由发挥。
- 多音字预检：通读全部台词与字幕，挑出多音字逐条写进 polyphone_check，格式「字：本集读音+所在词」，重点查：长（cháng/zhǎng）、行、重、发、转、种、累、血、壳、亡（读 wú，如「亡赖」）。没有也要给空列表。
"""


def build_system_prompt(characters=None, duration_hint=None):
    prompt = _SYSTEM_PROMPT
    if characters:
        prompt += (
            "\n## 已定角色（必须原样保留在输出 characters 中，"
            "desc 锁定词逐镜带上，不要改名、不要换装）\n"
            + json.dumps(characters, ensure_ascii=False, indent=2) + "\n")
    else:
        prompt += "\n## 角色\n用户未预设角色，请根据梗概设计 characters 并写死形象锁定词。\n"
    if duration_hint:
        prompt += (f"\n## 时长\n目标总时长约 {duration_hint} 秒，"
                   "各镜 duration_sec 之和尽量接近该值。\n")
    return prompt


def parse_storyboard_json(text):
    """解析模型输出为 dict，容忍 markdown 代码块与前后杂字。失败抛 ValueError。"""
    if not isinstance(text, str):
        raise ValueError("模型输出不是文本")
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        start, end = s.find("{"), s.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("输出中找不到 JSON 对象") from None
        try:
            data = json.loads(s[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 解析失败：{exc}") from None
    if not isinstance(data, dict):
        raise ValueError("JSON 顶层不是对象")
    return data


def generate_storyboard(logline, characters, config, duration_hint=None, client=None):
    """梗概 → 校验合格的分镜 dict。失败抛 StoryboardError / LLMError。"""
    if not logline or not str(logline).strip():
        raise StoryboardError("梗概不能为空：请先输入一句话梗概。")
    cfg = config.get("llm", config) if isinstance(config, dict) else {}
    try:
        max_rewrite = int(cfg.get("max_rewrite", 3))
    except (TypeError, ValueError):
        max_rewrite = 3
    client = client or LLMClient(config)

    messages = [
        {"role": "system", "content": build_system_prompt(characters, duration_hint)},
        {"role": "user", "content": f"梗概：{logline}\n请输出分镜 JSON。"},
    ]
    last_errors, last_raw = [], ""
    for attempt in range(max_rewrite + 1):
        raw = client.chat(messages, json_mode=True)  # LLMError 直接上抛
        last_raw = raw
        try:
            data = parse_storyboard_json(raw)
            errors = validate_shots(data)
        except ValueError as exc:
            data, errors = None, [str(exc)]
        if not errors:
            return normalize_shots(data)
        last_errors = errors
        if attempt < max_rewrite:
            messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": (
                    "上一版分镜未通过校验，错误清单如下：\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\n请逐条修正后重新输出完整分镜 JSON（只输出 JSON，"
                      "不要解释，不要 markdown 代码块）。")},
            ]
    raise StoryboardError(
        f"分镜重写 {max_rewrite} 次仍未通过校验，已转人工。"
        f"最后错误：{'；'.join(last_errors)}。"
        "模型最后一次原始输出在异常的 raw_output 属性里，"
        "建议保存到项目目录 storyboard_raw.txt 后人工修改，"
        "或改好后用界面「手动粘贴分镜 JSON」入口载入。",
        errors=last_errors, raw_output=last_raw)
