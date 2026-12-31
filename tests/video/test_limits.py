"""The rule of the ``make hil`` test on recorded runs: the old firmware is bad, the new one good."""

from itertools import combinations

import pytest

from stand.events.receiver import Event
from stand.events.score import Outcome, Visit
from stand.video.analyze.limits import (
    event_problem,
    longest_pause_ms,
    pauses_ok,
    typical_pause_ms,
)
from stand.video.run import RESULTS


def recorded(name: str) -> list[float]:
    return [longest_pause_ms(path, "loss_only") for path in sorted(RESULTS.glob(f"*_{name}"))]


@pytest.mark.parametrize(
    ("name", "count", "ok"), [("loss_only_old", 8, False), ("loss_only_new", 6, True)]
)
def test_rule_on_recorded_runs(name, count, ok):
    pauses = recorded(name)
    assert len(pauses) == count
    # Whichever three runs you take, the answer is the same.
    assert {pauses_ok(three) for three in combinations(pauses, 3)} == {ok}


def test_one_unlucky_run_does_not_decide():
    assert typical_pause_ms([5900, 800, 1000]) == 1000
    assert pauses_ok([5900, 800, 1000])
    assert not pauses_ok([5900, 800, 1600])


def test_limit_itself_passes():
    assert pauses_ok([1500, 1500, 1500])
    assert not pauses_ok([1500.1, 1500.1, 1500.1])


def test_needs_exactly_three_runs():
    with pytest.raises(ValueError, match="runs needed: 3"):
        pauses_ok([800, 900])


def test_missing_metric_is_an_error():
    run = next(RESULTS.glob("*_loss_only_old"))
    with pytest.raises(ValueError, match="tunnel"):
        longest_pause_ms(run, "tunnel")


def outage(network_ms: float | None, seen: bool = True) -> Outcome:
    """The person came at 10 s, the camera wrote the event at 10.7, the network came back at 12."""
    visit = Visit(1, 3, 9_500_000, 10_000_000, 13_000_000, step=2, back_us=12_000_000)
    if not seen:
        return Outcome(visit)
    return Outcome(visit, Event(1, True, 0.9, 0, 0), camera_ms=700, network_ms=network_ms)


def test_an_event_must_come_within_5_s_after_an_outage():
    assert event_problem(outage(network_ms=6300)) is None  # 5 s after the return, the limit itself
    assert "5.10 s after the network was back" in event_problem(outage(network_ms=6400))


def test_a_lost_event_and_a_missed_person_are_different_problems():
    assert "did not arrive" in event_problem(outage(network_ms=None))
    assert "did not see" in event_problem(outage(network_ms=None, seen=False))
