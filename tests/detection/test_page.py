"""The HTML report: what it says about the decision and which pictures it shows."""

import base64
import json
import re

import cv2
import numpy as np
import pytest

from stand.detection import coco, gate, hil, metrics, model, page, run, sets
from stand.detection.gate import BLOCK, NOT_ENOUGH, PASS
from stand.detection.metrics import Box, Object, Picture

LEFT, MIDDLE, RIGHT = (0, 0, 50, 90), (100, 0, 150, 90), (200, 0, 250, 90)


def picture(number, objects, boxes):
    return Picture(
        number, [Object("person", p) for p in objects], [Box("person", p, s) for p, s in boxes]
    )


def pair(current, candidate, objects=(LEFT, MIDDLE), number=1):
    [found] = page.pairs(
        "set",
        ["person"],
        [picture(number, objects, current)],
        [picture(number, objects, candidate)],
    )
    return found


def check(metric=gate.RECALL, decision=PASS, **values):
    numbers = {"current": 60, "candidate": 58, "change": -2, "low": -4, "high": 0, "limit": -5}
    rule = {"rule": "hil", "dataset": "hil-v1", "metric": metric, "classes": ["person", "car"]}
    return rule | numbers | values | {"decision": decision}


def decision(*checks, metamorphic=()):
    return {"checks": list(checks), "metamorphic": list(metamorphic)}


def test_mistakes_are_missed_objects_and_false_boxes():
    p = pair([(LEFT, 0.9), (MIDDLE, 0.8)], [(LEFT, 0.9), (RIGHT, 0.4)])
    assert (p.current.mistakes, p.candidate.mistakes, p.worse) == (0, 2, 2)
    assert (p.candidate.missed, p.candidate.false) == ([1], 1)
    assert p.lost == 0.8


def test_other_classes_are_not_looked_at():
    cat = Picture(1, [Object("cat", LEFT)], [Box("cat", MIDDLE, 0.9)])
    [p] = page.pairs("set", ["person", "car"], [cat], [cat])
    assert (p.candidate.mistakes, p.candidate.objects) == (0, [])


def test_the_worst_picture_is_the_one_that_got_worse():
    """Not the one with the most mistakes: the current model may make them too."""
    hard = pair([], [], objects=(LEFT, MIDDLE, RIGHT), number=1)
    unsure = pair([(LEFT, 0.3)], [], objects=(LEFT,), number=2)
    sure = pair([(LEFT, 0.9)], [], objects=(LEFT,), number=3)
    better = pair([], [(LEFT, 0.9)], objects=(LEFT,), number=4)
    assert [p.id for p in page.worst([better, hard, unsure, sure])] == [3, 2, 1, 4]
    assert [p.id for p in page.worst([better, hard, unsure, sure], 2)] == [3, 2]


def test_numbers():
    assert [page.number(x) for x in (-14.94, 0.96, -0.04, 0)] == ["−14.9", "+1.0", "0.0", "0.0"]
    assert page.number(53.34, sign=False) == "53.3"


def test_reason_names_only_what_stopped_the_model():
    stopped = check(decision=BLOCK, change=-14.94, low=-17.3, high=-12.7)
    [line] = page.reasons(decision(stopped, check(gate.PRECISION)))
    assert line == "Recall: −14.9 points. Even at best it is −12.7, and only −5 is allowed."
    unclear = check(decision=NOT_ENOUGH, change=-5.6, low=-7.5, high=-3.8)
    [line] = page.reasons(decision(unclear, check(gate.PRECISION)))
    assert "from −7.5 to −3.8" in line and "not enough to decide" in line


def test_more_false_alarms_are_worse():
    """For this number the best end of the interval is the lower one."""
    alarms = {"change": 8.0, "low": 5.5, "high": 10.5, "limit": 3}
    [line] = page.reasons(decision(check(gate.ALARMS, BLOCK, **alarms)))
    assert "Even at best it is +5.5, and only +3 is allowed" in line
    calm = {"change": 0.5, "low": -1.0, "high": 2.0, "limit": 3}
    [line] = page.reasons(decision(check(gate.ALARMS, **calm)))
    assert "at worst +2.0" in line


def test_reason_of_a_released_model_is_every_rule():
    assert len(page.reasons(decision(check(), check(gate.PRECISION)))) == 2


def test_changed_answer_on_a_changed_picture_is_a_reason():
    mirror = {"change": "mirror", "lost_pct": 4.04, "limit": 4.0, "decision": BLOCK}
    [line] = page.reasons(decision(check(), metamorphic=[mirror]))
    assert line.startswith("Small changes, mirror: 4.04 %")


@pytest.mark.parametrize(
    "values",
    [
        {"change": -58, "low": -60, "high": -55},
        {"change": 14, "low": 11, "high": 16.5},
        {"change": 0, "low": 0, "high": 0},
        {"change": 8, "low": 5, "high": 10, "limit": 3},
    ],
)
def test_everything_is_inside_the_plot(values):
    text = page.plot(check(**values))
    places = [float(x) for x in re.findall(r"(?:left|right|width):([-\d.]+)", text)]
    assert len(places) >= 8
    assert all(0 <= x <= 100 for x in places)


