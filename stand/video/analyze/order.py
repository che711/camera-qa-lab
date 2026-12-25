"""Идут ли номера меток по порядку. Нужна только запись: лог TestCard не требуется."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from stand.video.analyze.tags import TAG_COUNT


@dataclass(frozen=True)
class OrderCheck:
    seen: int  # сколько номеров увидел зритель; один номер в нескольких кадрах — это один
    skipped: int  # сколько номеров между ними не увидел
    backwards: int  # сколько раз следующий номер оказался меньше


def check_order(tags: Sequence[int]) -> OrderCheck:
    """``tags`` — номера меток в порядке прихода кадров."""
    # Номера идут по кругу: после 586 снова 0. Поэтому шаг больше полкруга — это шаг назад.
    steps = [(after - before) % TAG_COUNT for before, after in pairwise(tags)]
    forward = [step for step in steps if 0 < step <= TAG_COUNT // 2]
    backwards = sum(step > TAG_COUNT // 2 for step in steps)
    return OrderCheck(
        seen=min(len(tags), 1) + len(forward) + backwards,
        skipped=sum(step - 1 for step in forward),
        backwards=backwards,
    )
