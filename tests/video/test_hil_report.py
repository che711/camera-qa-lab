"""The Allure report of ``make hil``, made from recorded runs: no camera is needed."""

import csv
import json
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest

from stand.video.clip import CLIP_FILE
from stand.video.report import ROOT, copy_allure, pauses_svg
from stand.video.run import RESULTS

EVENTS = RESULTS.parent / "events" / "2026-12-31T18-13-50Z_all_profiles"
PASSED = RESULTS / "2026-12-27T15-18-38Z_loss_only_test"
FAILED = RESULTS / "2026-12-27T15-05-32Z_loss_only_test"  # recorded at JPEG quality 90


def hil_report(recorded: Path, out: Path, test: str = "test_loss_only.py") -> tuple[dict, str]:
    """The result of the hardware test as it gets into the run folder, and its chart."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    command += ["--recorded", str(recorded), "--alluredir", str(out / "raw")]
    command += [f"stand/video/{test}"]
    subprocess.run(command, cwd=ROOT, capture_output=True, timeout=60)
    copy_allure(out / "raw", out / "allure")
    [result] = (out / "allure").glob("*-result.json")
    [chart] = (out / "allure").glob("*-attachment.svg")
    return json.loads(result.read_text(encoding="utf-8")), chart.read_text(encoding="utf-8")


def test_shows_pauses_next_to_the_limit(tmp_path):
    result, chart = hil_report(PASSED, tmp_path)
    assert result["status"] == "passed"
    assert "p4-camera-1.1.1" in result["description"]
    assert [step["name"] for step in result["steps"]] == [
        "before, no loss: 0.55 s",
        "repeat 1, 2 % loss: 0.87 s",
        "repeat 2, 2 % loss: 0.68 s",
        "repeat 3, 2 % loss, middle: 0.69 s",
        "after, no loss: 0.33 s",
        "the middle one of 3: 0.69 s, limit 1.50 s",
    ]
    assert "limit 1.50" in chart
    assert "The clip" not in result["description"]  # this run has none


def test_bad_firmware_fails_and_nothing_private_is_left(tmp_path):
    result, _ = hil_report(FAILED, tmp_path)
    assert result["status"] == "failed"
    assert result["steps"][2]["name"] == "repeat 2, 2 % loss: 1.92 s, over the limit"
    assert "the middle one 1.54, allowed 1.50" in result["statusDetails"]["message"]
    [log] = [a["source"] for a in result["attachments"] if a["name"] == "log"]
    text = (tmp_path / "allure" / log).read_text(encoding="utf-8")
    assert "failed: the middle one of 3: 1.54 s, limit 1.50 s" in text
    assert not {"host", "thread"} & {label["name"] for label in result["labels"]}
    raw, copied = (
        "".join(path.read_text(encoding="utf-8") for path in (tmp_path / name).iterdir())
        for name in ("raw", "allure")
    )
    assert str(ROOT) in raw and socket.gethostname() in raw  # there was something to remove
    assert str(ROOT) not in copied and str(Path.home()) not in copied


def test_clip_of_the_run_is_in_the_report(tmp_path):
    run = tmp_path / PASSED.name
    shutil.copytree(PASSED, run)
    (run / CLIP_FILE).write_bytes(b"video")
    result, _ = hil_report(run, tmp_path)
    [clip] = [a for a in result["attachments"] if a["type"] == "video/mp4"]
    assert (tmp_path / "allure" / clip["source"]).read_bytes() == b"video"
    assert "The clip shows the longest pause" in result["description"]


def test_addresses_are_removed(tmp_path):
    (tmp_path / "raw").mkdir()
    text = json.dumps({"message": "http://192.168.1.50:80 does not answer, p4-camera-1.2.1"})
    (tmp_path / "raw" / "x-container.json").write_text(text, encoding="utf-8")
    (tmp_path / "raw" / "x-attachment.txt").write_text(f"GET {ROOT}/a → 10.0.0.7", encoding="utf-8")
    copy_allure(tmp_path / "raw", tmp_path / "allure")
    copied = (tmp_path / "allure" / "x-container.json").read_text(encoding="utf-8")
    assert "http://<address>:80 does not answer, p4-camera-1.2.1" in copied
    log = (tmp_path / "allure" / "x-attachment.txt").read_text(encoding="utf-8")
    assert log == "GET a → <address>"


@pytest.mark.parametrize("longest", [0, 700, 1500, 5900, 45000])
def test_chart_fits_any_pause(longest):
    svg = pauses_svg([("before & after", 0), ("repeat 1", longest)], 1500)
    ElementTree.fromstring(svg)
    width = float(re.search(r'width="(\d+)"', svg)[1])
    assert all(float(x) < width for x in re.findall(r' x="([\d.]+)"', svg))


def events_with(tmp_path: Path, line: int, **cells: str) -> Path:
    """The recorded run of events with another visit in the tunnel, lines count from 1."""
    run = tmp_path / "changed"
    shutil.copytree(EVENTS, run)
    path = run / "visits_tunnel.csv"
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rows[line - 1] |= cells
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.DictWriter(f, rows[0])
        out.writeheader()
        out.writerows(rows)
    return run


def test_events_that_got_through_an_outage(tmp_path):
    result, chart = hil_report(EVENTS, tmp_path, "test_events_network.py")
    assert result["status"] == "passed"
    clean, tunnel, last = result["steps"]
    assert (clean["name"], tunnel["name"]) == ("clean: 30 people", "tunnel: 30 people")
    assert tunnel["steps"][0]["name"] == (
        "1. a person for 10 s: the event came after 5.20 s, 2.96 s after the network was back"
    )
    assert last["name"] == (
        "events that arrived: 60 of 60; after an outage they came in 3.47 s at most, allowed 5 s"
    )
    assert "limit 5.00" in chart and "from the return of the network" in chart


@pytest.mark.parametrize(
    ("cells", "why"),
    [
        ({"missed_by": "network", "network_ms": ""}, "the event did not arrive"),
        ({"missed_by": "model", "event": "", "camera_ms": "", "network_ms": ""}, "did not see"),
        ({"network_ms": "9000"}, "the event came only 7.37 s after the network was back"),
    ],
)
def test_a_lost_or_late_event_fails(tmp_path, cells, why):
    run = events_with(tmp_path, 1, **cells)
    result, _ = hil_report(run, tmp_path, "test_events_network.py")
    assert result["status"] == "failed"
    lines = result["statusDetails"]["message"].splitlines()
    assert any("tunnel, person 1: " in line and why in line for line in lines), lines
