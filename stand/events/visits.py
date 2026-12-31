"""Showing people on the TestCard while the network is spoiled by a profile."""

from __future__ import annotations

import random
import statistics
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

import yaml

from stand.common.netem import Impairment, Netem, Profile
from stand.detection import coco
from stand.events.receiver import now_us
from stand.events.score import Visit

PICTURES = Path(__file__).resolve().parents[2] / "scenarios" / "events" / "pictures-v1.yaml"
LENGTHS_S = (1, 3, 10)
# The camera says "gone" after two frames, that is up to 2.7 s with a viewer. The next person must
# not come before that. The random part: people do not come in step with the frames of the camera.
GAP_S, GAP_RANDOM_S = 4.0, 0.6
SETTLE_S = 5.0  # after a change of the network, before the next person
# An outage of 5 s begins so long before the person. The camera reports 0.7 s after the person came,
# 1 s at most, so the event falls into the outage, sometimes near its start, sometimes near its end.
CUT_S = (0.7, 3.8)
RECOVER_S = 6.0  # added to the gap after an outage: a lost packet is sent again after up to 5 s
SEED = 1  # the same people in the same order in every recording


@dataclass(frozen=True)
class Showing:
    """One line of the plan: a person and then a picture without people."""

    person: int
    length_s: float
    nobody: int
    gap_s: float
    cut_s: float  # only for a profile with an outage


def pictures(path: Path = PICTURES) -> dict[str, list[int]]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def plan(each: int, chosen: Mapping[str, Sequence[int]], seed: int = SEED) -> list[Showing]:
    """``each`` visits of every length in a random order, no picture twice."""
    count = each * len(LENGTHS_S)
    if count > min(len(chosen["people"]), len(chosen["nobody"])):
        raise ValueError(f"there are not enough pictures for {count} visits")
    rnd = random.Random(seed)
    lengths = [length for length in LENGTHS_S for _ in range(each)]
    rnd.shuffle(lengths)
    people, nobody = rnd.sample(chosen["people"], count), rnd.sample(chosen["nobody"], count)
    return [
        Showing(
            person,
            length,
            empty,
            gap_s=round(GAP_S + rnd.uniform(0, GAP_RANDOM_S), 2),
            cut_s=round(rnd.uniform(*CUT_S), 2),
        )
        for person, length, empty in zip(people, lengths, nobody, strict=True)
    ]


class Weather:
    """The network during the visits. A profile is not simply played, it is tied to the visits:

    * a constant one is turned on once;
    * the steps of ``staircase`` get equal shares of the visits, whatever their length;
    * in ``tunnel`` an outage begins shortly before every person: played as it is, it would meet one
      event out of ten.

    Without ``net`` nothing is changed: this is the clean network.
    """

    def __init__(self, profile: Profile, net: Netem | None) -> None:
        if net is None and any(step.impairment != Impairment() for step in profile.steps):
            raise ValueError(f"{profile.name}: nothing to spoil the network with")
        self.profile = profile
        losses = [step.impairment.loss_pct for step in profile.steps]
        self.outage = losses.index(100) if 100 in losses else None
        self._net = net
        self._now: int | None = None
        self._timer = ThreadPoolExecutor(1)

    def _turn(self, step: int) -> None:
        if self._net and step != self._now:
            self._net.apply(self.profile.steps[step].impairment)
        self._now = step

    def step_of(self, visit: int, visits: int) -> int:
        """The step of the profile for this visit, both count from zero."""
        return visit * len(self.profile.steps) // visits if self.outage is None else self.outage

    def prepare(self, visit: int, visits: int) -> None:
        """Before a visit: changes the step if it is time to."""
        step = self.step_of(visit, visits)
        if self.outage is None and step != self._now:
            self._turn(step)
            time.sleep(SETTLE_S)

    def cut(self) -> Future[int]:
        """Begins an outage and returns at once. The result: when the network came back."""
        assert self.outage is not None
        self._turn(self.outage)
        end = time.monotonic() + (self.profile.steps[self.outage].duration_s or 0)

        def restore() -> int:
            time.sleep(max(0.0, end - time.monotonic()))
            self._turn(0)
            return now_us()

        return self._timer.submit(restore)

    def __enter__(self) -> Weather:
        self._turn(0)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._timer.shutdown()
        if self._net:
            self._net.apply(Impairment())


def seconds(showings: Sequence[Showing], profile: Profile) -> float:
    """About how long ``show_people`` takes."""
    weather = Weather(profile, Netem("any"))
    if weather.outage is None:
        gaps = sum(s.length_s + s.gap_s for s in showings)
        return gaps + GAP_S + SETTLE_S * (len(profile.steps) - 1)
    outage = profile.steps[weather.outage].duration_s or 0
    return GAP_S + sum(max(outage, s.cut_s + s.length_s) + s.gap_s + RECOVER_S for s in showings)


def show_people(
    testcard: str, showings: Sequence[Showing], jpegs: Mapping[int, bytes], weather: Weather
) -> list[Visit]:
    """Goes through the plan. Returns when the last gap is over."""
    took: list[float] = []  # seconds from sending a picture to seeing it on the screen

    def show(number: int, kind: str) -> tuple[int, int]:
        sent = now_us()
        coco.show(testcard, f"{kind}-{number}", jpegs[number])
        drawn = now_us()
        took.append((drawn - sent) / 1e6)
        return sent, drawn

    def wait(since_us: int, seconds: float) -> None:
        """The next picture is sent earlier by the time that it takes to get on the screen."""
        time.sleep(max(0.0, since_us / 1e6 + seconds - statistics.median(took) - time.time()))

    visits = []
    _, drawn = show(showings[-1].nobody, "nobody")
    wait(drawn, GAP_S)
    for i, showing in enumerate(showings):
        weather.prepare(i, len(showings))
        cut = None
        if weather.outage is not None:
            cut = weather.cut()
            wait(now_us(), showing.cut_s)
        sent, drawn = show(showing.person, "person")
        wait(drawn, showing.length_s)
        _, gone = show(showing.nobody, "nobody")
        back = cut.result() if cut else None
        step = weather.step_of(i, len(showings)) + 1
        visits.append(Visit(showing.person, showing.length_s, sent, drawn, gone, step, back))
        print(f"\r{weather.profile.name}: {i + 1} of {len(showings)}", end="", flush=True)
        wait(max(gone, back or 0), showing.gap_s + (RECOVER_S if cut else 0))
    print("\r" + " " * 40 + "\r", end="")
    return visits
