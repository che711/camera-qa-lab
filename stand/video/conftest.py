"""Camera tests on hardware: ``make hil``. ``make test`` and CI do not go here (``testpaths``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from stand.video.report import ALLURE_DIR, copy_allure

RUN_DIR = pytest.StashKey[Path]()  # the test puts the folder of its run here


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--recorded",
        type=Path,
        metavar="DIR",
        help="take the numbers from this run folder instead of running the camera",
    )


def pytest_unconfigure(config: pytest.Config) -> None:
    """Copies the reports next to ``metrics.jsonl``.

    pytest cannot write there directly: it needs the path at the start, the folder appears later.
    """
    run_dir = config.stash.get(RUN_DIR, None)
    if not run_dir:
        return
    if report := config.getoption("--junitxml"):
        shutil.copyfile(report, run_dir / "junit.xml")
    if allure := config.getoption("--alluredir"):
        copy_allure(Path(allure), run_dir / ALLURE_DIR)
