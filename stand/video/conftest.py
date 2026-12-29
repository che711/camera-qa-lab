"""Camera tests on hardware: ``make hil``. ``make test`` and CI do not go here (``testpaths``)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import allure
import pytest

from stand.video.boards import only_run, settings_kept
from stand.video.camera import Camera
from stand.video.pattern.testcard import open_measure
from stand.video.report import ALLURE_DIR, ROOT, copy_allure, without_private
from stand.video.run import resolve, wait_no_viewers

RUN_DIR = pytest.StashKey[Path]()  # the test puts the folder of its run here


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--recorded",
        type=Path,
        metavar="DIR",
        help="take the numbers from this run folder instead of running the camera",
    )
    parser.addoption("--camera", default="http://p4cam.local", help="camera address")
    parser.addoption("--testcard", default="http://tcard.local", help="TestCard address")
    parser.addoption(
        "--firmware",
        type=Path,
        default=ROOT / "firmware" / "p4-camera",
        metavar="DIR",
        help="firmware project: the update tests take build/p4-camera.bin and the password from it",
    )


@pytest.fixture(scope="session")
@allure.title("No other run uses the camera")
def camera_url(request: pytest.FixtureRequest) -> Iterator[str]:
    url = resolve(request.config.getoption("--camera"))[1]
    with only_run(url):
        yield url


@pytest.fixture(scope="session")
@allure.title("The camera answers and is free")
def free_camera(camera_url: str) -> Camera:
    camera = Camera(camera_url)
    if wait_no_viewers(camera.url)["record"]["recording"]:
        raise RuntimeError("the camera is recording to the card: stop it, a test would break it")
    return camera


@pytest.fixture
@allure.title("Camera settings are put back after the test")
def camera(free_camera: Camera) -> Iterator[Camera]:
    with settings_kept(free_camera):
        yield free_camera


class Secret(str):
    """pytest does not print it when a test fails."""

    def __repr__(self) -> str:
        return "'***'"


@pytest.fixture(scope="session")
@allure.title("The password for updates is known")
def password(request: pytest.FixtureRequest) -> Secret:
    secrets: Path = request.config.getoption("--firmware") / "main" / "secrets.h"
    if not secrets.exists():
        pytest.skip(f"needs {secrets}")
    found = re.search(r'^#define OTA_PASSWORD\s+"(.+?)"', secrets.read_text("utf-8"), re.M)
    if not found:
        pytest.skip(f"no OTA_PASSWORD in {secrets}: the update over the network is off")
    return Secret(found[1])


@pytest.fixture(scope="session")
@allure.title("The TestCard shows the Measure screen")
def testcard_on(request: pytest.FixtureRequest) -> None:
    open_measure(resolve(request.config.getoption("--testcard"))[1])


def pytest_unconfigure(config: pytest.Config) -> None:
    """Copies the reports next to ``metrics.jsonl``.

    pytest cannot write there directly: it needs the path at the start, the folder appears later.
    """
    run_dir = config.stash.get(RUN_DIR, None)
    if not run_dir:
        return
    if report := config.getoption("--junitxml"):
        text = without_private(Path(report).read_text(encoding="utf-8"))
        (run_dir / "junit.xml").write_text(text, encoding="utf-8")
    if data := config.getoption("--alluredir"):
        copy_allure(Path(data), run_dir / ALLURE_DIR)
