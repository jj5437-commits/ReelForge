"""shots.json 结构校验与默认值补齐。

契约格式见 storyboard.py 系统提示词 / 工程说明。validate_shots 返回
错误清单（空列表 = 合格）；normalize_shots 深拷贝后补默认值，不改原数据。
只用标准库。
"""

import copy
import re

MODELS = ("meitu", "h3")
MOUTHS = ("speaking", "closed", "none")
SUBTITLE_POSITIONS = ("bottom", "bottom_left", "bottom_right", "mid_left", "mid_right")
_ID_RE = re.compile(r"^S(\d+)$")

SHOT_FIELDS = (
    "id", "duration_sec", "scene", "dialogue", "speaker", "first_frame",
    "last_frame", "model", "subtitle", "subtitle_pos", "mouth", "notes",
)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_offscreen(notes):
    return isinstance(notes, str) and ("画外音" in notes or "旁白" in notes)


def validate_shots(data):
    """校验分镜数据，返回错误字符串列表（空 = 合格）。"""
    errors = []
    if not isinstance(data, dict):
        return ["顶层必须是 JSON 对象"]

    # ---- 顶层字段 ----
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append("title 必须是非空字符串（片名）")
    if not isinstance(data.get("logline"), str):
        errors.append("logline 必须是字符串（梗概）")

    characters = data.get("characters")
    char_names = []
    if not isinstance(characters, list):
        errors.append("characters 必须是列表")
        characters = []
    for i, ch in enumerate(characters):
        where = f"characters[{i}]"
        if not isinstance(ch, dict):
            errors.append(f"{where} 必须是对象")
            continue
        name = ch.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{where}.name 必须是非空字符串")
        elif name in char_names:
            errors.append(f"角色名重复：{name}")
        else:
            char_names.append(name)
        for field in ("desc", "voice", "ref_image"):
            if field in ch and not isinstance(ch[field], str):
                errors.append(f"{where}.{field} 必须是字符串")

    poly = data.get("polyphone_check")
    if not isinstance(poly, list) or not all(isinstance(x, str) for x in poly):
        errors.append("polyphone_check 必须是字符串列表（多音字预检清单）")

    ending = data.get("ending_line")
    if not isinstance(ending, str) or not ending.strip():
        errors.append("ending_line 必须是非空字符串（结尾金句）")

    # ---- shots ----
    shots = data.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("shots 必须是非空列表")
        return errors

    seen_ids = set()
    prev_num = 0
    for i, shot in enumerate(shots):
        where = f"shots[{i}]"
        if not isinstance(shot, dict):
            errors.append(f"{where} 必须是对象")
            continue
        sid = shot.get("id")
        label = sid if isinstance(sid, str) and sid else where
        for field in SHOT_FIELDS:
            if field not in shot:
                errors.append(f"{label} 缺少字段 {field}")

        m = _ID_RE.match(sid) if isinstance(sid, str) else None
        if not m:
            errors.append(f"{label} 的 id 格式应为 S 加数字（如 S01），实际：{sid!r}")
        else:
            num = int(m.group(1))
            if sid in seen_ids:
                errors.append(f"id 重复：{sid}")
            if num <= prev_num:
                errors.append(f"id 必须严格递增：{sid} 出现在 S{prev_num:02d} 之后")
            seen_ids.add(sid)
            prev_num = max(prev_num, num)

        dur = shot.get("duration_sec")
        if not _is_number(dur):
            errors.append(f"{label} 的 duration_sec 必须是数字，实际：{dur!r}")
        elif not (3 <= dur <= 12):
            errors.append(
                f"{label} 的 duration_sec={dur} 越界（规范 5-10 秒，允许范围 3-12 秒）")

        for field in ("scene", "first_frame", "last_frame"):
            v = shot.get(field)
            if not isinstance(v, str) or not v.strip():
                errors.append(f"{label} 的 {field} 必须是非空字符串")

        dialogue = shot.get("dialogue")
        if not isinstance(dialogue, str):
            errors.append(f"{label} 的 dialogue 必须是字符串（无台词填空字符串）")
            dialogue = ""
        speaker = shot.get("speaker")
        if not isinstance(speaker, str):
            errors.append(f"{label} 的 speaker 必须是字符串（无说话人填空字符串）")
            speaker = ""
        notes = shot.get("notes")
        if not isinstance(notes, str):
            errors.append(f"{label} 的 notes 必须是字符串")
            notes = ""
        offscreen = _is_offscreen(notes)

        model = shot.get("model")
        if model not in MODELS:
            errors.append(f"{label} 的 model 必须是 meitu 或 h3，实际：{model!r}")
        elif dialogue.strip() and model != "meitu" and not offscreen:
            errors.append(
                f"{label} 有台词，model 必须为 meitu（人物对白走美图）；"
                "若为画外音/旁白请在 notes 注明")

        mouth = shot.get("mouth")
        if mouth not in MOUTHS:
            errors.append(f"{label} 的 mouth 必须是 speaking/closed/none，实际：{mouth!r}")
        elif dialogue.strip() and not offscreen and mouth != "speaking":
            errors.append(f"{label} 有台词，mouth 必须为 speaking，实际：{mouth}")
        elif not dialogue.strip() and mouth == "speaking":
            errors.append(f"{label} 无台词，mouth 不能为 speaking（应为 closed 或 none）")

        if speaker.strip() and char_names and speaker not in char_names:
            errors.append(f"{label} 的 speaker「{speaker}」不在 characters 角色表中")
        if dialogue.strip() and not speaker.strip() and not offscreen:
            errors.append(f"{label} 有台词但 speaker 为空（画外音/旁白请在 notes 注明）")

        if not isinstance(shot.get("subtitle"), str):
            errors.append(f"{label} 的 subtitle 必须是字符串")
        pos = shot.get("subtitle_pos")
        if pos not in SUBTITLE_POSITIONS:
            errors.append(
                f"{label} 的 subtitle_pos 必须是 "
                f"{'/'.join(SUBTITLE_POSITIONS)} 之一，实际：{pos!r}")

    return errors


