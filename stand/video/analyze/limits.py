"""The rules by which the hardware tests decide whether the firmware is good enough."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from statistics import median

from stand.common.results import METRICS_FILE, read_metrics
from stand.events.score import Outcome

PAUSE_RUNS = 3
# Every repeat has its own name: otherwise metrics.jsonl and frames_*.csv could not tell them apart.
PAUSE_REPEATS = [f"loss_only_run{i}" for i in range(1, PAUSE_RUNS + 1)]
MAX_PAUSE_MS = 1500
# The camera sends a lost packet again and again, and every wait is twice as long as the one before.
# So after an outage of 5 s the next attempt comes in about 5 s at the latest. The longest of the 60
# waits of 31 December 2026 was 3.6 s.
MAX_AFTER_OUTAGE_MS = 5000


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


def event_problem(outcome: Outcome) -> str | None:
    """What is wrong with the event about this person; None: nothing."""
    if outcome.missed_by == "model":
        return "the camera did not see the person"
    if outcome.missed_by == "network":
        return "the camera saw the person, but the event did not arrive"
    late = outcome.after_outage_ms
    if late is not None and late > MAX_AFTER_OUTAGE_MS:
        return f"the event came only {late / 1000:.2f} s after the network was back"
    return None
