"""The model check in GitHub Actions: nothing is forgotten there."""

from pathlib import Path

import pytest
import yaml

from stand.detection import page, spoil

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def jobs(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]


def commands(job):
    return [step["run"].strip() for step in job["steps"] if "run" in step]


def test_every_spoiled_model_is_checked():
    job = jobs("spoiled.yml")["spoiled"]
    assert job["strategy"]["matrix"]["case"] == [*spoil.CASES, spoil.SAME]
    assert any("--only ${{ matrix.case }}" in command for command in commands(job))


def test_release_decision_is_made_in_ci():
    assert "make model-pc" in commands(jobs("ci.yml")["model"])


def test_report_from_ci_has_no_copies_of_the_photos():
    """The folder with it is uploaded, and the photos belong to their authors."""
    [step] = [s for s in jobs("ci.yml")["model"]["steps"] if s.get("run") == "make model-pc"]
    assert step["env"] == {page.PICTURES: page.LINKS}


def test_site_is_made_anew_after_a_new_check():
    """Everything that the part of the site about the model is made of."""
    text = yaml.safe_load((WORKFLOWS / "pages.yml").read_text(encoding="utf-8"))
    paths = text[True]["push"]["paths"]  # PyYAML reads the word "on" as true
    assert {"results/detection/**", "scenarios/detection/**", "stand/**"} <= set(paths)


@pytest.mark.parametrize("command", ["run: make model-pc", "stand.detection.spoil"])
def test_failure_is_not_hidden(command):
    """The exit code is the decision: nothing after the command may replace it."""
    lines = [
        line
        for path in WORKFLOWS.glob("*.yml")
        for line in path.read_text(encoding="utf-8").splitlines()
        if command in line and not line.strip().startswith("#")
    ]
    assert lines
    assert not any(sign in line for line in lines for sign in ("||", "|", ";", "&&"))
    assert "continue-on-error" not in "".join(p.read_text() for p in WORKFLOWS.glob("*.yml"))


def test_spoiled_models_are_checked_before_and_after_the_merge():
    text = yaml.safe_load((WORKFLOWS / "spoiled.yml").read_text(encoding="utf-8"))
    starts = text[True]  # PyYAML reads the word "on" as true
    assert starts["push"]["paths"] == starts["pull_request"]["paths"]
    assert "stand/detection/**" in starts["push"]["paths"]


def test_both_workflows_use_one_cache():
    steps = [
        step["with"]
        for job in (jobs("ci.yml")["model"], *jobs("spoiled.yml").values())
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/cache")
    ]
    assert len(steps) == 3
    assert steps[0] == steps[1] == steps[2]
