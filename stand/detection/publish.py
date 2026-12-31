"""The model on the site: ``make site``. The page itself is made by ``stand/video/publish.py``.

Two things from ``results/detection`` get there:

* where the model loses objects: the four measurements of ``losses.py``, the last ``*_four_ways``;
* the checks of a new model through the lens: every folder with ``decision.json``, as
  ``make model-camera`` leaves it in ``out/hil``. Each one gets its own page, see ``page.py``.

Everything is counted from the saved answers. A check can have ``note.txt``: a line that explains
it. The photos are only links: they belong to their authors, so no copies may get to the site.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from stand.detection import camera, gate, losses, model, page
from stand.detection.page import number

RESULTS = Path(__file__).resolve().parents[2] / "results" / "detection"
NOTE_FILE = "note.txt"

# What may not be in a published report. The second: a page that is opened over https shows no
# pictures from http.
FORBIDDEN = {"data:image": "a copy of a photo", "http://": "an address without https"}

WAYS = {
    "A": ("from a file", "the computer"),
    "B": ("from a file", "the camera"),
    "C": ("through the lens", "the computer"),
    "D": ("through the lens", "the camera"),
}


@dataclass(frozen=True)
class Check:
    """One check of a new model: the folder that ``make model-camera`` has made."""

    folder: Path
    decision: dict[str, Any]
    note: str

    @property
    def page(self) -> str:
        return f"{self.folder.name}/{page.PAGE_FILE}"

    @property
    def time(self) -> str:
        """2026-12-30T12-52-40Z_camera → 2026-12-30 12:52"""
        return f"{self.folder.name[:10]} {self.folder.name[11:16].replace('-', ':')}"


def find_checks(results: Path = RESULTS) -> list[Check]:
    """All the checks, the newest first."""
    checks = []
    for path in sorted(results.glob(f"*/{gate.DECISION_FILE}"), reverse=True):
        decision, note = gate.load(path.parent), path.with_name(NOTE_FILE)
        if decision["scenario"] != camera.ON_CHIP:
            raise RuntimeError(f"{path.parent}: the site tells only about checks through the lens")
        text = note.read_text(encoding="utf-8").strip() if note.exists() else ""
        checks.append(Check(path.parent, decision, text))
    if not checks:
        raise FileNotFoundError(f"no checks of a model in {results}")
    return checks


def write_report(check: Check, out: Path) -> Path:
    folder = out / check.folder.name
    folder.mkdir(parents=True, exist_ok=True)
    folders = {role: check.folder / role for role in model.ROLES}
    path = page.write(check.decision, folders, folder, links=True)
    text = path.read_text(encoding="utf-8")
    for sign, what in FORBIDDEN.items():
        if sign in text:
            path.unlink()
            raise RuntimeError(f"{check.folder.name}: the report has {what}, it is not published")
    return path


def change(value: float, low: float, high: float) -> str:
    return f'{number(value)} <span class="range">({number(low)} to {number(high)})</span>'


# --- where the model loses objects -------------------------------------------


def last_four(results: Path = RESULTS) -> Path:
    folders = sorted(results.glob("*_four_ways"))
    if not folders:
        raise FileNotFoundError(f"no *_four_ways runs in {results}")
    return folders[-1]


def finding(folder: Path, data: str) -> str:
    """``data``: the address of ``results/detection`` on GitHub."""
    runs = losses.load([f for f in sorted(folder.iterdir()) if f.is_dir()], save=False)
    pictures = runs["A"][0].pictures
    objects = losses.metrics.count(pictures, losses.DECISIVE).objects
    rows = []
    for letter, (photo, place) in WAYS.items():
        found, right = (
            losses.value(runs[letter], metric) for metric in (gate.RECALL, gate.PRECISION)
        )
        lost = losses.change(runs["A"], runs[letter], gate.RECALL)
        apart = "" if letter == "A" else change(lost.value, lost.low, lost.high)
        rows.append(
            f"<tr><td>{photo}</td><td>{place}</td><td><b>{number(found, False)}&nbsp;%</b></td>"
            f"<td>{number(right, False)}&nbsp;%</td><td>{apart}</td></tr>"
        )
    lines = "\n".join(rows)
    return f"""<h3>The model: objects are lost on the screen and the lens, not on the chip</h3>
<p>The camera finds people and cars with a model, YOLO11n. The same {len(pictures)} photos with
{objects} people and cars went to it four ways: as files or from the screen through the lens, to the
original model on the computer or to the one squeezed for the chip of the camera.</p>
<div class="scroll"><table class="four">
<thead><tr><th>Photo</th><th>Model on</th><th>Found</th><th>Right boxes</th>
<th>Change in found, points</th></tr></thead>
<tbody>
{lines}
</tbody></table></div>
<p>Most of the loss comes from the screen and the lens. Squeezing the model costs much less. In
brackets is where the change could be on other photos.</p>
<p class="muted">The camera looks at a photo on a screen from close by, not at a real street. Runs
of {folder.name[:10]}, everything through the lens was shot twice:
<a href="{data}/{escape(folder.name)}">raw data</a>.</p>"""


# --- the checks --------------------------------------------------------------


def _row(check: Check, data: str) -> str:
    answer = check.decision["decision"]
    kind = {gate.PASS: "passed", gate.BLOCK: "failed"}.get(answer, "unknown")
    by_metric = {c["metric"]: c for c in check.decision["checks"]}
    cells = "".join(
        f"<td>{change(*(by_metric[metric][key] for key in ('change', 'low', 'high')))}</td>"
        for metric in (gate.RECALL, gate.PRECISION)
    )
    noted = ' class="noted"' if check.note else ""
    row = (
        f'<tr{noted}><td>{check.time}<div class="links">'
        f'<a href="{escape(check.page)}">report</a>'
        f'<a href="{data}/{escape(check.folder.name)}">raw data</a></div></td>'
        f'<td><span class="badge {kind}">{escape(answer)}</span></td>{cells}</tr>'
    )
    if check.note:
        row += f'<tr><td class="note" colspan="4">{escape(check.note)}</td></tr>'
    return row


def table(checks: list[Check], data: str) -> str:
    limits = sorted({-c["limit"] for check in checks for c in check.decision["checks"]})
    allowed = " or ".join(f"{limit:g}" for limit in limits)
    rows = "\n".join(_row(check, data) for check in checks)
    return f"""<h2>Model checks</h2>
<p>Every row is one <code>make model-camera</code>: may a new model go to the camera? The new model
and the current one work on the camera in turn and look at the same photos on the screen. The new
one may lose at most {allowed} points of each number: the share of people and cars that it finds and
the share of its boxes that are right.</p>
<p class="muted">BLOCK means that the loss is over the limit even at best. A report has the reason
and the photos where the new model does worst.</p>
<div class="scroll"><table class="runs">
<thead><tr><th>Check, UTC</th><th>Answer</th><th>Found, points</th><th>Right boxes, points</th></tr>
</thead><tbody>
{rows}
</tbody></table></div>"""
