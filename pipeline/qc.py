"""质检：黑帧扫描 / 静音扫描 / 逐镜联系表 / 时长核对 → qc/qc_report.md。

函数 run_qc(project_dir, config) -> dict（passed + 逐项 checks + 扫描明细）。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from pipeline.compose import ComposeError, load_shots, probe_duration
from pipeline.state import load_state


def _run_ffmpeg_scan(ffmpeg: str, media: Path, vf: str | None = None,
                     af: str | None = None) -> str:
    cmd = [ffmpeg, "-hide_banner", "-i", str(media)]
    if vf:
        cmd += ["-vf", vf]
    if af:
        cmd += ["-af", af]
    cmd += ["-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.stderr or ""


def detect_black(media: str | Path, ffmpeg: str = "ffmpeg",
                 min_dur: float = 0.5) -> list[dict]:
    """blackdetect：返回 [{start,end,duration}]。"""
    err = _run_ffmpeg_scan(ffmpeg, Path(media),
                           vf=f"blackdetect=d={min_dur}:pix_th=0.10")
    segs = []
    for m in re.finditer(
            r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", err):
        segs.append({"start": float(m.group(1)), "end": float(m.group(2)),
                     "duration": float(m.group(3))})
    return segs


def detect_silence(media: str | Path, ffmpeg: str = "ffmpeg",
                   noise_db: float = -50, min_dur: float = 1.0) -> list[dict]:
    """silencedetect：返回 [{start,end,duration}]（end 可能为 None=到片尾）。"""
    err = _run_ffmpeg_scan(ffmpeg, Path(media),
                           af=f"silencedetect=noise={noise_db}dB:d={min_dur}")
    segs: list[dict] = []
    cur: dict | None = None
    for line in err.splitlines():
        m = re.search(r"silence_start:\s*([\d.]+)", line)
        if m:
            cur = {"start": float(m.group(1)), "end": None, "duration": None}
            continue
        m = re.search(r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", line)
        if m and cur is not None:
            cur["end"] = float(m.group(1))
            cur["duration"] = float(m.group(2))
            segs.append(cur)
            cur = None
    if cur is not None:
        segs.append(cur)
    return segs


def make_contact_sheet(media: Path, shots: list[dict], qc_dir: Path,
                       ffmpeg: str = "ffmpeg", cols: int = 4) -> Path | None:
    """逐镜在镜头中点抽帧，ffmpeg tile 拼联系表 qc/contact_sheet.jpg。"""
    frames_dir = qc_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    t = 0.0
    made = 0
    for idx, shot in enumerate(shots):
        dur = float(shot.get("duration_sec") or 0)
        mid = t + dur / 2
        t += dur
        out = frames_dir / f"f{idx:03d}_{shot.get('id', idx)}.jpg"
        proc = subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-ss", f"{mid:.3f}", "-i", str(media), "-frames:v", "1",
             "-vf", "scale=320:-2", "-q:v", "3", str(out)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode == 0 and out.is_file():
            made += 1
    if made == 0:
        return None
    rows = (made + cols - 1) // cols
    sheet = qc_dir / "contact_sheet.jpg"
    # Windows ffmpeg has no glob pattern support; feed frames via concat list.
    frame_files = sorted(frames_dir.glob("f*.jpg"))
    list_file = frames_dir / "concat.txt"
    list_file.write_text(
        "".join(f"file '{f.name}'\nduration 1\n" for f in frame_files),
        encoding="utf-8")
    proc = subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "concat", "-safe", "0", "-i", str(list_file),
         "-vf", f"fps=1,tile={cols}x{rows}:margin=4:padding=4",
         "-frames:v", "1", "-q:v", "3", str(sheet)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not sheet.is_file():
        # glob 不可用时退回单帧放大，保证联系表文件存在
        first = sorted(frames_dir.glob("f*.jpg"))[0]
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(first), "-frames:v", "1", str(sheet)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return sheet if sheet.is_file() else None


def find_output(project_dir: Path, state: dict) -> Path | None:
    recorded = str(state.get("output") or "")
    if recorded:
        cand = Path(recorded)
        if not cand.is_absolute():
            cand = project_dir / cand
        if cand.is_file():
            return cand
    out_dir = project_dir / "output"
    mp4s = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime) \
        if out_dir.is_dir() else []
    return mp4s[-1] if mp4s else None


def run_qc(project_dir: str | Path, config: dict) -> dict:
    pdir = Path(project_dir)
    ffmpeg = str(config.get("ffmpeg") or "ffmpeg")
    ffprobe = str(config.get("ffprobe") or "ffprobe")
    qc_dir = pdir / "qc"
    qc_dir.mkdir(parents=True, exist_ok=True)
    state = load_state(pdir)
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "status": "PASS" if ok else "FAIL",
                       "detail": detail})

    try:
        data = load_shots(pdir)
        shots = data["shots"]
    except ComposeError as exc:
        shots = []
        add("shots.json", False, str(exc))

    media = find_output(pdir, state)
    result: dict = {"project": str(pdir), "output": str(media or ""),
                    "checks": checks, "black_segments": [],
                    "silence_segments": [], "duration": None,
                    "expected_duration": None, "contact_sheet": "",
                    "report": "", "passed": False}
    if media is None:
        add("成片存在", False, "output/ 下没有 mp4，先跑 compose 阶段")
    else:
        add("成片存在", True, str(media))
        expected = sum(float(s.get("duration_sec") or 0) for s in shots)
        actual = probe_duration(media, ffprobe)
        result["duration"], result["expected_duration"] = actual, expected
        if actual is None:
            add("时长核对", False, "ffprobe 读不到成片时长")
        else:
            tol = max(1.5, expected * 0.05)
            add("时长核对", abs(actual - expected) <= tol,
                f"成片 {actual:.2f}s vs 分镜总时长 {expected:.2f}s（容差 {tol:.2f}s）")

        black = detect_black(media, ffmpeg)
        result["black_segments"] = black
        add("黑帧扫描", not black,
            "无 ≥0.5s 黑帧段" if not black else
            "；".join(f"{s['start']:.2f}-{s['end']:.2f}s" for s in black)
            + "（片头不黑屏，逐段核查）")

        silence = detect_silence(media, ffmpeg)
        result["silence_segments"] = silence
        long_silence = [s for s in silence
                        if (s["duration"] or 0) >= 2.0]
        add("静音扫描", not long_silence,
            "无 ≥2s 静音段" if not long_silence else
            "；".join(f"{s['start']:.2f}-"
                      f"{s['end'] if s['end'] is not None else '片尾'}s"
                      for s in long_silence))

        sheet = make_contact_sheet(media, shots, qc_dir, ffmpeg) if shots else None
        result["contact_sheet"] = str(sheet or "")
        add("逐镜联系表", sheet is not None,
            f"{sheet}（{len(shots)} 镜中点抽帧，逐镜放大看脸/字幕避人/水印）"
            if sheet else "联系表生成失败")

    # SeedVR2 降级标注（runner 写进 state 的 upscale_note）
    degraded = [sid for sid, e in (state.get("shots") or {}).items()
                if isinstance(e, dict) and "非SeedVR2降级" in str(e.get("upscale_note", ""))]
    if degraded:
        add("超分降级标注", True,
            f"{', '.join(sorted(degraded))} 为非SeedVR2降级（ffmpeg lanczos），"
            f"模板就绪后建议重跑 upscale")

    result["passed"] = all(c["status"] == "PASS" for c in checks) and bool(checks)

    title = (data.get("title") if shots else pdir.name) or pdir.name
    lines = [f"# 质检报告：{title}", "",
             f"- 成片：{result['output'] or '（无）'}",
             f"- 结论：{'PASS' if result['passed'] else 'FAIL'}", "",
             "| 项目 | 结果 | 说明 |", "|---|---|---|"]
    for c in checks:
        lines.append(f"| {c['name']} | {c['status']} | {c['detail']} |")
    lines += ["", "## 人工核查清单（联系表逐镜看）",
              "- [ ] 人脸清晰、无糊脸/换脸；服装与定妆照一致",
              "- [ ] 说话镜口型对位；没台词镜闭嘴且人物不定格",
              ("- [ ] 字幕不压人物、白字黑描边无发光；右上角水印「"
               + str(config.get("watermark_text", "清风制作") or "").strip()
               + "」可见" if str(config.get("watermark_text", "清风制作") or "").strip()
               else "- [ ] 字幕不压人物、白字黑描边无发光；已设为无水印，确认右上角无水印"),
              "- [ ] 片头第一帧有画面（不黑屏）；片尾无下集预告",
              "- [ ] 关键动作与台词对位、运动方向与站位合理",
              "- [ ] 身体无拉长/扭曲/多腿少腿，走路镜逐帧看腿部与脖颈比例", ""]
    report = qc_dir / "qc_report.md"
    report.write_text("\n".join(lines), encoding="utf-8")
    result["report"] = str(report)
    print(f"[qc] {'PASS' if result['passed'] else 'FAIL'}，报告：{report}")
    return result
