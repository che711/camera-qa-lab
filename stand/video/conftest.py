"""Camera tests on hardware: ``make hil``. ``make test`` and CI do not go here (``testpaths``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

RUN_DIR = pytest.StashKey[Path]()  # the test puts the folder of its run here


def pytest_unconfigure(config: pytest.Config) -> None:
    """Copies the report next to ``metrics.jsonl``.

    pytest cannot write there directly: it needs the path at the start, the folder appears later.
    """
    run_dir = config.stash.get(RUN_DIR, None)
    report = config.getoption("--junitxml")
    if run_dir and report:
        shutil.copyfile(report, run_dir / "junit.xml")
