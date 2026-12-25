"""Тесты камеры на железе: ``make hil``. ``make test`` и CI сюда не заходят (``testpaths``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

RUN_DIR = pytest.StashKey[Path]()  # тест кладёт сюда папку своего прогона


def pytest_unconfigure(config: pytest.Config) -> None:
    """Копирует отчёт к ``metrics.jsonl``.

    Сразу туда pytest писать не может: путь он узнаёт на старте, а папка появляется в ходе теста.
    """
    run_dir = config.stash.get(RUN_DIR, None)
    report = config.getoption("--junitxml")
    if run_dir and report:
        shutil.copyfile(report, run_dir / "junit.xml")
