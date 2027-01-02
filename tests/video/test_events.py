"""Events: the receiver, the scoring and the whole run, on a camera without hardware."""

import csv
import json
import time
from dataclasses import replace

import cv2
import numpy as np
import pytest
from fake_camera import PAGE_PASSWORD, fake_camera

from stand.common.netem import Impairment, load_profiles
from stand.common.results import read_metrics
from stand.detection import sets
from stand.events import run, visits
from stand.events.receiver import Clock, Event, Moment, Receiver, journal, moment, now_us
from stand.events.score import Visit, score, summary
from stand.video import test_events_network as hil
from stand.video.boards import only_run
from stand.video.test_search import NOBODY, PERSON

SAME = Clock(Moment(0, 0, 0), Moment(1, 0, 0))  # both clocks are the same


def visit(second: float, length: float = 3) -> Visit:
    drawn = int(second * 1e6)
    return Visit(1, length, drawn - 500_000, drawn, drawn + int(length * 1e6))


def event(n: int, second: float, appeared: bool = True) -> Event:
    """The frame is taken at this second, the model needs half a second."""
    at = int(second * 1e6)
    return Event(n, appeared, 0.9 if appeared else 0.0, at, at + 500_000)


def test_the_delay_is_split_between_the_camera_and_the_network():
    events = [event(1, 10.2), event(2, 13.8, appeared=False)]
    result = score([visit(10)], events, {1: 10_900_000, 2: 14_500_000}, SAME)
    [o] = result.outcomes
    assert (o.camera_ms, o.network_ms, o.delay_ms, o.gone_ms) == (700, 200, 900, 1500)
    assert (o.missed_by, result.false, result.repeated) == (None, [], [])


def test_who_is_to_blame_for_a_missed_event():
    # The camera saw the first and the second person, the event about the second did not arrive.
    people = [visit(10), visit(20), visit(30), visit(40)]
    events = [event(1, 10.2), event(2, 13.8, False), event(3, 20.2), event(4, 23.8, False)]
    result = score(people, events, {1: 10_800_000, 2: 14_400_000}, SAME)
    assert [o.missed_by for o in result.outcomes] == [None, "network", "model", "model"]
    values = summary(result.outcomes)
    assert values["event_missed_pct"] == 75
    assert values["event_missed_by_model_pct"] == 50
    assert values["event_missed_by_network_pct"] == 25
    assert values["event_delay_p95_ms"] == 800


def test_without_events_there_is_no_delay():
    values = summary(score([visit(10)], [], {}, SAME).outcomes)
    assert values["event_missed_pct"] == 100
    assert not [name for name in values if name.endswith("_ms")]


def test_false_and_repeated_events():
    # The model loses the person for a moment and finds them again; later it sees one on nothing.
    events = [event(1, 10.2), event(2, 11, False), event(3, 12), event(4, 13.8, False)]
    events += [event(5, 17), event(6, 18, False)]
    result = score([visit(10)], events, {n: 0 for n in range(1, 7)}, SAME)
    assert [e.n for e in result.repeated] == [3]
    assert [e.n for e in result.false] == [5]
    assert result.outcomes[0].event == events[0]
    assert result.outcomes[0].gone_ms == -13_000  # by the last "gone", number 4, not 2 or 6


def test_an_event_from_a_half_drawn_picture_belongs_to_the_visit():
    result = score([visit(10)], [event(1, 9.7)], {1: 10_250_000}, SAME)
    assert result.outcomes[0].delay_ms == 250
    assert not result.false


def test_time_after_an_outage_counts_only_for_events_from_the_outage():
    # The network came back at 14 s. The first event was written at 10.7, the second one at 14.5.
    out = [replace(visit(10), back_us=14_000_000), replace(visit(13.5), back_us=14_000_000)]
    events = [event(1, 10.2), event(2, 13, False), event(3, 14.0), event(4, 17, False)]
    result = score(out, events, {1: 15_500_000, 3: 14_600_000}, SAME)
    assert [o.after_outage_ms for o in result.outcomes] == [1500, None]
    assert summary(result.outcomes)["event_after_outage_p50_ms"] == 1500


def test_clocks_that_drift_apart():
    clock = Clock(Moment(0, 1000, 5), Moment(1_000_000, 3000, 20))
    assert clock.to_computer(0) == 1000
    assert clock.to_computer(500_000) == 502_000
    assert clock.error_ms == 0.02


