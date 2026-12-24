"""Что увидел зритель: кадры в секунду, замирания и на сколько отстала картинка."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from stand.video.analyze.tags import TagReading

FREEZE_MS = 200  # номер в метке не меняется дольше — это замирание


@dataclass(frozen=True)
class ViewedFrame:
    camera_us: int  # когда кадр пришёл с сенсора, часы камеры
    arrived_us: int  # когда дошёл до зрителя, часы компьютера
    reading: TagReading | None


@dataclass(frozen=True)
class ViewStats:
    seconds: float
    fps: float
    freezes: int
    frozen_ms: float  # сколько всего простояла картинка
    longest_freeze_ms: float
    # Время прихода минус время кадра у камеры. Часы разные, поэтому само число ничего не
    # значит, смысл имеет только разница с прогоном по чистой сети. None — кадров не было.
    lag_p50_ms: float | None
    lag_p95_ms: float | None

    @property
    def freezes_per_min(self) -> float:
        return self.freezes * 60 / self.seconds

    @property
    def frozen_ms_per_min(self) -> float:
        return self.frozen_ms * 60 / self.seconds


def changes(frames: Sequence[ViewedFrame]) -> list[int]:
    """Когда зритель видел новый номер. Непрочитанный кадр новым не считается."""
    moments, last = [], None
    for frame in frames:
        if frame.reading is not None and frame.reading.tag != last:
            last = frame.reading.tag
            moments.append(frame.arrived_us)
    return moments


def measure(frames: Sequence[ViewedFrame], start_us: int, end_us: int) -> ViewStats:
    """Статистика за отрезок. ``frames`` — вся запись: замирание может начаться до отрезка."""
    moments = changes(frames)
    # Если до конца отрезка ничего не пришло, картинка простояла до самого конца.
    edges = [min([start_us, *moments]), *moments, max([end_us, *moments])]
    frozen = []
    for begin, end in pairwise(edges):
        overlap = min(end, end_us) - max(begin, start_us)
        if end - begin > FREEZE_MS * 1000 and overlap > 0:
            frozen.append(overlap / 1000)
    inside = [f for f in frames if start_us <= f.arrived_us < end_us]
    lags = [(f.arrived_us - f.camera_us) / 1000 for f in inside]
    seconds = (end_us - start_us) / 1e6
    return ViewStats(
        seconds=seconds,
        fps=len(inside) / seconds,
        freezes=len(frozen),
        frozen_ms=sum(frozen),
        longest_freeze_ms=max(frozen, default=0.0),
        lag_p50_ms=float(np.percentile(lags, 50)) if lags else None,
        lag_p95_ms=float(np.percentile(lags, 95)) if lags else None,
    )


def recovery_ms(frames: Sequence[ViewedFrame], outage_end_us: int) -> float | None:
    """От конца обрыва до первого нового номера. None — видео так и не вернулось."""
    after = [moment for moment in changes(frames) if moment >= outage_end_us]
    return (after[0] - outage_end_us) / 1000 if after else None
