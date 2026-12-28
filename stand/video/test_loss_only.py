"""Firmware test on hardware: how long the picture freezes when the network loses 2 % of packets.

Run it with ``make hil``. Needs the camera, the TestCard and the camera page closed. The test itself
sets up the camera and opens the Measure screen, and puts the camera settings back afterwards.

``--recorded results/video/<run>`` takes the numbers of a run that is already recorded: no boards
are needed. This is how an Allure report is made for an old run.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import allure
import pytest

from stand.common.netem import load_profiles
from stand.common.results import METRICS_FILE, read_metrics
from stand.video.analyze.limits import (
    MAX_PAUSE_MS,
    PAUSE_RUNS,
    longest_pause_ms,
    pauses_ok,
    typical_pause_ms,
)
from stand.video.boards import prepared
from stand.video.conftest import RUN_DIR
from stand.video.report import pauses_svg
from stand.video.run import CLEAN, CLEAN_AFTER, make_parser, resolve, run_all

PROFILE = "loss_only"
# The limit was chosen from runs with a frame of this size. At quality 90 the frame is four times
# bigger, and the pauses are longer with any firmware.
SETTINGS = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 40}
# Every repeat has its own name: otherwise metrics.jsonl and frames_*.csv could not tell them apart.
REPEATS = [f"{PROFILE}_run{i}" for i in range(1, PAUSE_RUNS + 1)]


@pytest.fixture
@allure.title("Run on the camera")
def run_dir(request: pytest.FixtureRequest) -> Path:
    """A run on the camera. If it fails, that is a test error, not a failure of the firmware."""
    if recorded := request.config.getoption("--recorded"):
        return recorded
    profile = load_profiles()[PROFILE]
    repeats = [replace(profile, name=name) for name in REPEATS]
    args = make_parser().parse_args(["--name", f"{PROFILE}_test"])
    with prepared(resolve(args.camera)[1], resolve(args.testcard)[1], SETTINGS):
        path, wrong = run_all(args, [CLEAN, *repeats, CLEAN_AFTER])
    request.config.stash[RUN_DIR] = path
    if wrong:
        raise RuntimeError(f"tags not matching the TestCard log: {wrong}, do not trust the numbers")
    return path


@allure.feature("Video over a bad network")
@allure.title("Longest pause when the network loses 2 % of packets")
def test_longest_pause_with_packet_loss(run_dir: Path) -> None:
    def seconds(scenario: str) -> str:
        return f"{longest_pause_ms(run_dir, scenario) / 1000:.2f}"

    pauses = [longest_pause_ms(run_dir, name) for name in REPEATS]
    typical = typical_pause_ms(pauses)
    middle, limit = f"{typical / 1000:.2f}", f"{MAX_PAUSE_MS / 1000:.2f}"
    before, after = seconds(CLEAN.name), seconds(CLEAN_AFTER.name)
    summary = (
        f"longest pause, s: {', '.join(map(seconds, REPEATS))}; "
        f"the middle one {middle}, allowed {limit}; no impairment: {before}, {after}"
    )
    print(f"\n{summary}")

    run = read_metrics(run_dir / METRICS_FILE)[0]
    allure.dynamic.description(
        f"Firmware **{run.version}**, run {run.run_id}, stand commit {run.commit}.\n\n"
        f"The network loses 2 % of packets, the camera is watched {PAUSE_RUNS} times. Every time "
        "the stand finds the longest pause of the video. The firmware is good enough if the "
        f"middle one of the {PAUSE_RUNS} pauses is not longer than {limit} s: one unlucky repeat "
        "does not decide.\n\n"
        "Before and after the repeats the video is watched with no impairment. If the pauses are "
        "long there too, the Wi-Fi itself is to blame, not the firmware."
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
    for name, pause in rows:
        # Allure marks these steps green: they are measurements, only the last step decides.
        over = ", over the limit" if pause > MAX_PAUSE_MS else ""
        with allure.step(f"{name}: {pause / 1000:.2f} s{over}"):
            pass
    with allure.step(f"the middle one of {PAUSE_RUNS}: {middle} s, limit {limit} s"):
        assert pauses_ok(pauses), summary