def test_moment_compares_the_clocks():
    with fake_camera() as camera:
        found = moment(camera.url)
        now = now_us()
        assert abs(camera.clock_us() + found.ahead_us - now) < found.error_us + 5000
        assert 0 <= found.error_us < 5000


def turn_on(camera) -> None:
    camera.turn_search({"on": True})


def wait_for(receiver: Receiver, count: int) -> None:
    deadline = time.monotonic() + 5
    while len(receiver.arrived) < count and time.monotonic() < deadline:
        time.sleep(0.01)


def test_receiver_gets_new_events_at_once():
    with fake_camera() as camera:
        turn_on(camera)
        camera.show(PERSON)
        with Receiver(camera.url, after=1) as receiver:
            shown = now_us()
            camera.show(NOBODY)
            wait_for(receiver, 1)
        assert list(receiver.arrived) == [2]  # not the first one, it was there before
        assert 0 <= receiver.arrived[2] - shown < 200_000
        assert receiver.breaks == 0
        assert [e.appeared for e in journal(camera.url, 0)[1]] == [True, False]


def test_receiver_asks_for_the_missed_events_after_a_break(monkeypatch):
    monkeypatch.setattr("stand.events.receiver.RETRY_S", 0.1)
    with fake_camera() as camera:
        turn_on(camera)
        camera.breaks_at = 2
        with Receiver(camera.url, after=0) as receiver:
            for picture in (PERSON, NOBODY, PERSON):
                camera.show(picture)
            wait_for(receiver, 3)
        assert sorted(receiver.arrived) == [1, 2, 3]
        assert (receiver.breaks, camera.connections) == (1, 2)


def test_receiver_says_why_there_are_no_events(monkeypatch):
    monkeypatch.setattr("stand.events.receiver.SILENCE_S", 0.3)
    with (
        pytest.raises(RuntimeError, match="does not send events"),
        Receiver("http://127.0.0.1:9", 0),
    ):
        pass


def test_plan_is_the_same_every_time_and_repeats_no_picture():
    chosen = visits.pictures()
    plan = visits.plan(10, chosen)
    assert plan == visits.plan(10, chosen)
    assert sorted(s.length_s for s in plan) == [1] * 10 + [3] * 10 + [10] * 10
    assert len({s.person for s in plan} | {s.nobody for s in plan}) == 60
    assert all(4 <= s.gap_s <= 4.6 for s in plan)
    # The event, 0.6 to 1.1 s after the person, falls into the outage of 5 s.
    assert all(0.7 <= s.cut_s <= 3.8 for s in plan)
    with pytest.raises(ValueError, match="not enough pictures"):
        visits.plan(100, chosen)


def test_pictures_are_from_the_set_and_have_the_right_people():
    people = {s.id: sum(box[0] == "person" for box in s.boxes) for s in sets.read(sets.HIL)}
    chosen = visits.pictures()
    assert {people[n] for n in chosen["people"]} == {1}
    assert {people[n] for n in chosen["nobody"]} == {0}


class FakeNet:
    """Instead of Netem: remembers what the network was and when."""

    def __init__(self) -> None:
        self.log: list[tuple[int, Impairment]] = []
        self.open = False

    def apply(self, impairment: Impairment) -> None:
        self.log.append((now_us(), impairment))

    def __enter__(self) -> "FakeNet":
        self.open = True
        return self

    def __exit__(self, *_) -> None:
        self.open = False


def test_steps_get_equal_shares_of_the_visits(monkeypatch):
    monkeypatch.setattr(visits, "SETTLE_S", 0)
    profile, net = load_profiles()["staircase"], FakeNet()
    with visits.Weather(profile, net) as weather:
        steps = []
        for i in range(30):
            weather.prepare(i, 30)
            steps.append(weather.step_of(i, 30))
    assert steps == [step for step in range(6) for _ in range(5)]
    rates = [impairment.rate_kbit for _, impairment in net.log]
    assert rates == [4000, 2000, 1000, 500, 250, 125, None]  # at the end the network is clean


