"""state.json 读写：原子写（临时文件 + fsync + os.replace），断点续跑依据。

结构：
{"project","updated_at","stage","shots":{"S01":{"keyframe","clip","upscale","error"}},
 "output","qc_report"}
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SHOT_FIELDS = ("keyframe", "clip", "upscale")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_state(project_name: str) -> dict:
    return {
        "project": project_name,
        "updated_at": _now(),
        "stage": "idle",
        "shots": {},
        "output": "",
        "qc_report": "",
    }


def state_path(project_dir: str | os.PathLike) -> Path:
    return Path(project_dir) / "state.json"


def load_state(project_dir: str | os.PathLike) -> dict:
    """读 state.json；不存在或损坏则返回全新默认状态（损坏时先备份 .bak）。"""
    pdir = Path(project_dir)
    path = state_path(pdir)
    if not path.is_file():
        return default_state(pdir.name)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("顶层不是对象")
    except (OSError, json.JSONDecodeError, ValueError):
        try:
            path.replace(path.with_suffix(".json.bak"))
        except OSError:
            pass
        print(f"[state] state.json 损坏，已备份为 .bak 并重建：{path}")
        return default_state(pdir.name)
    base = default_state(pdir.name)
    for key, val in base.items():
        data.setdefault(key, val)
    if not isinstance(data.get("shots"), dict):
        data["shots"] = {}
    return data


def save_state(project_dir: str | os.PathLike, state: dict) -> Path:
    """原子写：同目录临时文件写满 + fsync，再 os.replace，最后 fsync 目录。"""
    pdir = Path(project_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now()
    path = state_path(pdir)
    fd, tmp = tempfile.mkstemp(dir=str(pdir), prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:  # 目录 fsync，掉电也不丢 rename
        dfd = os.open(str(pdir), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass
    return path


def ensure_shot(state: dict, shot_id: str) -> dict:
    shots = state.setdefault("shots", {})
    entry = shots.get(shot_id)
    if not isinstance(entry, dict):
        entry = {}
        shots[shot_id] = entry
    for field in SHOT_FIELDS:
        entry.setdefault(field, "pending")
    entry.setdefault("error", "")
    return entry


def set_shot_status(project_dir, state: dict, shot_id: str, field: str,
                    status: str, error: str = "") -> dict:
    """更新单镜单阶段状态并立即落盘（每镜完成即写，VM 重启可续跑）。"""
    entry = ensure_shot(state, shot_id)
    entry[field] = status
    entry["error"] = error if status == "failed" else (error or entry.get("error", ""))
    if status == "done":
        entry["error"] = error  # 成功清掉旧错误（除非带降级标注）
    save_state(project_dir, state)
    return entry


def set_stage(project_dir, state: dict, stage: str, **extra) -> None:
    state["stage"] = stage
    state.update(extra)
    save_state(project_dir, state)


def is_done(state: dict, shot_id: str, field: str, artifact: str | os.PathLike) -> bool:
    """断点续跑判定：状态 done 且产物文件真实存在才跳过。"""
    entry = (state.get("shots") or {}).get(shot_id) or {}
    return entry.get(field) == "done" and Path(artifact).is_file() \
        and Path(artifact).stat().st_size > 0
