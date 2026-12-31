"""The site with all recorded runs of the stand: ``make site``. GitHub Actions puts it on Pages.

The page says what the stand is, what it has found and lists the ``make hil`` runs, every run has
its own Allure report. The model and the events have their parts there too, made by
``stand/detection/publish.py`` and ``stand/events/publish.py``.
Only what is in git gets there. A run can have ``note.txt`` in its folder: a line that
explains an unusual result. What changed in the firmware is in ``firmware_changes.yaml``.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

import yaml

from stand.common.results import METRICS_FILE, read_metrics
from stand.detection import publish as model
from stand.events import publish as events
from stand.video.analyze.limits import (
    MAX_PAUSE_MS,
    PAUSE_REPEATS,
    longest_pause_ms,
    typical_pause_ms,
)
from stand.video.report import ALLURE_DIR, ROOT, copy_allure
from stand.video.run import CLEAN, CLEAN_AFTER, RESULTS

REPOSITORY = "https://github.com/che711/camera-qa-lab"
DATA = f"{REPOSITORY}/tree/develop/results/video"  # the site is built from develop
MODEL_DATA = f"{REPOSITORY}/tree/develop/results/detection"
EVENTS_DATA = f"{REPOSITORY}/tree/develop/results/events"
NOTE_FILE = "note.txt"
CHANGES = Path(__file__).with_name("firmware_changes.yaml")
PICTURE = ROOT / "images" / "stand.png"


@dataclass(frozen=True)
class Run:
    folder: Path
    version: str
    started: str  # 2026-12-28T07:06:51Z
    pauses_ms: list[float]
    clean_ms: list[float]  # with no impairment, before and after
    tests: int
    failed: int
    errors: int
    note: str

    @property
    def page(self) -> str:
        return f"{self.folder.name}.html"

    @property
    def firmware(self) -> str:
        return self.version.removeprefix("p4-camera-")

    @property
    def time(self) -> str:
        return f"{self.started[:10]} {self.started[11:16]}"

    @property
    def verdict(self) -> str:
        if self.errors:
            return "error"
        return "failed" if self.failed else "passed"


def read_run(folder: Path) -> Run:
    first = read_metrics(folder / METRICS_FILE)[0]
    suites = list(ElementTree.parse(folder / "junit.xml").iter("testsuite"))
    tests, failed, errors = (
        sum(int(suite.get(name, 0)) for suite in suites) for name in ("tests", "failures", "errors")
    )
    note = folder / NOTE_FILE
    return Run(
        folder=folder,
        version=first.version,
        started=first.run_id,
        pauses_ms=[longest_pause_ms(folder, name) for name in PAUSE_REPEATS],
        clean_ms=[longest_pause_ms(folder, p.name) for p in (CLEAN, CLEAN_AFTER)],
        tests=tests,
        failed=failed,
        errors=errors,
        note=note.read_text(encoding="utf-8").strip() if note.exists() else "",
    )


def find_runs(results: Path) -> list[Run]:
    """All the runs of the hardware test, the newest first."""
    return [read_run(folder) for folder in sorted(results.glob("*_loss_only_test"), reverse=True)]


@dataclass(frozen=True)
class Series:
    """Runs of one firmware from the comparison of the TCP timer, they are not ``make hil`` runs."""

    days: set[str]  # 2026-12-25
    pauses_ms: list[float]  # the longest one of every run


def read_series(results: Path, name: str) -> Series:
    folders = sorted(results.glob(f"*_{name}"))
    if not folders:
        raise FileNotFoundError(f"no *_{name} runs in {results}")
    return Series(
        days={read_metrics(folder / METRICS_FILE)[0].run_id[:10] for folder in folders},
        pauses_ms=[longest_pause_ms(folder, "loss_only") for folder in folders],
    )


def read_changes(path: Path = CHANGES) -> dict[str, str]:
    """The main change of every firmware version. A version may be missing."""
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


# --- reports -----------------------------------------------------------------


def _recorded_data(folder: Path, started: str, tmp: Path) -> Path:
    """Allure data for a run made before ``make hil`` began to write it."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    command += ["--recorded", str(folder), "--alluredir", str(tmp / "raw")]
    command += ["stand/video/test_loss_only.py"]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    if done.returncode not in (0, 1):  # 1: the firmware failed, that is an answer too
        raise RuntimeError(f"no report for {folder.name}:\n{done.stdout}{done.stderr}")
    copy_allure(tmp / "raw", tmp / "data")
    # The report must show the time of the run, not of making the report.
    shift = int((datetime.fromisoformat(started) - datetime.now(UTC)).total_seconds() * 1000)
    for path in (tmp / "data").glob("*.json"):
        text = re.sub(
            r'"(start|stop)": (\d+)',
            lambda found: f'"{found[1]}": {int(found[2]) + shift}',
            path.read_text(encoding="utf-8"),
        )
        path.write_text(text, encoding="utf-8")
    return tmp / "data"


