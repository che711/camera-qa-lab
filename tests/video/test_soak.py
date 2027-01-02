"""The hour run: restarts, Wi-Fi drops and memory from the answers of the camera, the decision."""

import json
from contextlib import nullcontext

import pytest

from stand.video import soak
from stand.video.analyze.metrics import ViewedFrame


def answers(count=360, leak=0, restart_at=None, **fields):
    """An hour of answers. ``leak``: how many bytes go away with every answer."""
    rows = []
    for n in range(count):
        since = n if restart_at is None or n < restart_at else n - restart_at
        rows.append(
            {
                "time": 1000.0 + n * soak.POLL_S,
                "uptime_s": 500 * (since == n) + since * soak.POLL_S,
                "reset": "power_on" if since == n else "panic",
                "wifi_drops": 0,
                "internal_free": 300_000 - leak * since,
                **fields,
            }
        )
    return rows


def test_quiet_hour():
    rows = answers()
    assert soak.restarts(rows) == []
    assert soak.drops(rows) == 0
    assert soak.per_hour(rows, "internal_free") == pytest.approx(0, abs=1)


def test_leak_is_seen():
    assert soak.per_hour(answers(leak=100), "internal_free") == pytest.approx(-36_000, rel=0.01)


def test_warm_up_is_not_a_leak():
    rows = answers()
    for row in rows[: soak.WARM_UP_S // soak.POLL_S]:
        row["internal_free"] += 50_000
    assert soak.per_hour(rows, "internal_free") == pytest.approx(0, abs=1)


def test_leak_after_a_restart():
    """The memory freed by the restart must not hide the leak."""
    rows = answers(leak=100, restart_at=60)
    assert [r["reset"] for r in soak.restarts(rows)] == ["panic"]
    assert soak.per_hour(rows, "internal_free") == pytest.approx(-36_000, rel=0.01)


def test_too_little_for_a_trend():
    enough = (soak.WARM_UP_S + soak.MIN_TREND_S) // soak.POLL_S + 1
    assert soak.per_hour(answers(count=enough), "internal_free") is not None
    assert soak.per_hour(answers(count=enough - 1), "internal_free") is None
    assert soak.per_hour(answers(restart_at=180), "internal_free") is None


def test_wifi_drops():
    rows = answers(wifi_drops=2)  # these two were before the run
    for row in rows[100:]:
        row["wifi_drops"] = 3
    assert soak.drops(rows) == 1


def test_wifi_drops_after_a_restart():
    rows = answers(restart_at=100, wifi_drops=4)
    for row in rows[100:]:
        row["wifi_drops"] = 1
    assert soak.drops(rows) == 1


def test_longest_gap():
    frames = [ViewedFrame(0, moment, None) for moment in (100_000, 200_000, 900_000)]
    assert soak.longest_gap_ms(frames, 0, 1_000_000) == 700
    assert soak.longest_gap_ms(frames, 0, 5_000_000) == 4100
    assert soak.longest_gap_ms([], 0, 1_000_000) == 1000


def test_nothing_private_is_kept():
    status = {
        "hostname": "p4cam",
        "uptime_s": 1,
        "reset": "power_on",
        "chip_temp_c": 40,
        "stream": dict.fromkeys(("capture_fps", "encode_ms", "errors", "dropped", "clients"), 0),
        "net": {"wifi": {"ssid": "home-wifi", "ip": "192.168.1.5", "rssi": -30, "drops": 0}},
        "mem": dict.fromkeys(
            ("internal_free", "internal_min_free", "psram_free", "psram_min_free"), 1
        ),
    }
    kept = str(soak.picked(status))
    assert "home-wifi" not in kept and "192.168" not in kept


GOOD = {
    "stream_breaks": 0,
    "restarts": [],
    "internal_free_bytes_per_hour": -1147,  # the run of 2026-12-29
    "psram_free_bytes_per_hour": 0,
}


def test_good_run():
    assert soak.failures(GOOD) == []
    assert soak.failures(GOOD | {"internal_free_bytes_per_hour": -20 * 1024}) == []
    assert soak.failures(GOOD | {"internal_free_bytes_per_hour": 90_000}) == []  # it was freed


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ({"restarts": [{"time": 1, "reset": "panic"}]}, "restarted, times: 1 (panic)"),
        ({"stream_breaks": 2}, "broke off, times: 2"),
        ({"internal_free_bytes_per_hour": -25 * 1024}, "internal memory is running out: 25 KB"),
        ({"psram_free_bytes_per_hour": -300 * 1024}, "PSRAM is running out: 300 KB"),
    ],
)
def test_every_fault_is_found(fault, reason):
    (found,) = soak.failures(GOOD | fault)
    assert reason in found


def test_silent_camera_is_not_a_good_one():
    assert soak.failures({"stream_breaks": 0}) != []


@pytest.mark.parametrize(
    ("fault", "code", "last"),
    [
        ({}, 0, "PASS"),
        ({"stream_breaks": 1}, 1, "FAIL: the video broke off, times: 1"),
        ({"internal_free_bytes_per_hour": None}, 0, "PASS"),
    ],
)
def test_decision_is_printed_and_saved(fault, code, last, monkeypatch, tmp_path, capsys):
    status = {"record": {"recording": False}, "fw": {"version": "1.2.3"}}
    monkeypatch.setattr(soak.signal, "signal", lambda *_: None)
    monkeypatch.setattr(soak, "resolve", lambda url: ("", url))
    monkeypatch.setattr(soak, "find_camera", lambda url: url)
    monkeypatch.setattr(soak, "only_run", lambda camera: nullcontext())
    monkeypatch.setattr(soak, "wait_no_viewers", lambda camera: status)
    monkeypatch.setattr(soak, "prepared", lambda *_: nullcontext())
    monkeypatch.setattr(soak, "record", lambda *_: GOOD | fault)
    assert soak.main(["--out", str(tmp_path)]) == code
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == last
    assert ("memory was not checked" in out) == (None in fault.values())
    (saved,) = tmp_path.glob("*/summary.json")
    assert len(json.loads(saved.read_text())["failures"]) == code