@pytest.fixture
def saved(tmp_path):
    """Saved answers for hil-v1: the current model sees everything, the candidate only cars."""
    samples = sets.read(sets.HIL)

    def answers(role, names, file):
        lines = [
            {
                "id": s.id,
                "width": s.width,
                "height": s.height,
                "detections": [
                    {"class": c, "score": 0.9, "box": [x, y, x + w, y + h]}
                    for c, x, y, w, h in s.boxes
                    if c in names
                ],
            }
            for s in samples
        ]
        facts = {
            "run_id": "2026-12-31T08:00:00Z",
            "scenario": hil.SCENARIOS[hil.CAMERA],
            "model": {"file": file, "sha256": role.ljust(64, "0")},
            "firmware": {"version": "1.6.0", "built": "today"},
            "dataset": run.dataset_info(sets.HIL, len(samples)),
        }
        run.save(tmp_path / role / "answers", lines, facts)

    answers(model.CURRENT, metrics.CLASSES, "good.espdl")
    answers(model.CANDIDATE, ["car"], "<b>blind.espdl")
    folders = {role: tmp_path / role for role in model.ROLES}
    hil.judge(hil.CAMERA, folders, gate.read(where=gate.CAMERA), tmp_path)
    return tmp_path


def test_page_of_a_saved_run(saved, capsys):
    assert page.main([str(saved)]) == 0
    assert capsys.readouterr().out.strip() == str(saved / "report.html")
    html = (saved / "report.html").read_text()
    assert '<div class="decision"><span class="badge block">BLOCK</span></div>' in html
    assert html.count('<section class="picture">') == page.WORST
    assert "firmware 1.6.0" in html and "not as the camera saw them" in html
    assert "<b>blind" not in html and "&lt;b&gt;blind" in html
    # The worst one is a picture with the most people.
    people = max(sum(c == "person" for c, *_ in s.boxes) for s in sets.read(sets.HIL))
    assert f"1. {people} mistakes more than the current model" in html
    # Without the photos: only links to the site of COCO. A page on https shows nothing from http.
    assert html.count("https://s3.amazonaws.com/images.cocodataset.org/val2017/") == page.WORST
    assert "data:image" not in html and "<script" not in html and "http://" not in html


def test_every_photo_has_its_license_and_source(saved):
    page.main([str(saved)])
    html = (saved / "report.html").read_text()
    numbers = [int(n) for n in re.findall(r"COCO (\d+) ·", html)]
    assert len(numbers) == page.WORST
    for n in numbers:
        source = sets.sources()[n]
        assert f'<a href="{source.terms}">{source.license}</a>' in html
        assert f'<a href="{source.page}">source on Flickr</a>' in html


def test_page_of_a_run_that_keeps_the_current_model_elsewhere(saved, tmp_path):
    """As out/spoiled: the case is a folder, and the current model is next to it."""
    case = saved / model.CANDIDATE
    (saved / "decision.json").rename(case / "decision.json")
    assert page.main([str(case)]) == 0
    assert "BLOCK" in (case / "report.html").read_text()


def test_page_needs_a_decision(tmp_path, capsys):
    assert page.main([str(tmp_path)]) == 1
    assert "failed:" in capsys.readouterr().err


def test_photo_is_inside_the_page(monkeypatch):
    """Exactly the file that the model got."""
    monkeypatch.delenv(page.PICTURES)
    jpeg = cv2.imencode(".jpg", np.full((480, 640, 3), 90, np.uint8))[1].tobytes()
    monkeypatch.setattr(coco, "original", lambda name, sha256, cache: jpeg)
    shown = page.photo(sets.HIL, sets.read(sets.HIL)[0], (320, 240))
    kind, _, data = shown.source.partition(",")
    assert kind == "data:image/jpeg;base64"
    assert base64.b64decode(data) == coco.for_screen(jpeg)


def test_site_gets_links_whatever_the_environment_says(monkeypatch):
    monkeypatch.delenv(page.PICTURES)
    monkeypatch.setattr(coco, "original", lambda *_: pytest.fail("the photo is not needed"))
    sample = sets.read(sets.HIL)[0]
    shown = page.photo(sets.HIL, sample, (320, 240), links=True)
    assert shown.source == coco.SOURCE.format(sample.id)


def test_without_a_photo_the_page_has_a_link(monkeypatch, capsys):
    monkeypatch.delenv(page.PICTURES)

    def nothing(*_):
        raise OSError("no network")

    monkeypatch.setattr(coco, "original", nothing)
    sample = sets.read(sets.HIL)[0]
    assert page.photo(sets.HIL, sample, (320, 240)).source == coco.SOURCE.format(sample.id)
    assert "no network" in capsys.readouterr().err


def test_page_is_written_for_the_decision_that_is_saved(saved):
    page.main([str(saved)])
    text = (saved / "report.html").read_text()
    for c in json.loads((saved / "decision.json").read_text())["checks"]:
        assert f"<b>{page.number(c['change'])}</b>" in text
