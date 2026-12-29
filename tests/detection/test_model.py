import hashlib
import re

import pytest

from stand.detection import coco, model

RIGHT = hashlib.sha256(b"right").hexdigest()


@pytest.fixture
def two(tmp_path, monkeypatch):
    """models.yaml with two files of the same name, and the list of downloads."""
    calls = []
    answers = {"https://a.org/1/new.onnx": b"right", "https://a.org/2/new.onnx": b"other"}
    monkeypatch.setattr(coco, "request", lambda url: calls.append(url) or answers[url])
    other = hashlib.sha256(b"other").hexdigest()
    listed = {
        "current": model.Model("https://a.org/1/new.onnx", RIGHT),
        "candidate": model.Model("https://a.org/2/new.onnx", other),
    }
    monkeypatch.setattr(model, "read", lambda: listed)
    return listed, calls


def test_models_in_the_repository():
    models = model.read()
    assert set(models) == {"current", "candidate"}
    for m in models.values():
        # A branch changes with time, a commit and a release do not.
        for file in (m, m.chip) if m.chip else (m,):
            assert re.search(r"/[0-9a-f]{40}/|/releases/download/", file.url)
    assert models["current"].chip, "the camera needs its own file of the current model"


def test_models_with_one_name_do_not_overwrite_each_other(two, tmp_path):
    assert model.fetch("current", tmp_path).read_bytes() == b"right"
    assert model.fetch("candidate", tmp_path).read_bytes() == b"other"
    assert model.fetch("current", tmp_path).read_bytes() == b"right"
    assert len(two[1]) == 2  # each one is downloaded once


def test_changed_file_is_downloaded_again(two, tmp_path):
    model.fetch("current", tmp_path).write_bytes(b"changed")
    assert model.fetch("current", tmp_path).read_bytes() == b"right"


def test_wrong_model_is_rejected(two, tmp_path):
    two[0]["current"] = model.Model("https://a.org/2/new.onnx", RIGHT)
    with pytest.raises(RuntimeError, match="current: wrong file downloaded"):
        model.fetch("current", tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("candidate:", "new:", "expected exactly current and candidate"),
        ("sha256: 3", "sha: 3", "expected exactly url and sha256"),
        ("sha256: 3", "sha256: ", "64 digits"),
        ("https://", "http://", "https link"),
        ("answer: b", "sum: b", "chip: expected exactly url and sha256 and answer"),
        ("answer: b", "answer: ", "answer must be 64 digits"),
        (".espdl", ".onnx", "an .espdl file"),
    ],
)
def test_mistake_in_the_list_is_refused(old, new, message, tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text(model.LIST.read_text().replace(old, new))
    with pytest.raises(RuntimeError, match=message):
        model.read(path)
