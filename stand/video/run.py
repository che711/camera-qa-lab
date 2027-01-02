"""A camera run over a bad network: ``python -m stand.video.run``.

Turns on the network profiles one by one, records the camera stream and works out what the viewer
saw. Before and after the profiles there is a run with no impairment: the lag of the picture is
compared with the first one, the second one shows that nothing drifted during the run.

Only the traffic from the camera to this computer is impaired, the rest of the network works as
usual. Needs both boards, the Measure screen on the TestCard and ``sudo`` for ``tc``: run
``sudo -v`` in the same terminal first. Jenkins has no password, it has the rule from
``jenkins/sudoers`` instead.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import multiprocessing
import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import Executor, ProcessPoolExecutor
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import cv2

from stand.common import login
from stand.common.netem import (
    Impairment,
    Netem,
    Profile,
    Step,
    load_profiles,
    teardown_commands,
)
from stand.common.results import METRICS_FILE, MetricsWriter, new_run_id
from stand.video.analyze.check import LogCheck, check_against_log
from stand.video.analyze.metrics import ViewedFrame, ViewStats, measure, recovery_ms
from stand.video.analyze.tags import read_jpeg
from stand.video.boards import only_run
from stand.video.pattern.testcard import read_log
from stand.video.viewer.mjpeg import Recorder

log = logging.getLogger(__name__)

RESULTS = Path(__file__).resolve().parents[2] / "results" / "video"
INCOMPLETE = "_incomplete"  # the run is still going or was interrupted

CLEAN = Profile("clean", "No impairment", (Step(None, Impairment()),))
CLEAN_AFTER = Profile("clean_after", "No impairment, at the end", CLEAN.steps)


@dataclass(frozen=True)
class ProfileRun:
    """What came out of one profile."""

    profile: Profile
    frames: list[ViewedFrame]
    opened_us: int
    closed_us: int
    step_starts_us: list[int]
    breaks: int
    check: LogCheck
    pictures: list[bytes] = field(default_factory=list, repr=False)  # JPEG of every frame

    @property
    def started_us(self) -> int:
        """The first frame; the wait for it is a separate number."""
        return self.frames[0].arrived_us if self.frames else self.opened_us

    @property
    def total(self) -> ViewStats:
        """From the first frame to the end."""
        return measure(self.frames, self.started_us, self.closed_us)

    @property
    def steps(self) -> list[tuple[Step, ViewStats]]:
        """The same per step of the profile; a constant profile has no steps."""
        if self.profile.is_static:
            return []
        edges = [*self.step_starts_us, self.closed_us]
        return [
            (step, measure(self.frames, start, end))
            for step, start, end in zip(self.profile.steps, edges, edges[1:], strict=False)
        ]

    @property
    def first_frame_ms(self) -> float | None:
        return (self.frames[0].arrived_us - self.opened_us) / 1000 if self.frames else None

    @property
    def recovery_ms(self) -> float | None:
        """Recovery after the last complete outage, if there was one."""
        ends = [
            self.step_starts_us[i + 1]
            for i, step in enumerate(self.profile.steps[:-1])
            if step.impairment.loss_pct == 100
        ]
        return recovery_ms(self.frames, ends[-1]) if ends else None

    @property
    def unread(self) -> int:
        return sum(f.reading is None for f in self.frames)


def run_profile(
    net: Netem, profile: Profile, camera: str, testcard: str, hold_s: float, pool: Executor
) -> ProfileRun:
    net.apply(profile.steps[0].impairment)
    before = read_log(testcard, limit=1)
    starts: list[int] = []
    with Recorder(camera) as recorder:
        net.play(profile, on_step=lambda i, step: starts.append(time.time_ns() // 1000))
        if profile.is_static:
            time.sleep(hold_s)
    net.apply(Impairment())
    shown = read_log(testcard, start=max(0, before.next - 2000 // before.period_ms))
    if shown.session != before.session:
        raise RuntimeError("the Measure screen on the TestCard was restarted during the run")

    readings = pool.map(read_jpeg, [f.jpeg for f in recorder.frames], chunksize=16)
    frames = [
        ViewedFrame(f.camera_us, f.arrived_us, reading)
        for f, reading in zip(recorder.frames, readings, strict=True)
    ]
    good = [(f.camera_us, f.reading) for f in frames if f.reading is not None]
    return ProfileRun(
        profile=profile,
        frames=frames,
        opened_us=recorder.opened_us,
        closed_us=recorder.closed_us,
        step_starts_us=starts,
        breaks=recorder.breaks,
        check=check_against_log(good, shown.frames, before.next, shown.period_ms),
        pictures=[f.jpeg for f in recorder.frames],
    )


# --- report ------------------------------------------------------------------


def _row(name: str, stats: ViewStats, clean: ViewStats, tail: str = "") -> str:
    if stats.lag_p50_ms is None or clean.lag_p50_ms is None:
        lag = f"{'—':>8} {'—':>8}"
    else:
        lag = f"{stats.lag_p50_ms - clean.lag_p50_ms:>+8.0f} "
        lag += f"{(stats.lag_p95_ms or 0) - clean.lag_p50_ms:>+8.0f}"
    frozen = 100 * stats.frozen_ms / 1000 / stats.seconds
    return (
        f"{name:<34} {stats.fps:>5.1f} {stats.freezes_per_min:>8.1f} {frozen:>6.0f} "
        f"{stats.longest_freeze_ms / 1000:>7.1f} {lag}{tail}"
    )


HEADER = (
    f"{'':<34} {'':>5} {'freezes':>8} {'frozen':>6} {'longest':>7} {'lag, ms':>17} "
    f"{'lost':>8} {'':>6}\n"
    f"{'profile':<34} {'fps':>5} {'per min':>8} {'%':>6} {'s':>7} {'p50':>8} {'p95':>8} "
    f"{'tags, %':>8} {'breaks':>6}"
)


def _lost(run: ProfileRun) -> str:
    return f"{100 * (1 - run.check.seen / run.check.shown):.0f}" if run.check.shown else "—"


def summary(run: ProfileRun) -> str:
    """The result of a profile in one line, for the log of the test."""
    total = run.total
    text = (
        f"{run.profile.name}: {total.fps:.1f} fps, "
        f"longest pause {total.longest_freeze_ms / 1000:.2f} s, "
        f"frozen {total.frozen_ms / 10 / total.seconds:.0f} % of the time, "
        f"lost tags {_lost(run)} %"
    )
    if run.breaks:
        text += f", breaks of the stream: {run.breaks}"
    if run.check.wrong:
        text += f", tags not matching the TestCard log: {run.check.wrong}"
    return text


def report(run: ProfileRun, clean: ViewStats) -> str:
    lost = _lost(run)
    lines = [_row(run.profile.name, run.total, clean, f" {lost:>8} {run.breaks:>6}")]
    lines += [_row(f"  {step.impairment.describe()}", s, clean) for step, s in run.steps]
    if run.recovery_ms is not None:
        lines.append(f"  video came back {run.recovery_ms / 1000:.1f} s after the outage")
    if run.check.wrong:
        lines.append(f"  WARNING: {run.check.wrong} tags did not match the TestCard log")
    return "\n".join(lines)


def write_metrics(writer: MetricsWriter, run: ProfileRun, clean: ViewStats) -> None:
    def write(scenario: str, values: dict[str, float | None]) -> None:
        for metric, value in values.items():
            if value is not None:
                writer.write(scenario, metric, round(value, 1))

    def viewed(stats: ViewStats) -> dict[str, float | None]:
        base = clean.lag_p50_ms
        added = [
            None if lag is None or base is None else lag - base
            for lag in (stats.lag_p50_ms, stats.lag_p95_ms)
        ]
        return {
            "fps_mean": stats.fps,
            "freeze_count_per_min": stats.freezes_per_min,
            "freeze_total_ms_per_min": stats.frozen_ms_per_min,
            "freeze_max_ms": stats.longest_freeze_ms,
            "latency_added_p50_ms": added[0],
            "latency_added_p95_ms": added[1],
        }

    name = run.profile.name
    check = run.check
    write(name, viewed(run.total))
    write(
        name,
        {
            "time_to_first_frame_ms": run.first_frame_ms,
            "dropped_frames_pct": 100 * (1 - check.seen / check.shown) if check.shown else None,
            "unreadable_tags_pct": 100 * run.unread / len(run.frames) if run.frames else None,
            "stream_breaks_count": run.breaks,
            "recovery_ms": run.recovery_ms,
        },
    )
    for i, (_, stats) in enumerate(run.steps, start=1):
        write(f"{name}_step{i}", viewed(stats))


def write_frames(path: Path, run: ProfileRun) -> None:
    """Frames one by one: to draw a chart later or to look into a strange number."""
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["camera_us", "arrived_us", "step", "tag", "next_share"])
        for frame in run.frames:
            step = sum(start <= frame.arrived_us for start in run.step_starts_us)
            r = frame.reading
            tag = ["", ""] if r is None else [r.tag, f"{r.share:.2f}"]
            out.writerow([frame.camera_us, frame.arrived_us, step, *tag])


# --- running -----------------------------------------------------------------


def _camera_status(camera: str) -> dict[str, Any]:
    with login.urlopen(f"{camera}/api/status", timeout=6) as response:
        return json.load(response)


def wait_no_viewers(camera: str) -> dict[str, Any]:
    """A second viewer takes a part of the bandwidth and spoils the measurement."""
    for _ in range(5):
        status = _camera_status(camera)
        if status["stream"]["clients"] == 0:
            return status
        time.sleep(1)
    raise RuntimeError("somebody is watching the camera: close its page in the browser")


def resolve(url: str) -> tuple[str, str]:
    """IPv4 of the device and the URL with it: mDNS is then not needed in the middle of a run."""
    parts = urlsplit(url)
    host = parts.hostname or url
    try:
        ip = socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]
    except OSError as e:
        raise RuntimeError(f"{host} is not found on the network: is the device on?") from e
    return str(ip), f"http://{ip}:{parts.port or 80}"


def find_camera(url: str, project: Path | None = None) -> str:
    """The address of the camera. From now on the requests there have the password of its page."""
    camera = resolve(url)[1]
    login.log_in(camera, project)
    return camera


def interface_to(ip: str) -> str:
    """The interface through which the computer sees the camera."""
    out = subprocess.run(["ip", "route", "get", ip], capture_output=True, text=True, check=True)
    found = re.search(r"\bdev (\S+)", out.stdout)
    if not found:
        raise RuntimeError(f"could not tell which interface leads to the camera {ip}")
    return found[1]


def check_rights(dev: str) -> None:
    """Fails before the run if sudo would ask for a password in the middle of it.

    Tries a command of the run itself: Jenkins may run only those. It turns on what is on anyway.
    """
    command = ["sudo", "-n", *teardown_commands(dev, ingress=True)[0]]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(
            "changing the network needs root rights: run sudo -v in this terminal first "
            f"({done.stderr.strip()})"
        )


def check_clean(dev: str) -> None:
    left = subprocess.run(["tc", "qdisc", "show", "dev", dev], capture_output=True, text=True)
    if "ingress" in left.stdout:
        print(
            f"WARNING: the rules are still on, remove them: sudo tc qdisc del dev {dev} ingress; "
            f"sudo ip link del ifb0; sudo ethtool -K {dev} gro on",
            file=sys.stderr,
        )


def _start_worker() -> None:
    cv2.setNumThreads(1)  # there are already as many processes as cores
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the main process handles Ctrl+C


def result_dir(root: Path, run_id: str, name: str) -> Path:
    """The run folder: ``<start time>_<what the run is about>``, no colons in the name."""
    return root / f"{run_id.replace(':', '-')}_{name}"


def run_all(
    args: argparse.Namespace,
    profiles: list[Profile],
    on_run: Callable[[ProfileRun], None] = lambda run: None,
) -> tuple[Path, int]:
    """Runs the profiles one by one. Returns the run folder and the count of tags not in the log.

    ``on_run`` gets every recording with its pictures, they are not kept after it: a run over all
    the profiles would take a gigabyte of memory.
    """
    # The terminal was closed or the process stopped: the tc rules must be removed anyway.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(1))
    ip, camera = resolve(args.camera)
    testcard = resolve(args.testcard)[1]
    dev = args.dev or interface_to(ip)
    sudo = os.geteuid() != 0
    if sudo:
        check_rights(dev)
    read_log(testcard, limit=1)  # is the Measure screen open?
    status = wait_no_viewers(camera)
    stream = status["stream"]

    run_id = new_run_id()
    done_dir = result_dir(args.out, run_id, args.name)
    # The folder loses the mark only at the end: an interrupted run cannot pass for a real one.
    out_dir = done_dir.with_name(done_dir.name + INCOMPLETE)
    out_dir.mkdir(parents=True)
    version = f"p4-camera-{status['fw']['version']}"
    minutes = sum(p.duration_s or args.seconds for p in profiles) / 60
    print(f"camera {ip} via {dev}, {version}, {stream['width']}×{stream['height']} MJPEG")
    print(f"profiles: {len(profiles)}, about {minutes:.0f} min\n\n{HEADER}", flush=True)
    log.info(
        "%s, %d×%d MJPEG, recordings: %d", version, stream["width"], stream["height"], len(profiles)
    )

    clean: ViewStats | None = None
    wrong = 0
    # Not fork: if OpenCV has already worked in this process, forked workers hang.
    spawn = multiprocessing.get_context("spawn")
    with (
        ProcessPoolExecutor(mp_context=spawn, initializer=_start_worker) as pool,
        MetricsWriter(
            out_dir / METRICS_FILE, component="video", version=version, run_id=run_id
        ) as writer,
    ):
        try:
            with Netem(dev, ingress=True, src=ip, sudo=sudo) as net:
                for profile in profiles:
                    seconds = profile.duration_s or args.seconds
                    what = profile.steps[0].impairment.describe()
                    log.info(
                        "%s: %s, recording %g s",
                        profile.name,
                        what if profile.is_static else profile.title,
                        seconds,
                    )
                    run = run_profile(net, profile, camera, testcard, args.seconds, pool)
                    if clean is None:
                        clean = run.total
                        if clean.lag_p50_ms is None:
                            raise RuntimeError("the camera sent no frames even with no impairment")
                    print(report(run, clean), flush=True)
                    log.info(summary(run))
                    write_metrics(writer, run, clean)
                    write_frames(out_dir / f"frames_{profile.name}.csv", run)
                    wrong += run.check.wrong
                    on_run(run)
        finally:
            check_clean(dev)
    out_dir.rename(done_dir)
    print(f"\nresults: {done_dir}")
    return done_dir, wrong


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m stand.video.run")
    parser.add_argument("profiles", nargs="*", metavar="profile", help="all by default")
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument("--seconds", type=float, default=30, help="length of a stepless profile")
    parser.add_argument("--dev", help="interface to the camera; usually found automatically")
    parser.add_argument("--name", help="what the run is about, for the folder name: loss_vs_jitter")
    parser.add_argument("--out", type=Path, default=RESULTS, help="where to write")
    return parser


def main(argv: list[str] | None = None) -> int:
    available = load_profiles()
    parser = make_parser()
    args = parser.parse_args(argv)
    if unknown := [name for name in args.profiles if name not in available]:
        parser.error(f"no profile {', '.join(unknown)}; available: {', '.join(available)}")
    chosen = [available[name] for name in args.profiles or available]
    args.name = args.name or "_".join(args.profiles) or "all_profiles"
    if not re.fullmatch(r"[a-z0-9_]+", args.name):
        parser.error("--name: only lowercase Latin letters, digits and _")

    try:
        with only_run(find_camera(args.camera)):
            _, wrong = run_all(args, [CLEAN, *chosen, CLEAN_AFTER])
        return 1 if wrong else 0
    except KeyboardInterrupt:
        print("\nstopped, the network rules are removed", file=sys.stderr)
        return 130
    except subprocess.CalledProcessError as e:
        print(f"error: {' '.join(e.cmd)}: {(e.stderr or '').strip()}", file=sys.stderr)
        return 1
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
