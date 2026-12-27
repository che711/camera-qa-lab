"""Готовит платы к тесту на железе и возвращает настройки камеры, какими они были."""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.client import HTTPException
from typing import Any

from stand.video.pattern.testcard import open_measure

TIMEOUT_S = 10
ATTEMPTS = 3


def _settings(camera: str, change: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Настройки камеры; с ``change`` — сначала меняет их."""
    body = None if change is None else json.dumps(change).encode()
    with urllib.request.urlopen(f"{camera}/api/settings", body, timeout=TIMEOUT_S) as response:
        return json.load(response)


def _restore(camera: str, before: Mapping[str, Any]) -> None:
    for attempt in range(ATTEMPTS):
        try:
            _settings(camera, before)
        except (OSError, HTTPException):
            time.sleep(attempt + 1)
        else:
            print(f"настройки камеры возвращены: {json.dumps(before)}")
            return
    # Не ошибка: ответ теста уже есть, терять его нельзя.
    command = f"curl -X POST -d '{json.dumps(before)}' {camera}/api/settings"
    print(f"ВНИМАНИЕ: настройки камеры не вернулись, сделайте это сами: {command}")


@contextmanager
def prepared(camera: str, testcard: str, wanted: Mapping[str, Any]) -> Iterator[None]:
    """Внутри ``with`` у камеры настройки ``wanted``, а на TestCard открыт экран Measure."""
    now = _settings(camera)
    before = {name: now[name] for name, value in wanted.items() if now[name] != value}
    try:
        if before:
            change = {name: wanted[name] for name in before}
            print(f"\nкамера на время теста: {json.dumps(before)} → {json.dumps(change)}")
            applied = _settings(camera, change)
            if any(applied[name] != value for name, value in change.items()):
                raise RuntimeError(f"камера не приняла настройки {json.dumps(change)}")
        open_measure(testcard)
        yield
    finally:
        if before:
            _restore(camera, before)
