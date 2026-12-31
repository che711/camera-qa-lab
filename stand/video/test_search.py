"""The camera looks for people by itself, on hardware: it reports who came and who left.

A person here is a photo on the TestCard. Whether an event gets through a bad network is measured
apart, here the network is good.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any

import allure
import pytest

from stand.detection import coco
from stand.video.camera import Camera
from stand.video.pattern.testcard import open_measure
from stand.video.report import step
from stand.video.run import resolve

pytestmark = allure.feature("Events")

SEARCH = "/api/detect"
PERSON = "person-412286"  # one person, the model is 0.92 certain through the lens
NOBODY = "black"
EVENT_S = 5  # usually 0.8 for "appeared" and 1.4 for "gone"
LISTENERS = 3  # SEARCH_LISTENERS in firmware/p4-camera/main/search.h
Event = dict[str, Any]


def turn(camera: Camera, on: bool) -> dict[str, Any]:
    code, answer = camera.call(SEARCH, {"on": on})
    assert (code, answer.get("on")) == (200, on), f"{code}, {answer}"
    return answer


@pytest.fixture
@allure.title("The camera looks for people")
def searching(detector: Camera) -> Iterator[Camera]:
    turn(detector, True)
    yield detector
    turn(detector, False)


@pytest.fixture
@allure.title("The TestCard can show a person")
def show(request: pytest.FixtureRequest) -> Iterator[Callable[[str], object]]:
    testcard = resolve(request.config.getoption("--testcard"))[1]
    if PERSON not in coco.stored(testcard):
        pytest.skip(f"the TestCard has no {PERSON}: make coco")
    show = lambda name: coco.request(f"{testcard}/api/screen?name={name}", "POST", b"")  # noqa: E731
    show(NOBODY)
    yield show
    open_measure(testcard)


def next_event(lines: Iterator[Event]) -> Event:
    """Skips the lines that say that there is nothing new."""
    deadline = time.monotonic() + EVENT_S
    for line in lines:
        if "n" in line:
            return line
        assert time.monotonic() < deadline, f"no event in {EVENT_S} s"
    raise AssertionError("the camera ended the answer")


def searched(camera: Camera, more: int) -> dict[str, Any]:
    """Waits until the camera has searched so many frames more."""
    start = camera.call(SEARCH)[1]["frames"]
    deadline = time.monotonic() + 3 * more + 3
    while (now := camera.call(SEARCH)[1])["frames"] < start + more:
        assert time.monotonic() < deadline, f"the search does not go on: {now}"
        time.sleep(0.2)
    return now


@allure.title("A person came and left: two events, each at once and only once")
def test_person_appears_and_goes(show: Callable[[str], object], searching: Camera) -> None:
    last = searched(searching, 2)["last"]  # two frames without a person: nobody is there now
    with closing(searching.events(last)) as lines:
        with step("the first line is about the journal"):
            assert next(lines)["last"] == last
        show(PERSON)
        appeared = next_event(lines)
        with step(f"appeared: {appeared}"):
            assert (appeared["n"], appeared["event"]) == (last + 1, "appeared")
            assert appeared["class"] == "person"
            assert appeared["score"] >= 0.5
        with step("nothing new while the person is there"):
            now = searched(searching, 3)
            assert now["person"]
            assert now["last"] == last + 1
        show(NOBODY)
        gone = next_event(lines)
        with step(f"gone: {gone}"):
            assert (gone["n"], gone["event"]) == (last + 2, "gone")
            assert gone["score"] < 0.5
        with step("the times are in order"):
            times = [e[name] for e in (appeared, gone) for name in ("frame_us", "event_us")]
            assert times == sorted(times)
    with step("whoever comes later finds the same events in the journal"):
        assert list(searching.events(last, wait=False))[1:] == [appeared, gone]
        assert list(searching.events(last + 1, wait=False))[1:] == [gone]


@allure.title("While the camera looks for people, nobody else gets the model")
def test_search_keeps_the_model(detector: Camera) -> None:
    turn(detector, True)
    try:
        for path, body in ((f"{SEARCH}/capture", b""), (f"{SEARCH}/frame?id=1", None)):
            code, answer = detector.call(path, body)
            with step(f"{path}: {code}, {answer}"):
                assert code == 409
                assert "looking for people" in answer["error"]
        with step("turning it on again does not start it from the beginning"):
            frames = searched(detector, 1)["frames"]
            assert turn(detector, True)["frames"] >= frames
    finally:
        turn(detector, False)
    with step("after that the model is free at once"):
        assert detector.call(f"{SEARCH}/capture", b"")[0] == 200
    with step("it can be turned off twice"):
        turn(detector, False)


@allure.title("The search goes on after a change of the camera mode")
def test_search_after_mode_change(searching: Camera) -> None:
    searching.change({"mode": {"width": 1280, "height": 960, "fps": 45}})
    now = searched(searching, 3)
    with step(f"{now['frames']} frames, {now['errors']} errors"):
        assert now["on"]


@allure.title("A new listener takes the place of the oldest one")
def test_newer_listener(searching: Camera) -> None:
    # A connection that broke off keeps its place on the camera for a while. It must not be in the
    # way of the same computer when it comes back.
    feeds = [searching.events(0) for _ in range(LISTENERS + 1)]
    try:
        for feed in feeds:
            assert "session" in next(feed)
        with step("the answer to the oldest one has ended"):
            assert all("n" in line for line in feeds[0])
        with step("the others hear that the camera is alive"):
            for feed in feeds[1:]:
                assert next(line for line in feed if "n" not in line)["on"]
    finally:
        for feed in feeds:
            feed.close()


@allure.title("After a restart the search is off and the journal is new")
def test_search_after_restart(detector: Camera) -> None:
    before = turn(detector, True)
    detector.wait_boot(detector.restart())
    now = detector.call(SEARCH)[1]
    with step(f"now: {json.dumps(now)}"):
        assert not now["on"]
        assert now["last"] == 0
        assert now["session"] != before["session"]


@allure.title("Refuses {what}")
@pytest.mark.parametrize(
    ("what", "path", "body"),
    [
        ("a request without on", SEARCH, {}),
        ("a number instead of true", SEARCH, {"on": 1}),
        ("not JSON", SEARCH, b"{oops"),
        ("a word instead of the number of an event", f"{SEARCH}/events?after=last", None),
    ],
)
def test_refuses_search(detector: Camera, what: str, path: str, body: Any) -> None:
    code, answer = detector.call(path, body)
    with step(f"answer: {code}, {answer}"):
        assert code == 400
    with step("the search is off, as it was"):
        assert not detector.call(SEARCH)[1]["on"]
