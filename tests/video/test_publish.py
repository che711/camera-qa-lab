"""The site with the ``make hil`` runs. The Allure program is not needed here."""

import json
import re
import shutil
from datetime import UTC, datetime, timedelta

import pytest

from stand.detection import publish as model
from stand.video import publish
from stand.video.publish import (
    NOTE_FILE,
    find_runs,
    index_html,
    main,
    read_changes,
    read_run,
    read_series,
    write_report,
)
from stand.video.run import RESULTS

PASSED = "2026-12-27T15-18-38Z_loss_only_test"
FAILED = "2026-12-27T15-05-32Z_loss_only_test"


def page_of(runs, changes=None):
    old, new = (read_series(RESULTS, f"loss_only_{name}") for name in ("old", "new"))
    changes = read_changes() if changes is None else changes
    return index_html(runs, old, new, changes, "<p>events</p>", "<p>finding</p>", "<p>checks</p>")


def test_every_recorded_run_is_on_the_page():
    runs = find_runs(RESULTS)
    folders = {path.name for path in RESULTS.glob("*_loss_only_test")}
    assert {run.folder.name for run in runs} == folders
    assert [run.started for run in runs] == sorted((run.started for run in runs), reverse=True)
    page = page_of(runs)
    assert all(f'href="{name}.html">Allure report</a>' in page for name in folders)
    assert all(f'/results/video/{name}">raw data</a>' in page for name in folders)


def test_verdict_and_note():
    bad, good = read_run(RESULTS / FAILED), read_run(RESULTS / PASSED)
    assert (bad.verdict, good.verdict) == ("failed", "passed")
    assert "JPEG quality 90" in bad.note and not good.note
    page = page_of([good, bad])
    assert "0.87, 0.68, <b>0.69</b>" in page
    assert "JPEG quality 90" in page


def test_error_is_not_a_failure_of_the_firmware(tmp_path):
    folder = tmp_path / PASSED
    shutil.copytree(RESULTS / PASSED, folder)
    junit = folder / "junit.xml"
    junit.write_text(junit.read_text("utf-8").replace('errors="0"', 'errors="1"'), "utf-8")
    (folder / NOTE_FILE).write_text("<b>note</b>\n", encoding="utf-8")
    run = read_run(folder)
    assert run.verdict == "error"
    assert "&lt;b&gt;note" in page_of([run])


def test_finding_is_counted_from_the_recorded_runs():
    page = page_of(find_runs(RESULTS))
    assert "<td>before</td><td><b>3.3 s</b> on average</td><td>1.7 to 5.9 s</td><td>8</td>" in page
    assert "<td>after</td><td><b>1.0 s</b> on average</td><td>0.8 to 1.3 s</td><td>6</td>" in page
    assert "separate runs of 2026-12-25," in page
    assert page.count("limit of the test below is 1.5 s") == page.count("1.5 s.") == 1


def test_no_series_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="loss_only_old"):
        read_series(tmp_path, "loss_only_old")


def test_version_and_its_change_are_written_once():
    runs = find_runs(RESULTS)
    page = page_of(runs, {"1.1.1": "fixed <colors>"})
    versions = re.findall(r'scope="rowgroup"><b>(.+?)</b>(.*?)</th>', page)
    assert len(versions) == len({run.version for run in runs})
    # A version with no line in the file is on the page too, just without the text.
    assert dict(versions) == dict.fromkeys(dict(versions), "") | {"1.1.1": ": fixed &lt;colors&gt;"}


def test_changes_are_one_line_each():
    for version, change in read_changes().items():
        assert isinstance(version, str) and change and "\n" not in change


def test_page_loads_nothing_from_other_sites(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "write_report", lambda run, allure, out: None)
    assert main(["--allure", "allure", "--out", str(tmp_path)]) == 0
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'src="(.+?)"', page) == ["camera_lab_inside.png"]
    assert (tmp_path / "camera_lab_inside.png").stat().st_size > 0
    assert not re.search(r"<script|<link|<iframe|@import|url\(", page)
    assert "http://" not in page
    # The model is there too, and its reports are where the page looks for them.
    reports = re.findall(r'href="([^"]+)">report</a>', page)
    assert len(reports) == len(model.find_checks())
    assert all((tmp_path / report).is_file() for report in reports)
    assert page.index("four ways") < page.index("Firmware tests") < page.index("Model checks")
    assert page.index("a slow timer") < page.index("Events: a person") < page.index("four ways")


@pytest.mark.parametrize("analytics", [False, True])
def test_report_with_analytics_is_not_published(tmp_path, analytics):
    # The program instead of Allure: allure generate --single-file -o <folder> --name <name> <data>
    # The page is the name of the report and the data of the test.
    allure = tmp_path / "allure"
    page = "googletagmanager" if analytics else "report"
    allure.write_text(
        f'#!/bin/sh\nmkdir -p "$4"\necho {page} "$6" > "$4/index.html"\n'
        'cat "$7"/*-result.json >> "$4/index.html"\n'
    )
    allure.chmod(0o755)
    run = read_run(RESULTS / PASSED)
    if analytics:
        with pytest.raises(RuntimeError, match="Analytics"):
            write_report(run, allure, tmp_path)
        assert not (tmp_path / run.page).exists()
    else:
        write_report(run, allure, tmp_path)
        text = (tmp_path / run.page).read_text(encoding="utf-8")
        name, _, data = text.partition("\n")
        assert name == "report p4-camera-1.1.1"
        started = datetime.fromtimestamp(json.loads(data)["start"] / 1000, UTC)
        assert abs(started - datetime(2026, 12, 27, 15, 18, 38, tzinfo=UTC)) < timedelta(minutes=1)


def test_no_runs_is_an_error(tmp_path):
    with pytest.raises(SystemExit):
        main(["--allure", "allure", "--results", str(tmp_path), "--out", str(tmp_path / "site")])
