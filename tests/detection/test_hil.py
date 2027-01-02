"""The release decision on the camera, checked without one: what is run, and what is left behind."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from stand.detection import camera as lens
from stand.detection import chip, gate, hil, metrics, model, run, sets, spoil_chip
from stand.detection.gate import BLOCK, PASS
from stand.video.camera import update_password

SAMPLES = sets.read(sets.HIL)
PASSWORD = "secret-password"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FakeCamera:
    """Two slots. ``refuses``: the bytes of a model that it does not run."""

    url = "http://camera"

    def __init__(self, active, spare):
        self.slots, self.active = [active, spare], 0
        self.refuses, self.uploads, self.gone, self.built = None, [], False, "today"

    def models(self):
        slots = [
            s and {"name": s[0], "sha256": sha(s[1]), "answer": s[2], "ok": True}
            for s in self.slots
        ]
        now = {"active": self.active, "running": {"detector": True, "answer": "5" * 64}}
        return now | {"slots": slots, "problem": None}

    def status(self):
        return {"fw": {"version": "1.6.0", "built": self.built}}

    def upload_model(self, path, data, password):
        assert password == PASSWORD
        query = dict(x.split("=") for x in path.partition("?")[2].split("&"))
        slot = int(query["slot"])
        assert slot != self.active, "a write to the active slot"
        assert query["sha256"] == sha(data)
        self.slots[slot] = (query["name"], data, query.get("answer"))
        self.uploads.append(query["name"])
        return 200, self.models()

    def activate(self, slot):
        if self.gone:
            raise TimeoutError("timed out")
        if self.slots[slot][1] == self.refuses:
            return 409, {"error": "the answer to the test picture differs from the reference"}
        self.active = slot
        return 200, self.models()


@pytest.fixture
def stand(tmp_path, monkeypatch):
    """Models are text files: how many of the first pictures of hil-v1 they do not see, and how
    many false boxes they draw on each of the others."""

    def file(name, blind):
        path = tmp_path / "models" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(str(blind))
        return path

    good, tiny = file("good.espdl", 0), file("selftest.espdl", 600)
    onnx = file("good.onnx", 0)
    listed = {role: (good, "a" * 64) for role in model.ROLES}
    monkeypatch.setattr(model, "fetch_chip", lambda role=model.CURRENT: listed[role])
    monkeypatch.setattr(model, "fetch", lambda role=model.CURRENT: onnx)
    monkeypatch.setattr(model, "FOLDER", tmp_path / "ml")
    monkeypatch.setattr(hil, "TEST_MODEL", tiny)
    monkeypatch.setattr(hil, "RUNS", tmp_path / "hil")
    monkeypatch.setattr(spoil_chip, "RUNS", tmp_path / "spoiled")
    monkeypatch.setattr(gate, "DRAWS", 300)
    camera = FakeCamera(("yolo", good.read_bytes(), "a" * 64), ("selftest", b"600", None))
    asked = []

    def answer(scenario, dataset, out, computer):
        name, data, _ = camera.slots[camera.active]
        asked.append((out.name, name, computer))
        blind, *extra = map(int, data.split())
        lines = []
        for n, s in enumerate(SAMPLES):
            boxes = [
                {"class": c, "score": 0.9, "box": [x, y, x + w, y + h]} for c, x, y, w, h in s.boxes
            ]
            size = {"id": s.id, "width": s.width, "height": s.height}
            boxes = boxes if n >= blind else []
            lines.append(size | {"detections": boxes + boxes[:1] * sum(extra)})
        facts = {
            "run_id": "2026-12-30T12:00:00Z",
            "scenario": scenario,
            "model": {"file": f"{name}.espdl", "sha256": sha(data)},
            "firmware": {"version": "1.6.0", "built": "today"},
            "dataset": run.dataset_info(dataset, len(SAMPLES)),
        }
        return run.save(out / scenario, lines, facts)

    def run_camera(url, testcard, dataset, out, computer):
        assert (url, testcard) == ("http://camera", "http://testcard")
        return [answer(s, dataset, out, computer) for s in (lens.ON_CHIP, lens.ON_PC)]

    monkeypatch.setattr(
        chip, "run_chip", lambda url, d, out, computer: answer(chip.SCENARIO, d, out, computer)
    )
    monkeypatch.setattr(lens, "run_camera", run_camera)

    class Connected:
        def __init__(self, way, *_):
            screen = "http://testcard" if way == hil.CAMERA else None
            self.boards = hil.Boards(camera, PASSWORD, screen)

        def __enter__(self):
            return self.boards

        def __exit__(self, *_):
            return None

    monkeypatch.setattr(hil, "connected", Connected)
    return SimpleNamespace(camera=camera, file=file, listed=listed, asked=asked, good=good)


def last_decision():
    [folder] = hil.RUNS.iterdir()
    return folder, json.loads((folder / gate.DECISION_FILE).read_text())


def test_rule_in_the_repository():
    rules = gate.read(where=gate.CAMERA)
    assert [(r.name, r.metric) for r in rules] == [
        ("hil", gate.RECALL),
        ("hil_precision", gate.PRECISION),
    ]
    for rule in rules:
        assert (rule.dataset, rule.classes) == (sets.HIL, metrics.DECISIVE)
        assert (rule.limit, rule.confidence) == (-5, 0.95)
    assert not {r.name for r in rules} & {r.name for r in gate.read()}, "make model-pc: no camera"


@pytest.mark.parametrize("way", hil.SCENARIOS)
def test_current_model_against_itself(stand, way, capsys):
    assert hil.main([way]) == 0
    out = capsys.readouterr().out
    assert "Decision: PASS" in out and "answer of the candidate" not in out
    # Both models worked on the camera, each from its own slot, the candidate first.
    assert [(role, name) for role, name, _ in stand.asked if role] == [
        *[("candidate", "good")] * (1 if way == hil.CHIP else 2),
        *[("current", "yolo")] * (1 if way == hil.CHIP else 2),
    ]
    assert last_decision()[1]["scenario"] == hil.SCENARIOS[way]


def test_camera_is_left_as_it_was(stand):
    before = stand.camera.models()
    assert hil.main(["chip"]) == 0
    assert stand.camera.models() == before
    assert stand.camera.uploads == ["good", "selftest"]


def test_bad_candidate_is_stopped_and_can_be_judged_again(stand, capsys):
    bad = stand.file("bad.espdl", 100)
    before = stand.camera.models()
    assert hil.main(["chip", "--candidate", str(bad)]) == 1
    assert stand.camera.models() == before
    folder, decision = last_decision()
    assert (decision["decision"], decision["models"]["candidate"]["file"]) == (BLOCK, "bad.espdl")
    checks = {c["rule"]: c["decision"] for c in decision["checks"]}
    assert checks == {"hil": BLOCK, "hil_precision": PASS}  # it finds less, but every box is right
    out = capsys.readouterr().out
    assert f"answer of the candidate for models.yaml\n  {'5' * 64}" in out  # it has no reference
    text = (folder / gate.DECISION_FILE).read_text()
    asked = len(stand.asked)
    assert hil.main(["chip", "--saved", str(folder)]) == 1
    assert (folder / gate.DECISION_FILE).read_text() == text
    assert len(stand.asked) == asked  # the camera was not needed


def test_model_that_the_camera_refuses(stand, capsys):
    bad = stand.file("bad.espdl", 100)
    before, stand.camera.refuses = stand.camera.models(), bad.read_bytes()
    assert hil.main(["chip", "--candidate", str(bad)]) == 1
    assert "refused to run model_1: the answer to the test picture" in capsys.readouterr().err
    assert stand.camera.models() == before
    assert not stand.asked


def test_broken_run_leaves_the_current_model(stand, monkeypatch, capsys):
    def broken(*_, **__):
        raise TimeoutError("no answer")

    monkeypatch.setattr(chip, "run_chip", broken)
    before = stand.camera.models()
    assert hil.main(["chip"]) == 1
    assert "no answer" in capsys.readouterr().err
    assert stand.camera.models() == before


def test_camera_that_is_gone_at_the_end_does_not_spoil_the_answers(stand, capsys):
    usual = chip.run_chip

    def last(url, dataset, out, computer):
        usual(url, dataset, out=out, computer=computer)
        stand.camera.gone = out.name == model.CURRENT

    chip.run_chip = last  # monkeypatch of the fixture puts the real one back
    assert hil.main(["chip"]) == 0
    captured = capsys.readouterr()
    assert "WARNING: the models of the camera were not put back" in captured.err
    assert f"curl -u camera -X POST '{stand.camera.url}/api/model/activate?slot=0'" in captured.out


def test_other_model_on_the_camera_is_not_compared(stand, capsys):
    stand.listed[model.CURRENT] = (stand.file("next.espdl", 1), None)
    assert hil.main(["chip"]) == 1
    assert "the camera runs yolo, and the current model" in capsys.readouterr().err
    assert not stand.camera.uploads


def test_model_that_would_be_lost_is_not_erased(stand, capsys):
    stand.camera.slots[1] = ("previous", b"0 previous", None)
    assert hil.main(["chip"]) == 1
    assert "slot 1 holds the model previous" in capsys.readouterr().err
    assert not stand.camera.uploads
    copy = model.FOLDER / "1234567" / "previous.espdl"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"0 previous")
    assert hil.main(["chip"]) == 0
    assert stand.camera.slots[1] == ("previous", b"0 previous", None)


@pytest.fixture
def spoil(stand, monkeypatch):
    """How many pictures each spoiled model does not see."""
    blind = dict.fromkeys(spoil_chip.CASES, 300) | {"threshold_010": "0 1", "red_and_blue": 60}
    monkeypatch.setattr(
        spoil_chip, "spoiled", lambda good, name, folder: stand.file(f"{name}.espdl", blind[name])
    )
    return blind


def test_spoiled_models_are_stopped(stand, spoil, capsys):
    before = stand.camera.models()
    assert spoil_chip.main(["chip"]) == 0
    assert stand.camera.models() == before
    assert [role for role, _, _ in stand.asked] == ["current", *spoil_chip.CASES, "same"]
    last = capsys.readouterr().out.rpartition("  decision\n")[2].splitlines()
    assert [line.split()[-1] for line in last[:3]] == [BLOCK] * 3
    assert last[5].startswith("the current model against itself") and last[5].endswith(PASS)
    assert "certainty limit 0.1" in last[3] and last[3].endswith(BLOCK)
    assert last[3].count("* ") == 1  # only the precision stopped it


def test_spoiled_model_that_passes_is_a_failure(stand, spoil, capsys):
    spoil["wrong_classes"] = 0
    assert spoil_chip.main(["camera", "--only", "wrong_classes"]) == 1
    assert "NOT WHAT WAS EXPECTED" in capsys.readouterr().out


def test_saved_answers_of_the_good_model(stand, spoil, monkeypatch, capsys):
    assert hil.main(["chip"]) == 0
    saved = last_decision()[0] / model.CURRENT
    monkeypatch.setattr(chip, "running", lambda url: stand.camera.models()["slots"][0])
    stand.asked.clear()
    options = ["chip", "--only", "wrong_classes", "--current", str(saved)]
    assert spoil_chip.main(options) == 0
    assert [role for role, _, _ in stand.asked] == ["wrong_classes"]
    stand.camera.built = "tomorrow"
    assert spoil_chip.main(options) == 1
    assert "made on firmware" in capsys.readouterr().err
    stand.camera.built = "today"
    monkeypatch.setattr(chip, "running", lambda url: {"name": "other", "sha256": "1" * 64})
    assert spoil_chip.main(options) == 1
    assert "answers of another model" in capsys.readouterr().err


def test_password_comes_from_the_firmware(tmp_path):
    with pytest.raises(RuntimeError, match=r"needs .*secrets\.h"):
        update_password(tmp_path)
    (tmp_path / "main").mkdir()
    secrets = tmp_path / "main" / "secrets.h"
    secrets.write_text('#define WIFI_PASSWORD "a"\n')
    with pytest.raises(RuntimeError, match="no OTA_PASSWORD"):
        update_password(tmp_path)
    secrets.write_text('#define WIFI_PASSWORD "a"\n#define OTA_PASSWORD  "b c"\n')
    assert update_password(tmp_path) == "b c"


def test_commands_of_the_makefile():
    makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text(encoding="utf-8")
    for way in hil.SCENARIOS:
        assert f"\nmodel-{way}: install" in makefile
        assert f"stand.detection.hil {way} --firmware $(FIRMWARE)" in makefile


def test_candidate_of_the_list_may_have_no_answer_yet(tmp_path):
    raw = yaml.safe_load(model.LIST.read_text())
    del raw["candidate"]["chip"]["answer"]
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(raw))
    assert model.read(path)["candidate"].chip.answer is None
    del raw["current"]["chip"]["answer"]
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(RuntimeError, match="current: chip: expected exactly url and sha256 and"):
        model.read(path)
