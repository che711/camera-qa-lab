"""Единый формат результатов: metrics.jsonl, одна строка на измерение.

Каждый прогон любого компонента оставляет два файла:

* ``junit.xml`` — какие тесты прошли и какие упали; его пишет pytest (``--junitxml``);
* ``metrics.jsonl`` — все измеренные числа; его пишет :class:`MetricsWriter`.

Строка ``metrics.jsonl``::

    {"component": "video", "version": "p4-camera-0.3.0", "commit": "a1b2c3d",
     "scenario": "lte_rural", "metric": "latency_p95_ms", "value": 412,
     "run_id": "2027-01-10T21:04:11Z"}

Проверить файлы: ``python -m stand.common.results check results/``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import IO, Any

FIELDS = ("component", "version", "commit", "scenario", "metric", "value", "run_id")
METRICS_FILE = "metrics.jsonl"

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_RUN_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def new_run_id(now: datetime | None = None) -> str:
    """Идентификатор прогона: время старта в UTC с точностью до секунды."""
    now = now or datetime.now(UTC)
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stand_commit(repo: Path | None = None) -> str:
    """Короткий коммит стенда: из окружения CI или из git, иначе ``unknown``."""
    for var in ("STAND_COMMIT", "GITHUB_SHA"):
        if value := os.environ.get(var):
            return value[:7]
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() or "unknown"


@dataclass(frozen=True)
class Metric:
    """Одно измерение. Поля — ровно те, что в строке ``metrics.jsonl``."""

    component: str  # компонент стенда: video, ota, agent, power, ...
    version: str  # версия проверяемого устройства, например p4-camera-0.3.0
    commit: str  # коммит стенда
    scenario: str  # сценарий или профиль сети, например lte_rural
    metric: str  # что измеряли, с единицей в имени: latency_p95_ms
    value: int | float
    run_id: str  # в каком прогоне

    def __post_init__(self) -> None:
        for name in ("component", "scenario", "metric"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _NAME_RE.match(value):
                raise ValueError(f"{name}: ожидается snake_case латиницей, получено {value!r}")
        for name in ("version", "commit"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name}: ожидается непустая строка, получено {value!r}")
        if not isinstance(self.run_id, str) or not _RUN_ID_RE.match(self.run_id):
            raise ValueError(f"run_id: ожидается YYYY-MM-DDTHH:MM:SSZ, получено {self.run_id!r}")
        # bool — подкласс int, но как значение метрики это ошибка.
        if isinstance(self.value, bool) or not isinstance(self.value, int | float):
            raise ValueError(f"value: ожидается число, получено {self.value!r}")
        if not math.isfinite(self.value):
            raise ValueError(f"value: ожидается конечное число, получено {self.value!r}")

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Metric:
        missing = [f for f in FIELDS if f not in data]
        extra = sorted(set(data) - set(FIELDS))
        if missing or extra:
            raise ValueError(f"поля: нет {missing}, лишние {extra}")
        return cls(**data)


class MetricsWriter:
    """Дописывает измерения одного прогона в ``metrics.jsonl``.

    Общие поля (компонент, версия, коммит, прогон) задаются один раз::

        with MetricsWriter(out_dir / "metrics.jsonl", component="video",
                           version="webcam-0") as m:
            m.write("lte_rural", "latency_p95_ms", 412)
    """

    def __init__(
        self,
        path: Path | str,
        *,
        component: str,
        version: str,
        commit: str | None = None,
        run_id: str | None = None,
    ) -> None:
        self.path = Path(path)
        self.component = component
        self.version = version
        self.commit = commit or stand_commit()
        self.run_id = run_id or new_run_id()
        # Проверяем общие поля сразу, а не на первом write().
        Metric(component, version, self.commit, "check", "check", 0, self.run_id)
        self._file: IO[str] | None = None

    def write(self, scenario: str, metric: str, value: int | float) -> Metric:
        m = Metric(self.component, self.version, self.commit, scenario, metric, value, self.run_id)
        if self._file is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Построчная буферизация: при падении прогона записанное не теряется.
            self._file = self.path.open("a", encoding="utf-8", buffering=1)
        self._file.write(m.to_json() + "\n")
        return m

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> MetricsWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def read_metrics(path: Path | str) -> list[Metric]:
    """Читает и проверяет ``metrics.jsonl``. Ошибка называет номер строки."""
    metrics = []
    with Path(path).open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("ожидается объект JSON")
                metrics.append(Metric.from_dict(data))
            except ValueError as e:  # json.JSONDecodeError — тоже ValueError
                raise ValueError(f"{path}:{lineno}: {e}") from e
    return metrics


def _find_metrics_files(paths: list[Path]) -> Iterator[Path]:
    for p in paths:
        if p.is_dir():
            yield from sorted(p.rglob(METRICS_FILE))
        else:
            yield p


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.common.results")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check", help="проверить формат metrics.jsonl")
    check.add_argument("paths", nargs="+", type=Path, help="файлы или папки (ищет metrics.jsonl)")
    args = parser.parse_args(argv)

    errors = 0
    files = 0
    for path in _find_metrics_files(args.paths):
        files += 1
        try:
            n = len(read_metrics(path))
        except (OSError, ValueError) as e:
            errors += 1
            print(f"FAIL {e}", file=sys.stderr)
        else:
            print(f"ok   {path}: {n} измерений")
    print(f"файлов: {files}, с ошибками: {errors}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
