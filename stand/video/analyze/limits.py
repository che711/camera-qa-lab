"""Правила, по которым тест на железе решает, годится ли прошивка."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from statistics import median

from stand.common.results import METRICS_FILE, read_metrics

PAUSE_RUNS = 3
MAX_PAUSE_MS = 1500


def longest_pause_ms(run_dir: Path, scenario: str) -> float:
    """Самая долгая пауза (``freeze_max_ms``) одного профиля в записанном прогоне."""
    found = [
        m.value
        for m in read_metrics(run_dir / METRICS_FILE)
        if (m.scenario, m.metric) == (scenario, "freeze_max_ms")
    ]
    if len(found) != 1:
        raise ValueError(f"{run_dir.name}: freeze_max_ms у {scenario} — {len(found)} шт., нужно 1")
    return found[0]


def typical_pause_ms(pauses_ms: Sequence[float]) -> float:
    """Средняя по величине из трёх: одна случайно долгая или короткая пауза её не сдвинет."""
    if len(pauses_ms) != PAUSE_RUNS:
        raise ValueError(f"нужно прогонов: {PAUSE_RUNS}, получено: {len(pauses_ms)}")
    return median(pauses_ms)


def pauses_ok(pauses_ms: Sequence[float]) -> bool:
    return typical_pause_ms(pauses_ms) <= MAX_PAUSE_MS
