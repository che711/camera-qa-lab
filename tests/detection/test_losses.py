"""The table of the four measurements on answers whose recall is known."""

import pytest

from stand.detection import gate, losses, run, sets
from stand.detection.losses import LETTERS

SAMPLES = sets.read(sets.SMOKE)
OBJECTS = [sum(b[0] in ("person", "car") for b in s.boxes) for s in SAMPLES]


def folder(where, scenario, blind, **facts):
    """A run of a model that finds everything, except on the first ``blind`` pictures."""
    lines = []
    for n, s in enumerate(SAMPLES):
        boxes = [
            {"class": c, "score": 0.9, "box": [x, y, x + w, y + h]} for c, x, y, w, h in s.boxes
        ]
        answer = {"id": s.id, "width": s.width, "height": s.height}
        lines.append(answer | {"detections": boxes if n >= blind else []})
    on_chip = scenario.endswith("chip")
    conditions = {
        "run_id": "2026-12-30T12:00:00Z",
        "scenario": scenario,
        "model": {"file": "a.espdl" if on_chip else "a.onnx", "sha256": str(int(on_chip)) * 64},
        "dataset": run.dataset_info(sets.SMOKE, len(SAMPLES)),
        "camera": {"fixed_color": True},
        "testcard": {"brightness": 100},
    }
    return run.save(where / f"{scenario}-{blind}", lines, conditions | facts)


def recall(blind):
    return 100 * sum(OBJECTS[blind:]) / sum(OBJECTS)


@pytest.fixture
def four(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "DRAWS", 500)
    blind = dict(zip(LETTERS, (0, 3, 10, 14), strict=True))
    return [folder(tmp_path, scenario, n) for scenario, n in blind.items()]


def test_four_numbers_and_what_every_change_costs(four, capsys):
    assert losses.main([str(f) for f in reversed(four)]) == 0  # the order does not matter
    out = capsys.readouterr().out
    for letter, blind in zip("ABCD", (0, 3, 10, 14), strict=True):
        assert f"{letter}  {recall(blind):.1f} / 100.0" in out
    [line] = [line for line in out.splitlines() if line.startswith("A → C")]
    assert f"  {recall(10) - 100:+.1f} [" in line
    assert "whether the stand repeats itself is not checked" in out
    assert (four[0] / "metrics.jsonl").exists()


def test_recorded_runs_can_be_read_without_writing(four):
    """The site counts the runs from results/, and those are in git."""
    before = [sorted(p.name for p in f.iterdir()) for f in four]
    losses.load(four, save=False)
    assert [sorted(p.name for p in f.iterdir()) for f in four] == before
    assert "metrics.jsonl" not in before[0]


def test_change_has_an_interval_around_it(four):
    found = losses.load(four)
    lost = losses.change(found["A"], found["D"], "recall_pct")
    assert lost.low < lost.value < lost.high < 0
    assert lost.value == pytest.approx(recall(14) - 100)
    same = losses.change(found["A"], found["A"], "recall_pct")
    assert (same.low, same.value, same.high) == (0, 0, 0)


def second_run(tmp_path, *blind, **facts):
    names = ("camera_pc", "camera_chip")
    return [folder(tmp_path / "2", n, b, **facts) for n, b in zip(names, blind, strict=True)]


def test_stand_that_repeats_itself(four, tmp_path, capsys):
    assert losses.main([str(f) for f in [*four, *second_run(tmp_path, 10, 14)]]) == 0
    assert capsys.readouterr().out.rstrip().endswith("OK")


def test_table_is_counted_over_both_runs(four, tmp_path):
    found = losses.load([*four, *second_run(tmp_path, 12, 14)])
    assert losses.value(found["C"], "recall_pct") == pytest.approx((recall(10) + recall(12)) / 2)
    small, medium, large = losses.table(found).splitlines()[-5].split()[-3:]
    assert int(small) + int(medium) + int(large) == sum(OBJECTS)  # not twice as many


def test_stand_that_does_not_repeat_itself(four, tmp_path, capsys):
    assert abs(recall(20) - recall(14)) > losses.MAX_REPEAT_PP
    assert losses.main([str(f) for f in [*four, *second_run(tmp_path, 10, 20)]]) == 1
    assert "repair the stand first" in capsys.readouterr().out


def test_two_runs_must_be_alike(four, tmp_path, capsys):
    again = second_run(tmp_path, 10, 14, testcard={"brightness": 50})
    assert losses.main([str(f) for f in [*four, *again]]) == 1
    assert "different settings" in capsys.readouterr().err


def test_missing_and_foreign_runs(four, tmp_path, capsys):
    assert losses.main([str(f) for f in four[:3]]) == 1
    assert "no run for D (camera_chip)" in capsys.readouterr().err
    other = folder(tmp_path / "3", "camera_chip", 0, model={"file": "b.espdl", "sha256": "5" * 64})
    assert losses.main([str(f) for f in [*four[:3], other]]) == 1
    assert "B and D are of different models" in capsys.readouterr().err
    dark = folder(tmp_path / "4", "file_pc_dark", 0)
    assert losses.main([str(f) for f in [*four, dark]]) == 1
    assert "file_pc_dark is not one of" in capsys.readouterr().err
