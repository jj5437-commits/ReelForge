"""调度运行器：逐镜状态机 + GPU 串行 + 断点续跑。

CLI: python -m pipeline.runner <项目目录> [--stage keyframes|clips|upscale|compose|qc|all]
     [--shot S01] [--dry-run] [--config config.json]

阶段链：keyframes(FLUX Klein 锁脸,8188) → clips(美图8189对白 / H3 8188空镜)
→ upscale(SeedVR2 8188，模板缺失降级 ffmpeg lanczos 并标注) → compose → qc。
单进程顺序跑 = GPU 串行；每镜提交前查温度；每镜完成即写 state。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

from pipeline.comfy_client import ComfyClient, ComfyError, fill_workflow
from pipeline.compose import (ComposeError, compose_project,
                              has_audio_stream, load_shots)
from pipeline.config import load_config, resolve_workflows_dir
from pipeline.gpu import wait_gpu_cool
from pipeline.qc import run_qc
from pipeline.state import (ensure_shot, is_done, load_state, save_state,
                            set_shot_status, set_stage)

STAGES = ("keyframes", "clips", "upscale", "compose", "qc")
_LAST_SERVICE = ""
TEMPLATES = {
    "keyframes": "flux_klein_lockface.json",
    "meitu": "infinitetalk.json",
    "h3": "h3_triprism_i2v.json",
    "upscale": "seedvr2.json",
}


class RunnerError(RuntimeError):
    pass


def _seed_for(shot_id: str) -> int:
    return int(hashlib.md5(shot_id.encode()).hexdigest()[:8], 16)


def load_template(config: dict, name: str) -> dict:
    path = resolve_workflows_dir(config) / name
    if not path.is_file():
        raise RunnerError(f"缺工作流模板文件：{path}（请确认 workflows/ 下有 {name}）")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise RunnerError(f"工作流模板解析失败：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise RunnerError(f"工作流模板顶层必须是节点字典：{path}")
    return data


def _client(config: dict, which: str) -> ComfyClient:
    if which == "meitu":
        return ComfyClient(str(config.get("meitu_url")), label="美图 InfiniteTalk")
    return ComfyClient(str(config.get("comfy_url")), label="ComfyUI")


def _gpu_gate(config: dict) -> None:
    limit = float(config.get("gpu_temp_limit_c") or 85)
    if not wait_gpu_cool(limit, poll_sec=float(config.get("gpu_poll_sec") or 15)):
        raise RunnerError(f"GPU 温度长时间超过 {limit:.0f}°C，中止本镜")


def _run_template(config: dict, which: str, template_name: str, values: dict,
                  dest_dir: Path, prefix: str, transform=None) -> list[Path]:
    template = load_template(config, template_name)
    workflow = fill_workflow(template, values)
    if transform is not None:
        workflow = transform(workflow)
    _gpu_gate(config)
    client = _client(config, which)
    try:
        return client.run_workflow(
        workflow, dest_dir, prefix=prefix,
            timeout_sec=float(config.get("comfy_timeout_sec") or 1800),
            poll_sec=float(config.get("comfy_poll_sec") or 3))
    finally:
        if config.get("free_vram_after_shot", True):
            client.free_memory()


GEN_FPS = {"meitu": 25, "h3": 24}  # 实测：美图25fps / H3 24fps


def _base_values(config: dict, shot: dict) -> dict:
    """生成尺寸默认832x480（两模型实测值），不是成片输出尺寸。"""
    model = str(shot.get("model") or "h3").lower()
    fps = GEN_FPS.get(model, 25)
    return {
        "PROMPT": str(shot.get("scene") or ""),
        "SEED": _seed_for(str(shot["id"])),
        "WIDTH": int(config.get("gen_width") or 832),
        "HEIGHT": int(config.get("gen_height") or 480),
        "FRAMES": max(1, round(float(shot.get("duration_sec") or 0) * fps)),
        "FPS": fps,
    }


def seg_lens(frames: int) -> list[int]:
    """美图分段（prep_it_batch.py实测规则）：单段<=81帧，
    其后每段贡献72新帧（段长81含9帧motion上下文）。"""
    if frames <= 81:
        return [frames]
    lens = [81]
    remaining = frames - 81
    while remaining > 72:
        lens.append(81)
        remaining -= 72
    lens.append(remaining + 9)
    return lens


def infinitetalk_frames(duration_sec: float) -> int:
    """帧数=ceil(时长*25)，向上补0-3帧使末段长度4n+1（实测铁律）。"""
    frames = max(5, math.ceil(duration_sec * 25))
    frames += (1 - seg_lens(frames)[-1] % 4) % 4
    return frames


def expand_infinitetalk(workflow: dict, frames: int, seed: int) -> dict:
    """把单段模板展开为多段链式（照run_it_batch.py build()实测接线）：
    第2段起previous_frames续接，段解码后ImageFromBatch切9帧上下文再BatchImages合并。"""
    wf = copy.deepcopy(workflow)
    for nid in ("100", "101", "102", "103", "104", "105", "900", "901"):
        wf.pop(nid, None)

    def node(nid, ctype, inputs):
        wf[str(nid)] = {"class_type": ctype, "inputs": inputs}

    prev_images = None
    nid = 100
    for i, length in enumerate(seg_lens(frames)):
        wan, guider, sched, noise, samp, dec = (nid, nid + 1, nid + 2,
                                                nid + 3, nid + 4, nid + 5)
        inputs = {"mode": "single_speaker", "model": ["2", 0],
                  "model_patch": ["7", 0], "positive": ["4", 0],
                  "negative": ["5", 0], "vae": ["6", 0],
                  "width": 832, "height": 480, "length": length,
                  "audio_encoder_output_1": ["10", 0],
                  "motion_frame_count": 9, "audio_scale": 1.0,
                  "start_image": ["11", 0]}
        if prev_images is not None:
            inputs["previous_frames"] = [str(prev_images), 0]
        node(wan, "WanInfiniteTalkToVideo", inputs)
        node(guider, "CFGGuider", {"model": [str(wan), 0],
                                   "positive": [str(wan), 1],
                                   "negative": [str(wan), 2], "cfg": 1.0})
        node(sched, "BasicScheduler", {"model": [str(wan), 0],
                                       "scheduler": "normal", "steps": 6,
                                       "denoise": 1.0})
        node(noise, "RandomNoise", {"noise_seed": seed + i})
        node(samp, "SamplerCustomAdvanced",
             {"noise": [str(noise), 0], "guider": [str(guider), 0],
              "sampler": ["12", 0], "sigmas": [str(sched), 0],
              "latent_image": [str(wan), 3]})
        node(dec, "VAEDecode", {"samples": [str(samp), 0], "vae": ["6", 0]})
        nid += 10
        if prev_images is None:
            prev_images = dec
        else:
            trim, batch = nid, nid + 1
            node(trim, "ImageFromBatch", {"image": [str(dec), 0],
                                          "batch_index": 9,
                                          "length": length - 9})
            node(batch, "BatchImagesNode",
                 {"images.image0": [str(prev_images), 0],
                  "images.image1": [str(trim), 0]})
            prev_images = batch
            nid += 10
    node(900, "CreateVideo", {"images": [str(prev_images), 0],
                              "fps": 25.0, "audio": ["9", 0]})
    node(901, "SaveVideo", {"video": ["900", 0],
                            "filename_prefix": "video/shortdrama-infinitetalk",
                            "format": "auto"})
    return wf


def h3_reference_variant(workflow: dict) -> dict:
    """无尾帧时切参考图版（ep01-ep10实测接线）：节点11换
    MiniMaxH3ReferenceToVideo，删尾帧LoadImage节点21。"""
    wf = copy.deepcopy(workflow)
    old = wf["11"]["inputs"]
    wf.pop("21", None)
    wf["11"] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {
        "clip": ["7", 0], "prompt": old["prompt"], "width": old["width"],
        "height": old["height"], "length": old["length"], "vae": ["8", 0],
        "audio_vae": ["9", 0], "ref_images.ref_image_0": ["10", 0],
        "ref_image_size": "match"}}
    return wf


def _audio_duration(config: dict, audio: Path) -> float | None:
    ffprobe = str(config.get("ffprobe") or "ffprobe")
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(audio)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return float(proc.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _find_ref_image(pdir: Path, data: dict, shot: dict) -> Path | None:
    """说话角色优先，其次任意带 ref_image 的角色；路径相对项目目录解析。"""
    chars = data.get("characters") or []
    speaker = str(shot.get("speaker") or "")
    ordered = sorted(chars, key=lambda c: 0 if c.get("name") == speaker else 1)
    for char in ordered:
        ref = str(char.get("ref_image") or "")
        if not ref:
            continue
        for cand in (Path(ref), pdir / ref, pdir / "assets" / Path(ref).name):
            if cand.is_file():
                return cand
    return None


# ---------------- 各阶段单镜 ----------------

def do_keyframe(pdir: Path, data: dict, shot: dict, config: dict) -> Path:
    sid = str(shot["id"])
    ref = _find_ref_image(pdir, data, shot)
    if ref is None:
        raise RunnerError(
            f"{sid} 无可用定妆照（characters[].ref_image 缺失或文件不在 assets/），"
            f"已跳过——请补定妆照后重跑，不编造文生图")
    client = _client(config, "comfy")
    values = _base_values(config, shot)
    values["REF_IMAGE"] = client.upload_image(ref)
    prompt = str(shot.get("first_frame") or shot.get("scene") or "")
    values["PROMPT"] = prompt
    out_dir = pdir / "keyframes"
    saved = _run_template(config, "comfy", TEMPLATES["keyframes"], values,
                          out_dir, prefix=f"{sid}_first")
    first = out_dir / f"{sid}_first.png"
    if saved and saved[0] != first:
        saved[0].replace(first)
    if str(shot.get("last_frame") or "").strip():
        values["PROMPT"] = str(shot["last_frame"])
        values["SEED"] = _seed_for(sid + "_last")
        saved = _run_template(config, "comfy", TEMPLATES["keyframes"], values,
                              out_dir, prefix=f"{sid}_last")
        last = out_dir / f"{sid}_last.png"
        if saved and saved[0] != last:
            saved[0].replace(last)
    return first


def do_clip(pdir: Path, data: dict, shot: dict, config: dict) -> Path:
    sid = str(shot["id"])
    model = str(shot.get("model") or "h3").lower()
    first_frame = pdir / "keyframes" / f"{sid}_first.png"
    if not first_frame.is_file():
        raise RunnerError(f"{sid} 缺首帧关键帧：{first_frame}，先跑 keyframes 阶段")
    values = _base_values(config, shot)
    out_dir = pdir / "clips"
    if model == "meitu":
        audio = next((pdir / "assets" / f"{sid}_audio{ext}"
                      for ext in (".wav", ".mp3")
                      if (pdir / "assets" / f"{sid}_audio{ext}").is_file()), None)
        if audio is None:
            raise RunnerError(
                f"{sid} 美图对白镜缺音频：assets/{sid}_audio.wav（或 .mp3）不存在；"
                f"请按 notes 切好该镜音轨放入 assets/ 后重跑")
        client = _client(config, "meitu")
        values["FIRST_FRAME"] = client.upload_image(first_frame)
        values["AUDIO"] = client.upload_audio(audio)
        dur = _audio_duration(config, audio) or float(shot.get("duration_sec") or 0)
        frames = infinitetalk_frames(dur)
        values["FRAMES"] = frames
        seed = int(values["SEED"])
        saved = _run_template(
            config, "meitu", TEMPLATES["meitu"], values, out_dir, prefix=sid,
            transform=lambda wf: expand_infinitetalk(wf, frames, seed))
        target = out_dir / f"{sid}.mp4"
        if saved and saved[0] != target:
            saved[0].replace(target)
        return target
    elif model == "h3":
        # 防扭曲（2026-12-30小样教训：橘猫走路身体拉长变形）：
        # 首尾帧距离大/朝镜头走近时H3会拉伸身体，提示词锁比例与景别
        values["PROMPT"] = (str(values.get("PROMPT") or "") +
            " Keep the subject's body proportions exactly consistent throughout, "
            "same size in frame from start to end, no stretching, no morphing, "
            "no elongated neck or body, natural leg movement with correct anatomy, "
            "stable camera, subject does not move closer to or farther from camera.")
        client = _client(config, "comfy")
        values["FIRST_FRAME"] = client.upload_image(first_frame)
        last_frame = pdir / "keyframes" / f"{sid}_last.png"
        transform = None
        if last_frame.is_file():
            values["LAST_FRAME"] = client.upload_image(last_frame)
        else:
            values["LAST_FRAME"] = values["FIRST_FRAME"]  # 占位，变体里删节点21
            transform = h3_reference_variant
        saved = _run_template(config, "comfy", TEMPLATES["h3"], values,
                              out_dir, prefix=sid, transform=transform)
        target = out_dir / f"{sid}.mp4"
        if saved and saved[0] != target:
            saved[0].replace(target)
        return target
    raise RunnerError(f"{sid} model 只能是 meitu|h3，当前：{model}")


def do_upscale(pdir: Path, data: dict, shot: dict, config: dict,
               state: dict) -> Path:
    sid = str(shot["id"])
    clip = pdir / "clips" / f"{sid}.mp4"
    if not clip.is_file():
        raise RunnerError(f"{sid} 缺 clip：{clip}，先跑 clips 阶段")
    out_dir = pdir / "clips_up"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{sid}.mp4"
    wf_dir = resolve_workflows_dir(config)
    template_path = wf_dir / TEMPLATES["upscale"]
    if template_path.is_file() and not (wf_dir / (TEMPLATES["upscale"] + ".MISSING")).exists():
        client = _client(config, "comfy")
        values = _base_values(config, shot)
        values["WIDTH"] = int(config.get("upscale_width") or 1248)
        values["HEIGHT"] = int(config.get("upscale_height") or 720)
        values["FIRST_FRAME"] = client.upload_image(clip)  # 视频同走 /upload/image
        saved = _run_template(config, "comfy", TEMPLATES["upscale"], values,
                              out_dir, prefix=sid)
        if saved:
            # SeedVR2 template history also carries the LoadVideo preview
            # (a copy of the input clip) before the SaveVideo output;
            # the real upscaled file is the largest one.
            best = max(saved, key=lambda f: f.stat().st_size)
            for extra in saved:
                if extra != best and extra != target:
                    extra.unlink(missing_ok=True)
            if best != target:
                if target.exists():
                    target.unlink()
                best.replace(target)
        # SeedVR2 output is video-only; mux the original clip audio back
        # or compose would produce a silent film.
        ffprobe = str(config.get("ffprobe") or "ffprobe")
        if has_audio_stream(clip, ffprobe) and not has_audio_stream(target, ffprobe):
            ffmpeg = str(config.get("ffmpeg") or "ffmpeg")
            tmp = target.with_suffix(".mux.mp4")
            proc = subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-i", str(target), "-i", str(clip),
                 "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                 "-shortest", str(tmp)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace")
            if proc.returncode == 0 and tmp.is_file():
                tmp.replace(target)
            else:
                tmp.unlink(missing_ok=True)
                print(f"[upscale] {sid} 警告：原音轨合并失败，成片该镜将无声")
        ensure_shot(state, sid).pop("upscale_note", None)
        return target
    # 模板缺失：ffmpeg lanczos 降级，state/qc 标注「非SeedVR2降级」
    width = int(config.get("output_width") or 1280)
    height = int(config.get("output_height") or 720)
    ffmpeg = str(config.get("ffmpeg") or "ffmpeg")
    proc = subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(clip),
         "-vf", f"scale={width}:{height}:flags=lanczos:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy", str(target)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not target.is_file():
        raise RunnerError(f"{sid} ffmpeg 降级放大失败：{proc.stderr.strip()[-800:]}")
    ensure_shot(state, sid)["upscale_note"] = \
        "非SeedVR2降级（ffmpeg lanczos，seedvr2 模板缺失）"
    print(f"[upscale] {sid} 非SeedVR2降级：ffmpeg lanczos → {target}")
    return target


_STAGE_FIELD = {"keyframes": "keyframe", "clips": "clip", "upscale": "upscale"}
_STAGE_ARTIFACT = {
    "keyframes": lambda pdir, sid: pdir / "keyframes" / f"{sid}_first.png",
    "clips": lambda pdir, sid: pdir / "clips" / f"{sid}.mp4",
    "upscale": lambda pdir, sid: pdir / "clips_up" / f"{sid}.mp4",
}
_STAGE_FN = {"keyframes": do_keyframe, "clips": do_clip}  # upscale 需 state，单独调


def plan_lines(pdir: Path, data: dict, config: dict, stages: list[str],
               shot_filter: str | None, state: dict) -> list[str]:
    lines = [f"项目：{pdir}（{data.get('title', '')}）",
             f"ComfyUI={config.get('comfy_url')} 美图={config.get('meitu_url')} "
             f"工作流目录={resolve_workflows_dir(config)}"]
    for stage in stages:
        if stage in _STAGE_FIELD:
            for shot in data["shots"]:
                sid = str(shot["id"])
                if shot_filter and sid != shot_filter:
                    continue
                artifact = _STAGE_ARTIFACT[stage](pdir, sid)
                if is_done(state, sid, _STAGE_FIELD[stage], artifact):
                    lines.append(f"[{stage}] {sid} 跳过（done 且产物存在）")
                elif stage == "keyframes":
                    ref = _find_ref_image(pdir, data, shot)
                    lines.append(f"[{stage}] {sid} FLUX锁脸 模板={TEMPLATES['keyframes']} "
                                 f"定妆照={ref or '缺失→将报错跳过'} → {artifact}")
                elif stage == "clips":
                    model = str(shot.get("model") or "h3")
                    tpl = TEMPLATES.get(model, "?")
                    extra = f" 音频=assets/{sid}_audio.wav" if model == "meitu" else ""
                    lines.append(f"[{stage}] {sid} model={model} 模板={tpl}{extra} → {artifact}")
                else:
                    wf = resolve_workflows_dir(config) / TEMPLATES["upscale"]
                    how = "SeedVR2" if wf.is_file() else "非SeedVR2降级(ffmpeg lanczos)"
                    lines.append(f"[{stage}] {sid} {how} → {artifact}")
        elif stage == "compose":
            lines.append(f"[compose] 合成 output/<{data.get('title', pdir.name)}>.mp4"
                         f"（字幕避人+右上角水印+loudnorm -19LUFS）")
        elif stage == "qc":
            lines.append("[qc] 黑帧/静音扫描+逐镜联系表 → qc/qc_report.md")
    return lines


def run_project(project_dir: str | Path, config: dict, stage: str = "all",
                shot_filter: str | None = None, dry_run: bool = False) -> dict:
    pdir = Path(project_dir)
    if not pdir.is_dir():
        raise RunnerError(f"项目目录不存在：{pdir}")
    data = load_shots(pdir)
    stages = list(STAGES) if stage == "all" else [stage]
    state = load_state(pdir)
    for shot in data["shots"]:
        ensure_shot(state, str(shot["id"]))

    summary = {"project": str(pdir), "stages": stages, "done": [],
               "skipped": [], "failed": [], "output": "", "qc": None,
               "dry_run": dry_run}
    if dry_run:
        print("\n".join(plan_lines(pdir, data, config, stages, shot_filter, state)))
        print("[dry-run] 只打印计划，未连接任何服务、未写 state")
        return summary

    for current in stages:
        set_stage(pdir, state, current)
        if current in _STAGE_FIELD:
            field = _STAGE_FIELD[current]
            for shot in data["shots"]:
                sid = str(shot["id"])
                if shot_filter and sid != shot_filter:
                    continue
                artifact = _STAGE_ARTIFACT[current](pdir, sid)
                if is_done(state, sid, field, artifact):
                    print(f"[{current}] {sid} 跳过（断点续跑）")
                    summary["skipped"].append(f"{current}:{sid}")
                    continue
                try:
                    if current == "upscale":
                        do_upscale(pdir, data, shot, config, state)
                    else:
                        _STAGE_FN[current](pdir, data, shot, config)
                    note = ensure_shot(state, sid).get("upscale_note", "") \
                        if current == "upscale" else ""
                    set_shot_status(pdir, state, sid, field, "done", error=note)
                    print(f"[{current}] {sid} done → {artifact}")
                    summary["done"].append(f"{current}:{sid}")
                except (RunnerError, ComfyError, ComposeError, OSError) as exc:
                    set_shot_status(pdir, state, sid, field, "failed", error=str(exc))
                    print(f"[{current}] {sid} FAILED：{exc}", file=sys.stderr)
                    summary["failed"].append(f"{current}:{sid}: {exc}")
            if summary["failed"] and stage == "all":
                set_stage(pdir, state, "failed")
                print("[runner] 有镜失败，停在当前阶段；修好后重跑自动续跑，"
                      "或 --shot 单镜重跑", file=sys.stderr)
                return summary
        elif current == "compose":
            try:
                out = compose_project(pdir, config)
                summary["output"] = str(out)
                set_stage(pdir, state, "compose", output=str(out))
            except ComposeError as exc:
                set_stage(pdir, state, "failed")
                summary["failed"].append(f"compose: {exc}")
                print(f"[compose] FAILED：{exc}", file=sys.stderr)
                return summary
        elif current == "qc":
            result = run_qc(pdir, config)
            summary["qc"] = result
            set_stage(pdir, state, "qc" if result["passed"] else "failed",
                      qc_report=result["report"])
            if not result["passed"]:
                summary["failed"].append("qc: 质检未通过，见 qc/qc_report.md")

    if not summary["failed"]:
        set_stage(pdir, state, "done" if stage == "all" else stages[-1])
    save_state(pdir, state)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pipeline.runner",
                                     description="短剧流水线调度运行器")
    parser.add_argument("project_dir", help="项目目录（含 shots.json）")
    parser.add_argument("--stage", default="all",
                        choices=[*STAGES, "all"], help="跑哪个阶段（默认 all）")
    parser.add_argument("--shot", default=None, help="只跑单镜，如 S01")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印计划，不连服务")
    parser.add_argument("--config", default=None, help="config.json 路径")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    try:
        summary = run_project(args.project_dir, config, stage=args.stage,
                              shot_filter=args.shot, dry_run=args.dry_run)
    except (RunnerError, ComposeError) as exc:
        print(f"[runner] 错误：{exc}", file=sys.stderr)
        return 2
    if summary["failed"]:
        print(f"[runner] 失败 {len(summary['failed'])} 项：", file=sys.stderr)
        for item in summary["failed"]:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("[runner] 完成" + (f"，成片 {summary['output']}" if summary["output"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
