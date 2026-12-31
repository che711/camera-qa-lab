"""The model on the computer looks for people in the recorded video: on a video made here."""

import csv
import json

import cv2
import numpy as np
import pytest

from stand.common.results import read_metrics
from stand.detection.detector import Detection
from stand.events import computer, run
from stand.events.computer import Frame, find, judge
from stand.events.receiver import Event
from stand.events.score import Outcome, Score, Visit

RULE = {"class": "person", "score": 0.5, "gone_after": 2}
MODEL_US = 20_000


def visit(second: float, length: float = 3) -> Visit:
    drawn = int(second * 1e6)
    return Visit(1, length, drawn - run.SENDING_US, drawn, drawn + int(length * 1e6))


def frame(second: float, score: float, late: float = 0.1) -> Frame:
    at = int(second * 1e6)
    return Frame(int(second * 10), at, at + int(late * 1e6), score)


def judged(visits: list[Visit], frames: list[Frame]) -> tuple[Score, int]:
    watched, left = judge(visits, frames, RULE, MODEL_US)
    return watched.score, left


def test_the_same_rule_as_on_the_camera():
    scores = [0, 0.5, 0.9, 0.49, 0.9, 0.1, 0.1, 0.1]
    events, ready = find([frame(i, s) for i, s in enumerate(scores)], RULE, MODEL_US)
    assert [(e.appeared, e.frame_us) for e in events] == [(True, 1_000_000), (False, 6_000_000)]
    assert ready == {1: 1_120_000, 2: 6_120_000}


def test_frames_that_came_together_wait_for_the_model():
    frames = [frame(1.0, 0, late=1.0), frame(1.1, 0, late=0.9), frame(1.2, 0.9, late=0.8)]
    assert find(frames, RULE, MODEL_US)[1] == {1: 2_000_000 + 3 * MODEL_US}


def test_the_delay_is_split_between_the_shot_and_the_way():
    frames = [frame(9, 0), frame(10.3, 0.9), frame(13.2, 0), frame(13.4, 0), frame(20, 0)]
    result, left = judged([visit(10)], frames)
    [o] = result.outcomes
    assert (o.camera_ms, o.network_ms, o.delay_ms, o.gone_ms) == (300, 120, 420, 520)
    assert (o.missed_by, result.false, result.repeated, left) == (None, [], [], 0)


def test_the_network_is_to_blame_if_no_frame_with_the_person_came():
    frames = [frame(9.5, 0), frame(13.5, 0), frame(13.6, 0)]
    assert judged([visit(10)], frames)[0].outcomes[0].missed_by == "network"


def test_the_model_is_to_blame_if_it_had_the_frames():
    frames = [frame(9.5, 0), frame(11, 0.3), frame(13.5, 0)]
    assert judged([visit(10)], frames)[0].outcomes[0].missed_by == "model"


def test_the_network_is_to_blame_if_two_people_became_one():
    # Only one empty frame came between them, so for the computer the first one is still there.
    frames = [frame(11, 0.9), frame(15, 0), frame(19, 0.9), frame(22, 0), frame(23, 0)]
    result, _ = judged([visit(10), visit(18)], frames)
    assert [o.missed_by for o in result.outcomes] == [None, "network"]


def test_a_person_whose_video_is_cut_off_is_not_judged():
    frames = [frame(11, 0.9), frame(14, 0), frame(15, 0), frame(18.5, 0.9)]
    result, left = judged([visit(10), visit(18)], frames)
    assert (len(result.outcomes), left) == (1, 1)
    assert not result.false
    assert judged([visit(10)], [])[1] == 1


def test_visits_are_read_as_they_were_written(tmp_path):
    seen = Outcome(visit(10), Event(7, True, 0.9, 0, 0), camera_ms=700, network_ms=60, gone_ms=900)
    lost = Outcome(visit(20), Event(9, True, 0.8, 0, 0), camera_ms=650)
    unseen, no_frames = Outcome(visit(30)), Outcome(visit(40), at_fault="network")
    outcomes = [seen, lost, unseen, no_frames]
    watched = run.Watched(Score(outcomes, [], []), [], {}, 0, computer.SAME, {})
    run.write_visits(tmp_path / "visits.csv", watched)
    back = run.read_visits(tmp_path / "visits.csv")
    assert [o.visit for o in back] == [o.visit for o in outcomes]
    assert [o.missed_by for o in back] == [None, "network", "model", "network"]
    assert [o.delay_ms for o in back] == [760, None, None, None]
    assert back[0].gone_ms == 900


