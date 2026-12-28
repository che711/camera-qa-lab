from stand.detection import coco, dataset

NAMES = ["person", "bicycle", "car", "cat", "dog"]
IDS = {"person": 1, "bicycle": 2, "car": 3, "cat": 17, "dog": 18}  # the COCO numbers have gaps


def annotations(*pictures, crowd=()):
    """Each picture is a list of the classes in it, picture numbers start from one."""
    return {
        "categories": [{"id": i, "name": name} for name, i in reversed(IDS.items())],
        "images": [{"id": n, "width": 200, "height": 100} for n, _ in enumerate(pictures, 1)],
        "annotations": [
            {
                "image_id": n,
                "category_id": IDS[name],
                "bbox": [20, 10, 100, 50],
                "iscrowd": int(n in crowd),
            }
            for n, names in enumerate(pictures, 1)
            for name in names
        ],
    }


def test_only_suitable_pictures():
    data = annotations(
        ["cat", "bicycle"], ["bicycle"], ["person"] * 10, ["person"] * 11, ["car"], [], crowd={5}
    )
    assert dataset.class_names(data) == NAMES
    assert [p.id for p in dataset.suitable(data)] == [1, 3]


def test_picture_without_our_classes():
    data = annotations(["cat", "bicycle"], ["bicycle"], [], ["person"], crowd={4})
    empty = [p.id for p in dataset.parse(data) if not dataset.has_ours(p, NAMES)]
    assert empty == [2, 3]  # a crowd of people is people too


def test_box_without_area_is_dropped():
    data = annotations(["cat"], ["cat"])
    data["annotations"][0]["bbox"] = [20, 10, 0, 50]
    assert [p.id for p in dataset.suitable(data)] == [2]


def test_pick_is_even_and_repeatable():
    data = annotations(*[["person", "dog"]] * 5, *[["person"]] * 20, *[["cat"]] * 5, *[["car"]] * 5)
    pictures = dataset.suitable(data)
    chosen = dataset.pick(pictures, NAMES, 3)
    assert len({p.id for p in chosen}) == len(chosen) == 12
    assert sum(p.boxes[0][0] == NAMES.index("cat") for p in chosen) == 3
    assert chosen == dataset.pick(pictures[::-1], NAMES, 3)


def test_download_writes_yolo_and_does_not_repeat(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(coco, "request", lambda url: calls.append(url) or b"jpeg")
    pictures = dataset.suitable(annotations(["car", "bicycle"]))
    assert dataset.download("train", pictures, tmp_path) == 1
    assert dataset.download("train", pictures, tmp_path) == 0
    assert calls == ["http://images.cocodataset.org/train2017/000000000001.jpg"]
    assert (tmp_path / "images/train/000000000001.jpg").read_bytes() == b"jpeg"
    # Class, center, width and height: a box of 20…120 out of 200 and 10…60 out of 100.
    assert (tmp_path / "labels/train/000000000001.txt").read_text() == (
        "2 0.350000 0.350000 0.500000 0.500000\n1 0.350000 0.350000 0.500000 0.500000\n"
    )
    assert not list(tmp_path.rglob("*.part"))
