"""Firmware test on hardware: how long the picture freezes when the network loses 2 % of packets.

Run it with ``make hil``. Needs the camera, the TestCard and the camera page closed. The test itself
sets up the camera and opens the Measure screen, and puts the camera settings back afterwards.

``--recorded results/video/<run>`` takes the numbers of a run that is already recorded: no boards
are needed. This is how an Allure report is made for an old run.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import allure
import pytest

from stand.common.netem import load_profiles
from stand.common.results import METRICS_FILE, read_metrics
from stand.video.analyze.limits import (
    MAX_PAUSE_MS,
    PAUSE_REPEATS,
    PAUSE_RUNS,
    longest_pause_ms,
    pauses_ok,
    typical_pause_ms,
)
from stand.video.analyze.metrics import FREEZE_MS
from stand.video.boards import prepared
from stand.video.camera import Camera
from stand.video.clip import CLIP_FILE, write_clip
from stand.video.conftest import RUN_DIR
from stand.video.report import pauses_svg, step
from stand.video.run import CLEAN, CLEAN_AFTER, ProfileRun, make_parser, resolve, run_all

log = logging.getLogger(__name__)

PROFILE = "loss_only"
# The limit was chosen from runs with a frame of this size. At quality 90 the frame is four times
# bigger, and the pauses are longer with any firmware.
SETTINGS = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 40}

CLIP_TEXT = (
    "\n\nThe clip shows the longest pause of the three repeats, on the right. On the left are the "
    "same seconds of the video with no loss. “Frozen” counts while no new picture comes for longer "
    f"than {FREEZE_MS / 1000:g} s."
)


def save_clip(run_dir: Path, runs: dict[str, ProfileRun]) -> None:
    """The clip only shows the answer: the test counts without it too."""
    longest = max(PAUSE_REPEATS, key=lambda name: runs[name].total.longest_freeze_ms)
    label = f"2 % loss, repeat {PAUSE_REPEATS.index(longest) + 1}"
    try:
        write_clip(run_dir / CLIP_FILE, ("no loss", runs[CLEAN.name]), (label, runs[longest]))
    except (OSError, RuntimeError) as e:
        print(f"WARNING: the report will have no clip: {e}")
        log.warning("the report will have no clip: %s", e)
    else:
        log.info("the clip is ready: no loss on the left, %s on the right", label)


@pytest.fixture
@allure.title("Run on the camera")
def run_dir(request: pytest.FixtureRequest) -> Path:
    """A run on the camera. If it fails, that is a test error, not a failure of the firmware."""
    if recorded := request.config.getoption("--recorded"):
        return recorded
    profile = load_profiles()[PROFILE]
    repeats = [replace(profile, name=name) for name in PAUSE_REPEATS]
    args = make_parser().parse_args(["--name", f"{PROFILE}_test"])
    args.camera = request.getfixturevalue("camera_url")
    args.testcard = request.config.getoption("--testcard")
    Camera(args.camera).guard(False)  # the test before this one could restart the camera
    runs: dict[str, ProfileRun] = {}
    with prepared(args.camera, resolve(args.testcard)[1], SETTINGS):
        path, wrong = run_all(
            args,
            [CLEAN, *repeats, CLEAN_AFTER],
            on_run=lambda run: runs.update({run.profile.name: run}),
        )
    request.config.stash[RUN_DIR] = path
    if wrong:
        raise RuntimeError(f"tags not matching the TestCard log: {wrong}, do not trust the numbers")
    save_clip(path, runs)
    return path


@allure.feature("Video over a bad network")
@allure.title("Longest pause when the network loses 2 % of packets")
def test_longest_pause_with_packet_loss(run_dir: Path) -> None:
    def seconds(scenario: str) -> str:
        return f"{longest_pause_ms(run_dir, scenario) / 1000:.2f}"

    pauses = [longest_pause_ms(run_dir, name) for name in PAUSE_REPEATS]
    typical = typical_pause_ms(pauses)
    middle, limit = f"{typical / 1000:.2f}", f"{MAX_PAUSE_MS / 1000:.2f}"
    before, after = seconds(CLEAN.name), seconds(CLEAN_AFTER.name)
    summary = (
        f"longest pause, s: {', '.join(map(seconds, PAUSE_REPEATS))}; "
        f"the middle one {middle}, allowed {limit}; no impairment: {before}, {after}"
    )
    print(f"\n{summary}")

    run = read_metrics(run_dir / METRICS_FILE)[0]
    clip = run_dir / CLIP_FILE  # runs before 2026-12-28 have none
    allure.dynamic.description(
        f"Firmware **{run.version}**, run {run.run_id}, stand commit {run.commit}.\n\n"
        f"The network loses 2 % of packets, the camera is watched {PAUSE_RUNS} times. Every time "
        "the stand finds the longest pause of the video. The firmware is good enough if the "
        f"middle one of the {PAUSE_RUNS} pauses is not longer than {limit} s: one unlucky repeat "
        "does not decide.\n\n"
        "Before and after the repeats the video is watched with no impairment. If the pauses are "
        "long there too, the Wi-Fi itself is to blame, not the firmware."
        f"{CLIP_TEXT if clip.exists() else ''}"
    )
    names = [f"repeat {i}, 2 % loss" for i in range(1, PAUSE_RUNS + 1)]
    names[pauses.index(typical)] += ", middle"
    rows = [
        ("before, no loss", longest_pause_ms(run_dir, CLEAN.name)),
        *zip(names, pauses, strict=True),
        ("after, no loss", longest_pause_ms(run_dir, CLEAN_AFTER.name)),
    ]
    allure.attach(
        pauses_svg(rows, MAX_PAUSE_MS), "Pauses and the limit", allure.attachment_type.SVG
    )
    if clip.exists():
        allure.attach.file(
            clip,
            "The longest pause: no loss on the left, 2 % loss on the right",
            allure.attachment_type.MP4,
        )
    for name, pause in rows:
        # Allure marks these steps green: they are measurements, only the last step decides.
        over = ", over the limit" if pause > MAX_PAUSE_MS else ""
        with step(f"{name}: {pause / 1000:.2f} s{over}"):
            pass
    with step(f"the middle one of {PAUSE_RUNS}: {middle} s, limit {limit} s"):
        assert pauses_ok(pauses), summary
