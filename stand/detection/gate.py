"""Decides whether the candidate may replace the current model on the camera.

    make model-pc                                          # both models from models.yaml, 3 minutes
    python -m stand.detection.gate --candidate new.onnx    # another file as the candidate
    python -m stand.detection.gate --saved out/gate/<run>  # decide again, without the models

The candidate is released if two things are true, only then the exit code is 0:

* it is not worse than the current model by the rules from ``scenarios/detection/gate.yaml``. The
  three decisions are explained there;
* small changes of a picture do not change its answer, see ``stand.detection.metamorphic``.

Recall in the dark, in motion and after strong compression is shown too, but decides nothing.

The interval of a change comes from the bootstrap: as many pictures as there are in the set are
drawn from it at random, so that some come twice and some do not come at all, and the change is
counted on them. After 10 000 draws the middle 95 % of the results are the interval. Whole pictures
are drawn and not single objects: objects of one picture are often found or missed together.

A run is a folder in ``out/gate``: the answers of both models, ``decision.json``, ``report.txt``
with the same text as on the screen, and ``report.html`` with the worst pictures, see ``page.py``.
If MLflow runs on this computer, the check goes there too, see ``history.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from stand.common.results import METRICS_FILE, new_run_id, stand_commit
from stand.detection import changes, conditions, metamorphic, metrics, model, run, sets
from stand.detection.metrics import Count, Picture

RULES = sets.LISTS / "gate.yaml"
RUNS = Path("out/gate")
DECISION_FILE, REPORT_FILE = "decision.json", "report.txt"

PASS, BLOCK, NOT_ENOUGH = "PASS", "BLOCK", "NOT ENOUGH DATA"
RECALL, PRECISION = "recall_pct", "precision_pct"
ALARMS = "false_alarms_per_100_images"
FIELDS = {  # what a rule consists of depends on its metric
    RECALL: {"where", "dataset", "metric", "classes", "max_drop_pp", "confidence"},
    PRECISION: {"where", "dataset", "metric", "classes", "max_drop_pp", "confidence"},
    ALARMS: {"where", "dataset", "metric", "max_increase", "confidence"},
}
COMPUTER, CAMERA = PLACES = ("computer", "camera")  # where a rule is applied

DRAWS = 10_000
SEED = 0  # the same answers always give the same interval


@dataclass(frozen=True)
class Rule:
    name: str
    dataset: str
    metric: str
    classes: tuple[str, ...]
    limit: float  # the worst allowed change: −3 for a share, +3 for false alarms
    confidence: float


@dataclass(frozen=True)
class Check:
    """What one rule has shown. ``change`` is the candidate minus the current model."""

    rule: str
    dataset: str
    metric: str
    classes: tuple[str, ...]
    current: float
    candidate: float
    change: float
    low: float
    high: float
    limit: float
    decision: str


def read(path: Path = RULES, where: str = COMPUTER) -> list[Rule]:
    """The rules for this place. A mistake in the file must not switch a rule off, so nothing is
    guessed, and the rules for the other place are checked too."""

    def positive(value: Any) -> bool:
        return isinstance(value, int | float) and not isinstance(value, bool) and value > 0

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise RuntimeError(f"{path}: no rules")
    rules = []
    for name, fields in raw.items():
        title = f"{path}: {name}"
        metric = fields.get("metric") if isinstance(fields, dict) else None
        if metric not in FIELDS:
            raise RuntimeError(f"{title}: metric must be one of {', '.join(FIELDS)}")
        if set(fields) != FIELDS[metric]:
            raise RuntimeError(f"{title}: expected exactly {', '.join(sorted(FIELDS[metric]))}")
        if fields["where"] not in PLACES:
            raise RuntimeError(f"{title}: where must be {' or '.join(PLACES)}")
        classes = tuple(fields.get("classes", metrics.CLASSES))
        if not classes or not set(classes) <= set(metrics.CLASSES):
            raise RuntimeError(f"{title}: classes must be from {', '.join(metrics.CLASSES)}")
        limit = fields["max_increase" if metric == ALARMS else "max_drop_pp"]
        if not positive(limit):
            raise RuntimeError(f"{title}: the limit must be a number above 0, got {limit}")
        confidence = fields["confidence"]
        if not positive(confidence) or confidence >= 1:
            raise RuntimeError(f"{title}: confidence must be between 0 and 1, got {confidence}")
        if not sets.list_file(fields["dataset"]).exists():
            raise RuntimeError(f"{title}: no set {fields['dataset']}")
        signed = limit if metric == ALARMS else -limit
        if fields["where"] == where:
            rules.append(Rule(name, fields["dataset"], metric, classes, signed, confidence))
    if not rules:
        raise RuntimeError(f"{path}: no rules for the {where}")
    return rules


def parts(metric: str, counts: Sequence[Count]) -> np.ndarray:
    """What the metric is a share of: the upper row is divided by the lower one, both are summed
    over the pictures first. A column is one picture."""
    pairs = {
        RECALL: lambda c: (c.found, c.objects),
        PRECISION: lambda c: (c.found, c.boxes),
        ALARMS: lambda c: (c.boxes, 1),
    }
    return np.array([pairs[metric](c) for c in counts]).T


def value(sums: np.ndarray) -> float:
    """Per cent, or false alarms per 100 pictures. A model without a single box has a precision of
    0: nothing is known about its boxes, and that is not a reason to release it."""
    part, whole = sums
    return 100 * part / whole if whole else 0.0


def interval(old: np.ndarray, new: np.ndarray, confidence: float) -> tuple[float, float]:
    """Between which values the change from ``old`` to ``new`` lies. Both come from ``parts``.

    The two models are always counted on the same drawn pictures.
    """
    random = np.random.default_rng(SEED)
    both = np.concatenate([old, new])
    changes = np.empty(DRAWS)
    for n in range(DRAWS):
        sums = both[:, random.integers(both.shape[1], size=both.shape[1])].sum(axis=1)
        changes[n] = value(sums[2:]) - value(sums[:2])
    tail = (1 - confidence) / 2
    low, high = np.quantile(changes, [tail, 1 - tail])
    return float(low), float(high)


def decide(low: float, high: float, limit: float, more_is_better: bool) -> str:
    if not more_is_better:
        low, high, limit = -high, -low, -limit
    if low > limit:
        return PASS
    return BLOCK if high < limit else NOT_ENOUGH


def compare(rule: Rule, current: Sequence[Picture], candidate: Sequence[Picture]) -> Check:
    """Applies a rule to the answers of the two models on the same pictures."""
    counts = [
        [metrics.count([p], rule.classes) for p in pictures] for pictures in (current, candidate)
    ]
    objects = any(c.objects for c in counts[0])
    if rule.metric == ALARMS and objects:
        raise RuntimeError(f"{rule.name}: {rule.dataset} is not a set without objects")
    if rule.metric != ALARMS and not objects:
        raise RuntimeError(f"{rule.name}: {rule.dataset} has nothing to find")
    old, new = (parts(rule.metric, c) for c in counts)
    if not old[1].any():  # against a precision of 0 any candidate would look good
        raise RuntimeError(f"{rule.name}: the current model has no boxes, nothing to compare with")
    low, high = interval(old, new, rule.confidence)
    before, after = (value(x.sum(axis=1)) for x in (old, new))
    return Check(
        rule.name,
        rule.dataset,
        rule.metric,
        rule.classes,
        *(round(float(v), 2) for v in (before, after, after - before, low, high)),
        rule.limit,
        decide(low, high, rule.limit, rule.metric != ALARMS),
    )


def together(checks: Sequence[Check], steady: Sequence[metamorphic.Check] = ()) -> str:
    """One failed rule or one failed metamorphic check is enough to stop the model."""
    decisions = {c.decision for c in checks} | {BLOCK for s in steady if not s.passed}
    return next((d for d in (BLOCK, NOT_ENOUGH) if d in decisions), PASS)


def judge(
    folders: dict[str, Path],
    rules: Sequence[Rule],
    out: Path,
    steady: Sequence[metamorphic.Check] = (),
    scenario: str = run.SCENARIO,
) -> dict[str, Any]:
    """Counts the saved answers of both models, decides and writes decision.json to ``out``.

    ``folders``: role → where the answers of this model are. ``steady``: how well the candidate
    keeps its answer on changed pictures. ``scenario``: which of the runs in the folders to take.
    """
    models, pictures = {}, {}
    for dataset in dict.fromkeys(rule.dataset for rule in rules):
        for role in model.ROLES:
            facts, answers, _ = metrics.save(metrics.find(folders[role], dataset, scenario))
            if models.setdefault(role, facts["model"]) != facts["model"]:
                raise RuntimeError(f"{folders[role]}: runs of different models")
            pictures[role, dataset] = answers
    checks = [
        compare(r, *(pictures[role, r.dataset] for role in (model.CURRENT, model.CANDIDATE)))
        for r in rules
    ]
    decision = {
        "decision": together(checks, steady),
        "commit": stand_commit(),
        "scenario": scenario,
        "models": models,
        "checks": [asdict(c) for c in checks],
        "metamorphic": [
            {
                "change": s.name,
                "certain_boxes": s.sure,
                "lost": len(s.lost),
                "lost_pct": round(s.lost_pct, 2),
                "limit": s.limit,
                "decision": PASS if s.passed else BLOCK,
            }
            for s in steady
        ],
    }
    text = json.dumps(decision, indent=2) + "\n"
    (out / DECISION_FILE).write_text(text, encoding="utf-8")
    return decision


def load(folder: Path) -> dict[str, Any]:
    """The saved decision. The first ones were written without some of the fields."""
    decision = json.loads((folder / DECISION_FILE).read_text(encoding="utf-8"))
    return {"scenario": run.SCENARIO, "metamorphic": []} | decision


def ask(path: Path, rules: Sequence[Rule], folder: Path) -> None:
    """Runs a model on all the sets that the rules need. The answers go to ``folder``."""
    for dataset in dict.fromkeys(rule.dataset for rule in rules):
        print(f"\n{folder.name}, {dataset}")
        run.run(path, dataset, folder)


def look(path: Path, plan: changes.Plan, folder: Path, changed: Sequence[changes.Change]) -> None:
    """Runs a model on the changed pictures."""
    for change in changed:
        print(f"\n{folder.name}, {plan.dataset}, {change.name}")
        run.run(path, plan.dataset, folder, change)


def report(decision: dict[str, Any], tables: Sequence[str] = ()) -> str:
    """``tables`` go between the rules and the decision."""
    lines = [f"{role:10} {metrics.version({'model': m})}" for role, m in decision["models"].items()]
    for c in decision["checks"]:
        lines += [
            f"\n{c['rule']}: {c['metric']} on {c['dataset']}, {' + '.join(c['classes'])}",
            f"  current {c['current']:.2f}, candidate {c['candidate']:.2f}",
            f"  change {c['change']:+.2f}, interval from {c['low']:+.2f} to {c['high']:+.2f}, "
            f"limit {c['limit']:+.2f}",
            f"  {c['decision']}",
        ]
    lines += [f"\n{table}" for table in tables]
    return "\n".join([*lines, f"\nDecision: {decision['decision']}"])


def same_model(folders: dict[str, Path], dataset: str) -> bool:
    """Until there is a new model, the candidate is the current one."""
    runs = [metrics.load(metrics.find(folder, dataset))[0] for folder in folders.values()]
    return len({r["model"]["sha256"] for r in runs}) == 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decide whether a new model may be released")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--candidate", type=Path, help="ONNX file instead of the one in models.yaml"
    )
    source.add_argument("--saved", type=Path, help="folder from out/gate: decide by its answers")
    args = parser.parse_args(argv)
    from stand.detection import history, page  # here, not at the top: they need this module itself

    try:
        rules, plan = read(), changes.read()
        folder = args.saved or RUNS / new_run_id().replace(":", "-")
        folders = {role: folder / role for role in model.ROLES}
        if not args.saved:  # the candidate first: a wrong file is seen at once
            candidate = args.candidate or model.fetch(model.CANDIDATE)
            current = model.fetch(model.CURRENT)
            ask(candidate, rules, folders[model.CANDIDATE])
            ask(current, rules, folders[model.CURRENT])
            steady_changes = [c for c, _ in plan.metamorphic]
            look(candidate, plan, folders[model.CANDIDATE], [*steady_changes, *plan.conditions])
            if not same_model(folders, plan.dataset):
                look(current, plan, folders[model.CURRENT], plan.conditions)
        for where in folders.values():  # with --saved the numbers are already there
            (where / METRICS_FILE).unlink(missing_ok=True)
        steady = metamorphic.check(folders[model.CANDIDATE], plan)
        decision = judge(folders, rules, folder, steady)
        roles = [model.CANDIDATE] if same_model(folders, plan.dataset) else model.ROLES
        tables = [f"{model.CANDIDATE} on changed pictures\n{metamorphic.table(steady)}"]
        for role in roles:
            shown = conditions.table(conditions.count(folders[role], plan), plan)
            tables.append(f"{role} in bad conditions, decides nothing\n{shown}")
    except (OSError, HTTPException, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    text = report(decision, tables)
    (folder / REPORT_FILE).write_text(text + "\n", encoding="utf-8")
    print(f"\n{text}\n{folder / REPORT_FILE}")
    print(page.write(decision, folders, folder))  # last: the answer must not depend on it
    print(history.after(folder))
    return 0 if decision["decision"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
