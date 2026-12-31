"""The events of the camera against what was on the screen of the TestCard.

A visit is one showing of a person. For every visit there are two questions, and a missed event is
the fault of the one that answers "no":

* has the camera seen the person: the event is in its journal, which is read over a good network;
* has the network brought the event: the computer received it by itself.

The delay counts from the moment when the person is on the screen. It has two parts: the camera
(it takes a frame and runs the model) and the network.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from stand.events.receiver import Clock, Event


@dataclass(frozen=True)
class Visit:
    """One showing of a person. The times are of the computer clock, Unix, microseconds."""

    picture: int  # its number in COCO
    length_s: float  # as planned
    sent_us: int  # the picture is on its way to the TestCard
    drawn_us: int  # the whole person is on the screen
    gone_us: int  # the whole next picture is on the screen, nobody is on it
    step: int = 1  # of the network profile, from 1
    back_us: int | None = None  # the network was cut off for this visit, here it came back

    @property
    def shown_s(self) -> float:
        return (self.gone_us - self.drawn_us) / 1e6


@dataclass(frozen=True)
class Outcome:
    """What has come out of one visit. None: there was no such event."""

    visit: Visit
    event: Event | None = None  # "appeared" from the journal of the camera
    camera_ms: float | None = None  # from the person on the screen to the event in the journal
    network_ms: float | None = None  # from the journal to the computer
    gone_ms: float | None = None  # from the empty screen to "gone" on the computer
    at_fault: str = "model"  # or "network": why there is no event, if there is none

    @property
    def delay_ms(self) -> float | None:
        if self.camera_ms is None or self.network_ms is None:
            return None
        return self.camera_ms + self.network_ms

    @property
    def after_outage_ms(self) -> float | None:
        """From the return of the network to the event, if it was written during the outage."""
        if self.visit.back_us is None or self.camera_ms is None or self.delay_ms is None:
            return None
        outage_ms = (self.visit.back_us - self.visit.drawn_us) / 1000
        return self.delay_ms - outage_ms if self.camera_ms < outage_ms else None

    @property
    def missed_by(self) -> str | None:
        if self.event is None:
            return self.at_fault
        return "network" if self.network_ms is None else None


def missed(outcomes: Sequence[Outcome], by: str) -> int:
    return sum(o.missed_by == by for o in outcomes)


def summary(outcomes: Sequence[Outcome]) -> dict[str, float]:
    """The numbers for metrics.jsonl. A number that cannot be counted is left out."""
    count, by_model, by_network = (
        len(outcomes),
        missed(outcomes, "model"),
        missed(outcomes, "network"),
    )
    values = {
        "event_missed_pct": 100 * (by_model + by_network) / count,
        "event_missed_by_model_pct": 100 * by_model / count,
        "event_missed_by_network_pct": 100 * by_network / count,
    }
    parts = {
        "delay": [o.delay_ms for o in outcomes],
        "camera": [o.camera_ms for o in outcomes],
        "network": [o.network_ms for o in outcomes],
        "gone_delay": [o.gone_ms for o in outcomes],
        "after_outage": [o.after_outage_ms for o in outcomes],
    }
    for name, all_ms in parts.items():
        if ms := [value for value in all_ms if value is not None]:
            values |= {f"event_{name}_p{p}_ms": float(np.percentile(ms, p)) for p in (50, 95)}
            values[f"event_{name}_max_ms"] = max(ms)
    return {name: round(value, 1) for name, value in values.items()}


@dataclass(frozen=True)
class Score:
    outcomes: list[Outcome]
    false: list[Event]  # "appeared" while nobody was on the screen
    repeated: list[Event]  # one more "appeared" during the same visit


def score(
    visits: Sequence[Visit], events: Sequence[Event], arrived: Mapping[int, int], clock: Clock
) -> Score:
    """``events``: the journal of the camera. ``arrived``: number → when it came, computer clock."""
    first: dict[int, Event] = {}
    gone: dict[int, Event] = {}
    false, repeated = [], []
    current: int | None = None  # the visit that the camera is reporting on
    for event in events:
        if not event.appeared:
            if current is not None:
                gone[current] = event
            current = None
            continue
        at = clock.to_computer(event.frame_us)
        # From sent_us: the picture is being drawn, and the camera may have seen enough of it.
        current = next((i for i, v in enumerate(visits) if v.sent_us <= at <= v.gone_us), None)
        if current is None:
            false.append(event)
        elif current in first:
            repeated.append(event)
        else:
            first[current] = event

    outcomes = []
    for i, visit in enumerate(visits):
        if i not in first:
            outcomes.append(Outcome(visit))
            continue
        event, end = first[i], gone.get(i)
        written, came = clock.to_computer(event.event_us), arrived.get(event.n)
        left = arrived.get(end.n) if end else None
        outcomes.append(
            Outcome(
                visit,
                event,
                camera_ms=(written - visit.drawn_us) / 1000,
                network_ms=None if came is None else (came - written) / 1000,
                gone_ms=None if left is None else (left - visit.gone_us) / 1000,
            )
        )
    return Score(outcomes, false, repeated)
