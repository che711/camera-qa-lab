"""The release decision as one HTML file: the answer, the reason for it and the worst pictures.

    python -m stand.detection.page out/gate/<run>    # also out/hil/<run>, out/spoiled/<run>/<case>
    python -m stand.detection.page out/spoiled_chip/<run>/<case> --current out/hil/<run>/current

``make model-pc``, ``make model-chip`` and ``make model-camera`` write it by themselves, next to
``report.txt``. The page is made of the saved answers: no models, no boards and no server.

The worst pictures are those where the candidate makes more mistakes than the current model. A
mistake is a missed object or a false box, only of the classes that the rules look at. If two
pictures are equally bad, the first is the one where the current model was more certain of what the
candidate has lost.

The file holds the photos, so it opens without the network. They belong to their authors on Flickr:
do not publish such a file. With STAND_PICTURES=links it has only links to the COCO site: GitHub
Actions makes it this way, and so does ``make site``. Under every photo there is its license and a
link to its page on Flickr.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from html import escape
from http.client import HTTPException
from pathlib import Path
from typing import Any

from stand.detection import camera, changes, chip, coco, conditions, gate, metrics, model, run, sets
from stand.detection.metrics import DECISIVE, Box, Object, Picture

PAGE_FILE = "report.html"
WORST = 20
PICTURES = "STAND_PICTURES"  # the variable of the environment
LINKS = "links"

WAYS = {
    run.SCENARIO: "pictures from files, the models on the computer",
    chip.SCENARIO: "pictures from files, the models on the camera",
    camera.ON_CHIP: "pictures through the screen and the lens, the models on the camera",
}
# The name of a metric, its unit in the text, and what the number says.
METRICS = {
    gate.RECALL: ("Recall", "points", "how many of 100 objects are found"),
    gate.PRECISION: ("Precision", "points", "how many of 100 boxes are right"),
    gate.ALARMS: (
        "False alarms",
        "per 100 pictures",
        "how many false boxes 100 pictures without objects get",
    ),
}


# --- the answers -------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """What one model saw in one picture. Only the classes that the rules look at."""

    objects: list[Object]
    boxes: list[Box]  # from the most certain one
    hits: list[int | None]  # for every box, the number of the object that it found

    @property
    def missed(self) -> list[int]:
        return [n for n in range(len(self.objects)) if n not in self.hits]

    @property
    def false(self) -> int:
        return self.hits.count(None)

    @property
    def mistakes(self) -> int:
        return len(self.missed) + self.false


def answer(picture: Picture, classes: Iterable[str]) -> Answer:
    objects = [o for o in picture.objects if o.name in classes]
    boxes = sorted((b for b in picture.boxes if b.name in classes), key=lambda b: -b.score)
    return Answer(objects, boxes, metrics.match(boxes, objects, metrics.OVERLAP))


@dataclass(frozen=True)
class Pair:
    """The answers of both models to one picture."""

    dataset: str
    id: int
    current: Answer
    candidate: Answer

    @property
    def worse(self) -> int:
        """How many more mistakes the candidate makes. Below zero: fewer."""
        return self.candidate.mistakes - self.current.mistakes

    @cached_property
    def lost(self) -> float:
        """How certain the current model was of the objects that the candidate has lost."""
        gone = set(self.candidate.missed)
        both = zip(self.current.boxes, self.current.hits, strict=True)
        return sum(box.score for box, hit in both if hit in gone)


def pairs(
    dataset: str, classes: Iterable[str], current: Sequence[Picture], candidate: Sequence[Picture]
) -> list[Pair]:
    return [
        Pair(dataset, old.id, answer(old, classes), answer(new, classes))
        for old, new in zip(current, candidate, strict=True)
    ]


def worst(found: Iterable[Pair], number: int = WORST) -> list[Pair]:
    return sorted(found, key=lambda p: (-p.worse, -p.lost, -p.candidate.mistakes, p.id))[:number]


# --- the reason --------------------------------------------------------------


def number(value: float, sign: bool = True) -> str:
    """With a real minus and without the digits that say nothing."""
    value = round(value, 1) or 0.0  # not −0.0
    text = f"{value:+.1f}" if sign and value else f"{value:.1f}"
    return text.replace("-", "−")


def limit(check: dict[str, Any]) -> str:
    return f"{check['limit']:+g}".replace("-", "−")


def reasons(decision: dict[str, Any]) -> list[str]:
    """Why the decision is what it is. If the model is stopped, only what has stopped it."""
    lines = []
    for c in decision["checks"]:
        title, unit, _ = METRICS[c["metric"]]
        change, low, high = (number(c[key]) for key in ("change", "low", "high"))
        if c["decision"] == gate.BLOCK:
            best = low if c["metric"] == gate.ALARMS else high
            lines.append(
                f"{title}: {change} {unit}. Even at best it is {best}, and only {limit(c)} is "
                "allowed."
            )
        elif c["decision"] == gate.NOT_ENOUGH:
            lines.append(
                f"{title}: {change} {unit}. On other pictures it could be from {low} to {high}, "
                f"and the limit, {limit(c)}, is inside: these pictures are not enough to decide."
            )
    lines += [
        f"Small changes, {m['change']}: {m['lost_pct']} % of the certain boxes come or go, "
        f"only {m['limit']:g} % is allowed."
        for m in decision["metamorphic"]
        if m["decision"] != gate.PASS
    ]
    if lines:
        return lines
    for c in decision["checks"]:
        title, unit, _ = METRICS[c["metric"]]
        at_worst = c["high"] if c["metric"] == gate.ALARMS else c["low"]
        lines.append(
            f"{title}: {number(c['change'])} {unit}, at worst {number(at_worst)}. "
            f"{limit(c)} is allowed."
        )
    return lines


# --- the page ----------------------------------------------------------------

# The colours of the boxes are the same on every picture of the project: green and solid is the
# right answer, blue and dashed is the model. Whether a box is right is said by its label.
STYLE = """
:root { color-scheme: light dark; --page: #fff; --text: #191919; --muted: #666; --line: #e7e7e7;
  --mark: #257de0; --good: #0aac23; --bad: #dc3c3d; --warn: #fbb315; --link: #1b64be;
  --right: #16b34f; --model: #3d6bff; }
@media (prefers-color-scheme: dark) { :root { --page: #191919; --text: #efefef; --muted: #9c9c9c;
  --line: #303030; --mark: #338ced; --link: #84b9f3; } }
body { margin: 0 auto; max-width: 900px; padding: 32px 16px 48px; background: var(--page);
  color: var(--text); font: 15px/1.5 system-ui, sans-serif; }
h1 { font-size: 24px; margin: 0 0 16px; }
h2 { font-size: 19px; margin: 36px 0 8px; }
h3 { font-size: 15px; margin: 0; }
p, ul { margin: 0 0 12px; }
ul { padding-left: 20px; }
a { color: var(--link); }
.muted { color: var(--muted); }
.decision { font-size: 20px; font-weight: 600; margin-bottom: 8px; }
.badge::before { content: ""; display: inline-block; width: .55em; height: .55em;
  margin-right: .5em; border-radius: 50%; background: var(--warn); }
.badge.pass::before { background: var(--good); }
.badge.block::before { background: var(--bad); border-radius: 0; }
.scroll { overflow-x: auto; margin: 12px 0; }
table { border-collapse: collapse; font-variant-numeric: tabular-nums; }
th { text-align: left; font-weight: 400; color: var(--muted); }
th, td { padding: 8px 24px 8px 0; border-bottom: 1px solid var(--line); white-space: nowrap; }
td.n, th.n { text-align: right; }
.facts td, td:first-child { white-space: normal; }
.rule { padding: 14px 0 10px; border-bottom: 1px solid var(--line); }
.rule .head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 16px; }
.plot { position: relative; height: 24px; margin: 24px 0 26px; }
.plot div, .plot span { position: absolute; }
.axis { left: 0; right: 0; top: 12px; height: 1px; background: var(--line); }
.not-allowed { top: 0; bottom: 0; background: var(--line); }
.tick { top: 0; bottom: 0; width: 1px; background: var(--muted); }
.above, .below { font-size: 12px; line-height: 16px; color: var(--muted); white-space: nowrap; }
.above { bottom: 100%; } .below { top: 100%; }
.interval { top: 10px; height: 4px; border-radius: 2px; background: var(--mark); min-width: 2px; }
.dot { top: 7px; width: 10px; height: 10px; margin-left: -5px; border-radius: 50%;
  background: var(--mark); box-shadow: 0 0 0 2px var(--page); }
.legend { display: flex; flex-wrap: wrap; gap: 4px 20px; margin: 12px 0; font-size: 13px; }
.legend i { display: inline-block; width: 22px; height: 12px; margin-right: 6px;
  vertical-align: -1px; box-sizing: border-box; border: 3px solid var(--right); }
.legend i.model { border: 3px dashed var(--model); }
.picture { margin: 0; padding: 20px 0; border-bottom: 1px solid var(--line); }
.two { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 10px; }
.two svg { display: block; width: auto; height: auto; max-width: 100%; max-height: 420px;
  border-radius: 4px; }
.two b { font-weight: 600; }
.two ul { list-style: none; margin: 6px 0 0; padding: 0; font-size: 13px;
  font-variant-numeric: tabular-nums; }
rect { fill: none; stroke-width: 2; vector-effect: non-scaling-stroke; }
rect.right { stroke: var(--right); }
rect.model { stroke: var(--model); stroke-dasharray: 6 4; }
text { font: 600 9px system-ui, sans-serif; fill: #fff; stroke-width: 3; paint-order: stroke;
  stroke-linejoin: round; }
text.right { stroke: #0b6b2e; } text.model { stroke: #1f3fae; }
@media (max-width: 560px) { body { font-size: 14px; } .two { grid-template-columns: 1fr; }
  th, td { padding-right: 14px; } }
"""


def badge(decision: str) -> str:
    kind = {gate.PASS: "pass", gate.BLOCK: "block"}.get(decision, "unknown")
    return f'<span class="badge {kind}">{escape(decision)}</span>'


def plot(check: dict[str, Any]) -> str:
    """The interval of the change on its own scale, with zero and the limit."""
    edge, low, high = check["limit"], check["low"], check["high"]
    left, right = min(low, edge, 0.0), max(high, edge, 0.0)
    room = 0.12 * (right - left)
    left, right = left - room, right + room

    def at(value: float) -> float:
        return round(100 * (value - left) / (right - left), 2)

    def label(place: str, value: float, text: str) -> str:
        # Near the right end the text goes to the left of its line, so that it stays on the page.
        side = f"right:{100 - at(value):.2f}%" if at(value) > 70 else f"left:{at(value)}%"
        return f'<span class="{place}" style="{side}">{text}</span>'

    zone = f"left:0;width:{at(edge)}%" if edge < 0 else f"left:{at(edge)}%;right:0"
    title = f"change {number(check['change'])}, interval from {number(low)} to {number(high)}"
    return (
        f'<div class="plot" role="img" aria-label="{title}, limit {limit(check)}" title="{title}">'
        f'<div class="not-allowed" style="{zone}"></div><div class="axis"></div>'
        f'<div class="tick" style="left:{at(edge)}%"></div>'
        f'<div class="tick" style="left:{at(0)}%"></div>'
        f'<div class="interval" style="left:{at(low)}%;width:{at(high) - at(low):.2f}%"></div>'
        f'<div class="dot" style="left:{at(check["change"])}%"></div>'
        f"{label('above', edge, f'limit {limit(check)}')}{label('below', 0, '0, no change')}</div>"
    )


def rule(check: dict[str, Any]) -> str:
    title, unit, meaning = METRICS[check["metric"]]
    names = " and ".join(check["classes"]) if len(check["classes"]) < 3 else "all four classes"
    return f"""<div class="rule">
<div class="head"><h3>{title}</h3>{badge(check["decision"])}</div>
<div class="muted">{meaning}; {names}, {escape(check["dataset"])}</div>
{plot(check)}
<div>{number(check["current"], False)} → {number(check["candidate"], False)}:
<b>{number(check["change"])}</b> {unit}, interval from {number(check["low"])} to
{number(check["high"])}</div>
</div>"""


def steadiness(rows: Sequence[dict[str, Any]]) -> str:
    if not rows:
        return ""
    lines = "".join(
        f'<tr><td>{escape(m["change"])}</td><td class="n">{m["certain_boxes"]}</td>'
        f'<td class="n">{m["lost"]}</td><td class="n">{m["lost_pct"]} %</td>'
        f'<td class="n">{m["limit"]:g} %</td><td>{badge(m["decision"])}</td></tr>'
        for m in rows
    )
    return f"""<h2>Small changes of a picture</h2>
<p>A mirror or a bit of light must not change the answer. A certain box that comes or goes is
counted.</p>
<div class="scroll"><table><thead><tr><th>Change</th><th class="n">Certain boxes</th>
<th class="n">Come or go</th><th class="n">Share</th><th class="n">Limit</th><th></th></tr></thead>
<tbody>{lines}</tbody></table></div>"""


def share(count: metrics.Count) -> str:
    return "—" if count.recall_pct is None else f"{count.recall_pct:.1f} %"


def losses(current: Sequence[Picture], candidate: Sequence[Picture], plan: changes.Plan) -> str:
    """The recall by class and by size: where the change comes from."""
    rows = [
        (name, metrics.count(current, [name]), metrics.count(candidate, [name]))
        for name in metrics.CLASSES
    ]
    sizes = [conditions.by_size(pictures, plan) for pictures in (current, candidate)]
    rows += [
        (f"{' and '.join(DECISIVE)}, {size}", *(s[size] for s in sizes))
        for size in conditions.SIZES
    ]
    lines = "".join(
        f'<tr><td>{title}</td><td class="n">{old.objects}</td><td class="n">{share(old)}</td>'
        f'<td class="n">{share(new)}</td>'
        f'<td class="n">{number(new.recall_pct - old.recall_pct)}</td></tr>'
        for title, old, new in rows
        if old.recall_pct is not None and new.recall_pct is not None
    )
    return f"""<h2>Where objects are lost</h2>
<p>How many objects of every kind are found. There are too few cats and dogs to decide by them.
A small object has a side under {plan.small_below:g} px, a large one {plan.large_from:g} px and
more.</p>
<div class="scroll"><table><thead><tr><th></th><th class="n">Objects</th>
<th class="n">Current</th><th class="n">Candidate</th><th class="n">Change</th></tr>
</thead><tbody>{lines}</tbody></table></div>"""


@dataclass(frozen=True)
class Photo:
    """The picture as the model got it: its size, and the file itself or a link to the original."""

    width: int
    height: int
    source: str


def photo(dataset: str, sample: sets.Sample, size: tuple[int, int], links: bool = False) -> Photo:
    link = coco.SOURCE.format(sample.id)
    if links or os.environ.get(PICTURES) == LINKS:
        return Photo(*size, link)
    try:
        data = coco.original(f"{dataset}-{sample.id}", sample.sha256, sets.folder(dataset))
        text = base64.b64encode(coco.for_screen(data)).decode()
    except (OSError, HTTPException, RuntimeError) as e:  # the decision is more than a picture
        print(f"picture {sample.id} is only a link in the report: {e}", file=sys.stderr)
        return Photo(*size, link)
    return Photo(*size, f"data:image/jpeg;base64,{text}")


def drawn(a: Answer, shown: Photo, name: str) -> str:
    """The picture with both kinds of boxes. ``name`` is of the picture that is already there."""

    def box(kind: str, what: Object, code: str) -> str:
        left, top, right, bottom = what.box
        y = top + 10 if kind == "right" else bottom - 4  # the labels of a good pair do not collide
        x, y = min(max(left + 3, 3), shown.width - 18), min(max(y, 10), shown.height - 3)
        return (
            f'<rect class="{kind}" x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" '
            f'height="{bottom - top:.1f}"/>'
            f'<text class="{kind}" x="{x:.1f}" y="{y:.1f}">{code}</text>'
        )

    boxes = [box("right", o, f"O{n}") for n, o in enumerate(a.objects, 1)]
    boxes += [box("model", b, f"M{n}") for n, b in enumerate(a.boxes, 1)]
    size = f"0 0 {shown.width} {shown.height}"
    return f'<svg viewBox="{size}"><use href="#{name}"/>{"".join(boxes)}</svg>'


def described(a: Answer) -> str:
    """Every box and every missed object, by the codes on the picture."""
    lines = [
        f"M{n} {escape(b.name)} {b.score:.2f}: {'false' if hit is None else f'found O{hit + 1}'}"
        for n, (b, hit) in enumerate(zip(a.boxes, a.hits, strict=True), 1)
    ]
    lines += [f"O{n + 1} {escape(a.objects[n].name)}: missed" for n in a.missed]
    return "".join(f"<li>{line}</li>" for line in lines or ["no boxes"])


def total(a: Answer) -> str:
    found = f"{len(a.objects) - len(a.missed)} of {len(a.objects)} found, " if a.objects else ""
    return f"{found}{a.false} false"


def compared(p: Pair) -> str:
    """In words, how the candidate differs."""
    if not p.worse:
        return "as many mistakes as the current model"
    word = "mistake" if abs(p.worse) == 1 else "mistakes"
    return f"{abs(p.worse)} {word} {'more' if p.worse > 0 else 'fewer'} than the current model"


def card(place: int, p: Pair, shown: Photo, source: sets.Source) -> str:
    name = f"p{p.id}"
    sides = "".join(
        f"<div>{drawn(a, shown, name)}"
        f"<ul><li><b>{role}</b>: {total(a)}</li>{described(a)}</ul></div>"
        for role, a in ((model.CURRENT, p.current), (model.CANDIDATE, p.candidate))
    )
    return f"""<section class="picture">
<svg width="0" height="0" style="position:absolute"><defs><image id="{name}" width="{shown.width}"
height="{shown.height}" preserveAspectRatio="none" href="{escape(shown.source)}"/></defs></svg>
<h3>{place}. {compared(p)}</h3>
<div class="muted">{escape(p.dataset)}, COCO {p.id} ·
<a href="{escape(source.terms)}">{escape(source.license)}</a> ·
<a href="{escape(source.page)}">source on Flickr</a></div>
<div class="two">{sides}</div>
</section>"""


def gallery(found: Sequence[Pair], cards: Sequence[str], scenario: str) -> str:
    more, fewer = sum(p.worse > 0 for p in found), sum(p.worse < 0 for p in found)
    text = (
        f"The candidate makes more mistakes than the current model on {more} of {len(found)} "
        f"pictures, fewer on {fewer}. A mistake is a missed object or a false box."
    )
    if scenario == camera.ON_CHIP:
        text += (
            " The pictures are shown as they were sent to the screen, not as the camera saw them."
        )
    return f"""<h2>The worst pictures</h2>
<p>{text}</p>
<p class="muted">The photos belong to their authors on Flickr, the licenses are as COCO has them. If
a link opens no photo, the author has removed or hidden it.</p>
<div class="legend"><span><i></i>O1, O2 … the right answer</span>
<span><i class="model"></i>M1, M2 … the model, the most certain box first</span></div>
{"".join(cards)}"""


def html(
    decision: dict[str, Any],
    facts: dict[str, Any],
    found: Sequence[Pair],
    cards: Sequence[str],
    where_lost: str,
) -> str:
    """``facts``: run.json of the candidate."""
    versions = [metrics.version({"model": m}) for m in decision["models"].values()]
    same = " Both are the same file: any difference comes from the stand."
    same = same if len(set(versions)) == 1 else ""
    firmware = f", firmware {facts['firmware']['version']}" if "firmware" in facts else ""
    lines = "".join(f"<li>{escape(line)}</li>" for line in reasons(decision))
    rules = "".join(rule(c) for c in decision["checks"])
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(decision["decision"])}: {escape(versions[1])}</title>
<style>{STYLE}</style>
</head>
<body>
<h1>May the new model go to the camera?</h1>
<div class="decision">{badge(decision["decision"])}</div>
<ul>{lines}</ul>
<div class="scroll"><table class="facts"><tbody>
<tr><th>candidate</th><td>{escape(versions[1])}</td></tr>
<tr><th>current</th><td>{escape(versions[0])}</td></tr>
<tr><th>checked</th><td>{WAYS[decision["scenario"]]}{escape(firmware)}</td></tr>
<tr><th>started</th><td>{escape(facts["run_id"].replace("T", " ").replace("Z", " UTC"))}</td></tr>
</tbody></table></div>
<p class="muted">The candidate is compared with the current model on the same pictures.{same}</p>

<h2>The rules</h2>
<p>The dot is the measured change, the bar is where it could be on other pictures. If the bar is
clear of the grey zone, the rule is passed; if it is all inside, the model is stopped; if it is on
the edge, there is not enough data.</p>
{rules}
{steadiness(decision["metamorphic"])}
{where_lost}
{gallery(found, cards, decision["scenario"])}
</body>
</html>
"""


def write(
    decision: dict[str, Any], folders: dict[str, Path], out: Path, links: bool = False
) -> Path:
    """``folders``: role → where the answers of this model are, as for ``gate.judge``.

    With ``links`` the page has no copies of the photos, whatever STAND_PICTURES says.
    """
    scenario = decision["scenario"]
    classes: dict[str, set[str]] = {}
    for c in decision["checks"]:
        classes.setdefault(c["dataset"], set()).update(c["classes"])
    found, sizes, samples, where_lost, facts = [], {}, {}, "", {}
    for dataset, names in classes.items():
        runs = [metrics.find(folders[role], dataset, scenario) for role in model.ROLES]
        (_, current), (last, candidate) = map(metrics.load, runs)
        facts = facts or last  # of the first set: that is when the check started
        found += pairs(dataset, names, current, candidate)
        samples |= {(dataset, s.id): s for s in sets.read(dataset)}
        with (runs[1] / run.PREDICTIONS_FILE).open(encoding="utf-8") as lines:
            answers = map(json.loads, lines)
            sizes |= {(dataset, a["id"]): (a["width"], a["height"]) for a in answers}
        if not metrics.is_empty(current):
            where_lost += losses(current, candidate, changes.read())
    cards, sources = [], sets.sources()
    for place, p in enumerate(worst(found), 1):
        key = p.dataset, p.id
        shown = photo(p.dataset, samples[key], sizes[key], links)
        cards.append(card(place, p, shown, sources[p.id]))
    path = out / PAGE_FILE
    path.write_text(html(decision, facts, found, cards, where_lost), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The release decision as an HTML page")
    parser.add_argument("run", type=Path, help="folder with decision.json")
    parser.add_argument("--current", type=Path, help="answers of the current model, if not there")
    args = parser.parse_args(argv)
    inside = args.run / model.CANDIDATE
    beside = [args.run / model.CURRENT, args.run.parent / model.CURRENT]  # the second: out/spoiled
    folders = {
        model.CURRENT: args.current or next((f for f in beside if f.is_dir()), beside[0]),
        model.CANDIDATE: inside if inside.is_dir() else args.run,
    }
    try:
        print(write(gate.load(args.run), folders, args.run))
    except (OSError, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
