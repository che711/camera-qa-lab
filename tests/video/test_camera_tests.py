"""The hardware tests of settings, restart and update, checked on a camera without hardware."""

import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest
from fake_camera import (
    BASIC,
    DEFAULTS,
    PAGE_PASSWORD,
    PASSWORD,
    WIFI,
    fake_camera,
    make_firmware,
    slot,
)

from stand.video.report import ROOT

FILES = (
    "test_settings.py",
    "test_restart.py",
    "test_ota.py",
    "test_model_slots.py",
    "test_detect.py",
    "test_search.py",
)


def hil(
    camera,
    out: Path,
    *options: str,
    firmware: bytes | None = None,
    page_password: str = PAGE_PASSWORD,
) -> tuple[dict, str]:
    """The answers of the hardware tests, ``{test: passed | failed | skipped | error}``."""
    (out / "build").mkdir()
    (out / "main").mkdir()
    (out / "build" / "p4-camera.bin").write_bytes(firmware or make_firmware())
    (out / "main" / "secrets.h").write_text(
        f'#define WEB_PASSWORD "{page_password}"\n'
        f'#define OTA_PASSWORD "{PASSWORD}" // for updates\n'
    )
    command = [sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider"]
    command += ["--camera", camera.url, "--testcard", camera.url, "--firmware", str(out)]
    command += ["--junitxml", str(out / "junit.xml"), *options]
    command += [f"stand/video/{name}" for name in FILES]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    kinds = {"failure": "failed", "error": "error", "skipped": "skipped"}
    answers = {
        case.get("name"): next((kinds[x.tag] for x in case if x.tag in kinds), "passed")
        for case in ElementTree.parse(out / "junit.xml").iter("testcase")
    }
    return answers, done.stdout + done.stderr


def test_good_camera_passes_and_is_left_as_it_was(tmp_path):
    with fake_camera() as camera:
        camera.settings["quality"] = 77
        camera.guards = True  # and again after every restart
        camera.locked = True
        answers, text = hil(camera, tmp_path)
        assert camera.settings == DEFAULTS | {"quality": 77}
        assert camera.guards
    assert set(answers.values()) == {"passed"}, text
    assert len(answers) == 59
    secrets = (PASSWORD, PAGE_PASSWORD, BASIC.removeprefix("Basic "))
    assert not [x for x in secrets if x in text]
    report = (tmp_path / "junit.xml").read_text(encoding="utf-8")
    logs = {
        case.get("name"): case.findtext("system-out", "")
        for case in ElementTree.fromstring(report).iter("testcase")
    }
    assert all("step: " in log for log in logs.values()), logs
    log = logs["test_wrong_values[quality 101]"]
    assert 'POST /api/settings {"quality": 101} → 400 {"error": "value out of range"}' in log
    # The report is committed to a public repository.
    assert not [x for x in (*secrets, WIFI, "192.168.1.50") if x in report]


@pytest.mark.parametrize(
    ("fault", "test"),
    [
        ("cuts numbers to a byte", "test_wrong_values[quality 296, in one byte it turns into 40]"),
        ("applies a refused request", "test_partly_wrong_request"),
        ("ignores vflip", "test_flips[vflip]"),
        ("forgets settings", "test_restart"),
        ("counts models wrong", "test_model_library"),
        ("takes a damaged file", "test_refuses[a damaged firmware-500]"),
        ("no rollback", "test_rollback"),
        ("keeps half of a model", "test_refuses_model[a damaged model-400]"),
        ("writes over the active model", "test_refuses_model[a write to the active slot-409]"),
        ("forgets the active model", "test_model_switch"),
        ("believes any model", "test_wrong_model_is_not_activated"),
        ("stays with the model that crashed it", "test_model_that_crashes"),
        ("another answer of the model", "test_active_model"),
        ("never answers twice alike", "test_finds_an_object"),
        ("rounds the certainty limit", "test_uncertain_object"),
        (
            "takes a tiny picture",
            "test_refuses_picture[a picture 16 pixels wide-/api/detect/image?w=16&h=240-11520]",
        ),
        ("gives another frame", "test_frame_of_the_model"),
        ("gives any frame", "test_last_frame"),
        (
            "takes a part that sticks out",
            "test_refuses_part[a part that sticks out to the right-x=501&y=0&w=300&h=300]",
        ),
        ("video stops for the model", "test_video_goes_on"),
        ("reports a person twice", "test_person_appears_and_goes"),
        ("keeps no journal", "test_person_appears_and_goes"),
        ("gives the model to all", "test_search_keeps_the_model"),
        ("stops the search with the mode", "test_search_after_mode_change"),
        ("keeps every listener", "test_newer_listener"),
        ("searches after a restart", "test_search_after_restart"),
        (
            "takes a number for true",
            "test_refuses_search[a number instead of true-/api/detect-body1]",
        ),
    ],
)
def test_bad_camera_is_caught(tmp_path, fault, test):
    name = test.partition("[")[0]
    with fake_camera(fault) as camera:
        answers, text = hil(camera, tmp_path, "-k", name)
    assert [name for name, answer in answers.items() if answer == "failed"] == [test], text
    assert PASSWORD not in text


def test_another_build_is_not_installed(tmp_path):
    with fake_camera() as camera:
        firmware = make_firmware(built=b"09:15:00")
        answers, text = hil(camera, tmp_path, "-k", "rollback or update", firmware=firmware)
        assert camera.slot == "ota_0"
    assert answers == {"test_rollback": "skipped", "test_update": "skipped"}, text


def test_does_not_erase_a_real_model(tmp_path):
    with fake_camera() as camera:
        camera.models[1] = slot("the next model", b"EDL2 it waits for its turn")
        before = list(camera.models)
        answers, text = hil(camera, tmp_path, "-k", "test_model_switch")
        assert camera.models == before
    assert answers == {"test_model_switch": "skipped"}, text


@pytest.mark.parametrize("given", ["another-password", ""])
def test_wrong_password_of_the_page(tmp_path, given):
    with fake_camera() as camera:
        camera.locked = True
        answers, text = hil(camera, tmp_path, "-k", "test_model_library", page_password=given)
    assert answers == {"test_model_library": "error"}, text
    assert f"WEB_PASSWORD in {tmp_path}/main/secrets.h must be the one" in text
    assert not given or given not in text


def test_guard_that_was_off_stays_off(tmp_path):
    with fake_camera() as camera:
        camera.guards = False
        answers, text = hil(camera, tmp_path, "-k", "test_search_after_restart")
        assert camera.session == 2  # it did restart, and that turned the guard on
        assert camera.guards is False
    assert answers == {"test_search_after_restart": "passed"}, text


def test_guard_that_does_not_turn_off(tmp_path):
    with fake_camera("stays on guard") as camera:
        camera.guards = True
        answers, text = hil(camera, tmp_path, "-k", "test_finds_an_object")
    assert answers == {"test_finds_an_object": "error"}, text
    assert "the guard did not turn off" in text


def test_does_not_break_a_recording(tmp_path):
    with fake_camera() as camera:
        camera.recording = True
        answers, text = hil(camera, tmp_path, "-k", "test_restart")
        assert camera.reset == "power_on"
    assert answers == {"test_restart": "error", "test_model_library": "error"}
    assert "the camera is recording to the card" in text
