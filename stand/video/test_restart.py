"""Restart of the camera on hardware: it comes back by itself, with the same settings and video."""

from __future__ import annotations

import allure

from stand.video.camera import NOT_DEFAULT, Camera
from stand.video.report import step


@allure.feature("Camera restart")
@allure.title("After a restart the settings and the video are the same")
def test_restart(camera: Camera) -> None:
    camera.change(NOT_DEFAULT)
    firmware = camera.status()["fw"]
    status, seconds = camera.wait_boot(camera.restart())
    print(f"\nthe camera came back {seconds:.0f} s after the restart")
    with step(f"came back after {seconds:.0f} s"):
        assert status["reset"] == "restart"
        assert status["fw"] == firmware
    with step("the settings are the same"):
        assert camera.settings() == NOT_DEFAULT
    with step("the camera gives a picture"):
        mode = NOT_DEFAULT["mode"]
        assert camera.picture_size() == (mode["width"], mode["height"])
