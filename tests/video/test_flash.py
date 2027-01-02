"""``make hil`` puts the new firmware on the camera before the tests."""

import base64
import json
import subprocess
from pathlib import Path

import pytest
from fake_camera import PAGE_PASSWORD, PASSWORD, fake_camera, make_firmware

from stand.common import login
from stand.video import flash

OLD = "08.12.2026 06:00"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """The firmware project; ``done`` gets the commands instead of the computer."""
    (tmp_path / "main").mkdir()
    (tmp_path / "main" / "secrets.h").write_text(
        f'#define WEB_PASSWORD "{PAGE_PASSWORD}"\n#define OTA_PASSWORD "{PASSWORD}"\n'
    )
    (tmp_path / "CMakeLists.txt").touch()
    (tmp_path / "export.sh").touch()
    done = []

    def run(command, **_):
        done.append([str(part) for part in command])
        if command[0] == "bash":
            (tmp_path / "build").mkdir(exist_ok=True)
            (tmp_path / flash.FILE).write_bytes(make_firmware())
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(flash.subprocess, "run", run)
    monkeypatch.setattr(flash.pwd, "getpwnam", lambda _: None)
    return tmp_path, done


def start(camera, folder: Path) -> int:
    return flash.main(["--camera", camera.url, "--firmware", str(folder), "--idf", str(folder)])


def test_new_build_is_uploaded_and_confirmed(project, capsys):
    folder, done = project
    with fake_camera() as camera:
        camera.builds["ota_0"], camera.guards, camera.locked = OLD, True, True
        assert start(camera, folder) == 0
        assert (camera.slot, camera.trial, camera.guards) == ("ota_1", False, True)
    assert [command[0] for command in done] == ["bash", "sudo", "sudo"]
    assert done[1][-2:] == [str(folder / flash.FILE), str(flash.JENKINS / flash.FILE)]
    text = capsys.readouterr().out
    assert f"the camera runs 1.2.1 of {OLD}, uploading 1.2.1" in text
    assert PASSWORD not in text + json.dumps(done)
    assert PAGE_PASSWORD not in text + json.dumps(done)


def test_same_build_is_not_uploaded_again(project, capsys):
    folder, _ = project
    with fake_camera() as camera:
        assert start(camera, folder) == 0
        assert (camera.slot, camera.reset) == ("ota_0", "power_on")
    assert "already runs this build" in capsys.readouterr().out


def test_jenkins_has_no_source_and_keeps_the_firmware(project):
    folder, done = project
    (folder / "CMakeLists.txt").unlink()
    with fake_camera() as camera:
        camera.builds["ota_0"] = OLD
        assert start(camera, folder) == 0
        assert camera.reset == "power_on"
    assert done == []


@pytest.mark.parametrize(
    ("fault", "error"),
    [("crashes on trial", f"went back to 1.2.1 of {OLD}"), ("never confirms", "did not confirm")],
)
def test_firmware_that_does_not_work_stops_make(project, monkeypatch, capsys, fault, error):
    folder, done = project
    monkeypatch.setattr(flash, "CONFIRM_S", 2)
    with fake_camera(fault) as camera:
        camera.builds["ota_0"] = OLD
        assert start(camera, folder) == 1
    assert error in capsys.readouterr().err
    assert [command[0] for command in done] == ["bash"]  # Jenkins does not get it


def test_camera_with_another_password_keeps_the_firmware(project, capsys):
    folder, _ = project
    (folder / "main" / "secrets.h").write_text(
        f'#define WEB_PASSWORD "another"\n#define OTA_PASSWORD "{PASSWORD}"\n'
    )
    with fake_camera() as camera:
        camera.builds["ota_0"], camera.locked = OLD, True
        assert start(camera, folder) == 1
        assert camera.reset == "power_on"
    assert "did not accept the password of its page" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("page", "updates"),
    [("new-page", PASSWORD), (PAGE_PASSWORD, "new-updates"), ("new-page", "new-updates")],
)
def test_new_passwords_get_to_the_camera(project, monkeypatch, capsys, page, updates):
    """The camera lets in only with the old ones until it has the new firmware."""
    folder, done = project
    secrets = folder / "main" / "secrets.h"
    old, run = secrets.read_text(), flash.subprocess.run
    secrets.write_text(f'#define WEB_PASSWORD "{page}"\n#define OTA_PASSWORD "{updates}"\n')

    def run_with_copy(command, **options):
        result = run(command, **options)
        if "cat" in command:
            result.stdout = old
        return result

    monkeypatch.setattr(flash.subprocess, "run", run_with_copy)
    new = "Basic " + base64.b64encode(f"camera:{page}".encode()).decode()
    with fake_camera() as camera:
        camera.builds["ota_0"], camera.guards, camera.locked = OLD, False, True
        restart = camera.restart

        def restart_with_new_firmware(slot):
            monkeypatch.setattr("fake_camera.BASIC", new)
            restart(slot)

        monkeypatch.setattr(camera, "restart", restart_with_new_firmware)
        assert start(camera, folder) == 0
        assert (camera.slot, camera.trial, camera.guards) == ("ota_1", False, False)
        assert login.headers(camera.url) == {"Authorization": new}
    assert done[-1][-2:] == [str(secrets), str(flash.JENKINS / "main" / "secrets.h")]
    captured = capsys.readouterr()
    assert "the camera still has the old password" in captured.out
    for password in (page, updates, PAGE_PASSWORD, PASSWORD):
        assert password not in captured.out + captured.err + json.dumps(done)


def test_failed_build_is_not_uploaded(project, monkeypatch, capsys):
    folder, _ = project
    failed = subprocess.CompletedProcess([], 2)
    monkeypatch.setattr(flash.subprocess, "run", lambda *_, **__: failed)
    with fake_camera() as camera:
        camera.builds["ota_0"] = OLD
        assert start(camera, folder) == 1
        assert camera.reset == "power_on"
    assert "the firmware was not built" in capsys.readouterr().err


def test_make_hil_starts_with_it():
    makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.partition("\nhil: ")[2].partition("\n\n")[0]
    assert recipe.index("stand.video.flash --firmware $(FIRMWARE)") < recipe.index("$(HIL)")
