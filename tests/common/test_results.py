import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from stand.common.results import (
    FIELDS,
    Metric,
    MetricsWriter,
    main,
    new_run_id,
    read_metrics,
    stand_commit,
)

EXAMPLE = {
    "component": "video",
    "version": "p4-camera-0.3.0",
    "commit": "a1b2c3d",
    "scenario": "lte_rural",
    "metric": "latency_p95_ms",
    "value": 412,
    "run_id": "2027-01-10T21:04:11Z",
}


def test_example_from_docs_roundtrips():
    m = Metric.from_dict(EXAMPLE)
    assert json.loads(m.to_json()) == EXAMPLE
    assert tuple(json.loads(m.to_json())) == FIELDS


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("component", "Video"),
        ("component", "video-1"),
        ("scenario", ""),
        ("metric", "latency p95"),
        ("version", "  "),
        ("commit", ""),
        ("run_id", "2027-01-10 21:04:11"),
        ("value", "412"),
        ("value", True),
        ("value", float("nan")),
        ("value", float("inf")),
        ("value", None),
    ],
)
def test_rejects_bad_field(field, bad):
    with pytest.raises(ValueError, match=field):
        Metric.from_dict({**EXAMPLE, field: bad})


def test_rejects_missing_and_extra_fields():
    data = {k: v for k, v in EXAMPLE.items() if k != "run_id"}
    with pytest.raises(ValueError, match="run_id"):
        Metric.from_dict(data)
    with pytest.raises(ValueError, match="unit"):
        Metric.from_dict({**EXAMPLE, "unit": "ms"})


def test_run_id_is_utc_seconds():
    msk = timezone(timedelta(hours=3))
    assert new_run_id(datetime(2027, 1, 11, 0, 4, 11, 999, tzinfo=msk)) == "2027-01-10T21:04:11Z"
    assert new_run_id(datetime(2027, 1, 10, 21, 4, 11, tzinfo=UTC)) == "2027-01-10T21:04:11Z"


def test_commit_from_env(monkeypatch):
    monkeypatch.setenv("STAND_COMMIT", "")
    monkeypatch.setenv("GITHUB_SHA", "0123456789abcdef")
    assert stand_commit() == "0123456"
    monkeypatch.setenv("STAND_COMMIT", "deadbeef00")
    assert stand_commit() == "deadbee"


def test_writer_appends_lines(tmp_path):
    path = tmp_path / "run" / "metrics.jsonl"
    common = {"component": "video", "version": "webcam-0", "commit": "abc1234"}
    run_id = "2027-01-10T21:04:11Z"

    with MetricsWriter(path, **common, run_id=run_id) as m:
        m.write("lte_rural", "latency_p95_ms", 412)
        m.write("lte_rural", "vmaf_mean", 87.5)
    # A second writer of the same run appends instead of overwriting.
    with MetricsWriter(path, **common, run_id=run_id) as m:
        m.write("weak_3g", "latency_p95_ms", 980)

    metrics = read_metrics(path)
    assert [(x.scenario, x.metric, x.value) for x in metrics] == [
        ("lte_rural", "latency_p95_ms", 412),
        ("lte_rural", "vmaf_mean", 87.5),
        ("weak_3g", "latency_p95_ms", 980),
    ]
    assert {x.run_id for x in metrics} == {run_id}


def test_writer_checks_common_fields_upfront(tmp_path):
    with pytest.raises(ValueError, match="component"):
        MetricsWriter(tmp_path / "m.jsonl", component="Video", version="1", commit="a")


def test_writer_creates_no_file_without_metrics(tmp_path):
    path = tmp_path / "metrics.jsonl"
    with MetricsWriter(path, component="video", version="1", commit="a"):
        pass
    assert not path.exists()


def test_read_reports_line_number(tmp_path):
    path = tmp_path / "metrics.jsonl"
    good = json.dumps(EXAMPLE)
    path.write_text(f"{good}\n\n{good}\n{{not json\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"metrics\.jsonl:4:"):
        read_metrics(path)


def test_check_cli(tmp_path, capsys):
    ok = tmp_path / "a" / "metrics.jsonl"
    ok.parent.mkdir()
    ok.write_text(json.dumps(EXAMPLE) + "\n", encoding="utf-8")
    assert main(["check", str(tmp_path)]) == 0

    bad = tmp_path / "b" / "metrics.jsonl"
    bad.parent.mkdir()
    bad.write_text(json.dumps({**EXAMPLE, "value": "x"}) + "\n", encoding="utf-8")
    assert main(["check", str(tmp_path)]) == 1
    assert "files: 2, with errors: 1" in capsys.readouterr().out


def test_check_cli_empty_dir_passes(tmp_path):
    assert main(["check", str(tmp_path)]) == 0
