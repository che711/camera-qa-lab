"""The events on the site: ``make site``. The page itself is made by ``stand/video/publish.py``.

It shows the last run in ``results/events`` that has both ways: the model on the camera, nobody
watches the video, and the model on the computer, see ``computer.py``. Everything is counted from
the saved visits, the delays are those of ``metrics.jsonl``.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

from stand.common.netem import load_profiles
from stand.common.results import METRICS_FILE, read_metrics
from stand.events.computer import FOLDER
from stand.events.run import read_visits
from stand.events.score import Outcome
from stand.video.run import CLEAN

RESULTS = Path(__file__).resolve().parents[2] / "results" / "events"

# From the best network for the video to the worst one.
NETWORKS = {
    CLEAN.name: "clean",
    "good_wifi": "good Wi-Fi",
    "loss_only": "2 % loss",
    "lte_rural": "LTE in the countryside",
    "jitter_only": "packets out of order",
    "busy_wifi": "overloaded Wi-Fi",
    "weak_3g": "weak 3G",
    "staircase": "narrows to 125 kbit/s",
    "tunnel": "cut off for 5 s",
}


def last_run(results: Path = RESULTS) -> Path:
    folders = sorted(folder.parent for folder in results.glob(f"*/{FOLDER}"))
    if not folders:
        raise FileNotFoundError(f"no runs with the model on the computer in {results}")
    return folders[-1]


def _lost(outcomes: list[Outcome]) -> int:
    return sum(o.missed_by is not None for o in outcomes)


def _delays(folder: Path) -> dict[tuple[str, str], str]:
    """Recording and metric → seconds."""
    metrics = read_metrics(folder / METRICS_FILE)
    return {
        (m.scenario, m.metric): f"{m.value / 1000:.2f}"
        for m in metrics
        if m.metric.startswith("event_delay_")
    }


def _cells(outcomes: list[Outcome], usual: str, slow: str) -> str:
    lost = _lost(outcomes)
    missed = f"<b>{lost} of {len(outcomes)}</b>" if lost else f"0 of {len(outcomes)}"
    return f'<td>{missed}</td><td>{usual} <span class="range">({slow})</span></td>'


def finding(folder: Path, data: str) -> str:
    """``data``: the address of ``results/events`` on GitHub."""
    if unknown := load_profiles().keys() - NETWORKS.keys():
        raise RuntimeError(f"no name for the site: {', '.join(sorted(unknown))}, see NETWORKS")
    delays = _delays(folder) | _delays(folder / FOLDER)
    rows, shown, lost, left = [], 0, 0, 0
    for profile, name in NETWORKS.items():
        camera = read_visits(folder / f"visits_{profile}.csv")
        computer = read_visits(folder / FOLDER / f"visits_{profile}.csv")
        shown += len(camera)
        lost += _lost(camera)
        left += len(camera) - len(computer)
        cells = (
            _cells(outcomes, *(delays[recording, f"event_delay_{x}_ms"] for x in ("p50", "p95")))
            for outcomes, recording in ((camera, profile), (computer, f"{profile}_computer"))
        )
        rows.append(f"<tr><td>{name}</td>{''.join(cells)}</tr>")
    title = (
        "a person is reported even if the network was cut off"
        if not lost
        else f"the camera failed to report {lost} of {shown} people"
    )
    not_counted = (
        f" People not counted for the computer because the recording ended too early: {left}."
        if left
        else ""
    )
    lines = "\n".join(rows)
    return f"""<h3>Events: {title}</h3>
<p>The camera looks for people by itself and sends a short message, “I see a person”. The other way
is to send the video and to look for people on the computer. The screen showed {shown} people for 1,
3 or 10 seconds on good and bad networks, and both ways worked on the same people:</p>
<div class="scroll"><table class="four">
<thead><tr><th rowspan="2">Network</th><th colspan="2">Model on the camera</th>
<th colspan="2">Model on the computer</th></tr>
<tr><th>Missed</th><th>Delay, s</th><th>Missed</th><th>Delay, s</th></tr></thead>
<tbody>
{lines}
</tbody></table></div>
<p>On a good network the computer is faster: it sees every frame, the camera needs half a second for
one. But the camera keeps its message until it gets through, and the video shot without a connection
is lost.</p>
<p class="muted">The delay is the usual one, in brackets is the one that 95 of 100 are within; only
for the people that were found. The photos are easy on purpose, so that a miss is the fault of the
network and not of the model.{not_counted} The computer works on the video recorded in the same run
of {escape(folder.name[:10])}: <a href="{data}/{escape(folder.name)}">raw data</a>.</p>"""
