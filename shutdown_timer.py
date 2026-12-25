"""Windows 定时关机控制模块。"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ShutdownResult:
    """定时关机操作结果。"""

    ok: bool
    message: str
    target_time: datetime | None = None


def compute_target_datetime(hour: int, minute: int, now: datetime | None = None) -> datetime:
    """根据时/分计算下一次关机时间（若已过当前时刻则顺延至次日）。"""
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("请输入有效时间（小时 0-23，分钟 0-59）")

    current = now or datetime.now()
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= current + timedelta(seconds=10):
        target += timedelta(days=1)
    return target


def _run_shutdown(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["shutdown", *args],
        capture_output=True,
        text=True,
        encoding="gbk",
        errors="replace",
        timeout=5,
        creationflags=_CREATE_NO_WINDOW,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def abort_system_shutdown() -> None:
    """静默取消可能存在的系统级关机计划（不弹任何提醒）。"""
    try:
        _run_shutdown(["/a"])
    except Exception:
        pass


def execute_shutdown_now() -> None:
    """立即执行关机（倒计时为 0 秒，不触发 Windows 提前提醒弹窗）。"""
    try:
        _run_shutdown(["/s", "/t", "0"])
    except Exception:
        pass


def format_remaining(target: datetime, now: datetime | None = None) -> str:
    """格式化剩余倒计时字符串。"""
    current = now or datetime.now()
    diff = int((target - current).total_seconds())
    if diff <= 0:
        return "即将关机"
    hours, rem = divmod(diff, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