def test_outage_is_as_long_as_in_the_profile():
    profile, net = load_profiles()["tunnel"], FakeNet()
    short = replace(profile.steps[1], duration_s=0.2)
    profile = replace(profile, steps=(profile.steps[0], short, profile.steps[2]))
    with visits.Weather(profile, net) as weather:
        weather.prepare(0, 1)
        back = weather.cut()
        assert not back.done()
        assert 0 <= back.result() - net.log[1][0] - 200_000 < 100_000
    assert [i.loss_pct for _, i in net.log] == [0.1, 100, 0.1, 0]


def test_a_bad_network_needs_something_to_spoil_it_with():
    with pytest.raises(ValueError, match="nothing to spoil"):
        visits.Weather(load_profiles()["busy_wifi"], None)


@pytest.fixture
def fast(monkeypatch, tmp_path):
    """The whole run in seconds: short visits, no lens, one picture for all, a fake network."""
    file = tmp_path / "any.jpg"
    file.write_bytes(cv2.imencode(".jpg", np.zeros((40, 40, 3), np.uint8))[1].tobytes())
    everyone = [n for numbers in visits.pictures().values() for n in numbers]
    short = {"LENGTHS_S": (0.1, 0.2), "GAP_S": 0.1, "GAP_RANDOM_S": 0.0, "SETTLE_S": 0.0}
    for name, value in (short | {"RECOVER_S": 0.0, "CUT_S": (0.07, 0.1)}).items():
        monkeypatch.setattr(visits, name, value)
    monkeypatch.setattr(run, "PAUSE_S", 0)
    monkeypatch.setattr(run.sets, "fetch", lambda name: dict.fromkeys(everyone, file))
    monkeypatch.setattr(run.screen, "look", lambda camera, testcard: None)
    monkeypatch.setattr(run.screen, "check_still", lambda before, after: 0.1)
    settings = {"camera": {"fixed_color": True}, "testcard": {"brightness": 100}}
    monkeypatch.setattr(run, "boards", lambda camera, testcard: settings)
    net = FakeNet()
    monkeypatch.setattr(run, "Netem", lambda *args, **options: net)
    monkeypatch.setattr(run, "check_rights", lambda dev: None)
    monkeypatch.setattr(run, "check_clean", lambda dev: None)
    profiles = load_profiles()
    steps = [replace(s, duration_s=min(s.duration_s, 0.3)) for s in profiles["tunnel"].steps]
    profiles["tunnel"] = replace(profiles["tunnel"], steps=tuple(steps))
    monkeypatch.setattr(run, "load_profiles", lambda: profiles)
    return net


def start(camera, out, *options: str) -> int:
    where = ["--camera", camera.url, "--testcard", camera.url, "--out", str(out)]
    return run.main([*options, "--each", "2", *where])


