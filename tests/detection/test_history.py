"""The history in MLflow: what is sent, and that a decision never depends on it."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from stand.detection import chip, gate, history, metrics, model, run
from stand.detection.gate import BLOCK, PASS

ONNX, ESPDL, NEW_ONNX, NEW_ESPDL = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


class FakeClient:
    """The part of MlflowClient that is used, in memory."""

    def __init__(self):
        self.experiments, self.runs, self.versions = {}, {}, []
        self.aliases, self.files, self.model = {}, {}, None

    def get_experiment_by_name(self, name):
        known = name in self.experiments
        return SimpleNamespace(experiment_id=self.experiments[name]) if known else None

    def create_experiment(self, name):
        self.experiments[name] = str(len(self.experiments) + 1)
        return self.experiments[name]

    def create_run(self, where, start_time=0, tags=None, run_name=None):
        info = SimpleNamespace(
            run_id=f"run{len(self.runs)}", experiment_id=where, status="RUNNING", start=start_time
        )
        data = SimpleNamespace(metrics={}, params={}, tags=dict(tags or {}))
        self.runs[info.run_id] = SimpleNamespace(info=info, data=data, name=run_name, deleted=False)
        return self.runs[info.run_id]

    def log_batch(self, number, values, params):
        self.runs[number].data.metrics |= {m.key: m.value for m in values}
        self.runs[number].data.params |= {p.key: p.value for p in params}

    def log_param(self, number, key, value):
        self.runs[number].data.params[key] = value

    def log_artifact(self, number, path, folder=""):
        self.files.setdefault(number, []).append(str(Path(folder) / Path(path).name))

    def set_terminated(self, number, status, end=None):
        self.runs[number].info.status = status

    def delete_run(self, number):
        self.runs[number].deleted = True

    def search_runs(self, places, wanted, order_by=(), max_results=1000):
        tags = dict(re.findall(r"tags\.\"?(\w+)\"? = '([^']*)'", wanted))
        status = re.findall(r"attributes\.status = '(\w+)'", wanted)
        found = [
            r
            for r in self.runs.values()
            if not r.deleted
            and r.info.experiment_id in places
            and tags.items() <= r.data.tags.items()
            and (not status or r.info.status in status)
        ]
        return sorted(found, key=lambda r: -r.info.start)[:max_results]

    def search_registered_models(self, wanted):
        return [self.model] if self.model else []

    def create_registered_model(self, name):
        self.model = name

    def create_model_version(self, name, source, run_id, await_creation_for):
        version = SimpleNamespace(version=str(len(self.versions) + 1), run_id=run_id, tags={})
        self.versions.append(version)
        return version

    def search_model_versions(self, wanted):
        return list(self.versions)

    def set_model_version_tag(self, name, version, key, value):
        self.versions[int(version) - 1].tags[key] = value

    def set_registered_model_alias(self, name, alias, version):
        self.aliases[alias] = version


def listed(onnx, espdl=None):
    file = "https://example.com/{}".format
    return model.Model(
        file("new.onnx"), onnx, chip=model.Chip(file("new.espdl"), espdl) if espdl else None
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(history, "connect", lambda: fake)
    monkeypatch.setattr(history, "ROOT", tmp_path)
    fake.listed = dict.fromkeys(model.ROLES, listed(ONNX, ESPDL))
    monkeypatch.setattr(model, "read", lambda: fake.listed)
    monkeypatch.setattr(model, "fetch", lambda role: Path("new.onnx"))
    monkeypatch.setattr(model, "fetch_chip", lambda role: (Path("new.espdl"), None))
    return fake


@pytest.fixture
def check(tmp_path):
    """Makes the folder of a check through the lens or from files."""

    def make(name, decision=PASS, sha256=ESPDL, scenario=chip.SCENARIO, hour=12, recall=59.0):
        folder = tmp_path / name
        spoiled = name.startswith("spoiled")
        answers = (folder if spoiled else folder / model.CANDIDATE) / "run"
        answers.mkdir(parents=True)
        conditions = {
            "run_id": f"2026-12-30T{hour}:00:00Z",
            "seconds": 60.5,
            "scenario": scenario,
            "dataset": {"name": "hil-v1", "sha256": "e" * 64},
            "settings": {"score": 0.25},
            "firmware": {"version": "1.6.0"},
        }
        (answers / run.RUN_FILE).write_text(json.dumps(conditions))
        person = {"objects": 9, "boxes": 9, "found": 5, "recall_pct": 65.0, "precision_pct": None}
        details = {"classes": {"person": person}, "map_50": 0.5}
        (answers / metrics.DETAILS_FILE).write_text(json.dumps(details))
        (answers / chip.CHIP_FILE).write_text(json.dumps({"ms": {"infer": 469.8}}))
        rule = {
            **{"rule": "hil", "dataset": "hil-v1", "metric": gate.RECALL, "classes": ["person"]},
            **{"current": 60.0, "candidate": recall, "change": recall - 60, "low": -3.0},
            **{"high": 1.0, "limit": -5, "decision": decision},
        }
        text = {
            "decision": decision,
            "commit": "c57319f",
            "scenario": scenario,
            "models": {
                "current": {"file": "yolo.espdl", "sha256": ESPDL},
                "candidate": {"file": "yolo.espdl", "sha256": sha256},
            },
            "checks": [rule],
            "metamorphic": [],
        }
        (folder / gate.DECISION_FILE).write_text(json.dumps(text))
        (folder / gate.REPORT_FILE).write_text("the same for people")
        return folder

    return make


def shown(client, experiment):
    """The runs that are seen in MLflow."""
    where = client.experiments.get(experiment)
    return [r for r in client.runs.values() if r.info.experiment_id == where and not r.deleted]


def test_a_check_has_its_numbers_decision_and_files(client, check):
    line = history.after(check("hil/one"))
    [sent] = shown(client, "model-chip")
    assert line.startswith("in MLflow: http") and line.endswith(sent.info.run_id)
    assert (sent.name, sent.info.status) == (f"PASS yolo-{ESPDL[:7]}", "FINISHED")
    numbers = sent.data.metrics
    changes = [numbers[f"{name}recall_pct"] for name in ("", "current/", "change/")]
    assert changes == [59.0, 60.0, -1.0]
    others = [numbers[name] for name in ("recall_pct/person", "map_50", "infer_ms")]
    assert others == [65.0, 0.5, 469.8]
    assert "precision_pct/person" not in numbers  # nothing is known about it
    assert sent.data.params["hil-v1"] == "e" * 64
    assert (sent.data.params["firmware"], sent.data.params["score"]) == ("1.6.0", "0.25")
    assert (sent.data.tags["commit"], sent.data.tags["version"]) == ("c57319f", "1")
    assert "at worst −3.0" in sent.data.tags["mlflow.note.content"]
    assert client.files[sent.info.run_id] == ["report.txt", "decision.json"]


def test_quality_on_changed_pictures(client, check):
    folder = check("gate/one", scenario=run.SCENARIO, sha256=ONNX)
    lines = [
        {"scenario": scenario, "metric": metric, "value": value}
        for scenario, metric, value in (
            ("file_pc", "recall_pct", 1),  # the same picture: it is in the decision already
            ("file_pc_dark", "recall_pct", 52.6),
            ("file_pc_mirror", "lost_boxes_pct", 2.17),
        )
    ]
    text = "".join(json.dumps(x) + "\n" for x in lines)
    (folder / model.CANDIDATE / "metrics.jsonl").write_text(text)
    history.after(folder)
    [sent] = shown(client, "model-pc")
    assert sent.data.metrics["recall_pct"] == 59.0
    assert sent.data.metrics["recall_pct/dark"] == 52.6
    assert sent.data.metrics["lost_boxes_pct/mirror"] == 2.17


def test_nothing_is_sent_twice(client, check, capsys):
    check("hil/one", hour=12)
    check("spoiled_chip/run/case", decision=BLOCK, sha256=NEW_ESPDL, hour=11)
    assert history.main([]) == 0
    first, second = capsys.readouterr().out.splitlines()[:2]
    assert first.startswith("spoiled_chip/run/case: ") and second.startswith("hil/one: ")
    assert history.main([]) == 0
    assert capsys.readouterr().out.startswith("0 sent")
    assert len(shown(client, "model-chip")) == 1


def test_a_check_sent_again_replaces_the_old_one(client, check):
    folder = check("hil/one")
    history.after(folder)
    text = (folder / gate.DECISION_FILE).read_text()
    (folder / gate.DECISION_FILE).write_text(text.replace(PASS, BLOCK))  # --saved, other rules
    history.after(folder)
    [sent] = shown(client, "model-chip")
    assert sent.data.tags["decision"] == BLOCK
    assert client.versions[0].tags["model-chip"] == "BLOCK, recall 59.0"


def test_a_check_sent_in_part_is_sent_again(client, check, monkeypatch):
    folder = check("hil/one")

    def broken(*_):
        raise OSError("the server is gone")

    with monkeypatch.context() as m:
        m.setattr(client, "log_batch", broken)
        assert "WARNING: not in MLflow: the server is gone" in history.after(folder)
    assert [r.info.status for r in shown(client, "model-chip")] == ["RUNNING"]
    assert history.main([]) == 0
    assert [r.info.status for r in shown(client, "model-chip")] == ["FINISHED"]


def test_a_version_shows_its_last_check(client, check):
    late = check("hil/late", hour=15, recall=58.0)
    history.after(late)
    history.after(check("hil/early", hour=10))
    assert client.versions[0].tags["model-chip"] == "PASS, recall 58.0"


def test_spoiled_and_unknown_models_are_not_versions(client, check):
    history.after(check("spoiled/run/case", decision=BLOCK, scenario=run.SCENARIO, sha256=ONNX))
    history.after(check("hil/mine", sha256=NEW_ESPDL))  # --candidate
    [spoiled], [mine] = shown(client, history.SPOILED), shown(client, "model-chip")
    assert "version" not in spoiled.data.tags and "version" not in mine.data.tags
    assert spoiled.data.tags["mlflow.source.name"].endswith("detection.spoil")
    assert set(client.versions[0].tags) == {"onnx", "espdl"}


def test_versions_follow_the_list_of_models(client):
    history.register_all(client)
    assert client.aliases == {"champion": "1", "candidate": "1"}
    client.listed[model.CANDIDATE] = listed(NEW_ONNX)  # the file for the camera is not ready
    history.register_all(client)
    assert client.aliases == {"champion": "1", "candidate": "2"}
    assert client.versions[1].tags == {"onnx": NEW_ONNX}
    client.listed[model.CANDIDATE] = listed(NEW_ONNX, NEW_ESPDL)
    history.register_all(client)
    assert client.versions[1].tags == {"onnx": NEW_ONNX, "espdl": NEW_ESPDL}
    assert client.files[client.versions[1].run_id] == ["model/new.onnx", "model/new.espdl"]
    client.listed[model.CURRENT] = client.listed[model.CANDIDATE]  # released
    history.register_all(client)
    assert client.aliases == {"champion": "2", "candidate": "2"}
    assert len(client.versions) == 2


def test_another_file_for_the_camera_is_another_version(client):
    history.register_all(client)
    client.listed[model.CANDIDATE] = listed(ONNX, NEW_ESPDL)  # the same weights squeezed again
    history.register_all(client)
    assert client.aliases == {"champion": "1", "candidate": "2"}


def test_the_first_decisions_had_fewer_fields(client, check):
    folder = check("gate/old", scenario=run.SCENARIO, sha256=ONNX)
    decision = json.loads((folder / gate.DECISION_FILE).read_text())
    del decision["scenario"], decision["metamorphic"]
    (folder / gate.DECISION_FILE).write_text(json.dumps(decision))
    assert history.after(folder).startswith("in MLflow")
    assert len(shown(client, "model-pc")) == 1


def test_without_the_server(check, capsys):
    folder = check("hil/one")
    assert history.after(folder).startswith("not in MLflow: it does not run at http://127.0.0.1:9")
    assert history.main([]) == 1
    assert "make mlflow" in capsys.readouterr().err


@pytest.mark.parametrize("answer", [b"OK", b"hello"])
def test_only_mlflow_gets_the_checks(monkeypatch, answer):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        monkeypatch.setenv(history.ADDRESS, f"http://127.0.0.1:{server.server_port}/")
        for name in history.QUIET:
            monkeypatch.delenv(name, raising=False)
        assert bool(history.connect()) == (answer == b"OK")
