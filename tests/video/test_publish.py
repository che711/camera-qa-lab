"""The site with the ``make hil`` runs. The Allure program is not needed here."""

import json
import shutil
from datetime import UTC, datetime, timedelta

import pytest

from stand.video.publish import NOTE_FILE, find_runs, index_html, main, read_run, write_report
from stand.video.run import RESULTS

PASSED = "2026-12-27T15-18-38Z_loss_only_test"
FAILED = "2026-12-27T15-05-32Z_loss_only_test"


def test_every_recorded_run_is_on_the_page():
    runs = find_runs(RESULTS)
    folders = {path.name for path in RESULTS.glob("*_loss_only_test")}
    assert {run.folder.name for run in runs} == folders
    assert [run.started for run in runs] == sorted((run.started for run in runs), reverse=True)
    page = index_html(runs)
    assert all(f'href="{name}.html">Allure report</a>' in page for name in folders)
    assert all(f'/results/video/{name}">raw data</a>' in page for name in folders)


def test_verdict_and_note():
    bad, good = read_run(RESULTS / FAILED), read_run(RESULTS / PASSED)
    assert (bad.verdict, good.verdict) == ("failed", "passed")
    assert "JPEG quality 90" in bad.note and not good.note
    page = index_html([good, bad])
    assert "0.87, 0.68, 0.69" in page and "<b>0.69</b>" in page
    assert "JPEG quality 90" in page


def test_error_is_not_a_failure_of_the_firmware(tmp_path):
    folder = tmp_path / PASSED
    shutil.copytree(RESULTS / PASSED, folder)
    junit = folder / "junit.xml"
    junit.write_text(junit.read_text("utf-8").replace('errors="0"', 'errors="1"'), "utf-8")
    (folder / NOTE_FILE).write_text("<b>note</b>\n", encoding="utf-8")
    run = read_run(folder)
    assert run.verdict == "error"
    assert "&lt;b&gt;note" in index_html([run])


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
