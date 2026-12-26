"""番茄时钟核心状态机模块（无 GUI 依赖）。"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import date
from typing import Literal

PomodoroPhase = Literal["idle", "focus", "short_break", "long_break"]


@dataclass
class PomodoroConfig:
    """番茄时钟配置参数。"""

    focus_min: int = 25
    short_break_min: int = 5
    long_break_min: int = 15
    rounds_before_long: int = 4
    auto_next: bool = False

    def normalized(self) -> "PomodoroConfig":
        return PomodoroConfig(
            focus_min=max(1, min(180, int(self.focus_min))),
            short_break_min=max(1, min(60, int(self.short_break_min))),
            long_break_min=max(1, min(90, int(self.long_break_min))),
            rounds_before_long=max(1, min(12, int(self.rounds_before_long))),
            auto_next=bool(self.auto_next),
        )


@dataclass
class PomodoroEvent:
    """番茄阶段结束事件。"""

    completed_phase: PomodoroPhase
    next_phase: PomodoroPhase
    auto_started: bool


class PomodoroTimer:
    """基于单调时钟的番茄时钟状态机（避免系统时间变更或休眠导致漂移）。"""

    def __init__(
        self,
        config: PomodoroConfig | None = None,
        completed_today: int = 0,
        completed_date: str | None = None,
    ) -> None:
        self.config = (config or PomodoroConfig()).normalized()
        self.phase: PomodoroPhase = "idle"
        self.running: bool = False
        self.round_index: int = 1
        self._total_sec: float = float(self.config.focus_min * 60)
        self._remaining_sec: float = self._total_sec
        self._end_mono: float | None = None
        today_str = date.today().isoformat()
        if completed_date == today_str:
            self.completed_today = max(0, int(completed_today))
            self.completed_date = today_str
        else:
            self.completed_today = 0
            self.completed_date = today_str

    def _roll_day(self, today: str | None = None) -> None:
        cur = today or date.today().isoformat()
        if cur != self.completed_date:
            self.completed_date = cur
            self.completed_today = 0

    def _phase_duration(self, phase: PomodoroPhase) -> float:
        if phase == "short_break":
            return float(self.config.short_break_min * 60)
        if phase == "long_break":
            return float(self.config.long_break_min * 60)
        return float(self.config.focus_min * 60)

    def _next_phase_after(self, phase: PomodoroPhase) -> tuple[PomodoroPhase, int]:
        if phase == "focus":
            if self.round_index >= self.config.rounds_before_long:
                return "long_break", self.round_index
            return "short_break", self.round_index
        if phase == "short_break":
            return "focus", self.round_index + 1
        if phase == "long_break":
            return "focus", 1
        return "focus", 1

    def update_config(self, config: PomodoroConfig) -> None:
        self.config = config.normalized()
        if self.phase == "idle":
            self._total_sec = float(self.config.focus_min * 60)
            self._remaining_sec = self._total_sec
        elif not self.running and self._remaining_sec > self._phase_duration(self.phase):
            new_total = self._phase_duration(self.phase)
            self._total_sec = new_total
            self._remaining_sec = new_total

    def start(self, now_mono: float | None = None) -> None:
        mono = time.monotonic() if now_mono is None else now_mono
        if self.phase == "idle":
            self.phase = "focus"
            self.round_index = 1
            self._total_sec = self._phase_duration("focus")
            self._remaining_sec = self._total_sec
        self.running = True
        self._end_mono = mono + max(0.0, self._remaining_sec)

    def pause(self, now_mono: float | None = None) -> None:
        if not self.running:
            return
        self._remaining_sec = self.remaining_seconds(now_mono)
        self._end_mono = None
        self.running = False

    def resume(self, now_mono: float | None = None) -> None:
        if self.phase == "idle":
            self.start(now_mono)
            return
        if self.running:
            return
        mono = time.monotonic() if now_mono is None else now_mono
        self.running = True
        self._end_mono = mono + max(0.0, self._remaining_sec)

    def start_or_toggle(self, now_mono: float | None = None) -> None:
        if self.phase == "idle":
            self.start(now_mono)
        elif self.running:
            self.pause(now_mono)
        else:
            self.resume(now_mono)

    def reset(self) -> None:
        self.phase = "idle"
        self.running = False
        self.round_index = 1
        self._total_sec = self._phase_duration("focus")
        self._remaining_sec = self._total_sec
        self._end_mono = None

    def skip(self, now_mono: float | None = None) -> None:
        """跳过当前阶段（不计入今日完成数），进入下一阶段。"""
        if self.phase == "idle":
            return
        next_phase, next_round = self._next_phase_after(self.phase)
        was_running = self.running
        self.phase = next_phase
        self.round_index = next_round
        self._total_sec = self._phase_duration(next_phase)
        self._remaining_sec = self._total_sec
        if was_running and self.config.auto_next:
            mono = time.monotonic() if now_mono is None else now_mono
            self.running = True
            self._end_mono = mono + self._total_sec
        else:
            self.running = False
            self._end_mono = None

    def tick(self, now_mono: float | None = None, today: str | None = None) -> PomodoroEvent | None:
        self._roll_day(today)
        if not self.running or self._end_mono is None:
            return None
        mono = time.monotonic() if now_mono is None else now_mono
        rem = self._end_mono - mono
        if rem > 0.0:
            self._remaining_sec = rem
            return None

        completed = self.phase
        if completed == "focus":
            self.completed_today += 1
        next_phase, next_round = self._next_phase_after(completed)
        self.phase = next_phase
        self.round_index = next_round
        self._total_sec = self._phase_duration(next_phase)
        self._remaining_sec = self._total_sec

        # 休眠恢复或超时一次只完成一个阶段，避免连环补发提示音
        if self.config.auto_next:
            self.running = True
            self._end_mono = mono + self._total_sec
            return PomodoroEvent(completed_phase=completed, next_phase=next_phase, auto_started=True)
        self.running = False
        self._end_mono = None
        return PomodoroEvent(completed_phase=completed, next_phase=next_phase, auto_started=False)

    def is_active(self) -> bool:
        return self.phase != "idle"

    def remaining_seconds(self, now_mono: float | None = None) -> float:
        if self.running and self._end_mono is not None:
            mono = time.monotonic() if now_mono is None else now_mono
            return max(0.0, self._end_mono - mono)
        return max(0.0, self._remaining_sec)

    def total_seconds(self) -> float:
        return max(1.0, self._total_sec)

    def progress(self, now_mono: float | None = None) -> float:
        """返回剩余比例（1.0 -> 0.0），用于外圈进度弧随时间顺时针收短。"""
        if self.phase == "idle":
            return 0.0
        return max(0.0, min(1.0, self.remaining_seconds(now_mono) / self.total_seconds()))

    def format_mmss(self, now_mono: float | None = None) -> str:
        secs = int(math.ceil(self.remaining_seconds(now_mono)))
        mins, rem = divmod(max(0, secs), 60)
        return f"{mins:02d}:{rem:02d}"

    def format_orb_label(self, now_mono: float | None = None) -> str:
        secs = int(math.ceil(self.remaining_seconds(now_mono)))
        if secs <= 0:
            return "0s"
        if secs >= 60:
            return f"{(secs + 59) // 60}m"
        return f"{secs}s"

    def phase_label(self) -> str:
        if self.phase == "focus":
            base = f"专注 · {self.round_index}/{self.config.rounds_before_long}"
            return base if self.running else f"已暂停 · {base}"
        if self.phase == "short_break":
            return "短休" if self.running else "已暂停 · 短休"
        if self.phase == "long_break":
            return "长休" if self.running else "已暂停 · 长休"
        return "未开始"
