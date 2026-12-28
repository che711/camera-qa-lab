import hashlib
import json
from collections import Counter

import cv2
import numpy as np
import pytest

from stand.detection import coco, dataset, model, sets

# A finished list never changes. If this test fails, put the old file back and write a new version.
FROZEN = {
    "smoke-v1": "0642430fb82a573cf3895eaa6144175e5529802c4143f8f37a4c477a9d8ac1ed",
    "offline-v1": "305de9673a9d99f9d7a77039d326331674b50d0ccb948e928a464ba3c5f7607f",
    "empty-v1": "33a6c1c0995cdd94cb097301176f7a7457a96b2cd5105b1d4130b2ae0f10bf28",
}


def test_every_list_is_frozen():
    files = {p.stem: hashlib.sha256(p.read_bytes()) for p in sets.LISTS.glob("*.jsonl")}
    assert {name: h.hexdigest() for name, h in files.items()} == FROZEN
    assert set(FROZEN) == set(sets.SETS)


@pytest.mark.parametrize("name", FROZEN)
def test_list_is_valid(name):
    samples = sets.read(name)
    numbers = [s.id for s in samples]
    assert numbers == sorted(set(numbers))  # no picture twice
    assert len({s.sha256 for s in samples}) == len(samples)  # nor under two numbers
    assert all(len(bytes.fromhex(s.sha256)) == 32 for s in samples)
    for s in samples:
        assert len(s.boxes) <= dataset.MAX_OBJECTS
        for c, x, y, w, h in s.boxes:
            assert c in dataset.CLASSES
            assert min(x, y) >= 0 and min(w, h) > 0, s.id
            assert x + w <= s.width + 0.01 and y + h <= s.height + 0.01, s.id


def test_sets_are_big_enough():
    smoke, offline, empty = (sets.read(name) for name in sets.SETS)
    assert len(smoke) == 50
    assert {box[0] for s in smoke for box in s.boxes} == set(dataset.CLASSES)
    count = Counter(box[0] for s in offline for box in s.boxes)
    assert count["person"] + count["car"] >= 2000
    assert all(s.boxes for s in offline)
    assert len(empty) >= 500
    assert not any(s.boxes for s in empty)


def test_sets_do_not_mix():
    smoke, offline, empty = (sets.read(name) for name in sets.SETS)
    by_number = {s.id: s for s in offline}
    assert all(by_number[s.id] == s for s in smoke)
    assert not by_number.keys() & {s.id for s in empty}


@pytest.fixture
def small(tmp_path, monkeypatch):
    """A set of one picture with the content ``right``, its folder and the list of downloads."""
    calls = []
    monkeypatch.setattr(sets, "LISTS", tmp_path)
    monkeypatch.setattr(coco, "request", lambda url: calls.append(url) or b"right")
    line = {"id": 7, "sha256": hashlib.sha256(b"right").hexdigest(), "width": 4, "height": 3}
    (tmp_path / "empty-v9.jsonl").write_text(json.dumps({**line, "boxes": []}) + "\n")
    return tmp_path / "images", calls


def test_fetch_downloads_missing_and_changed_files(small):
    images, calls = small
    path = images / "empty" / "000000000007.jpg"
    assert sets.fetch("empty-v9", images) == {7: path}
    sets.fetch("empty-v9", images)
    assert len(calls) == 1  # the file is there, nothing to download
    path.write_bytes(b"changed")
    sets.fetch("empty-v9", images)
    assert path.read_bytes() == b"right"
    assert calls == ["http://images.cocodataset.org/val2017/000000000007.jpg"] * 2


def test_fetch_rejects_wrong_picture(small, monkeypatch):
    monkeypatch.setattr(coco, "request", lambda url: b"other")
    with pytest.raises(RuntimeError, match="empty-v9-7: wrong file"):
        sets.fetch("empty-v9", small[0])


def test_unknown_set():
    with pytest.raises(RuntimeError, match="no set offline-v0"):
        sets.read("offline-v0")


def test_build_never_overwrites_a_list(small):
    (sets.LISTS / "offline-v1.jsonl").write_text("old")
    with pytest.raises(RuntimeError, match="offline-v1: already there"):
        sets.build()
    assert (sets.LISTS / "offline-v1.jsonl").read_text() == "old"


def test_only_our_classes_get_into_the_list(tmp_path):
    cv2.imwrite(str(tmp_path / "000000000007.jpg"), np.zeros((30, 40, 3), np.uint8))
    names = ["person", "bicycle", "car"]
    boxes = [(1, [0, 0, 9, 9]), (2, [1.5, 2, 3, 4])]
    line = sets.sample(dataset.Picture(7, 40, 30, boxes), names, tmp_path)
    assert line.boxes == [["car", 1.5, 2, 3, 4]]
    with pytest.raises(RuntimeError, match="not the picture"):
        sets.sample(dataset.Picture(7, 30, 40, boxes), names, tmp_path)


def test_wrong_model_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(coco, "request", lambda url: b"other")
    with pytest.raises(RuntimeError, match="checksum"):
        model.fetch(tmp_path)
    assert not list(tmp_path.iterdir())


def test_model_is_downloaded_once_from_a_fixed_commit(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(coco, "request", lambda url: calls.append(url) or b"right")
    monkeypatch.setattr(model, "SHA256", hashlib.sha256(b"right").hexdigest())
    assert model.fetch(tmp_path).read_bytes() == b"right"
    model.fetch(tmp_path)
    assert len(calls) == 1
    assert "/master/" not in calls[0] and f"/{model.COMMIT}/" in calls[0]
