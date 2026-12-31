"""What the reports of ``make hil`` show: steps, the pauses next to the limit and a chart of them.

The numbers themselves live in ``metrics.jsonl``, Allure only shows them.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from html import escape
from pathlib import Path

import allure

log = logging.getLogger(__name__)

ALLURE_DIR = "allure"  # in the run folder, next to metrics.jsonl
ROOT = Path(__file__).resolve().parents[2]

WIDTH, LABELS, RIGHT = 720, 200, 60
TOP, ROW, BAR = 40, 36, 18


@contextmanager
def step(text: str) -> Iterator[None]:
    """A step of the test, both in Allure and in the log: Jenkins shows only the log."""
    log.info("step: %s", text)
    try:
        with allure.step(text):
            yield
    except Exception:
        log.error("failed: %s", text)
        raise


def _ticks(top_s: float) -> list[float]:
    """Round marks of the axis from zero to at least ``top_s``, ten steps at most."""
    step = next((s for s in (0.5, 1, 2, 5, 10) if top_s / s <= 10), 60)
    marks = [0.0]
    while marks[-1] < top_s:
        marks.append(marks[-1] + step)
    return marks


def pauses_svg(
    pauses_ms: Sequence[tuple[str, float]], limit_ms: float, axis: str = "longest pause, s"
) -> str:
    """Bars with the longest pause of every recording and a dashed line of the limit."""
    limit_s = limit_ms / 1000
    marks = _ticks(max(limit_s * 1.3, *(ms / 1000 for _, ms in pauses_ms)))
    scale = (WIDTH - LABELS - RIGHT) / marks[-1]
    bottom = TOP + ROW * len(pauses_ms)

    def x(seconds: float) -> float:
        return round(LABELS + seconds * scale, 1)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {bottom + 48}" '
        f'width="{WIDTH}" height="{bottom + 48}" '
        'font-family="system-ui, sans-serif" font-size="13" fill="#191919">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
    ]
    for mark in marks:
        color = "#c2c2c2" if mark == 0 else "#e7e7e7"
        parts.append(f'<path d="M{x(mark)} {TOP}V{bottom}" stroke="{color}"/>')
        parts.append(
            f'<text x="{x(mark)}" y="{bottom + 18}" text-anchor="middle" fill="#666666">'
            f"{mark:g}</text>"
        )
    parts.append(
        f'<text x="{x(marks[-1] / 2)}" y="{bottom + 38}" text-anchor="middle" fill="#666666">'
        f"{escape(axis)}</text>"
    )
    for i, (name, ms) in enumerate(pauses_ms):
        middle = TOP + ROW * i + ROW / 2
        end, r = x(ms / 1000), min(4, ms / 1000 * scale)
        parts.append(
            f'<text x="{LABELS - 12}" y="{middle + 4.5}" text-anchor="end">{escape(name)}</text>'
        )
        if ms > 0:
            parts.append(
                f'<path d="M{LABELS} {middle - BAR / 2}H{end - r}q{r} 0 {r} {r}v{BAR - 2 * r}'
                f'q0 {r} {-r} {r}H{LABELS}z" fill="#257de0"/>'
            )
    parts.append(
        f'<path d="M{x(limit_s)} {TOP - 8}V{bottom}" stroke="#666666" stroke-width="1.5" '
        'stroke-dasharray="6 4"/>'
        f'<text x="{x(limit_s)}" y="{TOP - 14}" text-anchor="middle">limit {limit_s:.2f}</text>'
    )
    # The numbers come last, on a white plate: a bar can end right at the line of the limit.
    for i, (_, ms) in enumerate(pauses_ms):
        middle = TOP + ROW * i + ROW / 2
        end = x(ms / 1000)
        parts.append(
            f'<rect x="{end + 4}" y="{middle - 9}" width="34" height="18" fill="#ffffff"/>'
            f'<text x="{end + 8}" y="{middle + 4.5}">{ms / 1000:.2f}</text>'
        )
    return "\n".join([*parts, "</svg>"])


# --- copying to the run folder -----------------------------------------------


def without_private(text: str) -> str:
    """Error texts hold full paths and addresses of the boards, junit.xml the computer's name."""
    text = re.sub(r' hostname="[^"]*"', "", text)
    text = text.replace(f"{ROOT}/", "").replace(str(Path.home()), "~")
    return re.sub(r"\b\d{1,3}(\.\d{1,3}){3}\b", "<address>", text)


def copy_allure(source: Path, target: Path) -> None:
    """Copies the Allure data without the name of the computer, home paths and addresses.

    Run folders are committed, and the repository is public.
    """
    target.mkdir()
    for path in sorted(source.iterdir()):
        if path.suffix not in (".json", ".txt"):
            shutil.copyfile(path, target / path.name)
            continue
        text = without_private(path.read_text(encoding="utf-8"))
        if path.suffix == ".txt":  # the log of a test
            (target / path.name).write_text(text, encoding="utf-8")
            continue
        data = json.loads(text)
        if "labels" in data:
            data["labels"] = [x for x in data["labels"] if x["name"] not in ("host", "thread")]
        text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
        (target / path.name).write_text(text, encoding="utf-8")
