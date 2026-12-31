"""The events on the site, from the run in ``results/events``."""

import re
import shutil

import pytest

from stand.common.netem import load_profiles
from stand.events import publish
from stand.events.publish import finding, last_run
from stand.video.run import CLEAN


def rows(page: str) -> dict[str, list[str]]:
    body = page.partition("<tbody>")[2].partition("</tbody>")[0]
    texts = [re.findall(r"<td>(.*?)</td>", row) for row in body.splitlines() if row]
    return {name: [re.sub(r"<.+?>", "", cell) for cell in cells] for name, *cells in texts}


def test_the_table_is_counted_from_the_visits():
    page = finding(last_run(), "https://example.org/events")
    table = rows(page)
    assert len(table) == len(load_profiles()) + 1
    assert table["clean"] == ["0 of 30", "0.76 (0.98)", "0 of 30", "0.01 (0.06)"]
    assert table["cut off for 5 s"] == ["0 of 30", "3.56 (5.53)", "19 of 30", "6.26 (7.65)"]
    assert table["2 % loss"][3] == "0.60 (1.21)"  # as in metrics.jsonl and in the README
    assert "showed 270 people" in page
    assert "the recording ended too early: 1." in page
    assert "a person is reported even if" in page
    assert page.count("https://example.org/events/2026-12-31T18-13-50Z_all_profiles") == 1


def test_a_lost_event_changes_the_title(tmp_path):
    folder = tmp_path / last_run().name
    shutil.copytree(last_run(), folder)
    path = folder / f"visits_{CLEAN.name}.csv"
    head, first, *rest = path.read_text(encoding="utf-8").splitlines()
    cells = dict(zip(head.split(","), first.split(","), strict=True))
    cells |= {"missed_by": "network", "delay_ms": "", "network_ms": ""}
    path.write_text("\n".join([head, ",".join(cells.values()), *rest]) + "\n", encoding="utf-8")
    page = finding(folder, "data")
    assert "the camera failed to report 1 of 270 people" in page
    assert rows(page)["clean"][0] == "1 of 30"


def test_a_new_profile_needs_a_name(monkeypatch):
    monkeypatch.setattr(publish, "NETWORKS", {CLEAN.name: "clean"})
    with pytest.raises(RuntimeError, match="no name for the site: busy_wifi"):
        finding(last_run(), "data")


def test_no_runs_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="no runs with the model on the computer"):
        last_run(tmp_path)
