"""Show pictures from the computer on the TestCard. They are not saved on the board, so there can be
any number of them.

    python -m stand.detection.show ml/data/coco              # the whole folder, one by one
    python -m stand.detection.show photo.jpg --interval 10   # how many seconds each one stays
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
    """Files as they are; from folders, all the pictures in alphabetical order."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(p for p in path.iterdir() if p.suffix.lower() in SUFFIXES)
        else:
            found.append(path)
    return found


def screen_name(path: Path) -> str:
    """A name for the board: Latin letters, digits and hyphens, up to 31 characters."""
    return re.sub(r"[^A-Za-z0-9]+", "-", path.stem)[:31]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show pictures from the computer on the TestCard")
    parser.add_argument("paths", nargs="+", type=Path, help="files and folders")
    parser.add_argument("--interval", type=float, default=5, help="how many seconds each one stays")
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
            print(f"{n} of {len(files)}: {name}", flush=True)
    except (OSError, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    if not files:
        print("no pictures found", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
