"""Тест прошивки на железе: сколько стоит картинка, когда сеть теряет 2 % пакетов.

Запуск — ``make hil``. Нужны камера, TestCard и закрытая страница камеры. Настройки камеры и экран
Measure тест ставит сам, настройки потом возвращает.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from stand.common.netem import load_profiles
from stand.video.analyze.limits import (
    MAX_PAUSE_MS,
    PAUSE_RUNS,
    longest_pause_ms,
    pauses_ok,
    typical_pause_ms,
)
from stand.video.boards import prepared
from stand.video.conftest import RUN_DIR
from stand.video.run import CLEAN, CLEAN_AFTER, make_parser, resolve, run_all

PROFILE = "loss_only"
# Предел выбран по прогонам с кадром такого размера. При качестве 90 кадр в четыре раза больше, и
# паузы длиннее у любой прошивки.
SETTINGS = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 40}
# Своё имя у каждого повтора: иначе в metrics.jsonl и frames_*.csv их не различить.
REPEATS = [f"{PROFILE}_run{i}" for i in range(1, PAUSE_RUNS + 1)]


@pytest.fixture
def run_dir(request: pytest.FixtureRequest) -> Path:
    """Прогон на камере. Не удался — это ошибка теста (error), а не провал прошивки (failed)."""
    profile = load_profiles()[PROFILE]
    repeats = [replace(profile, name=name) for name in REPEATS]
    args = make_parser().parse_args(["--name", f"{PROFILE}_test"])
    with prepared(resolve(args.camera)[1], resolve(args.testcard)[1], SETTINGS):
        path, wrong = run_all(args, [CLEAN, *repeats, CLEAN_AFTER])
    request.config.stash[RUN_DIR] = path
    if wrong:
        raise RuntimeError(f"меток не сошлось с логом TestCard: {wrong}, числам верить нельзя")
    return path


def test_longest_pause_with_packet_loss(run_dir: Path) -> None:
    def seconds(scenarios: list[str]) -> str:
        return ", ".join(f"{longest_pause_ms(run_dir, name) / 1000:.2f}" for name in scenarios)

    pauses = [longest_pause_ms(run_dir, name) for name in REPEATS]
    summary = (
        f"самая долгая пауза, с: {seconds(REPEATS)}; "
        f"средняя по величине {typical_pause_ms(pauses) / 1000:.2f}, "
        f"допустимо {MAX_PAUSE_MS / 1000:.2f}; "
        f"без искажений: {seconds([CLEAN.name, CLEAN_AFTER.name])}"
    )
    print(f"\n{summary}")
    assert pauses_ok(pauses), summary