def normalize_shots(data):
    """深拷贝并补默认值，返回新 dict（不保证校验通过，调用方再 validate）。"""
    if not isinstance(data, dict):
        data = {}
    out = copy.deepcopy(data)
    out.setdefault("title", "未命名")
    if not isinstance(out.get("title"), str) or not out["title"].strip():
        out["title"] = "未命名"
    if not isinstance(out.get("logline"), str):
        out["logline"] = ""

    chars = out.get("characters")
    if not isinstance(chars, list):
        chars = []
    norm_chars = []
    for ch in chars:
        if not isinstance(ch, dict):
            continue
        norm_chars.append({
            "name": ch.get("name", "") if isinstance(ch.get("name"), str) else "",
            "desc": ch.get("desc", "") if isinstance(ch.get("desc"), str) else "",
            "voice": ch.get("voice", "") if isinstance(ch.get("voice"), str) else "",
            "ref_image": ch.get("ref_image", "") if isinstance(ch.get("ref_image"), str) else "",
        })
    out["characters"] = norm_chars

    shots = out.get("shots")
    if not isinstance(shots, list):
        shots = []
    norm_shots = []
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            shot = {}
        dialogue = shot.get("dialogue") if isinstance(shot.get("dialogue"), str) else ""
        s = {
            "id": shot.get("id") if isinstance(shot.get("id"), str) and shot["id"]
                  else f"S{i + 1:02d}",
            "duration_sec": shot["duration_sec"] if _is_number(shot.get("duration_sec")) else 6,
            "scene": shot.get("scene") if isinstance(shot.get("scene"), str) else "",
            "dialogue": dialogue,
            "speaker": shot.get("speaker") if isinstance(shot.get("speaker"), str) else "",
            "first_frame": shot.get("first_frame") if isinstance(shot.get("first_frame"), str) else "",
            "last_frame": shot.get("last_frame") if isinstance(shot.get("last_frame"), str) else "",
            "model": shot.get("model") if shot.get("model") in MODELS
                     else ("meitu" if dialogue.strip() else "h3"),
            "subtitle": shot.get("subtitle") if isinstance(shot.get("subtitle"), str) else dialogue,
            "subtitle_pos": shot.get("subtitle_pos")
                            if shot.get("subtitle_pos") in SUBTITLE_POSITIONS else "bottom",
            "mouth": shot.get("mouth") if shot.get("mouth") in MOUTHS
                     else ("speaking" if dialogue.strip() else "closed"),
            "notes": shot.get("notes") if isinstance(shot.get("notes"), str) else "",
        }
        norm_shots.append(s)
    out["shots"] = norm_shots

    poly = out.get("polyphone_check")
    out["polyphone_check"] = [x for x in poly if isinstance(x, str)] if isinstance(poly, list) else []
    if not isinstance(out.get("ending_line"), str):
        out["ending_line"] = ""
    return out
