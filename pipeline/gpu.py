"""GPU 温度/显存查询与过热暂停。无 nvidia-smi 时返回 None、绝不报错。"""
from __future__ import annotations

import shutil
import subprocess
import time


def query_gpu() -> dict | None:
    """返回 {"temp_c","mem_used_mib","mem_total_mib","name"} 或 None。"""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "--query-gpu=temperature.gpu,memory.used,memory.total,name",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    try:
        return {
            "temp_c": float(parts[0]),
            "mem_used_mib": float(parts[1]),
            "mem_total_mib": float(parts[2]),
            "name": parts[3] if len(parts) > 3 else "",
        }
    except (ValueError, IndexError):
        return None


def wait_gpu_cool(limit_c: float, poll_sec: float = 15,
                  timeout_sec: float | None = None,
                  *, _query=query_gpu, _sleep=time.sleep) -> bool:
    """温度超限则暂停轮询直到降到限值以下。查不到 GPU 直接放行。

    返回 True=可继续；False=超时仍过热（调用方决定是否中止）。
    """
    waited = 0.0
    while True:
        info = _query()
        if info is None:
            return True
        temp = info["temp_c"]
        if temp <= limit_c:
            if waited:
                print(f"[gpu] 温度已降至 {temp:.0f}°C（限 {limit_c:.0f}°C），继续")
            return True
        print(f"[gpu] 温度 {temp:.0f}°C 超过上限 {limit_c:.0f}°C，"
              f"暂停 {poll_sec:.0f}s 等降温（已等 {waited:.0f}s）…")
        if timeout_sec is not None and waited >= timeout_sec:
            print("[gpu] 等待降温超时")
            return False
        _sleep(poll_sec)
        waited += poll_sec
