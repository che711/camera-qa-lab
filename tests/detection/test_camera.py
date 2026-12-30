"""The run behind the lens, checked without a camera: a drawn stand, and what may go wrong on it."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import cv2
import numpy as np
import pytest
from test_chip import answer_of_the_camera
from test_detector import DOG, raw
from test_screen import behind, shot

from sim.testcard import VIEW_TOP, draw_corner_tags
from stand.detection import camera, chip, coco, detector, model, run, screen, sets
from stand.detection.detector import Detection

SIZE = (800, 800)
TAGS = np.dstack([np.rot90(draw_corner_tags(), -1)[VIEW_TOP:][: coco.VIEW[1]]] * 3)


def photograph(view, move=(0, 0)):
    """The visible part of the screen, RGB → the frame of the camera."""
    rows, columns = np.mgrid[0 : SIZE[1], 0 : SIZE[0]] + 0.5
    source = behind(np.stack([columns.ravel(), rows.ravel()], 1), move=move) - 0.5
    source = source.reshape(SIZE[1], SIZE[0], 2).astype(np.float32)
    return cv2.remap(view, source, None, cv2.INTER_LINEAR, borderValue=0)


def rgb565(frame):
    r, g, b = frame.astype(np.uint16).transpose(2, 0, 1)
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).astype("<u2").tobytes()


def photo(number, width=320, height=240):
    """Blurred colour spots: like a photo, there are no sharp details in it."""
    small = np.random.default_rng(number).integers(0, 256, (6, 8, 3), np.uint8)
    return cv2.resize(small, (width, height), interpolation=cv2.INTER_CUBIC)


@pytest.fixture(scope="module")
def place():
    return screen.find(shot())


def test_colours_of_a_frame():
    frame = np.array([[[255, 255, 255], [8, 4, 0]], [[0, 0, 0], [130, 131, 132]]], np.uint8)
    expected = [[[248, 252, 248], [8, 4, 0]], [[0, 0, 0], [128, 128, 128]]]
    assert camera.rgb(rgb565(frame), 2, 2).tolist() == expected
    with pytest.raises(RuntimeError, match="7 bytes instead of 2×2×2"):
        camera.rgb(bytes(7), 2, 2)


@pytest.mark.parametrize("size", [(320, 213), (276, 368), (320, 320)])
def test_model_gets_the_whole_picture_and_little_else(place, size):
    part = camera.part_of(place, *size)
    along = np.linspace(0, 1, 50)
    edge = [(x * size[0], y) for x in along for y in (0, size[1])]
    edge += [(x, y * size[1]) for y in along for x in (0, size[0])]
    points = place.picture(*size, edge).clip(0, SIZE)
    assert (points >= (part.x, part.y)).all()
    assert (points <= (part.x + part.w, part.y + part.h)).all()
    assert part.x + part.w <= SIZE[0]
    assert part.y + part.h <= SIZE[1]
    assert part.w * part.h < 1.05 * size[0] * size[1] * place.scale**2


def test_box_comes_back_to_its_place_in_the_picture(place):
    size, box = (320, 213), (250, 10, 310, 90)  # far from the middle: the lens moves it most
    part = camera.part_of(place, *size)
    left, top, right, bottom = box
    corners = place.picture(*size, [(left, 50), (280, top), (right, 50), (280, bottom)])
    seen = (corners[0, 0], corners[1, 1], corners[2, 0], corners[3, 1])
    found = part.inside(Detection("dog", 0.9, seen))
    back = camera.on_picture(place, part, size, found)
    assert back.box == pytest.approx(box, abs=0.7)
    assert (back.name, back.score) == ("dog", 0.9)
    whole = camera.on_picture(place, part, size, Detection("dog", 0.9, (0, 0, part.w, part.h)))
    assert whole.box == (0, 0, 320, 213)  # the part is a bit bigger than the picture


def test_right_and_wrong_picture(place):
    where = camera.places(place)
    new, old = camera.drawn(photo(1)), camera.drawn(photo(2))
    sent, before = camera.squares(new), camera.squares(old)

    def problem(view, before=before):
        return camera.wrong_picture(
            camera.squares(camera.seen(photograph(view), where)), sent, before
        )

    assert problem(new) is None
    assert problem(new, before=None) is None
    assert "differs from the picture" in problem(old)
    assert "differs from the picture" in problem(TAGS)
    assert "differs from the picture" in problem(np.zeros_like(new))
    torn = np.concatenate([new[:200], old[200:]])  # the lower part is not drawn yet
    assert problem(torn)
    # Two alike pictures: the difference is small, but the frame is still nearer to the old one.
    alike = new.copy()
    alike[100:200, 50:150] = 255 - alike[100:200, 50:150]
    assert "still has the picture before" in problem(alike, before=camera.squares(alike))


class Stand:
    """Both boards. The faults are changed by the tests."""

    def __init__(self):
        self.view, self.old = TAGS, TAGS
        self.frames, self.shown, self.lookups = {}, [], 0
        self.late = set()  # numbers of the shows after which the old picture is still there
        self.moves = [(0, 0), (0, 0)]  # where the screen is when the tags are looked for
        self.brightness = [100, 100]
        self.breaks = 0

    def request(self, url, method="GET", body=None):
        address, query = urlsplit(url), dict(parse_qsl(urlsplit(url).query))
        path = address.hostname + address.path
        if path == "testcard/api/screen":
            self.view = TAGS
            return json.dumps({"picture": query["name"]}).encode()
        if path == "testcard/api/show":
            self.shown.append(query["name"])
            new = camera.drawn(run.decoded(body))
            self.view = self.view if len(self.shown) in self.late else new
            return json.dumps({"sent": True, "picture": query["name"]}).encode()
        if path == "testcard/api/status":
            state = {"firmware": "1.13.0", "brightness": self.brightness.pop(0), "ip": "10.0.0.7"}
            return json.dumps(state).encode()
        if path == "camera/api/settings":
            mode = {"width": SIZE[0], "height": SIZE[1], "fps": 50}
            flips = {"vflip": True, "hmirror": True, "quality": 90}
            return json.dumps({"mode": mode, "fixed_color": True, "controls": {}} | flips).encode()
        if path == "camera/api/status":
            return json.dumps({"fw": {"version": "1.6.0", "built": "today", "slot": "a"}}).encode()
        if path == "camera/capture":
            frame = photograph(self.view, self.moves.pop(0))
            return cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()
        if path == "camera/api/detect/capture":
            if self.breaks:
                self.breaks -= 1
                raise TimeoutError("timed out")
            return self.capture({k: int(v) for k, v in query.items()})
        assert path == "camera/api/detect/frame"
        return self.frames.pop(int(query["id"]))

    def capture(self, q):
        number = len(self.shown)
        self.frames = {number: rgb565(photograph(self.view))}
        frame = camera.rgb(self.frames[number], *SIZE)
        part = frame[q["y"] :][: q["h"], q["x"] :][:, : q["w"]]
        outputs = raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))
        body = answer_of_the_camera(part, outputs)
        [dog] = chip.boxes_of_numbers(chip.parse(body), q["w"], q["h"])
        left, top, right, bottom = dog.box
        box = (left + q["x"], top + q["y"], right + q["x"], bottom + q["y"])
        head, _, numbers = answer_of_the_camera(
            part, outputs, [Detection("dog", dog.score, box)]
        ).partition(b"\n")
        facts = {"frame_id": number, "width": SIZE[0], "height": SIZE[1]}
        return json.dumps(json.loads(head) | facts).encode() + b"\n" + numbers


@pytest.fixture
def stand(tmp_path, monkeypatch):
    stand, files = Stand(), {}
    for number in (5, 6, 7):
        files[number] = tmp_path / f"{number}.png"
        cv2.imwrite(str(files[number]), photo(number, 640, 480 + 20 * number))

    class Computer:
        def __init__(self, path):
            pass

        def raw(self, square):
            return raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))

        def __call__(self, image):
            height, width = image.shape[:2]
            limits = [detector.raw_limit(0.25)] * 3
            return detector.boxes(self.raw(None), limits, width, height, detector.Settings())

    path = tmp_path / "yolo.onnx"
    path.write_bytes(b"a model")
    slot = {"name": "yolo_int8", "sha256": "1" * 64}
    monkeypatch.setattr(coco, "request", stand.request)
    monkeypatch.setattr(sets, "fetch", lambda name: files)
    monkeypatch.setattr(model, "fetch", lambda: path)
    monkeypatch.setattr(chip, "running", lambda url: slot)
    monkeypatch.setattr(camera, "Detector", Computer)
    monkeypatch.setattr(screen, "SETTLE_S", 0)
    monkeypatch.setattr(chip, "PAUSE_S", 0)
    out = tmp_path / "out"

    def go(**options):
        return camera.run_camera("http://camera", "http://testcard", sets.HIL, out=out, **options)

    return SimpleNamespace(boards=stand, run=go, out=out)


def saved(folder):
    lines = (folder / run.PREDICTIONS_FILE).read_text(encoding="utf-8").splitlines()
    conditions = json.loads((folder / run.RUN_FILE).read_text(encoding="utf-8"))
    return [json.loads(line) for line in lines], conditions


def test_one_run_gives_two_measurements(stand, capsys):
    on_chip, on_pc = stand.run(keep_frames=True)
    (lines, facts), (other_lines, other_facts) = saved(on_chip), saved(on_pc)
    assert (facts["scenario"], other_facts["scenario"]) == ("camera_chip", "camera_pc")
    assert facts["model"]["file"] == "yolo_int8.espdl"
    assert other_facts["model"]["file"] == "yolo.onnx"
    assert [line["id"] for line in lines] == [line["id"] for line in other_lines] == [5, 6, 7]
    for line, other in zip(lines, other_lines, strict=True):
        [dog], [same] = line["detections"], other["detections"]
        assert dog["class"] == same["class"] == "dog"
        assert dog["box"] == pytest.approx(same["box"], abs=0.5)
        # In the input of the model the box is 56…136 by 104…152. The picture takes the whole width.
        up = (320 - line["height"]) / 2
        assert dog["box"] == pytest.approx([56, 104 - up, 136, 152 - up], abs=3)
    result = json.loads((on_chip / chip.CHIP_FILE).read_text())
    assert result["pictures_with_other_input"] == result["pictures_with_other_boxes"] == []
    [frames] = stand.out.glob("*_frames")
    assert cv2.imread(str(frames / "000000000006.png")).shape == (800, 800, 3)
    kept, expected = screen.saved(frames), screen.find(photograph(TAGS))
    assert np.allclose(kept.picture(320, 213), expected.picture(320, 213), atol=0.1)
    assert "the screen moved by 0.0" in capsys.readouterr().out


def test_conditions_are_written_down(stand):
    facts = saved(stand.run()[0])[1]
    assert facts["testcard"] == {"firmware": "1.13.0", "brightness": 100}
    assert facts["camera"]["mode"] == {"width": 800, "height": 800, "fps": 50}
    assert facts["camera"]["fixed_color"] is True
    assert facts["screen"]["frame_px_in_screen_px"] == pytest.approx(400 / 183.6, rel=0.01)
    assert facts["screen"]["moved_px"] < 0.1
    assert facts["right_picture"]["shown_again"] == []
    assert facts["firmware"] == {"version": "1.6.0", "built": "today"}
    assert not list(stand.out.glob("*_frames"))


def test_old_picture_is_shot_again(stand, capsys):
    stand.boards.late = {2}
    lines, facts = saved(stand.run()[0])
    assert stand.boards.shown == ["hil-5", "hil-6", "hil-6", "hil-7"]
    assert facts["right_picture"]["shown_again"] == [6]
    assert [line["id"] for line in lines] == [5, 6, 7]
    assert "picture 6, attempt 1 of 3" in capsys.readouterr().out


def test_picture_that_never_comes_stops_the_run(stand):
    stand.boards.late = set(range(2, 100))
    with pytest.raises(RuntimeError, match="picture 6: the frame differs"):
        stand.run()
    assert not list(stand.out.glob("*/run.json"))


def test_lost_connection_is_not_the_end(stand):
    stand.boards.breaks = 2
    lines, facts = saved(stand.run()[0])
    assert len(lines) == 3
    assert facts["right_picture"]["shown_again"] == [5]


def test_run_on_a_moving_screen_does_not_count(stand):
    stand.boards.moves[1] = (0, 2.6)
    with pytest.raises(RuntimeError, match=r"moved by 2\.\d px .* does not count"):
        stand.run()
    assert not list(stand.out.glob("*/run.json"))


def test_changed_settings_spoil_the_run(stand):
    stand.boards.brightness[1] = 40
    with pytest.raises(RuntimeError, match="settings of the boards"):
        stand.run()
    assert not list(stand.out.glob("*/run.json"))
