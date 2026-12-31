import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest

from stand.detection import changes, gate, metrics, model, run, sets
from stand.detection.gate import BLOCK, NOT_ENOUGH, PASS, Rule
from stand.detection.metrics import Box, Object, Picture

PLACE = (0, 0, 100, 100)
OFFLINE = Rule("offline", "offline-v9", gate.RECALL, ("person", "car"), -3, 0.95)
PRECISION = Rule("precision", "offline-v9", gate.PRECISION, ("person", "car"), -3, 0.95)
ALARMS = Rule("false_alarms", "empty-v9", gate.ALARMS, metrics.CLASSES, 3, 0.95)


def people(found, per_picture=1):
    """Pictures with people. ``found`` says for every picture whether the model sees them all."""
    places = [(200 * n, 0, 200 * n + 100, 100) for n in range(per_picture)]
    return [
        Picture(
            number,
            [Object("person", p) for p in places],
            [Box("person", p, 0.9) for p in places] if seen else [],
        )
        for number, seen in enumerate(found)
    ]


def repeated(pictures, times):
    """The same answers, but on the first ``times`` pictures every box is drawn twice."""
    return [
        Picture(p.id, p.objects, p.boxes * 2 if n < times else p.boxes)
        for n, p in enumerate(pictures)
    ]


def ones(gain):
    """Rows for ``interval``: one object on a picture, ``gain`` is what the new model adds."""
    whole = np.ones(len(gain))
    return np.array([whole, whole]), np.array([whole + gain, whole])


def empty(alarms):
    """Pictures without objects and how many false cats there are on each."""
    return [Picture(n, [], [Box("cat", PLACE, 0.9)] * k) for n, k in enumerate(alarms)]


def test_rules_in_the_repository():
    offline, precision, alarms = gate.read()
    assert (offline.dataset, offline.metric, offline.limit) == ("offline-v1", "recall_pct", -3)
    # metrics.jsonl must hold the same number that the decision is made by.
    assert offline.classes == precision.classes == metrics.DECISIVE
    assert (precision.dataset, precision.metric) == ("offline-v1", "precision_pct")
    assert precision.limit == -3
    assert (alarms.dataset, alarms.classes, alarms.limit) == ("empty-v1", metrics.CLASSES, 3)
    assert offline.confidence == precision.confidence == alarms.confidence == 0.95


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("max_drop_pp: 3 ", "max_drop: 3 ", "offline: expected exactly"),
        ("precision_pct", "precision", "precision: metric must be one of"),
        ("  max_increase: 3\n", "", "false_alarms: expected exactly"),
        ("max_increase: 3", "max_increase: null", "above 0, got None"),
        ("max_drop_pp: 3 ", "max_drop_pp: -3 ", "above 0, got -3"),
        ("confidence: 0.95 ", "confidence: 95 ", "between 0 and 1, got 95"),
        ("recall_pct", "recall", "offline: metric must be one of"),
        ("[person, car]", "[person, truck]", "offline: classes must be from"),
        ("offline-v1", "offline-v0", "offline: no set offline-v0"),
        ("where: computer", "where: here", "offline: where must be computer or camera"),
        ("  where: camera\n", "", "hil: expected exactly"),
    ],
)
def test_mistake_in_the_rules_is_refused(old, new, message, tmp_path):
    text = gate.RULES.read_text()
    assert old in text
    path = tmp_path / "gate.yaml"
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(RuntimeError, match=message):
        gate.read(path, gate.CAMERA)


def test_place_without_rules_is_refused(tmp_path):
    path = tmp_path / "gate.yaml"
    path.write_text(gate.RULES.read_text().replace("where: camera", "where: computer"))
    with pytest.raises(RuntimeError, match="no rules for the camera"):
        gate.read(path, gate.CAMERA)


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (-2.9, 1, PASS),
        (4, 9, PASS),  # a better model is never stopped
        (-5, -3.1, BLOCK),
        (-4, -2, NOT_ENOUGH),
        (-3, 1, NOT_ENOUGH),  # the limit on the very edge is still inside
        (-5, -3, NOT_ENOUGH),
    ],
)
def test_three_decisions(low, high, expected):
    assert gate.decide(low, high, -3, more_is_better=True) == expected
    # False alarms are the same upside down: more is worse.
    assert gate.decide(-high, -low, 3, more_is_better=False) == expected


