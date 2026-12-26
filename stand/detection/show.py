"""Показать на TestCard картинки с компьютера. На плате они не сохраняются, поэтому их может
быть сколько угодно.

    python -m stand.detection.show ml/data/coco              # вся папка по очереди
    python -m stand.detection.show photo.jpg --interval 10   # сколько секунд стоит каждая
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from stand.detection import coco

SUFFIXES = {".jpg", ".jpeg", ".png"}


def find(paths: list[Path]) -> list[Path]:
    """Файлы как есть, из папок — все картинки по алфавиту."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(p for p in path.iterdir() if p.suffix.lower() in SUFFIXES)
        else:
            found.append(path)
    return found


def screen_name(path: Path) -> str:
    """Имя для платы: латинские буквы, цифры и дефис, до 31 символа."""
    return re.sub(r"[^A-Za-z0-9]+", "-", path.stem)[:31]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Показать на TestCard картинки с компьютера")
    parser.add_argument("paths", nargs="+", type=Path, help="файлы и папки")
    parser.add_argument("--interval", type=float, default=5, help="сколько секунд стоит каждая")
    parser.add_argument("--testcard", default="http://tcard.local")
    args = parser.parse_args(argv)
    try:
        files = find(args.paths)
        for n, path in enumerate(files, 1):
            if n > 1:
                time.sleep(args.interval)
            name = screen_name(path)
            try:
                picture = coco.for_screen(path.read_bytes())
            except RuntimeError as e:
                raise RuntimeError(f"{path}: {e}") from e
            coco.show(args.testcard.rstrip("/"), name, picture)
            print(f"{n} из {len(files)}: {name}", flush=True)
    except (OSError, RuntimeError) as e:
        print(f"не получилось: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    if not files:
        print("картинок не нашлось", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
