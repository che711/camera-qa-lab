"""Two slots for ML models in the flash of the camera, on hardware.

The active model must survive everything: a refused file, a broken upload, a restart, a switch to
another model and back, a model that crashes the chip. The tests write only to the other slot, a
tiny model from the firmware project. If that slot holds a real model, they are skipped and do not
erase it.
"""

from __future__ import annotations

import hashlib
import struct
import time
from collections.abc import Iterator
from contextlib import suppress
from http.client import HTTPException

import allure
import pytest

from stand.video.camera import Camera, model_path
from stand.video.report import ROOT, step

pytestmark = allure.feature("ML model")

NAME = "selftest"
FILE = ROOT / "firmware" / "p4-camera" / "main" / "models" / "selftest.espdl"
BROKEN_S = 60  # the camera waits for a lost network for up to 30 s


@pytest.fixture(scope="module")
def model() -> bytes:
    return FILE.read_bytes()


@pytest.fixture
@allure.title("The slot that is not active may be overwritten")
def spare(camera: Camera) -> Iterator[int]:
    now = camera.models()
    if now["active"] is None:
        pytest.skip("the camera has no active model: upload one first, see README.md")
    slot = 1 - now["active"]
    kept = now["slots"][slot]
    if kept and kept["name"] != NAME:
        pytest.skip(f"slot {slot} holds the model {kept['name']}, the test would erase it")
    yield slot
    if camera.models()["active"] != now["active"]:
        camera.activate(now["active"])


def wrong_answer(model: bytes) -> bytes:
    """Other weights in the tiny model, while the right answer inside the file is the same."""
    return model[:4000] + bytes(b ^ 0x55 for b in model[4000:4100]) + model[4100:]


def crashing(model: bytes) -> bytes:
    """The checksum of the file is right, but the first link inside it leads out of the memory."""
    return model[:16] + struct.pack("<I", 0x3FFFFFF0) + model[20:]


def assert_active_untouched(camera: Camera, before: dict, uptime_s: int) -> dict:
    with step("the active model is the same, the camera did not restart"):
        after, active = camera.models(), before["active"]
        assert after["active"] == active
        assert after["slots"][active] == before["slots"][active]
        assert bool(after["running"]) == bool(before["running"])
        assert camera.status()["uptime_s"] >= uptime_s, "the camera restarted"
    return after


@allure.title("Refuses {what}")
@pytest.mark.parametrize(
    ("what", "code"),
    [
        ("a wrong password", 403),
        ("a file that is not a model", 400),
        ("a damaged model", 400),
        ("a slot that does not exist", 400),
        ("a write to the active slot", 409),
    ],
)
def test_refuses_model(
    camera: Camera, spare: int, model: bytes, password: str, what: str, code: int
) -> None:
    before, uptime_s = camera.models(), camera.status()["uptime_s"]
    path, sent = model_path(spare, NAME, model), model
    if what == "a wrong password":
        password += "x"
    elif what == "a file that is not a model":
        sent = bytes(len(model))
        path = model_path(spare, NAME, sent)
    elif what == "a damaged model":
        sent = model[:-1] + bytes([model[-1] ^ 0xFF])
    elif what == "a slot that does not exist":
        path = model_path(2, NAME, model)
    else:
        path = model_path(1 - spare, NAME, model)
    got, answer = camera.upload_model(path, sent, password)
    with step(f"answer: {got}, {answer}"):
        assert got == code
    after = assert_active_untouched(camera, before, uptime_s)
    if what == "a damaged model":
        with step("there is no half of a model in the slot, and it cannot become active"):
            assert after["slots"][spare] is None
            assert camera.activate(spare)[0] == 409


@allure.title("A broken upload of a model leaves the slot empty, and the next one is possible")
def test_broken_model_upload(camera: Camera, spare: int, model: bytes, password: str) -> None:
    before, uptime_s = camera.models(), camera.status()["uptime_s"]
    path = model_path(spare, NAME, model)
    camera.break_upload(model, password, len(model) - 100, path)
    deadline = time.monotonic() + BROKEN_S
    # 409: the camera has not noticed the break yet. 400: it looks at the file of zeros.
    while (code := camera.upload_model(path, bytes(len(model)), password)[0]) == 409:
        assert time.monotonic() < deadline, "the camera still waits for the broken upload"
        time.sleep(1)
    assert code == 400
    assert assert_active_untouched(camera, before, uptime_s)["slots"][spare] is None
    code, answer = camera.upload_model(path, model, password)
    with step(f"the next upload: {code}"):
        assert code == 200
        assert answer["slots"][spare]["ok"]


@allure.title("A switch to another model survives a restart, and the way back works")
def test_model_switch(camera: Camera, spare: int, model: bytes, password: str) -> None:
    before = camera.models()
    code, answer = camera.upload_model(model_path(spare, NAME, model), model, password)
    assert code == 200, f"the camera refused a good model: {code}, {answer}"
    with step("the upload alone does not switch the model"):
        assert answer["active"] == before["active"]
    assert camera.activate(spare)[0] == 200
    camera.wait_boot(camera.restart())
    after = camera.models()
    with step("after the restart the new model is active, both files are whole"):
        assert after["active"] == spare
        assert after["slots"][spare] == {
            "name": NAME,
            "bytes": len(model),
            "sha256": hashlib.sha256(model).hexdigest(),
            "answer": None,
            "ok": True,
            "crashed": False,
        }
        assert after["slots"][1 - spare] == before["slots"][1 - spare]
    code, answer = camera.activate(1 - spare)
    with step("back to the previous model"):
        assert code == 200
        assert answer["active"] == before["active"]


@allure.title("A model that gives a wrong answer does not become active")
def test_wrong_model_is_not_activated(
    camera: Camera, spare: int, model: bytes, password: str
) -> None:
    before, uptime_s = camera.models(), camera.status()["uptime_s"]
    wrong = wrong_answer(model)
    assert camera.upload_model(model_path(spare, NAME, wrong), wrong, password)[0] == 200
    code, answer = camera.activate(spare)
    with step(f"answer: {code}, {answer}"):
        assert code == 409
        assert "wrong answer" in answer["error"]
    assert_active_untouched(camera, before, uptime_s)
    camera.upload_model(model_path(spare, NAME, model), model, password)


@allure.title("After a model that crashes the chip the camera comes back with the previous one")
def test_model_that_crashes(camera: Camera, spare: int, model: bytes, password: str) -> None:
    before, crash = camera.models(), crashing(model)
    assert camera.upload_model(model_path(spare, NAME, crash), crash, password)[0] == 200
    since = time.monotonic()
    with suppress(OSError, HTTPException, ValueError):  # there is nobody to answer
        code, answer = camera.activate(spare)
        pytest.fail(f"the camera answered instead of crashing: {code}, {answer}")
    status, _ = camera.wait_boot(since)
    after = camera.models()
    with step("one restart, the previous model is active and runs"):
        assert status["reset"] in ("crash", "watchdog", "restart")
        assert after["active"] == before["active"]
        assert after["running"], after["problem"]
    with step("the camera remembers which model it was"):
        assert after["slots"][spare]["crashed"] is True
    code, answer = camera.upload_model(model_path(spare, NAME, model), model, password)
    with step("the slot takes the next model"):
        assert code == 200
        assert answer["slots"][spare]["crashed"] is False
