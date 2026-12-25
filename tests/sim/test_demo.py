import pytest

from sim.demo import find_problems
from stand.video.analyze.order import check_order
from stand.video.analyze.tags import TagReading


def judge(tags: list[int | None], seconds: float = 1) -> list[str]:
    readings = [None if tag is None else TagReading(tag, 0.0, 0.0) for tag in tags]
    order = check_order([tag for tag in tags if tag is not None])
    return find_problems(readings, order, seconds)


GOOD = [tag for tag in range(20) for _ in range(2)]  # 1 с: 20 номеров, каждый в двух кадрах


def test_accepts_good_recording():
    assert judge(GOOD) == []


def test_accepts_up_to_five_percent_unread():
    assert judge([None if i in (1, 21) else tag for i, tag in enumerate(GOOD)]) == []
    assert judge([None if i in (1, 21, 31) else tag for i, tag in enumerate(GOOD)]) != []


def test_rejects_wrong_order():
    assert judge([*GOOD[:10], 3, *GOOD[10:]]) == ["номера идут не по порядку"]


@pytest.mark.parametrize("tags", [GOOD[:20], [7] * 40, [None] * 40, []])
def test_rejects_when_video_stops_or_never_starts(tags):
    # Половина записи, застывший кадр, ни одной метки, ни одного кадра.
    assert judge(tags) != []
