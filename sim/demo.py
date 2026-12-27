"""Цепочка видео без железа: ``make demo``.

Программа рисует экран TestCard, ``ffmpeg`` сжимает его в H.264, MediaMTX отдаёт по WebRTC, Chrome
показывает, а стенд записывает кадры и читает в них метки. Код возврата 1 — цепочка не работает,
тогда логи и кадры остаются в ``out/demo``.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import signal
import sys
import traceback
from collections.abc import Sequence
from itertools import zip_longest
from pathlib import Path
from typing import NoReturn

from sim.source import FPS, Source
from sim.testcard import HEIGHT, PERIOD_MS, WIDTH
from stand.video.analyze.order import OrderCheck, check_order
from stand.video.analyze.tags import TagReading, read_jpeg
from stand.video.mediamtx import PLAYER_URL, PUBLISH_URL, MediaMTX
from stand.video.viewer.webrtc import Recording, record

MIN_SHARE = 0.95  # доля кадров с прочитанной меткой и доля номеров, дошедших до зрителя
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
SAVE_DIR = Path(__file__).resolve().parents[1] / "out" / "demo"


def find_problems(
    readings: Sequence[TagReading | None], order: OrderCheck, seconds: float
) -> list[str]:
    """Что не так с записью длиной ``seconds``. Пустой список — цепочка работает."""
    problems = []
    read = sum(reading is not None for reading in readings)
    if read < MIN_SHARE * len(readings) or not read:
        problems.append(f"метка прочиталась меньше чем в {MIN_SHARE:.0%} кадров")
    if order.backwards:
        problems.append("номера идут не по порядку")
    # Без этого замершая картинка сошла бы за исправную: старые кадры читаются отлично.
    if order.seen < MIN_SHARE * seconds * 1000 / PERIOD_MS:
        problems.append(f"до зрителя дошло меньше {MIN_SHARE:.0%} номеров")
    return problems


def report(
    recording: Recording, readings: Sequence[TagReading | None], order: OrderCheck, seconds: float
) -> str:
    read = sum(reading is not None for reading in readings)
    shown = round(seconds * 1000 / PERIOD_MS)
    stats = recording.stats[-1]
    lines = [
        f"кадров записано: {len(readings)}, {len(readings) / seconds:.1f} к/с",
        f"метка прочиталась: {read} из {len(readings)} ({read / len(readings):.1%})",
        f"разных номеров: {order.seen} (источник показал {shown}), "
        f"пропущено: {order.skipped}, шагов назад: {order.backwards}",
        f"по данным Chrome {recording.browser} (getStats): {stats['codec']}, "
        f"раскодировано кадров {stats['framesDecoded']}, выброшено {stats['framesDropped']}, "
        f"потеряно пакетов {stats['packetsLost']}, замираний {stats['freezeCount']}",
    ]
    if len(recording.stats) > 1:
        lines.append(f"ВНИМАНИЕ: видео обрывалось, подключений: {len(recording.stats)}")
    return "\n".join(lines)


def _show(server: MediaMTX, source: Source, seconds: float) -> Recording:
    with server, source:
        print(f"источник: {WIDTH}×{HEIGHT}, {FPS} к/с, новая метка каждые {PERIOD_MS} мс")
        print(f"запись {seconds:g} с из плеера {PLAYER_URL}", flush=True)
        try:
            return record(PLAYER_URL, seconds)
        finally:  # если упал источник или сервер, причина там, а не в браузере
            source.check()
            server.check()


def _save(
    server: MediaMTX,
    source: Source,
    recording: Recording | None,
    readings: Sequence[TagReading | None],
    error: str,
) -> None:
    """Складывает в ``SAVE_DIR`` то, по чему видно, на каком шаге цепочка сломалась."""
    (SAVE_DIR / "frames").mkdir(parents=True)
    for name, text in {"mediamtx": server.log, "ffmpeg": source.log, "error": error}.items():
        (SAVE_DIR / f"{name}.log").write_text(text, encoding="utf-8")
    with (SAVE_DIR / "source.csv").open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["frame", "late_ms"])
        out.writerows((i, round(late * 1000)) for i, late in enumerate(source.late_s))
    if recording is None:
        return
    stats = {"browser": recording.browser, "connections": recording.stats}
    (SAVE_DIR / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    with (SAVE_DIR / "frames.csv").open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["frame", "arrived_us", "tag"])
        for i, (frame, reading) in enumerate(zip_longest(recording.frames, readings)):
            out.writerow([i, frame.arrived_us, "" if reading is None else reading.tag])
            (SAVE_DIR / "frames" / f"{i:04d}.jpg").write_bytes(frame.jpeg)


def _stop(*_: object) -> NoReturn:
    """Первый сигнал останавливает показ, следующие не должны сорвать уборку."""
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sim.demo")
    parser.add_argument("--mediamtx", type=Path, required=True, help="программа MediaMTX")
    parser.add_argument("--seconds", type=float, default=10, help="сколько записывать")
    args = parser.parse_args(argv)
    for number in STOP_SIGNALS:
        signal.signal(number, _stop)
    shutil.rmtree(SAVE_DIR, ignore_errors=True)  # осталось от прошлой неудачи
    server, source = MediaMTX(args.mediamtx), Source(PUBLISH_URL)
    recording, readings, error = None, [], ""
    try:
        recording = _show(server, source, args.seconds)
        # Кадры разбираются, когда всё уже остановлено: иначе разбор мешал бы показу.
        readings = [read_jpeg(frame.jpeg) for frame in recording.frames]
        order = check_order([reading.tag for reading in readings if reading is not None])
    except KeyboardInterrupt:
        print("\nостановлено, всё убрано", file=sys.stderr)
        code = 130
    except (OSError, RuntimeError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        error = "".join(traceback.format_exception(e))
        code = 1
    else:
        print(report(recording, readings, order, args.seconds))
        problems = find_problems(readings, order, args.seconds)
        print(f"\nНЕ РАБОТАЕТ: {'; '.join(problems)}" if problems else "\nцепочка работает")
        code = 1 if problems else 0
    if code:
        _save(server, source, recording, readings, error)
        print(f"логи и кадры: {SAVE_DIR}")
    return code


if __name__ == "__main__":
    sys.exit(main())
