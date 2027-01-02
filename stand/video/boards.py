"""Takes the camera for one run, prepares the boards and puts the camera settings back."""

from __future__ import annotations

import errno
import json
import logging
import socket
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.client import HTTPException
from typing import Any
from urllib.parse import urlsplit

from stand.common import login
from stand.video.camera import Camera
from stand.video.pattern.testcard import open_measure

log = logging.getLogger(__name__)

TIMEOUT_S = 10
ATTEMPTS = 3
# For the commands that the user runs: the password itself must not get into the logs and reports.
ASKS = "curl asks for WEB_PASSWORD"


@contextmanager
def only_run(camera: str) -> Iterator[None]:
    """Inside ``with`` no other run on this computer can take the same camera.

    Two runs at once spoil each other: one restarts the camera while the other measures the video.
    If the program dies, the system itself releases the camera.
    """
    # The name of a socket, not a file: Jenkins runs as another user and could not open our file.
    # The zero byte at the start means that nothing appears on the disk (Linux only).
    with socket.socket(socket.AF_UNIX) as lock:
        try:
            lock.bind(f"\0camera-qa-lab {urlsplit(camera).netloc}")
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            raise RuntimeError("the camera is busy with another run: wait until it ends") from e
        yield


def _settings(camera: str, change: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The camera settings; with ``change``, changes them first."""
    body = None if change is None else json.dumps(change).encode()
    with login.urlopen(f"{camera}/api/settings", body, TIMEOUT_S) as response:
        return json.load(response)


def _restore(camera: str, before: Mapping[str, Any]) -> bool:
    for attempt in range(ATTEMPTS):
        try:
            _settings(camera, before)
        except (OSError, HTTPException):
            time.sleep(attempt + 1)
        else:
            return True
    # Not an error: the test already has its answer, and it must not be lost.
    command = f"curl -u camera -d '{json.dumps(before)}' {camera}/api/settings"
    text = f"the camera settings were not restored, do it yourself, {ASKS}: {command}"
    print(f"WARNING: {text}")
    log.warning(text)
    return False


@contextmanager
def settings_kept(camera: Camera) -> Iterator[None]:
    """Inside ``with`` the camera settings may be changed, afterwards they are as before."""
    before = camera.settings()
    try:
        yield
    finally:
        if _restore(camera.url, before):
            log.info("camera settings restored")


@contextmanager
def guard_off(camera: Camera) -> Iterator[None]:
    """Inside ``with`` the camera is not on guard, afterwards the guard is as before.

    A restart turns the guard on: after it, call ``camera.guard(False)`` again.
    """
    before = camera.on_guard()
    try:
        camera.guard(False)
        yield
    finally:
        if before is not None:
            _restore_guard(camera, before)


def _restore_guard(camera: Camera, on: bool) -> None:
    for attempt in range(ATTEMPTS):
        try:
            camera.guard(on)
        except (OSError, HTTPException, ValueError, RuntimeError):
            time.sleep(attempt + 1)
        else:
            log.info("the guard is %s, as before", "on" if on else "off")
            return
    # Not an error, as with the settings.
    command = f"curl -u camera -d '{json.dumps({'on': on})}' {camera.url}/api/guard"
    text = f"the guard was not put back, do it yourself, {ASKS}: {command}"
    print(f"WARNING: {text}")
    log.warning(text)


@contextmanager
def prepared(camera: str, testcard: str, wanted: Mapping[str, Any]) -> Iterator[None]:
    """Inside ``with`` the camera has the ``wanted`` settings and the TestCard shows Measure."""
    now = _settings(camera)
    before = {name: now[name] for name, value in wanted.items() if now[name] != value}
    try:
        if before:
            change = {name: wanted[name] for name in before}
            text = f"camera for the time of the test: {json.dumps(before)} → {json.dumps(change)}"
            print(f"\n{text}")
            log.info(text)
            applied = _settings(camera, change)
            if any(applied[name] != value for name, value in change.items()):
                raise RuntimeError(f"the camera did not accept the settings {json.dumps(change)}")
        open_measure(testcard)
        log.info("the TestCard shows the Measure screen")
        yield
    finally:
        if before and _restore(camera, before):
            text = f"camera settings restored: {json.dumps(before)}"
            print(text)
            log.info(text)
