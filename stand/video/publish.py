"""The site with all recorded ``make hil`` runs: ``make site``. GitHub Actions puts it on Pages.

One page lists the runs, and every run has its own Allure report. Only what is in git gets there.
A run can have ``note.txt`` in its folder: a line that explains an unusual result.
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
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from stand.common.results import METRICS_FILE, read_metrics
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
NOTE_FILE = "note.txt"
STRIP_WIDTH, STRIP_HEIGHT = 220, 24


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


# --- the list of runs --------------------------------------------------------

STYLE = """
:root { color-scheme: light dark; --page: #fff; --text: #191919; --muted: #666; --line: #e7e7e7;
  --mark: #257de0; --good: #0aac23; --bad: #dc3c3d; --warn: #fbb315; --link: #1b64be; }
@media (prefers-color-scheme: dark) { :root { --page: #191919; --text: #efefef; --muted: #9c9c9c;
  --line: #303030; --mark: #338ced; --link: #84b9f3; } }
body { margin: 0 auto; max-width: 1080px; padding: 32px 16px 48px; background: var(--page);
  color: var(--text); font: 15px/1.5 system-ui, sans-serif; }
h1 { font-size: 24px; margin: 0 0 8px; }
p { max-width: 70ch; margin: 0 0 12px; }
a { color: var(--link); }
.scroll { overflow-x: auto; margin: 24px 0; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th { text-align: left; font-weight: 400; color: var(--muted); }
th, td { padding: 10px 16px 10px 0; border-bottom: 1px solid var(--line); vertical-align: top;
  white-space: nowrap; }
td.note { white-space: normal; padding-top: 0; color: var(--muted); }
tr.noted td { border-bottom: 0; }
.muted { color: var(--muted); }
.links { font-size: 13px; }
.links a { margin-right: 12px; }
.badge::before { content: ""; display: inline-block; width: 8px; height: 8px; margin-right: 8px;
  border-radius: 50%; background: var(--warn); }
.badge.passed::before { background: var(--good); }
.badge.failed::before { background: var(--bad); border-radius: 0; }
svg { display: block; }
svg .axis { stroke: var(--line); }
svg .limit { stroke: var(--muted); stroke-width: 1.5; stroke-dasharray: 6 4; }
svg .repeat { fill: var(--page); stroke: var(--mark); stroke-width: 2; }
svg .middle { fill: var(--mark); }
"""


def _strip(run: Run, longest_ms: float) -> str:
    """Three pauses as dots on a line, the middle one filled, and the limit."""

    def x(ms: float) -> float:
        return round(8 + ms / longest_ms * (STRIP_WIDTH - 16), 1)

    y = STRIP_HEIGHT / 2
    middle = typical_pause_ms(run.pauses_ms)
    others = list(run.pauses_ms)
    others.remove(middle)
    # The small ones on top: a pause next to the middle one stays visible.
    dots = [f'<circle class="middle" cx="{x(middle)}" cy="{y}" r="7"/>']
    dots += [f'<circle class="repeat" cx="{x(ms)}" cy="{y}" r="3"/>' for ms in others]
    label = f"pauses {_seconds(run.pauses_ms)} s, limit {MAX_PAUSE_MS / 1000:.2f} s"
    return (
        f'<svg width="{STRIP_WIDTH}" height="{STRIP_HEIGHT}" role="img" aria-label="{label}">'
        f"<title>{label}</title>"
        f'<path class="axis" d="M{x(0)} {y}H{x(longest_ms)}"/>'
        f'<path class="limit" d="M{x(MAX_PAUSE_MS)} 0V{STRIP_HEIGHT}"/>{"".join(dots)}</svg>'
    )


def _seconds(values_ms: list[float]) -> str:
    return ", ".join(f"{ms / 1000:.2f}" for ms in values_ms)


def _row(run: Run, longest_ms: float) -> str:
    tests = "1 test" if run.tests == 1 else f"{run.tests} tests"
    noted = ' class="noted"' if run.note else ""
    row = (
        f'<tr{noted}><td>{run.time}<div class="links">'
        f'<a href="{escape(run.page)}">Allure report</a>'
        f'<a href="{DATA}/{escape(run.folder.name)}">raw data</a></div></td>'
        f"<td>{escape(run.version.removeprefix('p4-camera-'))}</td>"
        f'<td><span class="badge {run.verdict}">{run.verdict}</span> '
        f'<span class="muted">{tests}</span></td>'
        f"<td>{_seconds(run.pauses_ms)}</td>"
        f"<td><b>{typical_pause_ms(run.pauses_ms) / 1000:.2f}</b></td>"
        f"<td>{_strip(run, longest_ms)}</td>"
        f'<td class="muted">{_seconds(run.clean_ms)}</td></tr>'
    )
    if run.note:
        row += f'<tr><td class="note" colspan="7">{escape(run.note)}</td></tr>'
    return row


def index_html(runs: list[Run]) -> str:
    limit = f"{MAX_PAUSE_MS / 1000:.1f}"
    longest = max([MAX_PAUSE_MS * 1.3, *(ms for run in runs for ms in run.pauses_ms)])
    rows = "\n".join(_row(run, longest) for run in runs)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>camera-qa-lab: firmware tests on the camera</title>
<style>{STYLE}</style>
</head>
<body>
<h1>Firmware tests on the camera</h1>
<p>Every row is one <code>make hil</code> run on a real ESP32-P4 camera. The network loses 2 % of
packets, the stand watches the video three times and finds the longest pause of each. The firmware
passes if the middle one of the three is not longer than {limit} s.</p>
<p class="muted">The filled dot is the middle pause, the dashed line is the limit. “No loss” is the
same video with no packet loss, before and after: long pauses there mean that the Wi-Fi is to blame,
not the firmware. Since version 1.2.3 a run also checks settings, update and restart.</p>
<div class="scroll"><table>
<thead><tr><th>Run, UTC</th><th>Firmware</th><th>Answer</th><th>Longest pauses, s</th>
<th>Middle</th><th>Limit {limit} s</th><th>No loss, s</th></tr></thead>
<tbody>
{rows}
</tbody></table></div>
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
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        list(pool.map(lambda run: write_report(run, args.allure, args.out), runs))
    (args.out / "index.html").write_text(index_html(runs), encoding="utf-8")
    print(f"runs: {len(runs)}, site: {args.out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
