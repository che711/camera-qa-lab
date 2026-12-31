"""Sends the checks of the models to MLflow, where the history of all versions is.

    make history                                          # the checks from out/ that are not there
    python -m stand.detection.history out/gate/<run>      # one check, once more

``make model-pc``, ``make model-chip`` and ``make model-camera`` send their check by themselves when
everything else is done. If MLflow does not run, they say so and that is all: the decision is made
without it. ``make history`` sends the check later.

The server is started in the project camera-ml-pipeline by ``make mlflow``. Another address goes to
the variable MLFLOW_TRACKING_URI.

One check is one run in MLflow: the numbers of the candidate, how far they are from the current
model, the decision with its reason, what was checked and with what, and ``report.html``. The runs
are in four experiments: one for each of the three commands and one for the spoiled models.

A version is a pair of files from ``models.yaml``, the .onnx one and the .espdl one. The aliases are
from there too: ``champion`` is the current model, ``candidate`` is the candidate. PASS changes no
alias: the model is released by the one who edits ``models.yaml``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stand.common.results import METRICS_FILE
from stand.detection import camera, chip, gate, metrics, model, page, run

if TYPE_CHECKING:
    from mlflow import MlflowClient
    from mlflow.entities import Run
    from mlflow.entities.model_registry import ModelVersion

ADDRESS = "MLFLOW_TRACKING_URI"  # the variable of the environment, MLflow itself knows it too
HERE = "http://127.0.0.1:5000"

ROOT = Path("out")
SPOILED_FOLDERS = ("spoiled", "spoiled_chip")
CHECKS = ("gate/*", "hil/*", *(f"{name}/*/*" for name in SPOILED_FOLDERS))

COMMANDS = {
    run.SCENARIO: "model-pc",
    chip.SCENARIO: "model-chip",
    camera.ON_CHIP: "model-camera",
}
SPOILED, FILES = "spoiled-models", "model-files"  # the other experiments
MODEL = "p4-camera-detector"
ALIASES = {model.CURRENT: "champion", model.CANDIDATE: "candidate"}

CHECK = "check"  # the tag with the folder of the run: the same check is not sent twice
FINISHED = "FINISHED"
QUIET = {
    "MLFLOW_DISABLE_TELEMETRY": "true",
    "MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT": "true",
    "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "1",  # 7 by default, that is minutes without a server
    "MLFLOW_HTTP_REQUEST_TIMEOUT": "30",
}


def address() -> str:
    return os.environ.get(ADDRESS, HERE).rstrip("/")


def connect() -> MlflowClient | None:
    """None if the server does not answer. It is asked first: MLflow itself would wait for long."""
    try:
        with urllib.request.urlopen(f"{address()}/health", timeout=2) as answer:
            if answer.read(10).strip() != b"OK":  # another program has this port
                return None
    except (OSError, HTTPException, ValueError):
        return None
    for name, value in QUIET.items():
        os.environ.setdefault(name, value)
    from mlflow import MlflowClient  # here: it takes 2 seconds, and in CI there is no server

    return MlflowClient(address())


# --- one check ---------------------------------------------------------------


def key(folder: Path) -> str:
    """The name of a check: ``hil/2026-12-30T12-52-40Z_camera``."""
    folder = folder.resolve()
    root = ROOT.resolve()
    return str(folder.relative_to(root) if folder.is_relative_to(root) else folder)


def is_spoiled(folder: Path) -> bool:
    return key(folder).split("/")[0] in SPOILED_FOLDERS


def experiment(folder: Path, decision: dict[str, Any]) -> str:
    return SPOILED if is_spoiled(folder) else COMMANDS[decision["scenario"]]


def answers(folder: Path) -> Path:
    """Where the answers of the candidate are."""
    inside = folder / model.CANDIDATE
    return inside if inside.is_dir() else folder


def runs(folder: Path, decision: dict[str, Any]) -> list[tuple[Path, dict[str, Any]]]:
    """The runs of the candidate that the decision is made by, with their conditions."""
    found = []
    for dataset in dict.fromkeys(c["dataset"] for c in decision["checks"]):
        path = metrics.find(answers(folder), dataset, decision["scenario"])
        found.append((path, json.loads((path / run.RUN_FILE).read_text(encoding="utf-8"))))
    return found


def numbers(folder: Path, decision: dict[str, Any]) -> dict[str, float]:
    """The metrics. MLflow shows those with the same beginning, before the slash, together."""
    found: dict[str, float] = {}
    for c in decision["checks"]:
        metric = c["metric"]
        if metric in found:
            raise RuntimeError(f"two rules with {metric}: one would hide the other in MLflow")
        found[metric] = c["candidate"]
        for name in ("current", "change", "low", "high", "limit"):
            found[f"{name}/{metric}"] = c[name]
    changed = answers(folder) / METRICS_FILE  # on changed pictures: recall_pct/dark, .../dark_small
    lines = changed.read_text(encoding="utf-8").splitlines() if changed.exists() else []
    for m in map(json.loads, lines):
        change = m["scenario"].removeprefix(decision["scenario"]).strip("_")
        if change:
            found[f"{m['metric']}/{change}"] = m["value"]
    for path, _ in runs(folder, decision):
        details = json.loads((path / metrics.DETAILS_FILE).read_text(encoding="utf-8"))
        for name, row in details.pop("classes").items():
            shares = {k: v for k, v in row.items() if k not in ("objects", "boxes", "found")}
            found |= {f"{k}/{name}": v for k, v in shares.items() if v is not None}
        found |= {k: v for k, v in details.items() if v is not None}  # mAP
        speed = path / chip.CHIP_FILE
        if speed.exists():
            found["infer_ms"] = json.loads(speed.read_text(encoding="utf-8"))["ms"]["infer"]
    return found


def facts(folder: Path, decision: dict[str, Any]) -> dict[str, str]:
    """The parameters: what was checked and with what."""
    found = {role: metrics.version({"model": m}) for role, m in decision["models"].items()}
    found |= {f"{role}_sha256": m["sha256"] for role, m in decision["models"].items()}
    for _, conditions in runs(folder, decision):
        dataset = conditions["dataset"]
        found[dataset["name"]] = dataset["sha256"]
        found |= {k: str(v) for k, v in conditions.get("settings", {}).items()}
        if "firmware" in conditions:
            found["firmware"] = conditions["firmware"]["version"]
    return found


def times(folder: Path) -> tuple[int, int]:
    """When the check started and ended, in milliseconds: it may be sent much later."""
    starts, ends = [], []
    for path in folder.rglob(run.RUN_FILE):
        conditions = json.loads(path.read_text(encoding="utf-8"))
        start = datetime.strptime(conditions["run_id"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        starts.append(start.timestamp())
        ends.append(start.timestamp() + conditions.get("seconds", 0))
    return int(1000 * min(starts)), int(1000 * max(ends))


# --- MLflow ------------------------------------------------------------------


def experiment_id(client: MlflowClient, name: str) -> str:
    found = client.get_experiment_by_name(name)
    return found.experiment_id if found else client.create_experiment(name)


def sent(client: MlflowClient, folder: Path, where: str) -> list[Run]:
    """The runs of this check in MLflow, also those that were not sent to the end."""
    return client.search_runs([where], f"tags.\"{CHECK}\" = '{key(folder)}'")


def send(client: MlflowClient, folder: Path) -> str:
    """Sends one check and returns the link to it. The new run replaces the old one of this check:
    after ``--saved`` with other rules the folder has another decision too."""
    from mlflow.entities import Metric, Param

    decision = gate.load(folder)
    where = experiment_id(client, experiment(folder, decision))
    old = sent(client, folder, where)
    values, params, (start, end) = numbers(folder, decision), facts(folder, decision), times(folder)
    version = None if is_spoiled(folder) else version_of(client, decision["models"])
    tags = {
        CHECK: key(folder),
        "decision": decision["decision"],
        "commit": decision["commit"],
        "mlflow.source.name": f"make {COMMANDS[decision['scenario']]}",
        "mlflow.note.content": "\n".join(f"- {line}" for line in page.reasons(decision)),
        **({"version": version.version} if version else {}),
    }
    if is_spoiled(folder):
        tags["mlflow.source.name"] = "python -m stand.detection." + (
            "spoil" if decision["scenario"] == run.SCENARIO else "spoil_chip"
        )
    # The decision is in the name: the list of runs has no column for it until you add one.
    name = f"{decision['decision']} {params[model.CANDIDATE]}"
    number = client.create_run(where, start_time=start, tags=tags, run_name=name).info.run_id
    client.log_batch(
        number,
        [Metric(name, value, start, 0) for name, value in values.items()],
        [Param(name, text) for name, text in params.items()],
    )
    for file in (page.PAGE_FILE, gate.REPORT_FILE, gate.DECISION_FILE):
        if (folder / file).exists():  # the first checks have only the last one
            client.log_artifact(number, str(folder / file))
    client.set_terminated(number, FINISHED, end)
    for previous in old:  # last: if something breaks, the old run is still there
        client.delete_run(previous.info.run_id)
    if version:
        summarize(client, version, where, COMMANDS[decision["scenario"]])
    return f"{address()}/#/experiments/{where}/runs/{number}"


def summarize(client: MlflowClient, version: ModelVersion, where: str, command: str) -> None:
    """Puts the last check of a version next to it, one line for each command."""
    [last] = client.search_runs(
        [where],
        f"tags.version = '{version.version}' and attributes.status = '{FINISHED}'",
        order_by=["attributes.start_time DESC"],
        max_results=1,
    )
    titles = {metric: title.lower() for metric, (title, *_) in page.METRICS.items()}
    values = [
        f"{title} {last.data.metrics[metric]:.1f}"
        for metric, title in titles.items()
        if metric in last.data.metrics
    ]
    text = ", ".join([last.data.tags["decision"], *values])
    client.set_model_version_tag(MODEL, version.version, command, text)


# --- the versions ------------------------------------------------------------


def versions(client: MlflowClient) -> list[ModelVersion]:
    """The newest one first."""
    found = client.search_model_versions(f"name = '{MODEL}'")
    return sorted(found, key=lambda v: -int(v.version))


def version_of(client: MlflowClient, models: dict[str, dict[str, str]]) -> ModelVersion | None:
    """The version that was the candidate. None: the file is not from models.yaml."""
    sha256 = models[model.CANDIDATE]["sha256"]
    same = (v for v in versions(client) if sha256 in (v.tags.get("onnx"), v.tags.get("espdl")))
    return next(same, None)


def register(client: MlflowClient, role: str, listed: model.Model) -> str:
    """The number of the version from models.yaml. A version that is not in MLflow is created, and
    one without the file for the camera gets it."""
    espdl = listed.chip.sha256 if listed.chip else None
    same = (
        v
        for v in versions(client)
        if v.tags.get("onnx") == listed.sha256
        and (not espdl or v.tags.get("espdl", espdl) == espdl)
    )
    version = next(same, None)
    known = version.tags if version else {}
    files = {}  # what MLflow does not have yet
    if "onnx" not in known:
        files["onnx"] = model.fetch(role), listed.sha256, listed.url
    if listed.chip and "espdl" not in known:
        files["espdl"] = model.fetch_chip(role)[0], listed.chip.sha256, listed.chip.url
    if not files:
        assert version
        return version.version
    if version and version.run_id:
        number = version.run_id
    else:
        name = f"{Path(listed.url).stem}-{listed.sha256[:7]}"
        where = experiment_id(client, FILES)
        number = client.create_run(where, run_name=name).info.run_id
    for path, _, url in files.values():
        client.log_artifact(number, str(path), "model")
        client.log_param(number, path.suffix[1:], url)
    client.set_terminated(number, FINISHED)
    if not version:
        if not client.search_registered_models(f"name = '{MODEL}'"):
            client.create_registered_model(MODEL)
        source = f"runs:/{number}/model"
        version = client.create_model_version(MODEL, source, number, await_creation_for=0)
    for kind, (_, sha256, _) in files.items():
        client.set_model_version_tag(MODEL, version.version, kind, sha256)
    return version.version


def register_all(client: MlflowClient) -> None:
    """The versions and the aliases as in models.yaml."""
    for role, listed in model.read().items():
        number = register(client, role, listed)
        client.set_registered_model_alias(MODEL, ALIASES[role], number)


# --- the commands ------------------------------------------------------------


def missing(client: MlflowClient) -> Iterator[Path]:
    """The checks from out/ that are not in MLflow, the oldest first."""
    folders = [
        path.parent for pattern in CHECKS for path in ROOT.glob(f"{pattern}/{gate.DECISION_FILE}")
    ]
    for folder in sorted(folders, key=times):
        where = experiment_id(client, experiment(folder, gate.load(folder)))
        if not any(r.info.status == FINISHED for r in sent(client, folder, where)):
            yield folder


def after(folder: Path) -> str:
    """Sends the check that has just been made. Returns a line for the screen, never an error:
    the decision is made, and nothing here may change it."""
    later = "make history sends it later"
    try:
        client = connect()
        if not client:
            return f"not in MLflow: it does not run at {address()}, {later}"
        register_all(client)
        return f"in MLflow: {send(client, folder)}"
    except Exception as e:  # MLflow has a lot of its own errors
        return f"WARNING: not in MLflow: {e}; {later}"


def deliver(client: MlflowClient, folders: Iterable[Path]) -> int:
    count = 0
    for folder in folders:
        print(f"{key(folder)}: {send(client, folder)}", flush=True)
        count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send the checks of the models to MLflow")
    parser.add_argument("checks", nargs="*", type=Path, help="folders with decision.json")
    args = parser.parse_args(argv)
    client = connect()
    if not client:
        print(
            f"failed: MLflow does not run at {address()}, start it in camera-ml-pipeline: "
            "make mlflow",
            file=sys.stderr,
        )
        return 1
    from mlflow.exceptions import MlflowException

    try:
        register_all(client)
        count = deliver(client, args.checks or missing(client))
    except (OSError, HTTPException, RuntimeError, ValueError, MlflowException) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"{count} sent, the history is at {address()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
