"""The rule of the ``make hil`` test on recorded runs: the old firmware is bad, the new one good."""

from itertools import combinations

import pytest

from stand.video.analyze.limits import longest_pause_ms, pauses_ok, typical_pause_ms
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
