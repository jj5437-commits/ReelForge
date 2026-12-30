"""ffmpeg 合成：统一分辨率/fps → concat → ASS 字幕（避人位置、白字黑描边无发光）
→ 右上角水印（文字可设置，留空不要）白字描边 → 音轨 loudnorm -19 LUFS → output/<title>.mp4。

规矩：片头不黑屏（不加 fade-in 黑场）、无下集预告（本模块不生成）、
修复版不覆盖旧名（已存在自动 -v2/-v3）。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

# ASS alignment（小键盘布局）：1左下 2中下 3右下 4左中 6右中
SUBTITLE_ALIGN = {
    "bottom": 2, "bottom_left": 1, "bottom_right": 3,
    "mid_left": 4, "mid_right": 6,
}


class ComposeError(RuntimeError):
    pass


def load_shots(project_dir: str | Path) -> dict:
    path = Path(project_dir) / "shots.json"
    if not path.is_file():
        raise ComposeError(f"缺 shots.json：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ComposeError(f"shots.json 解析失败：{path}（{exc}）") from exc
    if not data.get("shots"):
        raise ComposeError(f"shots.json 里没有 shots：{path}")
    return data


def probe_duration(path: str | Path, ffprobe: str = "ffprobe") -> float | None:
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return float(json.loads(proc.stdout)["format"]["duration"])
    except Exception:
        return None


def has_audio_stream(path: str | Path, ffprobe: str = "ffprobe") -> bool:
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return bool(proc.stdout.strip())
    except Exception:
        return False


def detect_cjk_font(config: dict) -> tuple[str, str, str]:
    """返回 (字体文件路径, 字体族名, 警告)。中文字体缺失时警告不中断。"""
    font_file = str(config.get("font_file") or "")
    font_name = str(config.get("font_name") or "")
    if font_file:
        if Path(font_file).is_file():
            return font_file, font_name or Path(font_file).stem, ""
        return "", font_name, f"config.font_file 不存在：{font_file}，改用系统字体探测"
    # Windows: no fc-match; probe the stock CJK fonts directly.
    win_fonts = [
        ("C:/Windows/Fonts/msyh.ttc", "Microsoft YaHei"),
        ("C:/Windows/Fonts/msyhbd.ttc", "Microsoft YaHei"),
        ("C:/Windows/Fonts/simhei.ttf", "SimHei"),
        ("C:/Windows/Fonts/simsun.ttc", "SimSun"),
        ("C:/Windows/Fonts/Deng.ttf", "DengXian"),
    ]
    for cand, fam in win_fonts:
        if Path(cand).is_file():
            return cand, font_name or fam, ""
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            proc = subprocess.run([fc_match, "-f", "%{file}\t%{family}", ":lang=zh"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
            file_part, _, family = proc.stdout.partition("\t")
            if file_part and Path(file_part.strip()).is_file():
                fam = (font_name or family.split(",")[0]).strip()
                return file_part.strip(), fam, ""
        except (OSError, subprocess.TimeoutExpired):
            pass
    return "", font_name or "sans-serif", \
        "未检测到中文字体（fc-match :lang=zh 无结果），中文字幕/水印可能显示为方框；" \
        "请在 config.json 里设置 font_file 指向中文字体文件"


def _ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def build_ass(shots: list[dict], width: int, height: int, font_name: str) -> str:
    """按分镜时长累计时间轴生成 ASS；每种 subtitle_pos 一个样式。"""
    font_size = max(28, round(height * 0.045))
    margin_v = round(height * 0.04)
    margin_h = round(width * 0.04)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
    ]
    for pos, align in SUBTITLE_ALIGN.items():
        # 白字(&H00FFFFFF) 黑描边(&H00000000) Outline=2.5 Shadow=0 无发光
        lines.append(
            f"Style: {pos},{font_name},{font_size},&H00FFFFFF,&H00FFFFFF,"
            f"&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2.5,0,{align},"
            f"{margin_h},{margin_h},{margin_v},1")
    lines += ["", "[Events]",
              "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
              "MarginV, Effect, Text"]
    t = 0.0
    for shot in shots:
        dur = float(shot.get("duration_sec") or 0)
        text = str(shot.get("subtitle") or "").strip()
        if text and dur > 0:
            pos = shot.get("subtitle_pos") or "bottom"
            if pos not in SUBTITLE_ALIGN:
                pos = "bottom"
            safe = text.replace("\r", "").replace("\n", r"\N")
            lines.append(f"Dialogue: 0,{_ass_time(t)},{_ass_time(t + dur)},"
                         f"{pos},,0,0,0,,{safe}")
        t += dur
    return "\n".join(lines) + "\n"


def _escape_filter_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _escape_drawtext(text: str) -> str:
    return (text.replace("\\", r"\\").replace(":", r"\:")
            .replace("'", r"\'").replace("%", r"\%"))


def next_output_path(project_dir: Path, title: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|]', "_", title).strip() or "output"
    out_dir = project_dir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    cand = out_dir / f"{safe}.mp4"
    version = 2
    while cand.exists():
        cand = out_dir / f"{safe}-v{version}.mp4"
        version += 1
    return cand


def find_clip(project_dir: Path, shot_id: str) -> Path | None:
    for sub in ("clips_up", "clips"):
        cand = project_dir / sub / f"{shot_id}.mp4"
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def compose_project(project_dir: str | Path, config: dict) -> Path:
    """合成成片，返回输出路径。缺镜/ffmpeg 失败抛 ComposeError。"""
    pdir = Path(project_dir)
    data = load_shots(pdir)
    shots = data["shots"]
    title = str(data.get("title") or pdir.name)
    ffmpeg = str(config.get("ffmpeg") or "ffmpeg")
    ffprobe = str(config.get("ffprobe") or "ffprobe")
    width = int(config.get("output_width") or 1280)
    height = int(config.get("output_height") or 720)
    fps = int(config.get("fps") or 25)

    clips: list[Path] = []
    missing = []
    for shot in shots:
        clip = find_clip(pdir, str(shot["id"]))
        if clip is None:
            missing.append(str(shot["id"]))
        else:
            clips.append(clip)
    if missing:
        raise ComposeError(f"缺 clip 文件（clips_up/ 或 clips/ 下）：{', '.join(missing)}，"
                           f"先跑 clips/upscale 阶段")

    font_file, font_name, font_warn = detect_cjk_font(config)
    if font_warn:
        print(f"[compose] 警告：{font_warn}")

    ass_path = pdir / "output" / "_subtitles.ass"
    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(build_ass(shots, width, height, font_name), encoding="utf-8")

    track = next((pdir / "assets" / name for name in ("track.wav", "track.mp3")
                  if (pdir / "assets" / name).is_file()), None)
    clip_audio = [has_audio_stream(c, ffprobe) for c in clips]
    total_dur = sum(float(s.get("duration_sec") or 0) for s in shots)

    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for clip in clips:
        cmd += ["-i", str(clip)]
    track_idx = None
    if track is not None:
        track_idx = len(clips)
        cmd += ["-i", str(track)]

    filters: list[str] = []
    for i, shot in enumerate(shots):
        dur = float(shot.get("duration_sec") or 0)
        # tpad 克隆末帧再 trim：短镜补齐、长镜裁掉，时间轴与字幕严格对齐
        filters.append(
            f"[{i}:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
            f"tpad=stop_mode=clone:stop=-1,trim=0:{dur:.3f},setpts=PTS-STARTPTS[v{i}]")
        if track is None and all(clip_audio):
            filters.append(f"[{i}:a]aresample=44100,apad,atrim=0:{dur:.3f},"
                            f"asetpts=PTS-STARTPTS[a{i}]")
    v_labels = "".join(f"[v{i}]" for i in range(len(shots)))
    filters.append(f"{v_labels}concat=n={len(shots)}:v=1:a=0[vcat]")

    sub_filter = f"subtitles=filename='{_escape_filter_path(str(ass_path))}'"
    if font_file:
        sub_filter += f":fontsdir='{_escape_filter_path(str(Path(font_file).parent))}'"
    # 水印文字用户可设置（界面或 config.json 的 watermark_text）；留空 = 不要水印
    wm_raw = config.get("watermark_text", "清风制作")
    watermark = "" if wm_raw is None else str(wm_raw).strip()
    chain = sub_filter
    if watermark:
        wm_size = max(20, round(height * 0.035))
        draw = (f"drawtext=text='{_escape_drawtext(watermark)}'"
                f":fontsize={wm_size}:fontcolor=white:borderw=2:bordercolor=black"
                f":x=w-tw-{round(width * 0.02)}:y={round(height * 0.02)}")
        if font_file:
            draw += f":fontfile='{_escape_filter_path(font_file)}'"
        chain = f"{sub_filter},{draw}"
    # 不加 fade-in：片头第一帧就是画面，不黑屏
    filters.append(f"[vcat]{chain}[vout]")

    if track is not None:
        filters.append(f"[{track_idx}:a]aresample=44100,apad,atrim=0:{total_dur:.3f},"
                       f"loudnorm=I=-19:TP=-1.5:LRA=11[aout]")
    elif all(clip_audio):
        a_labels = "".join(f"[a{i}]" for i in range(len(shots)))
        filters.append(f"{a_labels}concat=n={len(shots)}:v=0:a=1[acat]")
        filters.append("[acat]loudnorm=I=-19:TP=-1.5:LRA=11[aout]")
    else:
        print("[compose] 警告：无 assets/track.wav|mp3 且部分 clip 无音轨，"
              "成片将带静音轨")
        filters.append(f"anullsrc=channel_layout=stereo:sample_rate=44100,"
                       f"atrim=0:{total_dur:.3f}[aout]")

    out_path = next_output_path(pdir, title)
    cmd += ["-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-c:a", "aac", "-ar", "44100",
            "-movflags", "+faststart", str(out_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not out_path.is_file():
        raise ComposeError(f"ffmpeg 合成失败（rc={proc.returncode}）："
                           f"{proc.stderr.strip()[-1500:]}")
    print(f"[compose] 成片：{out_path}（{len(shots)} 镜，约 {total_dur:.1f}s，"
          f"音轨={'整轨' if track else 'clip 音轨/静音'}）")
    return out_path
