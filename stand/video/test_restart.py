"""Start of the camera on hardware.

After a restart it comes back by itself, with the same settings and video. At every start it runs
a tiny ML model whose right answer is known: if it counts wrong, no other model can be trusted.
"""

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


@allure.feature("ML model")
@allure.title("The camera counted the test model right at the start")
def test_model_library(camera: Camera) -> None:
    with step("the answer is the same as the one inside the model"):
        assert camera.status()["model"]["self_test"]
