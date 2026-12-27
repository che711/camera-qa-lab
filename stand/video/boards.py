"""Prepares the boards for a hardware test and puts the camera settings back as they were."""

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
    """The camera settings; with ``change``, changes them first."""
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
            print(f"camera settings restored: {json.dumps(before)}")
            return
    # Not an error: the test already has its answer, and it must not be lost.
    command = f"curl -X POST -d '{json.dumps(before)}' {camera}/api/settings"
    print(f"WARNING: the camera settings were not restored, do it yourself: {command}")


@contextmanager
def prepared(camera: str, testcard: str, wanted: Mapping[str, Any]) -> Iterator[None]:
    """Inside ``with`` the camera has the ``wanted`` settings and the TestCard shows Measure."""
    now = _settings(camera)
    before = {name: now[name] for name, value in wanted.items() if now[name] != value}
    try:
        if before:
            change = {name: wanted[name] for name in before}
            print(f"\ncamera for the time of the test: {json.dumps(before)} → {json.dumps(change)}")
            applied = _settings(camera, change)
            if any(applied[name] != value for name, value in change.items()):
                raise RuntimeError(f"the camera did not accept the settings {json.dumps(change)}")
        open_measure(testcard)
        yield
    finally:
        if before:
            _restore(camera, before)
