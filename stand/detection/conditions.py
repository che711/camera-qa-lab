"""How well a model finds objects in the dark, in motion and after strong compression.

    python -m stand.detection.conditions                    # the model of the camera, a minute
    python -m stand.detection.conditions --model new.onnx   # another one

One number for all the pictures hides a lot: a model may find 9 large objects out of 10 and 1 small
one out of 10. So recall is counted apart for every condition and for small, medium and large
objects. The conditions are in ``scenarios/detection/conditions.yaml``. Nothing is decided here.

Precision has no sizes: a false box belongs to no object, so it is neither small nor large.

A folder in ``out/conditions`` has the answers of the model in every condition and
``metrics.jsonl``. There ``file_pc`` is the usual picture, ``file_pc_dark_small`` the small objects
in the dark.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from http.client import HTTPException
from pathlib import Path

from stand.common.results import METRICS_FILE, MetricsWriter, new_run_id
from stand.detection import changes, metrics, model, run
from stand.detection.metrics import DECISIVE, OVERLAP, Count, Picture

RUNS = Path("out/conditions")
SIZES = ("small", "medium", "large")


def size(box: metrics.Corners, plan: changes.Plan) -> str:
    left, top, right, bottom = box
    side = ((right - left) * (bottom - top)) ** 0.5
    if side < plan.small_below:
        return "small"
    return "large" if side >= plan.large_from else "medium"


def by_size(pictures: Sequence[Picture], plan: changes.Plan) -> dict[str, Count]:
    """Objects and hits for every size. All the objects are matched together, as in ``count``: a box
    of a large object must not be able to take a small one next to it.
    """
    totals = dict.fromkeys(SIZES, Count())
    for picture in pictures:
        objects = [o for o in picture.objects if o.name in DECISIVE]
        boxes = [b for b in picture.boxes if b.name in DECISIVE]
        found = set(metrics.match(boxes, objects, OVERLAP))
        for n, o in enumerate(objects):
            totals[size(o.box, plan)] += Count(objects=1, found=int(n in found))
    return totals


def measure(path: Path, plan: changes.Plan, out: Path) -> dict[str, tuple[Count, dict[str, Count]]]:
    """Runs the model in every condition. Condition → all the objects, the objects by size."""
    results = {}
    for change in (None, *plan.conditions):
        folder = run.run(path, plan.dataset, out, change)
        conditions, pictures = metrics.load(folder)
        results[conditions["scenario"]] = (
            metrics.count(pictures, DECISIVE),
            by_size(pictures, plan),
        )
    with MetricsWriter(
        out / METRICS_FILE,
        component="detection",
        version=metrics.version(conditions),
        run_id=conditions["run_id"],
    ) as writer:
        for scenario, (total, sizes) in results.items():
            values = [(scenario, "recall_pct", total.recall_pct)]
            values.append((scenario, "precision_pct", total.precision_pct))
            values += [(f"{scenario}_{n}", "recall_pct", c.recall_pct) for n, c in sizes.items()]
            for name, metric, value in values:
                if value is not None:
                    writer.write(name, metric, round(value, 2))
    return results


def table(results: dict[str, tuple[Count, dict[str, Count]]], plan: changes.Plan) -> str:
    def share(value: float | None) -> str:
        return "—" if value is None else f"{value:.1f} %"

    usual, sizes = results[run.SCENARIO]
    names = {run.SCENARIO: "usual"} | {f"{run.SCENARIO}_{c.name}": c.name for c in plan.conditions}
    lines = [
        f"{' + '.join(DECISIVE)}, recall" + "".join(f"{s:>10}" for s in ("all", "change", *SIZES)),
        f"{'objects':20}{usual.objects:>10}{'':10}"
        + "".join(f"{sizes[s].objects:>10}" for s in SIZES),
    ]
    lines[0] += f"{'precision':>12}"
    for scenario, (total, parts) in results.items():
        change = (total.recall_pct or 0) - (usual.recall_pct or 0)
        lines.append(
            f"{names[scenario]:20}{share(total.recall_pct):>10}"
            f"{'' if scenario == run.SCENARIO else f'{change:+.1f}':>10}"
            + "".join(f"{share(parts[s].recall_pct):>10}" for s in SIZES)
            + f"{share(total.precision_pct):>12}"
        )
    lines.append(
        f"small: the side is under {plan.small_below:g} px, large: {plan.large_from:g} px and more"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a model in bad conditions")
    parser.add_argument("--model", type=Path, help="ONNX file; without it, the one on the camera")
    args = parser.parse_args(argv)
    out = RUNS / new_run_id().replace(":", "-")
    try:
        plan = changes.read()
        results = measure(args.model or model.fetch(), plan, out)
    except (OSError, HTTPException, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"\n{table(results, plan)}\n{out / METRICS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
