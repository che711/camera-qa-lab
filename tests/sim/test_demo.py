import cv2
import pytest

from sim import demo
from sim.demo import find_problems
from sim.testcard import draw
from stand.video.analyze.order import check_order
from stand.video.analyze.tags import TagReading
from stand.video.viewer.webrtc import BrowserFrame, Recording


def judge(tags: list[int | None], seconds: float = 1) -> list[str]:
    readings = [None if tag is None else TagReading(tag, 0.0, 0.0) for tag in tags]
    order = check_order([tag for tag in tags if tag is not None])
    return find_problems(readings, order, seconds)


GOOD = [tag for tag in range(20) for _ in range(2)]  # 1 с: 20 номеров, каждый в двух кадрах


def test_accepts_good_recording():
    assert judge(GOOD) == []


def test_accepts_up_to_five_percent_unread():
    assert judge([None if i in (1, 21) else tag for i, tag in enumerate(GOOD)]) == []
    assert judge([None if i in (1, 21, 31) else tag for i, tag in enumerate(GOOD)]) != []


def test_rejects_wrong_order():
    assert judge([*GOOD[:10], 3, *GOOD[10:]]) == ["номера идут не по порядку"]


@pytest.mark.parametrize("tags", [GOOD[:20], [7] * 40, [None] * 40, []])
def test_rejects_when_video_stops_or_never_starts(tags):
    # Половина записи, застывший кадр, ни одной метки, ни одного кадра.
    assert judge(tags) != []


@pytest.fixture
def run_demo(tmp_path, monkeypatch):
    """``make demo`` без видео: вместо показа — ``show``. Возвращает код и папку с логами."""
    monkeypatch.setattr(demo, "SAVE_DIR", tmp_path / "demo")
    monkeypatch.setattr(demo, "STOP_SIGNALS", ())  # Ctrl+C остаётся у pytest

    def run(show):
        monkeypatch.setattr(demo, "_show", show)
        return demo.main(["--mediamtx", "no/such/file", "--seconds", "1"]), demo.SAVE_DIR

    return run


def recorded(tags: list[int]) -> Recording:
    frames = [
        BrowserFrame(i, cv2.imencode(".jpg", draw(t))[1].tobytes()) for i, t in enumerate(tags)
    ]
    names = ("framesDecoded", "framesDropped", "packetsLost", "freezeCount")
    return Recording(frames, [{"codec": "video/H264", **dict.fromkeys(names, 0)}], "1.0")


def test_failure_leaves_logs_and_frames_until_next_run(run_demo):
    code, saved = run_demo(lambda *_: recorded([7] * 40))  # картинка замерла
    assert code == 1
    assert len(list((saved / "frames").glob("*.jpg"))) == 40
    assert (saved / "frames.csv").read_text().splitlines()[:2] == ["frame,arrived_us,tag", "0,0,7"]
    assert (saved / "mediamtx.log").exists() and (saved / "ffmpeg.log").exists()

    code, saved = run_demo(lambda *_: recorded(GOOD))
    assert code == 0
    assert not saved.exists()


@pytest.mark.parametrize(
    ("error", "code"), [(RuntimeError("нет видео"), 1), (KeyboardInterrupt, 130)]
)
def test_failure_without_recording_leaves_logs(run_demo, error, code):
    def show(*_):
        raise error

    got, saved = run_demo(show)
    assert got == code
    assert (saved / "source.csv").exists()
    assert ("нет видео" in (saved / "error.log").read_text(encoding="utf-8")) == (code == 1)
