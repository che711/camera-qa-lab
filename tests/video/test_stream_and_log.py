import io
import itertools

import pytest

from stand.video.analyze.check import check_against_log
from stand.video.analyze.tags import TAG_COUNT, TagReading
from stand.video.pattern import testcard
from stand.video.pattern.testcard import ShownFrame, read_log
from stand.video.viewer.mjpeg import parse_mjpeg


def part(seq: int, jpeg: bytes) -> bytes:
    head = f"\r\n--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n"
    return (head + f"X-Seq: {seq}\r\nX-Timestamp-Us: {seq * 1000}\r\n\r\n").encode() + jpeg


def test_parses_stream_and_drops_unfinished_frame():
    # A JPEG may contain both line breaks and the boundary itself.
    first = b"\xff\xd8\r\n--frame\r\n\r\n\xff\xd9"
    data = part(7, first) + part(9, b"second") + part(10, b"cut off")[:-3]
    clock = itertools.count(500)
    frames = list(parse_mjpeg(io.BytesIO(data), now_us=lambda: next(clock)))
    assert [(f.seq, f.camera_us, f.arrived_us, f.jpeg) for f in frames] == [
        (7, 7000, 500, first),
        (9, 9000, 501, b"second"),
    ]


def fake_testcard(monkeypatch, total: int, page: int, running: bool = True) -> None:
    def get(url: str, start: int, limit: int) -> dict:
        rows = [[n, n % TAG_COUNT, n * 50_000, 12_000, 1] for n in range(start, total)]
        return {
            "session": "abc",
            "running": running,
            "next": total,
            "period_ms": 50,
            "frames": rows[: min(limit, page)],
        }

    monkeypatch.setattr(testcard, "_get", get)


def test_reads_log_page_by_page(monkeypatch):
    fake_testcard(monkeypatch, total=250, page=100)
    log = read_log("http://tcard", start=20)
    assert [f.frame for f in log.frames] == list(range(20, 250))
    assert len(read_log("http://tcard", limit=1).frames) == 1


def test_log_needs_measure_screen(monkeypatch):
    fake_testcard(monkeypatch, total=10, page=100, running=False)
    with pytest.raises(RuntimeError, match="Measure"):
        read_log("http://tcard")


CLOCK_SHIFT_US = -1_798_000_000_000_000  # the camera counts from power-on, the TestCard is Unix


def shown(count: int) -> list[ShownFrame]:
    start = 1_798_000_100_000_000
    return [ShownFrame(n, n % TAG_COUNT, start + n * 50_000, True) for n in range(count)]


def seen_by_camera(log: list[ShownFrame], first: int, last: int) -> list[tuple[int, TagReading]]:
    """A 30 fps camera: sees the tag that was on the screen 20 ms ago."""
    readings = []
    at = log[first].shown_us + 20_000
    while at < log[last].shown_us + 20_000:
        n = (at - 20_000 - log[0].shown_us) // 50_000
        readings.append((at + CLOCK_SHIFT_US, TagReading(n % TAG_COUNT, 0.0, 0.0)))
        at += 33_333
    return readings


def test_all_readings_match_log_even_when_tags_repeat():
    log = shown(1500)  # the tag numbers have time to repeat twice
    readings = seen_by_camera(log, 400, 1400)
    check = check_against_log(readings, log, first=395, period_ms=50)
    assert (check.matched, check.wrong) == (len(readings), 0)
    assert (check.shown, check.seen) == (1000, 1000)
    low, high = check.spread_ms
    assert high - low <= 50  # a tag stays on the screen for one period


def test_wrong_readings_are_counted():
    log = shown(300)
    readings = seen_by_camera(log, 100, 200)
    for i, error in ((10, 2), (20, -40), (30, 450)):  # 450: there is no such tag in the log
        at, reading = readings[i]
        readings[i] = (at, TagReading((reading.first + error) % TAG_COUNT, 0.0, 0.0))
    check = check_against_log(readings, log, first=100, period_ms=50)
    assert check.wrong == 3
    assert check.matched == len(readings) - 3


def test_nothing_to_compare():
    assert check_against_log([], shown(10), first=0, period_ms=50).matched == 0