@pytest.mark.parametrize(("pictures", "error"), [(2000, 1.4), (500, 2.8), (300, 3.6)])
def test_interval_is_as_wide_as_the_spec_says(pictures, error):
    """The models disagree on 10 % of the objects, each is right in a half of these cases."""
    gain = np.zeros(pictures, int)
    gain[: pictures // 20] = 1
    gain[-pictures // 20 :] = -1
    low, high = gate.interval(*ones(gain), 0.95)
    assert (high - low) / 2 == pytest.approx(error, abs=0.1)
    assert (high + low) / 2 == pytest.approx(0, abs=0.1)


def test_interval_is_the_same_every_time():
    gain = np.arange(1000) % 7 - 3
    assert gate.interval(*ones(gain), 0.95) == gate.interval(*ones(gain), 0.95)


def test_objects_of_one_picture_are_not_independent():
    seen = [n % 10 != 0 for n in range(200)]
    one = gate.compare(OFFLINE, people([True] * 200), people(seen))
    ten = gate.compare(OFFLINE, people([True] * 200, 10), people(seen, 10))
    # Ten times more objects, but they are found or missed together: the interval is not narrower.
    assert (one.low, one.high) == (ten.low, ten.high)
    assert (ten.current, ten.candidate, ten.change) == (100, 90, -10)


def test_same_model_passes():
    pictures = people([n % 3 > 0 for n in range(100)])
    check = gate.compare(OFFLINE, pictures, pictures)
    assert (check.change, check.low, check.high, check.decision) == (0, 0, 0, PASS)


def test_change_is_counted_on_the_same_pictures():
    """Both models find a half, but not the same half. Separate numbers would show no difference."""
    first = people([n % 2 == 0 for n in range(100)])
    second = people([n % 2 == 1 for n in range(100)])
    check = gate.compare(OFFLINE, first, second)
    assert (check.current, check.candidate, check.change) == (50, 50, 0)
    assert check.decision == NOT_ENOUGH


@pytest.mark.parametrize(("more", "expected"), [(5, PASS), (30, NOT_ENOUGH), (80, BLOCK)])
def test_false_alarms(more, expected):
    current = [1] * 60 + [0] * 940
    candidate = [1] * (60 + more) + [0] * (940 - more)
    check = gate.compare(ALARMS, empty(current), empty(candidate))
    assert (check.current, check.change) == (6, more / 10)
    assert check.decision == expected


@pytest.mark.parametrize(("times", "expected"), [(10, PASS), (32, NOT_ENOUGH), (60, BLOCK)])
def test_repeated_boxes(times, expected):
    """1000 found people and ``times`` extra boxes: the precision is 1000 / (1000 + times)."""
    good = people([True] * 1000)
    bad = repeated(good, times)
    check = gate.compare(PRECISION, good, bad)
    assert (check.current, check.candidate) == (100, round(100_000 / (1000 + times), 2))
    assert check.low < check.change < check.high
    assert check.decision == expected
    assert gate.compare(OFFLINE, good, bad).decision == PASS  # the recall does not see it


def test_precision_with_another_number_of_boxes():
    """Half of the people is lost, but every box is right: that is a matter for the recall."""
    good, careful = people([True] * 100), people([n % 2 == 0 for n in range(100)])
    check = gate.compare(PRECISION, good, careful)
    assert (check.current, check.candidate, check.change, check.decision) == (100, 100, 0, PASS)
    assert gate.compare(OFFLINE, good, careful).decision == BLOCK


def test_model_without_boxes_has_no_precision():
    good, silent = people([True] * 100), people([False] * 100)
    check = gate.compare(PRECISION, good, silent)
    assert (check.candidate, check.decision) == (0, BLOCK)
    with pytest.raises(RuntimeError, match="current model has no boxes"):
        gate.compare(PRECISION, silent, good)


def test_rule_needs_a_suitable_set():
    with pytest.raises(RuntimeError, match="nothing to find"):
        gate.compare(OFFLINE, empty([0]), empty([0]))
    with pytest.raises(RuntimeError, match="nothing to find"):
        gate.compare(PRECISION, empty([1]), empty([1]))
    with pytest.raises(RuntimeError, match="not a set without objects"):
        gate.compare(ALARMS, people([True]), people([True]))


@pytest.fixture
def stand(tmp_path, monkeypatch):
    """Two small sets, the rules for them, and a model that sees as many people as its file says.

    A second number in the file is how many of them it sees in a mirror.
    """
    plan = replace(changes.read(), dataset="offline-v9")
    monkeypatch.setattr(changes, "read", lambda: plan)
    monkeypatch.setattr(sets, "LISTS", tmp_path)
    monkeypatch.setattr(gate, "RUNS", tmp_path / "gate")
    rules = gate.RULES.read_text()
    for old, new in (
        ("offline-v1", "offline-v9"),
        ("empty-v1", "empty-v9"),
        ("hil-v1", "offline-v9"),
    ):
        rules = rules.replace(old, new)
    (tmp_path / "gate.yaml").write_text(rules)
    monkeypatch.setattr(
        gate, "read", lambda path=tmp_path / "gate.yaml", read=gate.read: read(path)
    )
    line = {"sha256": "0" * 64, "width": 640, "height": 480}
    for name, boxes in (("offline-v9", [["person", 0, 0, 200, 200]]), ("empty-v9", [])):
        lines = [json.dumps({"id": n, **line, "boxes": boxes}) + "\n" for n in range(100)]
        sets.list_file(name).write_text("".join(lines))
    rows = "".join(f"{n},4,{n}\n" for n in range(100))
    sets.photos_file().write_text(f"id,license,flickr\n{rows}")

    def answer(path, name, out, change=None):
        usual, *mirrored = map(int, path.read_text().split())
        if change and change.name == "mirror" and mirrored:
            [usual] = mirrored
        seen = usual if name == "offline-v9" else 0
        folder = out / (f"{name}_{change.name}" if change else name)
        folder.mkdir(parents=True)
        person = [{"class": "person", "score": 0.9, "box": [0, 0, 100, 100]}]
        lines = [
            {"id": n, "width": 320, "height": 240, "detections": person if n < seen else []}
            for n in range(100)
        ]
        text = "".join(json.dumps(x) + "\n" for x in lines)
        (folder / run.PREDICTIONS_FILE).write_text(text)
        conditions = {
            "run_id": "2026-12-29T12:00:00Z",
            "scenario": run.scenario(change),
            "model": {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
            "dataset": {
                "name": name,
                "sha256": hashlib.sha256(sets.list_file(name).read_bytes()).hexdigest(),
            },
        }
        (folder / run.RUN_FILE).write_text(json.dumps(conditions))
        return folder

    def file(name, seen):
        path = tmp_path / name
        path.write_text(str(seen))
        return path

    good = file("good.onnx", 90)
    monkeypatch.setattr(run, "run", answer)
    monkeypatch.setattr(model, "fetch", lambda role: good)
    return file


def test_current_model_against_itself(stand, capsys):
    assert gate.main([]) == 0
    out = capsys.readouterr().out
    assert out.count(PASS) == 8  # three rules, four changes of a picture and the decision
    # It is the same file: the second table would be the same.
    assert "candidate in bad conditions" in out and "current in bad conditions" not in out


def test_steady_answer_is_needed_too(stand, capsys):
    """By the rules this model is as good as the current one, but not in a mirror."""
    assert gate.main(["--candidate", str(stand("wobbly.onnx", "90 80"))]) == 1
    [folder] = gate.RUNS.iterdir()
    decision = json.loads((folder / "decision.json").read_text())
    assert decision["decision"] == BLOCK
    assert {c["decision"] for c in decision["checks"]} == {PASS}
    assert [(m["change"], m["decision"]) for m in decision["metamorphic"]] == [
        ("mirror", BLOCK),
        ("darker", PASS),
        ("brighter", PASS),
        ("shift", PASS),
    ]
    mirror = decision["metamorphic"][0]
    assert (mirror["certain_boxes"], mirror["lost"], mirror["lost_pct"]) == (170, 10, 5.88)
    out = capsys.readouterr().out
    assert (folder / "report.txt").read_text() in out
    html = (folder / "report.html").read_text()
    assert "Small changes, mirror: 5.88 % of the certain boxes come or go" in html
    assert "candidate in bad conditions" in out and "current in bad conditions" in out


def test_model_that_sees_nothing_is_a_decision_too(stand, capsys):
    assert gate.main(["--candidate", str(stand("blind.onnx", 0))]) == 1
    assert "Decision: BLOCK" in capsys.readouterr().out


def test_bad_candidate_is_stopped_and_can_be_judged_again(stand, capsys):
    assert gate.main(["--candidate", str(stand("bad.onnx", 60))]) == 1
    [folder] = gate.RUNS.iterdir()
    text = (folder / "decision.json").read_text()
    decision = json.loads(text)
    assert decision["decision"] == BLOCK
    assert [c["decision"] for c in decision["checks"]] == [BLOCK, PASS, PASS]
    offline = decision["checks"][0]
    assert (offline["current"], offline["candidate"], offline["change"]) == (90, 60, -30)
    assert decision["models"]["candidate"]["file"] == "bad.onnx"
    assert (folder / "candidate" / "offline-v9" / "details.json").exists()
    numbers = (folder / "candidate" / "metrics.jsonl").read_text()
    (folder / "decision.json").unlink()
    assert gate.main(["--saved", str(folder)]) == 1
    assert (folder / "decision.json").read_text() == text  # the same interval every time
    assert (folder / "candidate" / "metrics.jsonl").read_text() == numbers  # and not twice
    assert "Decision: BLOCK" in capsys.readouterr().out


def test_too_few_pictures_do_not_release_a_model(stand, capsys):
    assert gate.main(["--candidate", str(stand("other.onnx", 88))]) == 1
    assert "Decision: NOT ENOUGH DATA" in capsys.readouterr().out


def test_missing_run_is_not_a_decision(stand, tmp_path, capsys):
    assert gate.main(["--saved", str(tmp_path / "nothing")]) == 1
    assert "0 runs on offline-v9, need 1" in capsys.readouterr().err


def test_the_worst_decision_wins():
    checks = {
        d: gate.Check("r", "s", "m", (), 0, 0, 0, 0, 0, 0, d) for d in (PASS, NOT_ENOUGH, BLOCK)
    }
    assert gate.together([checks[PASS], checks[PASS]]) == PASS
    assert gate.together([checks[PASS], checks[NOT_ENOUGH]]) == NOT_ENOUGH
    assert gate.together([checks[NOT_ENOUGH], checks[BLOCK], checks[PASS]]) == BLOCK