def rows(path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_run_on_a_clean_network_does_not_touch_it(fast, tmp_path, capsys):
    with fake_camera() as camera:
        assert start(camera, tmp_path / "runs") == 0
        assert not camera.searches, "the search is left on"
        assert camera.settings["quality"] == 90
    assert not fast.log
    [folder] = (tmp_path / "runs").iterdir()
    assert folder.name.endswith("Z_clean")
    metrics = {m.metric: m.value for m in read_metrics(folder / "metrics.jsonl")}
    assert metrics["event_missed_pct"] == metrics["event_false_count"] == 0
    assert -100 < metrics["event_delay_p95_ms"] < 500
    journal = rows(folder / "events_clean.csv")
    assert [row["event"] for row in journal] == ["appeared", "gone"] * 4
    assert all(row["frame_us"] < row["event_us"] and row["arrived_us"] for row in journal)
    seen = rows(folder / "visits_clean.csv")
    assert [row["event"] for row in seen] == ["1", "3", "5", "7"]
    assert all(row["missed_by"] == "" and row["gone_ms"] for row in seen)
    facts = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert facts["pictures"] == "pictures-v1"
    assert facts["rule"]["gone_after"] == 2
    assert facts["recordings"]["clean"]["errors"] == 0
    assert "clean" in capsys.readouterr().out


def test_run_over_bad_networks_with_a_viewer(fast, tmp_path, capsys, monkeypatch):
    (tmp_path / "main").mkdir()
    (tmp_path / "main" / "secrets.h").write_text(f'#define WEB_PASSWORD "{PAGE_PASSWORD}"\n')
    monkeypatch.setattr("stand.common.login.PROJECT", tmp_path)
    with fake_camera() as camera:
        camera.locked = True  # the events and the video go through connections of their own
        assert start(camera, tmp_path / "runs", "tunnel", "staircase", "--viewer", "both") == 0
    assert not fast.open
    [folder] = (tmp_path / "runs").iterdir()
    assert folder.name.endswith("Z_tunnel_staircase")
    names = ["clean", "tunnel", "staircase", "clean_after"]
    names = [name + end for name in names for end in ("", "_viewer")]
    facts = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert list(facts["recordings"]) == names
    assert facts["again"] == []
    metrics = {(m.scenario, m.metric): m.value for m in read_metrics(folder / "metrics.jsonl")}
    assert [metrics[name, "event_missed_pct"] for name in names] == [0] * 8
    assert ("staircase_step1", "event_delay_p50_ms") in metrics
    assert ("clean_step1", "event_delay_p50_ms") not in metrics
    # In the tunnel every person comes during an outage.
    for row in rows(folder / "visits_tunnel.csv"):
        assert row["step"] == "2"
        assert int(row["drawn_us"]) < int(row["back_us"])
    assert sum(i.loss_pct == 100 for _, i in fast.log) == 8
    # The recorded video: every picture can be taken out of the file.
    data = (folder / "video_tunnel_viewer.mjpeg").read_bytes()
    index = rows(folder / "video_tunnel_viewer.csv")
    assert len(index) == facts["recordings"]["tunnel_viewer"]["video_frames"] > 10
    last = int(index[-1]["offset"])
    assert last + int(index[-1]["bytes"]) == len(data)
    assert cv2.imdecode(np.frombuffer(data[last:], np.uint8), 1) is not None
    assert not (folder / "video_tunnel.mjpeg").exists()
    assert "after the network came back" in capsys.readouterr().out


def test_the_short_run_of_make_hil(fast, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with fake_camera() as camera:
        folder = hil.record(camera.url, camera.url)
        assert not camera.searches
    assert folder.parent == run.RUNS
    assert folder.name.endswith("Z_events_test")
    assert len(rows(folder / "visits_clean.csv")) == 4
    # The network is spoiled only in the tunnel: once for every person.
    assert sum(i.loss_pct == 100 for _, i in fast.log) == len(rows(folder / "visits_tunnel.csv"))
    outcomes = run.read_visits(folder / "visits_tunnel.csv")
    assert all(o.missed_by is None and o.visit.back_us for o in outcomes)


def restarting(monkeypatch, camera, times: int) -> None:
    """The camera restarts in the middle of the first recordings."""
    real, left = run.show_people, [times]

    def shown(*args):
        done = real(*args)
        if left[0]:
            left[0] -= 1
            camera.session += 1
        return done

    monkeypatch.setattr(run, "show_people", shown)


def test_a_failed_recording_is_made_once_more(fast, tmp_path, monkeypatch):
    with fake_camera() as camera:
        restarting(monkeypatch, camera, times=1)
        assert start(camera, tmp_path / "runs") == 0
    [folder] = (tmp_path / "runs").iterdir()
    [again] = json.loads((folder / "run.json").read_text(encoding="utf-8"))["again"]
    assert again["recording"] == "clean"
    assert "restarted" in again["why"]


def test_a_run_that_fails_twice_does_not_look_like_a_real_one(fast, tmp_path, capsys, monkeypatch):
    with fake_camera() as camera:
        restarting(monkeypatch, camera, times=2)
        assert start(camera, tmp_path / "runs") == 1
        assert not camera.searches
        assert camera.settings["quality"] == 90
    [folder] = (tmp_path / "runs").iterdir()
    assert folder.name.endswith("_incomplete")
    assert "the camera restarted during the recording" in capsys.readouterr().err


def test_a_busy_camera_is_left_alone(fast, tmp_path, capsys):
    with fake_camera() as camera, only_run(camera.url):
        assert start(camera, tmp_path / "runs") == 1
        assert not camera.searches
    assert "busy with another run" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    ("options", "why"),
    [(["--each", "18"], "from 1 to 17"), (["wifi"], "no profile wifi; available: all, good_wifi")],
)
def test_wrong_options(capsys, options, why):
    with pytest.raises(SystemExit):
        run.main(options)
    assert why in capsys.readouterr().err
