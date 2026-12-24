"""Проверка, что камера читает метки: ``python -m stand.video.analyze --seconds 10``.

Нужны обе платы, на TestCard открыт экран Measure. Код возврата 1 — меток не видно или номера
не сошлись с логом TestCard.
"""

from __future__ import annotations

import argparse
import sys
from http.client import HTTPException

from stand.video.analyze.check import check_against_log
from stand.video.analyze.tags import read_jpeg
from stand.video.pattern.testcard import read_log
from stand.video.viewer.mjpeg import record


def run(camera: str, testcard: str, seconds: float) -> int:
    before = read_log(testcard, limit=1)
    frames = record(camera, seconds)
    # Запас в 2 с: поток открывается не мгновенно, и время первого кадра известно примерно.
    log = read_log(testcard, start=max(0, before.next - 2000 // before.period_ms))
    if log.session != before.session:
        raise RuntimeError("экран Measure на TestCard перезапустили во время записи")
    if len(frames) < 2:
        raise RuntimeError("камера прислала всего один кадр")

    readings = [(f.camera_us, read_jpeg(f.jpeg)) for f in frames]
    good = [(at, reading) for at, reading in readings if reading is not None]
    span = (frames[-1].arrived_us - frames[0].arrived_us) / 1e6
    lost = frames[-1].seq - frames[0].seq + 1 - len(frames)
    unread = len(frames) - len(good)
    mixed = sum(reading.mixed for _, reading in good)
    print(f"кадров: {len(frames)} за {span:.1f} с, {(len(frames) - 1) / span:.1f} к/с")
    print(f"не дошло по номерам камеры: {lost}")
    print(f"метка не прочиталась: {unread} ({100 * unread / len(frames):.1f} %)")
    print(f"кадров с двумя метками: {mixed}")
    if not good:
        print("ни одной метки: проверьте, что она в кадре целиком, с белым полем вокруг")
        return 1

    check = check_against_log(good, log.frames, before.next, log.period_ms)
    low, high = check.spread_ms
    print(f"сошлось с логом TestCard: {check.matched} из {len(good)}", end="")
    print(f", разброс {low:+.0f}…{high:+.0f} мс")
    print(f"меток показано: {check.shown}, попало в съёмку: {check.seen}")
    return 1 if check.wrong else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.video.analyze")
    parser.add_argument("--camera", default="http://p4cam.local", help="адрес камеры")
    parser.add_argument("--testcard", default="http://tcard.local", help="адрес TestCard")
    parser.add_argument("--seconds", type=float, default=10, help="сколько записывать")
    args = parser.parse_args(argv)
    try:
        return run(args.camera.rstrip("/"), args.testcard.rstrip("/"), args.seconds)
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
