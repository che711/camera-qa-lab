"""The part of the site about the model, made of the runs that are kept in results/."""

import hashlib
import json
import re
import shutil

import pytest

from stand.detection import gate, hil, losses, model, page, publish
from stand.detection.gate import BLOCK, PASS

DATA = "https://github.com/x/tree/develop/results/detection"
CHECKS = {c.folder.name: c for c in publish.find_checks()}
SPOILED = "2026-12-30T14-20-12Z_camera_threshold_060"
GOOD = "2026-12-30T12-52-40Z_camera"
FOUR = publish.RESULTS / "2026-12-30T11-17-04Z_four_ways"


def files():
    return {p: hashlib.sha256(p.read_bytes()).digest() for p in publish.RESULTS.rglob("*.*")}


def test_no_copies_of_the_photos_in_git():
    """A ready report.html has them inside."""
    assert {p.suffix for p in publish.RESULTS.rglob("*") if p.is_file()} == {
        ".json",
        ".jsonl",
        ".txt",
    }


@pytest.mark.parametrize("name", CHECKS)
def test_saved_answers_give_the_saved_decision(name, tmp_path):
    folder = tmp_path / name
    shutil.copytree(CHECKS[name].folder, folder)
    folders = {role: folder / role for role in model.ROLES}
    hil.judge(hil.CAMERA, folders, gate.read(where=gate.CAMERA), folder)
    new, old = (
        json.loads((f / "decision.json").read_text()) for f in (folder, publish.RESULTS / name)
    )
    assert (new["decision"], new["models"]) == (old["decision"], old["models"])
    for now, then in zip(new["checks"], old["checks"], strict=True):
        # Another version of numpy may draw other pictures for the interval.
        near = {key: pytest.approx(then[key], abs=0.2) for key in ("low", "high")}
        assert now == then | near


def test_four_ways_and_what_is_said_about_them():
    html = publish.finding(FOUR, DATA)
    assert re.findall(r"<b>([\d.]+)&nbsp;%</b>", html) == ["61.5", "59.0", "54.0", "52.8"]
    assert "600 photos with\n1198 people and cars" in html
    assert '−7.5 <span class="range">(−9.4 to −5.8)</span>' in html
    # The words on the page are true only while the lens costs clearly more than the chip.
    runs = losses.load([f for f in publish.last_four().iterdir() if f.is_dir()], save=False)
    chip, lens = (losses.change(runs["A"], runs[x], gate.RECALL) for x in "BC")
    assert lens.high < chip.low < chip.high < 0


def test_every_check_is_in_the_table():
    html = publish.table(list(CHECKS.values()), DATA)
    assert CHECKS[SPOILED].decision["decision"] == BLOCK
    assert CHECKS[GOOD].decision["decision"] == PASS
    assert html.index(SPOILED) < html.index(GOOD)  # the newest first
    assert '<span class="badge failed">BLOCK</span>' in html
    assert '<span class="badge passed">PASS</span>' in html
    assert "2026-12-30 14:20" in html and "spoiled on purpose" in html
    assert "lose at most 5 points" in html
    for name in CHECKS:
        assert f'<a href="{name}/report.html">report</a>' in html
        assert f'<a href="{DATA}/{name}">raw data</a>' in html


def test_report_for_the_site(tmp_path, monkeypatch):
    """Without copies of the photos, and nothing in results/ is changed."""
    monkeypatch.delenv(page.PICTURES)
    before = files()
    path = publish.write_report(CHECKS[SPOILED], tmp_path)
    assert path == tmp_path / SPOILED / "report.html"
    html = path.read_text()
    assert html.count('<section class="picture">') == html.count("source on Flickr") == page.WORST
    assert not any(sign in html for sign in publish.FORBIDDEN)
    publish.finding(publish.last_four(), DATA)
    assert files() == before


@pytest.mark.parametrize("sign", ['href="data:image/jpeg;base64,', 'href="http://example.org'])
def test_forbidden_report_is_not_published(tmp_path, monkeypatch, sign):
    def bad(decision, folders, out, links):
        (out / "report.html").write_text(sign)
        return out / "report.html"

    monkeypatch.setattr(page, "write", bad)
    with pytest.raises(RuntimeError, match="is not published"):
        publish.write_report(CHECKS[GOOD], tmp_path)
    assert not list(tmp_path.rglob("*.html"))


def test_only_checks_through_the_lens(tmp_path):
    with pytest.raises(FileNotFoundError, match="no checks"):
        publish.find_checks(tmp_path)
    with pytest.raises(FileNotFoundError, match="four_ways"):
        publish.last_four(tmp_path)
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "decision.json").write_text('{"scenario": "file_chip"}')
    with pytest.raises(RuntimeError, match="only about checks through the lens"):
        publish.find_checks(tmp_path)
