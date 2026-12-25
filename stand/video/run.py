"""Прогон камеры через плохую сеть: ``python -m stand.video.run``.

По очереди включает профили сети, записывает поток камеры и считает, что увидел зритель. До и
после профилей — прогон без искажений: с первым сравнивается отставание картинки, второй
показывает, что за время прогона ничего не уплыло.

Портится только трафик камеры к этому компьютеру, остальная сеть работает как обычно. Нужны обе
платы, экран Measure на TestCard и ``sudo`` для ``tc``: сначала ``sudo -v`` в том же терминале.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import Executor, ProcessPoolExecutor
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import cv2

from stand.common.netem import Impairment, Netem, Profile, Step, load_profiles
from stand.common.results import METRICS_FILE, MetricsWriter, new_run_id
from stand.video.analyze.check import LogCheck, check_against_log
from stand.video.analyze.metrics import ViewedFrame, ViewStats, measure, recovery_ms
from stand.video.analyze.tags import read_jpeg
from stand.video.pattern.testcard import read_log
from stand.video.viewer.mjpeg import Recorder

RESULTS = Path(__file__).resolve().parents[2] / "results" / "video"
INCOMPLETE = "_incomplete"  # прогон ещё идёт или был прерван

CLEAN = Profile("clean", "Без искажений", (Step(None, Impairment()),))
CLEAN_AFTER = Profile("clean_after", "Без искажений, в конце", CLEAN.steps)


@dataclass(frozen=True)
class ProfileRun:
    """Что получилось на одном профиле."""

    profile: Profile
    frames: list[ViewedFrame]
    opened_us: int
    closed_us: int
    step_starts_us: list[int]
    breaks: int
    check: LogCheck

    @property
    def total(self) -> ViewStats:
        """От первого кадра до конца; ожидание первого кадра — отдельное число."""
        start = self.frames[0].arrived_us if self.frames else self.opened_us
        return measure(self.frames, start, self.closed_us)

    @property
    def steps(self) -> list[tuple[Step, ViewStats]]:
        """То же по шагам профиля; у постоянного профиля шагов нет."""
        if self.profile.is_static:
            return []
        edges = [*self.step_starts_us, self.closed_us]
        return [
            (step, measure(self.frames, start, end))
            for step, start, end in zip(self.profile.steps, edges, edges[1:], strict=False)
        ]

    @property
    def first_frame_ms(self) -> float | None:
        return (self.frames[0].arrived_us - self.opened_us) / 1000 if self.frames else None

    @property
    def recovery_ms(self) -> float | None:
        """Восстановление после последнего полного обрыва, если он был."""
        ends = [
            self.step_starts_us[i + 1]
            for i, step in enumerate(self.profile.steps[:-1])
            if step.impairment.loss_pct == 100
        ]
        return recovery_ms(self.frames, ends[-1]) if ends else None

    @property
    def unread(self) -> int:
        return sum(f.reading is None for f in self.frames)


def run_profile(
    net: Netem, profile: Profile, camera: str, testcard: str, hold_s: float, pool: Executor
) -> ProfileRun:
    net.apply(profile.steps[0].impairment)
    before = read_log(testcard, limit=1)
    starts: list[int] = []
    with Recorder(camera) as recorder:
        net.play(profile, on_step=lambda i, step: starts.append(time.time_ns() // 1000))
        if profile.is_static:
            time.sleep(hold_s)
    net.apply(Impairment())
    log = read_log(testcard, start=max(0, before.next - 2000 // before.period_ms))
    if log.session != before.session:
        raise RuntimeError("экран Measure на TestCard перезапустили во время прогона")

    readings = pool.map(read_jpeg, [f.jpeg for f in recorder.frames], chunksize=16)
    frames = [
        ViewedFrame(f.camera_us, f.arrived_us, reading)
        for f, reading in zip(recorder.frames, readings, strict=True)
    ]
    good = [(f.camera_us, f.reading) for f in frames if f.reading is not None]
    return ProfileRun(
        profile=profile,
        frames=frames,
        opened_us=recorder.opened_us,
        closed_us=recorder.closed_us,
        step_starts_us=starts,
        breaks=recorder.breaks,
        check=check_against_log(good, log.frames, before.next, log.period_ms),
    )


# --- отчёт -------------------------------------------------------------------


def _row(name: str, stats: ViewStats, clean: ViewStats, tail: str = "") -> str:
    if stats.lag_p50_ms is None or clean.lag_p50_ms is None:
        lag = f"{'—':>8} {'—':>8}"
    else:
        lag = f"{stats.lag_p50_ms - clean.lag_p50_ms:>+8.0f} "
        lag += f"{(stats.lag_p95_ms or 0) - clean.lag_p50_ms:>+8.0f}"
    frozen = 100 * stats.frozen_ms / 1000 / stats.seconds
    return (
        f"{name:<34} {stats.fps:>5.1f} {stats.freezes_per_min:>8.1f} {frozen:>6.0f} "
        f"{stats.longest_freeze_ms / 1000:>7.1f} {lag}{tail}"
    )


HEADER = (
    f"{'':<34} {'':>5} {'замир.':>8} {'стоит,':>6} {'макс.,':>7} {'отстаёт, мс':>17} "
    f"{'пропало':>8} {'обры-':>6}\n"
    f"{'профиль':<34} {'к/с':>5} {'в мин':>8} {'%':>6} {'с':>7} {'p50':>8} {'p95':>8} "
    f"{'меток, %':>8} {'вов':>6}"
)


def report(run: ProfileRun, clean: ViewStats) -> str:
    lost = f"{100 * (1 - run.check.seen / run.check.shown):.0f}" if run.check.shown else "—"
    lines = [_row(run.profile.name, run.total, clean, f" {lost:>8} {run.breaks:>6}")]
    lines += [_row(f"  {step.impairment.describe()}", s, clean) for step, s in run.steps]
    if run.recovery_ms is not None:
        lines.append(f"  видео вернулось через {run.recovery_ms / 1000:.1f} с после обрыва")
    if run.check.wrong:
        lines.append(f"  ВНИМАНИЕ: {run.check.wrong} меток не сошлись с логом TestCard")
    return "\n".join(lines)


def write_metrics(writer: MetricsWriter, run: ProfileRun, clean: ViewStats) -> None:
    def write(scenario: str, values: dict[str, float | None]) -> None:
        for metric, value in values.items():
            if value is not None:
                writer.write(scenario, metric, round(value, 1))

    def viewed(stats: ViewStats) -> dict[str, float | None]:
        base = clean.lag_p50_ms
        added = [
            None if lag is None or base is None else lag - base
            for lag in (stats.lag_p50_ms, stats.lag_p95_ms)
        ]
        return {
            "fps_mean": stats.fps,
            "freeze_count_per_min": stats.freezes_per_min,
            "freeze_total_ms_per_min": stats.frozen_ms_per_min,
            "freeze_max_ms": stats.longest_freeze_ms,
            "latency_added_p50_ms": added[0],
            "latency_added_p95_ms": added[1],
        }

    name = run.profile.name
    check = run.check
    write(name, viewed(run.total))
    write(
        name,
        {
            "time_to_first_frame_ms": run.first_frame_ms,
            "dropped_frames_pct": 100 * (1 - check.seen / check.shown) if check.shown else None,
            "unreadable_tags_pct": 100 * run.unread / len(run.frames) if run.frames else None,
            "stream_breaks_count": run.breaks,
            "recovery_ms": run.recovery_ms,
        },
    )
    for i, (_, stats) in enumerate(run.steps, start=1):
        write(f"{name}_step{i}", viewed(stats))


def write_frames(path: Path, run: ProfileRun) -> None:
    """Кадры по одному: чтобы потом построить график или разобраться в странном числе."""
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["camera_us", "arrived_us", "step", "tag", "next_share"])
        for frame in run.frames:
            step = sum(start <= frame.arrived_us for start in run.step_starts_us)
            r = frame.reading
            tag = ["", ""] if r is None else [r.tag, f"{r.share:.2f}"]
            out.writerow([frame.camera_us, frame.arrived_us, step, *tag])


# --- запуск ------------------------------------------------------------------


def _camera_status(camera: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{camera}/api/status", timeout=6) as response:
        return json.load(response)


def _wait_no_viewers(camera: str) -> dict[str, Any]:
    """Второй зритель забирает часть канала и портит замер."""
    for _ in range(5):
        status = _camera_status(camera)
        if status["stream"]["clients"] == 0:
            return status
        time.sleep(1)
    raise RuntimeError("камеру кто-то смотрит: закройте её страницу в браузере")


def _resolve(url: str) -> tuple[str, str]:
    """IPv4 устройства и адрес с ним: mDNS тогда не нужен посреди прогона."""
    parts = urlsplit(url)
    host = parts.hostname or url
    try:
        ip = socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]
    except OSError as e:
        raise RuntimeError(f"{host} не находится в сети: устройство включено?") from e
    return str(ip), f"http://{ip}:{parts.port or 80}"


def _interface_to(ip: str) -> str:
    """Через какой интерфейс компьютер видит камеру."""
    out = subprocess.run(["ip", "route", "get", ip], capture_output=True, text=True, check=True)
    found = re.search(r"\bdev (\S+)", out.stdout)
    if not found:
        raise RuntimeError(f"не понял, через какой интерфейс доступна камера {ip}")
    return found[1]


def _check_clean(dev: str) -> None:
    left = subprocess.run(["tc", "qdisc", "show", "dev", dev], capture_output=True, text=True)
    if "ingress" in left.stdout:
        print(
            f"ВНИМАНИЕ: правила остались, уберите их: sudo tc qdisc del dev {dev} ingress; "
            f"sudo ip link del ifb0; sudo ethtool -K {dev} gro on",
            file=sys.stderr,
        )


def _start_worker() -> None:
    cv2.setNumThreads(1)  # процессов и так по числу ядер
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C обрабатывает главный процесс


def result_dir(root: Path, run_id: str, name: str) -> Path:
    """Папка прогона: ``<время старта>_<о чём прогон>``, без двоеточий в имени."""
    return root / f"{run_id.replace(':', '-')}_{name}"


def run_all(args: argparse.Namespace, profiles: list[Profile]) -> tuple[Path, int]:
    """Прогоняет профили по очереди. Возвращает папку прогона и число меток не из лога."""
    # Закрыли терминал или остановили процесс — правила tc всё равно нужно убрать.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(1))
    sudo = os.geteuid() != 0
    if sudo and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        raise RuntimeError("для tc нужны права: сначала выполните sudo -v в этом же терминале")
    ip, camera = _resolve(args.camera)
    testcard = _resolve(args.testcard)[1]
    dev = args.dev or _interface_to(ip)
    read_log(testcard, limit=1)  # экран Measure открыт?
    status = _wait_no_viewers(camera)
    stream = status["stream"]

    run_id = new_run_id()
    done_dir = result_dir(args.out, run_id, args.name)
    # Имя без пометки папка получит только в конце: прерванный прогон не сойдёт за настоящий.
    out_dir = done_dir.with_name(done_dir.name + INCOMPLETE)
    out_dir.mkdir(parents=True)
    version = f"p4-camera-{status['fw']['version']}"
    minutes = sum(p.duration_s or args.seconds for p in profiles) / 60
    print(f"камера {ip} через {dev}, {version}, {stream['width']}×{stream['height']} MJPEG")
    print(f"профилей: {len(profiles)}, около {minutes:.0f} мин\n\n{HEADER}", flush=True)

    clean: ViewStats | None = None
    wrong = 0
    with (
        ProcessPoolExecutor(initializer=_start_worker) as pool,
        MetricsWriter(
            out_dir / METRICS_FILE, component="video", version=version, run_id=run_id
        ) as writer,
    ):
        try:
            with Netem(dev, ingress=True, src=ip, sudo=sudo) as net:
                for profile in profiles:
                    run = run_profile(net, profile, camera, testcard, args.seconds, pool)
                    if clean is None:
                        clean = run.total
                        if clean.lag_p50_ms is None:
                            raise RuntimeError("даже без искажений камера не прислала кадров")
                    print(report(run, clean), flush=True)
                    write_metrics(writer, run, clean)
                    write_frames(out_dir / f"frames_{profile.name}.csv", run)
                    wrong += run.check.wrong
        finally:
            _check_clean(dev)
    out_dir.rename(done_dir)
    print(f"\nрезультаты: {done_dir}")
    return done_dir, wrong


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m stand.video.run")
    parser.add_argument("profiles", nargs="*", metavar="профиль", help="по умолчанию — все")
    parser.add_argument("--camera", default="http://p4cam.local", help="адрес камеры")
    parser.add_argument("--testcard", default="http://tcard.local", help="адрес TestCard")
    parser.add_argument("--seconds", type=float, default=30, help="длина профиля без шагов")
    parser.add_argument("--dev", help="интерфейс к камере; обычно определяется сам")
    parser.add_argument("--name", help="о чём прогон, для имени папки: loss_vs_jitter")
    parser.add_argument("--out", type=Path, default=RESULTS, help="куда писать")
    return parser


def main(argv: list[str] | None = None) -> int:
    available = load_profiles()
    parser = make_parser()
    args = parser.parse_args(argv)
    if unknown := [name for name in args.profiles if name not in available]:
        parser.error(f"нет профиля {', '.join(unknown)}; есть: {', '.join(available)}")
    chosen = [available[name] for name in args.profiles or available]
    args.name = args.name or "_".join(args.profiles) or "all_profiles"
    if not re.fullmatch(r"[a-z0-9_]+", args.name):
        parser.error("--name: только латинские строчные буквы, цифры и _")

    try:
        _, wrong = run_all(args, [CLEAN, *chosen, CLEAN_AFTER])
        return 1 if wrong else 0
    except KeyboardInterrupt:
        print("\nостановлено, правила сети убраны", file=sys.stderr)
        return 130
    except subprocess.CalledProcessError as e:
        print(f"ошибка: {' '.join(e.cmd)}: {(e.stderr or '').strip()}", file=sys.stderr)
        return 1
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
