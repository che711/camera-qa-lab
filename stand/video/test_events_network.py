"""Firmware test on hardware: does "I see a person" get to the computer if the network is cut off.

Run it with ``make hil``. The TestCard shows six people on a clean network and six more with an
outage of 5 s around each of them, for 1, 3 and 10 seconds. The camera must notice every person,
keep the event while there is no connection and send it soon after the network is back.

``--recorded <run folder of stand.events.run>`` takes the visits of a recorded run: no boards are
needed.
"""

from __future__ import annotations

import logging
from pathlib import Path

import allure
import pytest

from stand.common.netem import load_profiles
from stand.events import run
from stand.events.score import Outcome
from stand.video.analyze.limits import MAX_AFTER_OUTAGE_MS, event_problem
from stand.video.report import pauses_svg, step
from stand.video.run import CLEAN

log = logging.getLogger(__name__)

PROFILE = "tunnel"
EACH = 2  # people for 1 s, for 3 s and for 10 s
Visits = dict[str, list[Outcome]]


def record(camera: str, testcard: str) -> Path:
    """Returns the run folder."""
    where = ["--camera", camera, "--testcard", testcard]
    args = run.make_parser().parse_args(["--each", str(EACH), "--name", "events_test", *where])
    return run.run(args, [CLEAN, load_profiles()[PROFILE]])


@pytest.fixture
@allure.title("People on the screen, events on the computer")
def visits(request: pytest.FixtureRequest) -> Visits:
    """If this fails, that is a test error, not a failure of the firmware."""
    folder = request.config.getoption("--recorded")
    if not folder:
        camera = request.getfixturevalue("detector")
        folder = record(camera.url, request.config.getoption("--testcard"))
    found = {name: run.read_visits(folder / f"visits_{name}.csv") for name in (CLEAN.name, PROFILE)}
    # An event that the camera did not write at all is judged by the test.
    if all(o.event and o.after_outage_ms is None for o in found[PROFILE]):
        raise RuntimeError("not one event fell into an outage, the run says nothing")
    return found


def described(outcome: Outcome) -> str:
    text = f"a person for {outcome.visit.length_s:g} s: "
    if problem := event_problem(outcome):
        return text + problem
    text += f"the event came after {outcome.delay_ms / 1000:.2f} s"
    if (late := outcome.after_outage_ms) is not None:
        text += f", {max(late, 0) / 1000:.2f} s after the network was back"
    return text


@allure.feature("Events")
@allure.title("Every person is reported, even if the network is cut off for 5 s")
def test_events_get_through_an_outage(visits: Visits) -> None:
    limit = f"{MAX_AFTER_OUTAGE_MS / 1000:g} s"
    allure.dynamic.description(
        "The camera looks for people by itself and reports them over the network. The TestCard "
        "shows people one after another, first on a clean network, then with the connection cut "
        "off for 5 s around each of them.\n\n"
        "The firmware is good enough if every event has arrived, and those written during an "
        f"outage came not later than {limit} after it."
    )
    waits = [
        (f"person {i}, {o.visit.length_s:g} s", max(o.after_outage_ms, 0))
        for i, o in enumerate(visits[PROFILE], 1)
        if o.after_outage_ms is not None
    ]
    if waits:
        axis = "from the return of the network to the event, s"
        chart = pauses_svg(waits, MAX_AFTER_OUTAGE_MS, axis)
        allure.attach(chart, "Events after an outage", allure.attachment_type.SVG)

    problems = []
    for name, outcomes in visits.items():
        with step(f"{name}: {len(outcomes)} people"):
            for i, outcome in enumerate(outcomes, 1):
                # Allure marks these steps green: only the last one decides.
                with step(f"{i}. {described(outcome)}"):
                    pass
                if problem := event_problem(outcome):
                    problems.append(f"{name}, person {i}: {problem}")
    arrived = sum(o.missed_by is None for outcomes in visits.values() for o in outcomes)
    longest = max((wait for _, wait in waits), default=0) / 1000
    summary = (
        f"events that arrived: {arrived} of {sum(map(len, visits.values()))}; "
        f"after an outage they came in {longest:.2f} s at most, allowed {limit}"
    )
    print(f"\n{summary}")
    with step(summary):
        assert not problems, "\n".join([summary, *problems])
