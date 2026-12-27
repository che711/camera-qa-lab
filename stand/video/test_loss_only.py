"""Firmware test on hardware: how long the picture freezes when the network loses 2 % of packets.

Run it with ``make hil``. Needs the camera, the TestCard and the camera page closed. The test itself
sets up the camera and opens the Measure screen, and puts the camera settings back afterwards.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from stand.common.netem import load_profiles
from stand.video.analyze.limits import (
    MAX_PAUSE_MS,
    PAUSE_RUNS,
    longest_pause_ms,
    pauses_ok,
    typical_pause_ms,
)
from stand.video.boards import prepared
from stand.video.conftest import RUN_DIR
from stand.video.run import CLEAN, CLEAN_AFTER, make_parser, resolve, run_all

PROFILE = "loss_only"
# The limit was chosen from runs with a frame of this size. At quality 90 the frame is four times
# bigger, and the pauses are longer with any firmware.
SETTINGS = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 40}
# Every repeat has its own name: otherwise metrics.jsonl and frames_*.csv could not tell them apart.
REPEATS = [f"{PROFILE}_run{i}" for i in range(1, PAUSE_RUNS + 1)]


@pytest.fixture
def run_dir(request: pytest.FixtureRequest) -> Path:
    """A run on the camera. If it fails, that is a test error, not a failure of the firmware."""
    profile = load_profiles()[PROFILE]
    repeats = [replace(profile, name=name) for name in REPEATS]
    args = make_parser().parse_args(["--name", f"{PROFILE}_test"])
    with prepared(resolve(args.camera)[1], resolve(args.testcard)[1], SETTINGS):
        path, wrong = run_all(args, [CLEAN, *repeats, CLEAN_AFTER])
    request.config.stash[RUN_DIR] = path
    if wrong:
        raise RuntimeError(f"tags not matching the TestCard log: {wrong}, do not trust the numbers")
    return path


def test_longest_pause_with_packet_loss(run_dir: Path) -> None:
    def seconds(scenarios: list[str]) -> str:
        return ", ".join(f"{longest_pause_ms(run_dir, name) / 1000:.2f}" for name in scenarios)

    pauses = [longest_pause_ms(run_dir, name) for name in REPEATS]
    summary = (
        f"longest pause, s: {seconds(REPEATS)}; "
        f"the middle one {typical_pause_ms(pauses) / 1000:.2f}, "
        f"allowed {MAX_PAUSE_MS / 1000:.2f}; "
        f"no impairment: {seconds([CLEAN.name, CLEAN_AFTER.name])}"
    )
    print(f"\n{summary}")
    assert pauses_ok(pauses), summary