def write_report(run: Run, allure: Path, out: Path) -> None:
    with TemporaryDirectory() as name:
        tmp = Path(name)
        data = run.folder / ALLURE_DIR
        if not data.is_dir():
            data = _recorded_data(run.folder, run.started, tmp)
        command = [str(allure), "generate", "--single-file", "-o", str(tmp / "html")]
        command += ["--name", run.version, str(data)]
        env = os.environ | {"ALLURE_NO_ANALYTICS": "true"}
        subprocess.run(command, env=env, capture_output=True, check=True, timeout=120)
        page = tmp / "html" / "index.html"
        if "googletagmanager" in page.read_text(encoding="utf-8"):
            raise RuntimeError("Allure has put Google Analytics into the report")
        shutil.copyfile(page, out / run.page)


# --- the page ----------------------------------------------------------------

STYLE = """
:root { color-scheme: light dark; --page: #fff; --text: #191919; --muted: #666; --line: #e7e7e7;
  --mark: #257de0; --good: #0aac23; --bad: #dc3c3d; --warn: #fbb315; --link: #1b64be; }
@media (prefers-color-scheme: dark) { :root { --page: #191919; --text: #efefef; --muted: #9c9c9c;
  --line: #303030; --mark: #338ced; --link: #84b9f3; } }
body { margin: 0 auto; max-width: 720px; padding: 32px 16px 48px; background: var(--page);
  color: var(--text); font: 15px/1.5 system-ui, sans-serif; }
h1 { font-size: 24px; margin: 0 0 8px; }
h2 { font-size: 19px; margin: 36px 0 8px; }
h3 { font-size: 15px; margin: 24px 0 4px; }
figure { margin: 20px 0 0; }
figure img { display: block; width: 100%; height: auto; border-radius: 6px; }
figcaption { margin-top: 6px; font-size: 13px; color: var(--muted); }
p { margin: 0 0 12px; }
a { color: var(--link); }
.scroll { overflow-x: auto; margin: 16px 0 24px; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th { text-align: left; font-weight: 400; color: var(--muted); }
th, td { padding: 10px 16px 10px 0; border-bottom: 1px solid var(--line); vertical-align: top;
  white-space: nowrap; }
td.note { white-space: normal; padding-top: 0; color: var(--muted); }
.runs tbody th { padding-top: 24px; white-space: normal; color: var(--text); }
tr.noted td { border-bottom: 0; }
.muted, .range { color: var(--muted); }
.links { font-size: 13px; }
.links a { margin-right: 12px; }
.badge::before { content: ""; display: inline-block; width: 8px; height: 8px; margin-right: 8px;
  border-radius: 50%; background: var(--warn); }
.badge.passed::before { background: var(--good); }
.badge.failed::before { background: var(--bad); border-radius: 0; }
@media (max-width: 560px) { body { font-size: 14px; }
  th, td { padding-right: 10px; }
  .runs td:first-child, .runs tr > :nth-child(4) { white-space: normal; }
  .links a { display: block; margin: 0; white-space: nowrap; }
  .four th, .four td { white-space: normal; }
  .range { display: block; white-space: normal; }
  .tests { display: block; } }
"""


def _seconds(values_ms: list[float]) -> str:
    return ", ".join(f"{ms / 1000:.2f}" for ms in values_ms)


def _pauses(run: Run) -> str:
    """Three numbers, the middle one in bold: it decides."""
    texts = [f"{ms / 1000:.2f}" for ms in run.pauses_ms]
    middle = run.pauses_ms.index(typical_pause_ms(run.pauses_ms))
    texts[middle] = f"<b>{texts[middle]}</b>"
    return ", ".join(texts)


def _row(run: Run) -> str:
    tests = "1 test" if run.tests == 1 else f"{run.tests} tests"
    noted = ' class="noted"' if run.note else ""
    row = (
        f'<tr{noted}><td>{run.time}<div class="links">'
        f'<a href="{escape(run.page)}">Allure report</a>'
        f'<a href="{DATA}/{escape(run.folder.name)}">raw data</a></div></td>'
        f'<td><span class="badge {run.verdict}">{run.verdict}</span> '
        f'<span class="tests muted">{tests}</span></td>'
        f"<td>{_pauses(run)}</td>"
        f'<td class="muted">{_seconds(run.clean_ms)}</td></tr>'
    )
    if run.note:
        row += f'<tr><td class="note" colspan="4">{escape(run.note)}</td></tr>'
    return row


def _versions(runs: list[Run], changes: dict[str, str]) -> str:
    """The runs under their firmware, so that a version and its change are written once."""
    groups: dict[str, list[Run]] = {}
    for run in runs:
        groups.setdefault(run.firmware, []).append(run)
    parts = []
    for firmware, group in groups.items():
        change = f": {escape(changes[firmware])}" if changes.get(firmware) else ""
        parts.append(
            f'<tbody><tr><th colspan="4" scope="rowgroup"><b>{escape(firmware)}</b>{change}</th>'
            "</tr>"
        )
        parts += [_row(run) for run in group]
        parts.append("</tbody>")
    return "\n".join(parts)


