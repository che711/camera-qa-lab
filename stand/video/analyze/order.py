"""Whether the tag numbers are in order. Needs only the recording, not the TestCard log."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from stand.video.analyze.tags import TAG_COUNT


@dataclass(frozen=True)
class OrderCheck:
    seen: int  # how many numbers the viewer saw; one number in several frames counts as one
    skipped: int  # how many numbers between them it did not see
    backwards: int  # how many times the next number was smaller


def check_order(tags: Sequence[int]) -> OrderCheck:
    """``tags`` are the tag numbers in the order the frames arrived."""
    # The numbers go in a circle: 0 comes after 586. So a step of over half a circle is a step back.
    steps = [(after - before) % TAG_COUNT for before, after in pairwise(tags)]
    forward = [step for step in steps if 0 < step <= TAG_COUNT // 2]
    backwards = sum(step > TAG_COUNT // 2 for step in steps)
    return OrderCheck(
        seen=min(len(tags), 1) + len(forward) + backwards,
        skipped=sum(step - 1 for step in forward),
        backwards=backwards,
    )