class WhiteIsAPerson:
    """Instead of the model."""

    def __init__(self, path) -> None:
        pass

    def __call__(self, image: np.ndarray) -> list[Detection]:
        bright = float(image.mean()) / 255
        cat = Detection("cat", 0.99, (0, 0, 9, 9))
        return [cat, Detection("person", bright, (0, 0, 9, 9))] if bright > 0.25 else [cat]


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    """A run folder: the camera has seen both people, the video of the second one did not come."""
    model = tmp_path / "yolo.onnx"
    model.write_bytes(b"model")
    monkeypatch.setattr(computer.model, "fetch", lambda: model)
    monkeypatch.setattr(computer, "Detector", WhiteIsAPerson)
    monkeypatch.setattr(computer, "RUNS", tmp_path / "runs")  # not the real ones
    folder = tmp_path / "runs" / "2026-12-31T18-13-50Z_test"
    folder.mkdir(parents=True)
    people = [visit(10), visit(20)]
    outcomes = [Outcome(v, Event(1, True, 0.9, 0, 0), camera_ms=700, network_ms=50) for v in people]
    watched = run.Watched(Score(outcomes, [], []), [], {}, 0, computer.SAME, {})
    for name in ("clean", "clean_viewer"):
        run.write_visits(folder / f"visits_{name}.csv", watched)
    offset = 0
    with (
        (folder / "video_clean_viewer.csv").open("w", newline="") as f,
        (folder / "video_clean_viewer.mjpeg").open("wb") as video,
    ):
        out = csv.writer(f)
        out.writerow(["seq", "frame_us", "arrived_us", "offset", "bytes"])
        for second in (9, 10.5, 12, 14, 16, 25, 26):
            light = 255 if second in (10.5, 12) else 0
            picture = np.full((16, 16, 3), light, np.uint8)
            jpeg = cv2.imencode(".jpg", picture)[1].tobytes()
            video.write(jpeg)
            at = int(second * 1e6)
            out.writerow([int(second), at, at + 200_000, offset, len(jpeg)])
            offset += len(jpeg)
    facts = {"run_id": "2026-12-31T18:13:50Z", "firmware": {"version": "1.7.0"}, "rule": RULE}
    facts |= {"recordings": {"clean": {}, "clean_viewer": {}}}
    (folder / "run.json").write_text(json.dumps(facts))
    return folder


def test_the_whole_way(recorded, capsys):
    (recorded.parent / "2026-12-31T19-00-00Z_later_incomplete").mkdir()
    assert computer.main([str(recorded)]) == 0
    assert computer.main([]) == 0  # finds the run itself; the results are replaced, not added
    done = recorded / "computer"
    metrics = {(m.scenario, m.metric): m for m in read_metrics(done / "metrics.jsonl")}
    assert metrics["clean_computer", "event_missed_by_network_pct"].value == 50
    assert metrics["clean_computer", "event_missed_by_model_pct"].value == 0
    delay = metrics["clean_computer", "event_delay_p50_ms"]
    assert 700 <= delay.value < 750  # 500 to the shot, 200 on the way, the rest is the model
    assert delay.version.startswith("yolo-") and delay.version.endswith("+p4-camera-1.7.0")
    assert len((done / "metrics.jsonl").read_text().splitlines()) == len(metrics)
    facts = json.loads((done / "run.json").read_text())
    assert facts["model"]["file"] == "yolo.onnx"
    assert facts["not_judged"] == {}
    with (done / "frames_clean.csv").open(newline="") as f:
        scores = [row["score"] for row in csv.DictReader(f)]
    assert scores == ["0.000", "1.000", "1.000", "0.000", "0.000", "0.000", "0.000"]
    assert not list(recorded.glob("*_incomplete"))
    printed = capsys.readouterr().out
    assert all(name in printed for name in ("clean ", "clean_viewer", "clean_computer"))


def test_a_run_without_video(recorded, capsys):
    (recorded / "video_clean_viewer.csv").unlink()
    assert computer.main([str(recorded)]) == 1
    assert "without a viewer" in capsys.readouterr().err
    assert computer.main([str(recorded.parent)]) == 1
    assert "not a finished run" in capsys.readouterr().err
