"""Сверка прочитанных меток с логом TestCard.

Часы камеры и TestCard не сверены между собой, но идут одинаково. Поэтому разница «время кадра
у камеры минус время показа метки» должна быть почти постоянной: метка висит на экране один
период, и в него же укладывается разброс. Неверно прочитанный номер выбивается на период и больше.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

from stand.video.analyze.tags import TagReading
from stand.video.pattern.testcard import ShownFrame


@dataclass(frozen=True)
class LogCheck:
    matched: int  # номер сошёлся с логом
    wrong: int  # метка прочитана, но по времени её на экране быть не могло
    spread_ms: tuple[float, float]  # отклонения совпавших от медианы: от и до
    shown: int  # сколько кадров TestCard показал за время записи
    seen: int  # сколько из них попало хотя бы в один кадр камеры


def check_against_log(
    readings: Sequence[tuple[int, TagReading]],
    log: Sequence[ShownFrame],
    first: int,
    period_ms: int,
) -> LogCheck:
    """``readings`` — пары «время кадра у камеры, метка»; ``first`` — номер кадра TestCard,
    который был на экране примерно в начале записи.
    """
    by_tag: dict[int, list[ShownFrame]] = {}
    for shown in log:
        by_tag.setdefault(shown.tag, []).append(shown)
    start = next((s for s in log if s.frame >= first), None)
    if not readings or start is None:
        return LogCheck(0, len(readings), (0.0, 0.0), 0, 0)

    # Номера меток повторяются раз в полминуты: из одинаковых берём ближайшую по времени.
    guess = readings[0][0] - start.shown_us
    found = []
    for camera_us, reading in readings:
        same = by_tag.get(reading.tag)
        if same:
            shown = min(same, key=lambda s: abs(camera_us - s.shown_us - guess))
            found.append((camera_us - shown.shown_us, shown.frame, reading))
    if not found:
        return LogCheck(0, len(readings), (0.0, 0.0), 0, 0)
    middle = median(delta for delta, _, _ in found)
    good = [
        ((delta - middle) / 1000, frame, reading)
        for delta, frame, reading in found
        if abs(delta - middle) <= period_ms * 1000
    ]

    seen = set()
    for _, frame, reading in good:
        seen.add(frame)
        if reading.mixed:  # видна и вторая метка: следующая или предыдущая
            seen.add(frame + 1 if reading.share < 0.5 else frame - 1)
    deltas = [delta for delta, _, _ in good]
    return LogCheck(
        matched=len(good),
        wrong=len(readings) - len(good),
        spread_ms=(min(deltas), max(deltas)),
        shown=max(seen) - min(seen) + 1,
        seen=len(seen),
    )