def _series_row(name: str, series: Series) -> str:
    seconds = [ms / 1000 for ms in series.pauses_ms]
    return (
        f"<tr><td>{name}</td><td><b>{mean(seconds):.1f} s</b> on average</td>"
        f"<td>{min(seconds):.1f} to {max(seconds):.1f} s</td><td>{len(seconds)}</td></tr>"
    )


def index_html(
    runs: list[Run],
    old: Series,
    new: Series,
    changes: dict[str, str],
    events_finding: str,
    model_finding: str,
    model_checks: str,
) -> str:
    """The last three are ready parts of the page, see the start of this file."""
    days = " and ".join(sorted(old.days | new.days))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>camera-qa-lab: firmware and model tests on a real camera</title>
<style>{STYLE}</style>
</head>
<body>
<h1>camera-qa-lab: firmware and model tests on a real camera</h1>
<p>This stand tests the firmware of an ESP32-P4 network camera, so that a version that spoils the
video is caught before anyone uses it. The camera films a screen, the TestCard, where every picture
has its number. The computer makes the network bad on purpose and sees from the numbers in the
received video where it froze and for how long. A new version of the model that the camera runs is
checked here too, on photos with known answers.</p>
<figure><a href="{PICTURE.name}"><img src="{PICTURE.name}" width="1800" height="1000"
alt="The camera and the TestCard screen face each other on a rail inside an enclosure"></a>
<figcaption>A 3D model, not a photo. The closed enclosure around the stand has not been printed
yet.</figcaption></figure>

<h2>What the stand found</h2>
<h3>The network: a slow timer made the pauses long</h3>
<p>When the network lost 2 % of packets, the video froze for seconds: the camera waited too long
before sending a lost packet again. The TCP timer in the firmware was made five times faster, and
the longest pause became shorter:</p>
<div class="scroll"><table>
<thead><tr><th>Firmware</th><th>Longest pause</th><th>Range</th><th>Runs</th></tr></thead>
<tbody>
{_series_row("before", old)}
{_series_row("after", new)}
</tbody></table></div>
<p>The limit of the test below is {MAX_PAUSE_MS / 1000:.1f} s. It lies between the two, so a
firmware that brings the long pauses back does not pass.</p>
<p class="muted">These are separate runs of {days}, made to compare the two versions. They are not
<code>make hil</code> runs and are not in the list below. Their data is in the folders
<code>*_loss_only_old</code> and <code>*_loss_only_new</code> in
<a href="{DATA}">results/video</a>.</p>
{events_finding}
{model_finding}

<h2>Firmware tests</h2>
<p>Every row is one <code>make hil</code> run, a test of the firmware on the camera. With the same
packet loss the stand watches the video three times and finds the longest pause of each. The
firmware passes if the middle one of the three, in bold, is within the limit.</p>
<p class="muted">“No loss” is the same video with no packet loss, before and after: long pauses
there mean that the Wi-Fi is to blame, not the firmware. Runs with more than one test also check
settings, update and restart, and since 1.7.0 the events of the camera. Next to every version is its
main change.</p>
<div class="scroll"><table class="runs">
<thead><tr><th>Run, UTC</th><th>Answer</th><th>Pauses, s</th><th>No loss, s</th></tr></thead>
{_versions(runs, changes)}
</table></div>

{model_checks}
<p><a href="{REPOSITORY}">camera-qa-lab on GitHub</a></p>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.video.publish")
    parser.add_argument("--allure", type=Path, required=True, help="the allure program")
    parser.add_argument("--results", type=Path, default=RESULTS, help="where the run folders are")
    parser.add_argument("--out", type=Path, required=True, help="folder of the site")
    args = parser.parse_args(argv)

    runs = find_runs(args.results)
    if not runs:
        parser.error(f"no make hil runs in {args.results}")
    old, new = (read_series(args.results, f"loss_only_{name}") for name in ("old", "new"))
    checks = model.find_checks()
    changes = read_changes()
    for firmware in sorted({run.firmware for run in runs} - changes.keys()):
        print(f"no line about firmware {firmware} in {CHANGES.relative_to(ROOT)}")
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        list(pool.map(lambda run: write_report(run, args.allure, args.out), runs))
    for check in checks:
        model.write_report(check, args.out)
    shutil.copyfile(PICTURE, args.out / PICTURE.name)
    page = index_html(
        runs,
        old,
        new,
        changes,
        events.finding(events.last_run(), EVENTS_DATA),
        model.finding(model.last_four(), MODEL_DATA),
        model.table(checks, MODEL_DATA),
    )
    (args.out / "index.html").write_text(page, encoding="utf-8")
    count = f"runs: {len(runs)}, checks of the model: {len(checks)}"
    print(f"{count}, site: {args.out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
