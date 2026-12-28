"""The rules by which the hardware test decides whether the firmware is good enough."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from statistics import median

from stand.common.results import METRICS_FILE, read_metrics

PAUSE_RUNS = 3
# Every repeat has its own name: otherwise metrics.jsonl and frames_*.csv could not tell them apart.
PAUSE_REPEATS = [f"loss_only_run{i}" for i in range(1, PAUSE_RUNS + 1)]
MAX_PAUSE_MS = 1500


def longest_pause_ms(run_dir: Path, scenario: str) -> float:
    """The longest pause (``freeze_max_ms``) of one profile in a recorded run."""
    found = [
        m.value
        for m in read_metrics(run_dir / METRICS_FILE)
        if (m.scenario, m.metric) == (scenario, "freeze_max_ms")
    ]
    if len(found) != 1:
        raise ValueError(f"{run_dir.name}: {len(found)} freeze_max_ms for {scenario}, need 1")
    return found[0]


def typical_pause_ms(pauses_ms: Sequence[float]) -> float:
    """The middle one of three: a single unusually long or short pause does not shift it."""
    if len(pauses_ms) != PAUSE_RUNS:
        raise ValueError(f"runs needed: {PAUSE_RUNS}, got: {len(pauses_ms)}")
    return median(pauses_ms)


def pauses_ok(pauses_ms: Sequence[float]) -> bool:
    return typical_pause_ms(pauses_ms) <= MAX_PAUSE_MS
