"""People on the screen, events on the computer: ``python -m stand.events.run``.

    python -m stand.events.run                       # the clean network, 30 visits, 5 minutes
    python -m stand.events.run --each 17             # the same with 51 visits, 8 minutes
    python -m stand.events.run tunnel --viewer both  # one profile, without and with a viewer
    python -m stand.events.run all --viewer both     # all the profiles, about 1 h 45 min

The TestCard shows a person for 1, 3 or 10 seconds, then a picture without people, and so on. The
camera looks for people by itself, a receiver on this computer waits for its events. ``visits.py``
says how a profile is tied to the visits. Every run with profiles has a clean recording at the start
and at the end: the first one is to compare with, the second one shows that nothing drifted.

A viewer is the video of the camera, open on the same computer: it takes the same network, and it
makes the search of the camera slower. The video is kept in the run folder: ``computer.py`` gives it
to the model on the computer, that is the other way to build such a system.

Needs both boards and the camera page closed. A profile changes the network of this computer for the
traffic from the camera and needs ``sudo``: run ``sudo -v`` in the same terminal first. The JPEG
quality of the camera is 40 for the time of the run, as in ``make hil``; the search is turned off at
the end.

What makes a recording valid: the camera has not restarted, its settings are the same, and the
screen stands where it stood, see ``stand.detection.screen``. A recording that failed is made once
more, ``run.json`` tells about it.

The Wi-Fi radio of a laptop dozes off when nothing comes for a moment, and then a packet waits for
up to 0.1 s in the router. This is a habit of this computer and not of the camera, so for the time
of the run the radio is kept awake with tiny packets to the router.

The run folder, ``out/events/<start time>_<name>``:

* ``metrics.jsonl``: the numbers of every recording, ``<profile>`` or ``<profile>_viewer``;
* ``run.json``: the conditions;
* ``visits_<recording>.csv``: every visit;
* ``events_<recording>.csv``: the journal of the camera and when every event came, by the clock of
  the computer;
* ``video_<recording>.mjpeg``: the pictures one after another, ``video_<recording>.csv`` says when
  each came and where it is in the file. Up to 4 GB for all the profiles.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from typing import Any

from stand.common.netem import Netem, Profile, load_profiles
from stand.common.results import METRICS_FILE, MetricsWriter, new_run_id, stand_commit
from stand.detection import chip, coco, screen, sets
from stand.detection.camera import boards
from stand.detection.screen import Place
from stand.events.receiver import SEARCH, Clock, Event, Receiver, journal, moment
from stand.events.score import Outcome, Score, Visit, missed, score, summary
from stand.events.visits import (
    LENGTHS_S,
    PICTURES,
    SEED,
    Showing,
    Weather,
    pictures,
    plan,
    seconds,
    show_people,
)
from stand.video.boards import only_run, prepared
from stand.video.pattern.testcard import open_measure
from stand.video.run import (
    CLEAN,
    CLEAN_AFTER,
    INCOMPLETE,
    check_clean,
    check_rights,
    find_camera,
    interface_to,
    resolve,
    result_dir,
    wait_no_viewers,
)
from stand.video.viewer.mjpeg import Recorder, StreamFrame

RUNS = Path("out/events")
SETTINGS = {"quality": 40}  # as in make hil: at 90 the video alone fills the network
VIEWERS = {"no": (False,), "yes": (True,), "both": (False, True)}
TAIL_S = 20  # an event that has not come so long after the last visit is lost
ATTEMPTS, PAUSE_S = 2, 10
# visits_….csv does not say when the picture was sent. That takes half a second, and before it there
# is nobody on the screen for 4 s, so a longer time does no harm.
SENDING_US = 1_000_000
DISK_GB = 10
AWAKE_S = 0.02
DISCARD_PORT = 9  # nobody listens there


@contextmanager
def searching(camera: str) -> Iterator[None]:
    """Inside ``with`` the camera looks for people by itself."""

    def turn(on: bool) -> None:
        answer = json.loads(coco.request(camera + SEARCH, "POST", json.dumps({"on": on}).encode()))
        if answer["on"] != on:
            raise RuntimeError(f"the search did not turn {'on' if on else 'off'}: {answer}")

    turn(True)
    try:
        yield
    finally:
        turn(False)


@contextmanager
def radio_awake(dev: str) -> Iterator[None]:
    """Tiny packets to the router. Not to the camera: its answers would share the bad network."""
    text = subprocess.run(
        ["ip", "-j", "route", "show", "default", "dev", dev], capture_output=True, text=True
    ).stdout
    routers = [route["gateway"] for route in json.loads(text or "[]") if "gateway" in route]
    stop = threading.Event()

    def send() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
            while not stop.wait(AWAKE_S):
                try:
                    out.sendto(b"", (routers[0], DISCARD_PORT))
                except OSError:
                    continue  # the network is down for a moment: the run itself will notice

    if not routers:
        print(f"WARNING: no router on {dev}, events may come up to 0.1 s later", file=sys.stderr)
        yield
        return
    thread = threading.Thread(target=send, name="awake", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


@dataclass(frozen=True)
class Watched:
    """What came out of one recording."""

    score: Score
    events: list[Event]  # the journal of the camera
    arrived: Mapping[int, int]  # number of the event → when it came
    breaks: int  # of the connection of the receiver
    clock: Clock
    search: dict[str, Any]  # what the camera says about its search
    video: list[StreamFrame] = field(default_factory=list, repr=False)
    video_breaks: int = 0


def wait_last(receiver: Receiver, ahead_us: float, drawn_us: int) -> None:
    """The "gone" of the last person, who came at ``drawn_us``, may still be on its way."""
    deadline = time.monotonic() + TAIL_S
    while time.monotonic() < deadline:
        last = receiver.latest
        if last.get("event") == "gone" and last["frame_us"] + ahead_us > drawn_us:
            return
        time.sleep(0.1)


def wait_video(video: Recorder, ahead_us: float, gone_us: int) -> None:
    """On a narrow link the video is seconds behind: the last person may still be on the way."""
    deadline = time.monotonic() + TAIL_S
    while time.monotonic() < deadline:
        if video.frames and video.frames[-1].camera_us + ahead_us > gone_us:
            return
        time.sleep(0.1)


def watch(
    camera: str,
    testcard: str,
    showings: Sequence[Showing],
    jpegs: Mapping[int, bytes],
    weather: Weather,
    viewer: bool = False,
) -> Watched:
    """One recording: the network is clean before and after it."""
    with searching(camera):
        start, before = moment(camera), journal(camera, 0)[0]
        with (
            weather,
            Receiver(camera, after=before["last"]) as receiver,
            Recorder(camera) if viewer else nullcontext() as video,
        ):
            visits = show_people(testcard, showings, jpegs, weather)
            wait_last(receiver, start.ahead_us, visits[-1].drawn_us)
            if video:
                wait_video(video, start.ahead_us, visits[-1].gone_us)
        after, events = journal(camera, before["last"])
        if after["session"] != before["session"]:
            raise RuntimeError("the camera restarted during the recording")
        clock = Clock(start, moment(camera))
        search = json.loads(coco.request(camera + SEARCH))
    return Watched(
        score(visits, events, receiver.arrived, clock),
        events,
        receiver.arrived,
        receiver.breaks,
        clock,
        search,
        video.frames if video else [],
        video.breaks if video else 0,
    )


# --- report ------------------------------------------------------------------

HEADER = (
    f"{'':<22} {'':>6} {'missed by':>13} {'delay, s':>17} {'camera, s':>11} {'network, s':>11} "
    f"{'gone, s':>11}\n"
    f"{'recording':<22} {'visits':>6} {'model':>5} {'network':>7} {'p50':>5} {'p95':>5} {'max':>5} "
    f"{'p50':>5} {'p95':>5} {'p50':>5} {'p95':>5} {'p50':>5} {'p95':>5}  false again breaks"
)
SHOWN = [f"event_delay_{x}_ms" for x in ("p50", "p95", "max")]
SHOWN += [f"event_{p}_{x}_ms" for p in ("camera", "network", "gone_delay") for x in ("p50", "p95")]


def row(name: str, outcomes: Sequence[Outcome]) -> str:
    values = summary(outcomes)
    numbers = [f"{values[key] / 1000:>5.2f}" if key in values else f"{'—':>5}" for key in SHOWN]
    return (
        f"{name:<22} {len(outcomes):>6} {missed(outcomes, 'model'):>5} "
        f"{missed(outcomes, 'network'):>7} {' '.join(numbers)}"
    )


def by_step(profile: Profile, outcomes: Sequence[Outcome]) -> dict[int, list[Outcome]]:
    """Only for a profile whose visits are divided between the steps."""
    steps = {o.visit.step for o in outcomes}
    return {n: [o for o in outcomes if o.visit.step == n] for n in sorted(steps) if len(steps) > 1}


def details(profile: Profile, outcomes: Sequence[Outcome]) -> list[str]:
    """What goes under the row of a recording."""
    lines, values = [], summary(outcomes)
    for step, part in by_step(profile, outcomes).items():
        lines.append(row(f"  {profile.steps[step - 1].impairment.rate_kbit} kbit/s", part))
    if "event_after_outage_p50_ms" in values:
        p50, p95 = (values[f"event_after_outage_{x}_ms"] / 1000 for x in ("p50", "p95"))
        lines.append(f"  after the network came back: {p50:.2f} s, p95 {p95:.2f} s")
    return lines


def report(name: str, profile: Profile, watched: Watched) -> str:
    result = watched.score
    first = f"{row(name, result.outcomes)}  {len(result.false):>5} {len(result.repeated):>5}"
    return "\n".join([f"{first} {watched.breaks:>6}", *details(profile, result.outcomes)])


COLUMNS = ("drawn_us", "picture", "length_s", "shown_s", "step", "back_us", "event", "score")
COLUMNS += ("missed_by", "delay_ms", "camera_ms", "network_ms", "gone_ms", "after_outage_ms")


def write_visits(path: Path, watched: Watched) -> None:
    def cell(value: float | None) -> str:
        return "" if value is None else f"{value:.0f}"

    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(COLUMNS)
        for o in watched.score.outcomes:
            v, e = o.visit, o.event
            row = [v.drawn_us, v.picture, f"{v.length_s:g}", f"{v.shown_s:.2f}", v.step]
            row += [cell(v.back_us)]
            row += ["", ""] if e is None else [e.n, f"{e.score:.3f}"]
            row += [o.missed_by or "", cell(o.delay_ms), cell(o.camera_ms), cell(o.network_ms)]
            out.writerow([*row, cell(o.gone_ms), cell(o.after_outage_ms)])


def read_visits(path: Path) -> list[Outcome]:
    """What ``write_visits`` has written. The events have only their number and score."""

    def number(cell: str) -> float | None:
        return float(cell) if cell else None

    outcomes = []
    with path.open(newline="", encoding="utf-8") as f:
        for line in csv.DictReader(f):
            drawn, back = int(line["drawn_us"]), line["back_us"]
            visit = Visit(
                int(line["picture"]),
                float(line["length_s"]),
                drawn - SENDING_US,
                drawn,
                drawn + round(float(line["shown_s"]) * 1e6),
                int(line["step"]),
                int(back) if back else None,
            )
            event = None
            if line["event"]:
                event = Event(int(line["event"]), True, float(line["score"]), 0, 0)
            times = [number(line[name]) for name in ("camera_ms", "network_ms", "gone_ms")]
            outcomes.append(Outcome(visit, event, *times, at_fault=line["missed_by"] or "model"))
    return outcomes


def write_events(path: Path, watched: Watched) -> None:
    clock = watched.clock.to_computer
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["n", "event", "score", "frame_us", "event_us", "arrived_us"])
        for e in watched.events:
            times = [round(clock(e.frame_us)), round(clock(e.event_us))]
            came = watched.arrived.get(e.n, "")
            out.writerow(
                [e.n, "appeared" if e.appeared else "gone", f"{e.score:.3f}", *times, came]
            )


def write_video(folder: Path, name: str, watched: Watched) -> None:
    clock, offset = watched.clock.to_computer, 0
    with (
        (folder / f"video_{name}.mjpeg").open("wb") as pictures,
        (folder / f"video_{name}.csv").open("w", newline="", encoding="utf-8") as f,
    ):
        out = csv.writer(f)
        out.writerow(["seq", "frame_us", "arrived_us", "offset", "bytes"])
        for frame in watched.video:
            pictures.write(frame.jpeg)
            row = [frame.seq, round(clock(frame.camera_us)), frame.arrived_us, offset]
            out.writerow([*row, len(frame.jpeg)])
            offset += len(frame.jpeg)


def write_metrics(writer: MetricsWriter, name: str, profile: Profile, watched: Watched) -> None:
    result = watched.score
    values = summary(result.outcomes) | {
        "event_false_count": len(result.false),
        "event_repeated_count": len(result.repeated),
        "event_breaks_count": watched.breaks,
    }
    for metric, value in values.items():
        writer.write(name, metric, value)
    for step, outcomes in by_step(profile, result.outcomes).items():
        for metric, value in summary(outcomes).items():
            writer.write(f"{name}_step{step}", metric, value)


# --- running -----------------------------------------------------------------


@dataclass(frozen=True)
class Stand:
    """What stays the same for all the recordings of a run."""

    camera: str
    testcard: str
    showings: list[Showing]
    jpegs: dict[int, bytes]
    place: Place
    conditions: dict[str, Any]  # the settings of the boards
    folder: Path
    writer: MetricsWriter

    def record(
        self, name: str, profile: Profile, net: Netem | None, viewer: bool
    ) -> dict[str, Any]:
        """Makes a recording and writes it down. Returns its conditions for run.json."""
        weather = Weather(profile, net)
        watched = watch(self.camera, self.testcard, self.showings, self.jpegs, weather, viewer)
        moved = screen.check_still(self.place, screen.look(self.camera, self.testcard))
        if (now := boards(self.camera, self.testcard)) != self.conditions:
            raise RuntimeError(f"the settings were {self.conditions} and became {now}")
        write_metrics(self.writer, name, profile, watched)
        write_visits(self.folder / f"visits_{name}.csv", watched)
        write_events(self.folder / f"events_{name}.csv", watched)
        facts = {key: watched.search[key] for key in ("frames", "errors", "period_ms")}
        facts |= {"clock_error_ms": round(watched.clock.error_ms, 1)}
        facts |= {"screen_moved_px": round(moved, 2)}
        if viewer:
            write_video(self.folder, name, watched)
            facts |= {"video_frames": len(watched.video), "video_breaks": watched.video_breaks}
        print(report(name, profile, watched), flush=True)
        return facts


def run(args: argparse.Namespace, profiles: Sequence[Profile]) -> Path:
    """Returns the run folder. The network is not touched if only the clean one was asked for."""
    ip, camera = resolve(args.camera)
    testcard, dev = resolve(args.testcard)[1], args.dev or interface_to(ip)
    spoiled, sudo = list(profiles) != [CLEAN], os.geteuid() != 0
    if spoiled and sudo:
        check_rights(dev)
    viewers = VIEWERS[args.viewer]
    if True in viewers and shutil.disk_usage(".").free < DISK_GB * 1e9:
        raise RuntimeError(f"the video needs up to {DISK_GB} GB of free disk")
    status = wait_no_viewers(camera)
    slot, showings, files = chip.running(camera), plan(args.each, pictures()), sets.fetch(sets.HIL)
    numbers = {n for showing in showings for n in (showing.person, showing.nobody)}
    run_id, firmware = new_run_id(), status["fw"]
    done = result_dir(args.out, run_id, args.name)
    # The folder loses the mark only at the end: an interrupted run cannot pass for a real one.
    folder = done.with_name(done.name + INCOMPLETE)
    folder.mkdir(parents=True)
    version = f"{slot['name']}-{slot['sha256'][:7]}+p4-camera-{firmware['version']}"
    minutes = sum(seconds(showings, p) + 15 for p in profiles) * len(viewers) / 60
    print(f"{version}, camera {ip} via {dev}")
    print(f"recordings: {len(profiles) * len(viewers)}, about {minutes:.0f} min\n", flush=True)

    recordings: dict[str, Any] = {}
    again: list[dict[str, str]] = []
    facts = {
        "run_id": run_id,
        "commit": stand_commit(),
        "model": chip.chip_model(slot),
        "firmware": {"version": firmware["version"], "built": firmware["built"]},
        "quality": SETTINGS["quality"],
        "pictures": PICTURES.stem,
        "visits": {"each": args.each, "lengths_s": LENGTHS_S, "seed": SEED},
        "recordings": recordings,
        "again": again,
    }
    netem = Netem(dev, ingress=True, src=ip, sudo=sudo) if spoiled else nullcontext()
    try:
        with (
            prepared(camera, testcard, SETTINGS),
            MetricsWriter(
                folder / METRICS_FILE, component="detection", version=version, run_id=run_id
            ) as writer,
            radio_awake(dev),
            netem as net,
        ):
            conditions = boards(camera, testcard)
            facts |= conditions
            facts["rule"] = json.loads(coco.request(camera + SEARCH))["rule"]
            jpegs = {n: coco.for_screen(files[n].read_bytes()) for n in numbers}
            place = screen.look(camera, testcard)
            stand = Stand(camera, testcard, showings, jpegs, place, conditions, folder, writer)
            print(HEADER, flush=True)
            for profile in profiles:
                for viewer in viewers:
                    name = profile.name + ("_viewer" if viewer else "")
                    for attempt in range(1, ATTEMPTS + 1):
                        try:
                            recordings[name] = stand.record(name, profile, net, viewer)
                            break
                        except (OSError, HTTPException, RuntimeError) as e:
                            if attempt == ATTEMPTS:
                                raise
                            again.append({"recording": name, "why": str(e)})
                            print(f"\n{name}: {e}; once more", flush=True)
                            time.sleep(PAUSE_S)
                    text = json.dumps(facts, indent=2) + "\n"
                    (folder / "run.json").write_text(text, encoding="utf-8")
    finally:
        open_measure(testcard)  # not a still picture: it would leave a trace on the screen
        if spoiled:
            check_clean(dev)
    folder.rename(done)
    print(f"\nresults: {done}")
    return done


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m stand.events.run")
    parser.add_argument(
        "profiles", nargs="*", metavar="profile", help="all: every one; by default a clean network"
    )
    parser.add_argument("--viewer", choices=VIEWERS, default="no", help="is the video open too")
    parser.add_argument(
        "--each", type=int, default=10, help="visits of every length, 10 by default"
    )
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument("--dev", help="interface to the camera; usually found automatically")
    parser.add_argument("--name", help="what the run is about, for the folder name")
    parser.add_argument("--out", type=Path, default=RUNS, help="where to write")
    return parser


def main(argv: list[str] | None = None) -> int:
    available, parser = load_profiles(), make_parser()
    args = parser.parse_args(argv)
    wanted = list(available) if args.profiles == ["all"] else args.profiles
    if unknown := [name for name in wanted if name not in available]:
        parser.error(f"no profile {', '.join(unknown)}; available: all, {', '.join(available)}")
    args.name = args.name or {(): "clean", ("all",): "all_profiles"}.get(
        tuple(args.profiles), "_".join(args.profiles)
    )
    if not re.fullmatch(r"[a-z0-9_]+", args.name):
        parser.error("--name: only lowercase Latin letters, digits and _")
    most = min(map(len, pictures().values())) // len(LENGTHS_S)
    if not 1 <= args.each <= most:
        parser.error(f"--each: from 1 to {most}, no picture is shown twice")
    chosen = [CLEAN, *(available[name] for name in wanted), CLEAN_AFTER] if wanted else [CLEAN]
    # The search and the rules of the network must be turned off even if the process is stopped.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(1))
    try:
        with only_run(find_camera(args.camera)):
            run(args, chosen)
    except subprocess.CalledProcessError as e:
        print(f"error: {' '.join(e.cmd)}: {(e.stderr or '').strip()}", file=sys.stderr)
        return 1
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped, the network rules are removed", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
