"""Update of the camera over the network, on hardware.

The firmware on the camera stays the same: the test uploads the file that the camera was flashed
with, ``firmware/p4-camera/build/p4-camera.bin``. If the file is from another build, the tests that
install it are skipped.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import allure
import pytest

from stand.video.camera import NOT_DEFAULT, Camera
from stand.video.report import step

pytestmark = allure.feature("Camera update over the network")

# Places in the file: the description of the app is right after two headers, 24 and 8 bytes.
VERSION = slice(48, 80)
PROJECT = slice(80, 112)
PART = 64 * 1024
CONFIRM_S = 60  # usually 10 s after the camera has come back


@dataclass(frozen=True)
class Build:
    firmware: bytes = field(repr=False)
    password: str = field(repr=False)  # must not get into the terminal and the report

    @property
    def version(self) -> str:
        return self.firmware[VERSION].split(b"\0")[0].decode()

    def is_on(self, fw: dict[str, Any]) -> bool:
        """The camera reports the build time to the minute, the file holds the same text."""
        built = datetime.strptime(fw["built"], "%d.%m.%Y %H:%M")
        texts = f"{built:%b} {built.day:2} {built.year}", f"{built:%H:%M}:"
        return self.version == fw["version"] and all(t.encode() in self.firmware for t in texts)


@pytest.fixture(scope="module")
def build(request: pytest.FixtureRequest) -> Build:
    project: Path = request.config.getoption("--firmware")
    file, secrets = project / "build" / "p4-camera.bin", project / "main" / "secrets.h"
    if not file.exists() or not secrets.exists():
        pytest.skip(f"needs {file} and {secrets}")
    password = re.search(r'^#define OTA_PASSWORD\s+"(.+?)"', secrets.read_text("utf-8"), re.M)
    if not password:
        pytest.skip(f"no OTA_PASSWORD in {secrets}: the update over the network is off")
    return Build(file.read_bytes(), password[1])


@pytest.fixture
def same_build(camera: Camera, build: Build) -> Build:
    fw = camera.status()["fw"]
    if not build.is_on(fw):
        pytest.skip(
            f"the camera runs {fw['version']} built {fw['built']}, the build folder has another "
            f"build, {build.version}: flash the camera with it first"
        )
    return build


def install(camera: Camera, build: Build) -> dict[str, Any]:
    """Uploads the firmware and waits until the camera starts from the other slot."""
    old = camera.status()["fw"]["slot"]
    started = time.monotonic()
    code, answer = camera.upload(build.firmware, build.password)
    since = time.monotonic()
    assert code == 200, f"the camera refused its own firmware: {code}, {answer}"
    status, seconds = camera.wait_boot(since)
    text = f"uploaded in {since - started:.0f} s, came back after {seconds:.0f} s"
    print(f"\n{text}")
    with step(text):
        assert status["fw"]["slot"] != old, "the camera started the old firmware"
        assert status["fw"]["version"] == build.version
    return status


def assert_untouched(camera: Camera, before: dict[str, Any]) -> None:
    with step("the firmware is the same, the camera did not restart"):
        after = camera.status()
        assert after["fw"] == before["fw"]
        assert after["uptime_s"] >= before["uptime_s"], "the camera restarted"


@allure.title("Refuses {what}")
@pytest.mark.parametrize(
    ("what", "code"),
    [
        ("a wrong password", 403),
        ("a file that is not a firmware", 400),
        ("firmware of another project", 400),
        ("a damaged firmware", 500),
    ],
)
def test_refuses(camera: Camera, build: Build, what: str, code: int) -> None:
    part = bytearray(build.firmware[:PART])
    password = build.password
    if what == "a wrong password":
        password += "x"
    elif what == "a file that is not a firmware":
        part = bytearray(PART)
    elif what == "firmware of another project":
        part[PROJECT] = b"testcard".ljust(32, b"\0")
    else:
        part[-1] ^= 0xFF
    before = camera.status()
    got, answer = camera.upload(bytes(part), password)
    with step(f"answer: {got}, {answer}"):
        assert got == code
    assert_untouched(camera, before)


@allure.title("A broken upload changes nothing, and the next one is possible")
def test_broken_upload(camera: Camera, build: Build) -> None:
    before = camera.status()
    camera.break_upload(build.firmware, build.password, PART)
    deadline = time.monotonic() + CONFIRM_S
    # 409: the camera has not noticed the break yet. 400: it looks at the file of zeros again.
    while (code := camera.upload(bytes(PART), build.password)[0]) == 409:
        assert time.monotonic() < deadline, "the camera still waits for the broken upload"
        time.sleep(1)
    assert code == 400
    assert_untouched(camera, before)


@allure.title("A new firmware that restarts before it is confirmed is rolled back")
def test_rollback(camera: Camera, same_build: Build) -> None:
    # The camera confirms the firmware by itself. If it did so in the half a second between the
    # answer and the restart, there is nothing to roll back, and the slot stays new: try again.
    for _ in range(2):
        old = camera.status()["fw"]["slot"]
        status = install(camera, same_build)
        assert status["fw"]["trial"], "the new firmware is not on trial"
        status, _ = camera.wait_boot(camera.restart())
        if status["fw"]["slot"] == old:
            break
    with step(f"after the restart: {status['fw']['slot']}, before the update: {old}"):
        assert status["fw"]["slot"] == old
        assert not status["fw"]["trial"]


@allure.title("The update is installed and confirmed, the settings are kept")
def test_update(camera: Camera, same_build: Build) -> None:
    camera.change(NOT_DEFAULT)
    slot = install(camera, same_build)["fw"]["slot"]
    deadline = time.monotonic() + CONFIRM_S
    while (fw := camera.status()["fw"])["trial"]:
        assert time.monotonic() < deadline, "the camera did not confirm the new firmware"
        time.sleep(0.5)
    assert fw["slot"] == slot
    with step("the settings are the same"):
        assert camera.settings() == NOT_DEFAULT
    with step("the camera gives a picture"):
        mode = NOT_DEFAULT["mode"]
        assert camera.picture_size() == (mode["width"], mode["height"])
