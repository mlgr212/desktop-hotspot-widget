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


def schedule_shutdown(hour: int, minute: int) -> ShutdownResult:
    """设定系统定时关机（先取消旧计划再设置新时间）。"""
    try:
        target = compute_target_datetime(hour, minute)
    except ValueError as exc:
        return ShutdownResult(ok=False, message=str(exc))

    seconds = max(1, int((target - datetime.now()).total_seconds()))

    # 忽略 1116（当前没有待执行的关机任务），避免 1190 冲突
    _run_shutdown(["/a"])
    code, out, err = _run_shutdown(["/s", "/t", str(seconds)])
    if code == 0:
        day_label = "今日" if target.date() == datetime.now().date() else "明日"
        return ShutdownResult(
            ok=True,
            message=f"已设定 {day_label} {target.strftime('%H:%M')} 自动关机",
            target_time=target,
        )

    detail = err or out or f"错误码 {code}"
    return ShutdownResult(ok=False, message=f"设定关机失败: {detail}")


def cancel_shutdown() -> ShutdownResult:
    """取消已设定的系统关机。"""
    code, out, err = _run_shutdown(["/a"])
    if code == 0:
        return ShutdownResult(ok=True, message="已取消定时关机", target_time=None)
    if code == 1116:
        return ShutdownResult(ok=True, message="当前没有待执行的定时关机", target_time=None)

    detail = err or out or f"错误码 {code}"
    return ShutdownResult(ok=False, message=f"取消关机失败: {detail}")


def format_remaining(target: datetime, now: datetime | None = None) -> str:
    """格式化剩余倒计时字符串。"""
    current = now or datetime.now()
    diff = int((target - current).total_seconds())
    if diff <= 0:
        return "即将关机"
    hours, rem = divmod(diff, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
