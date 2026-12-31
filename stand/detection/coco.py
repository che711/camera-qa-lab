"""COCO pictures for the TestCard: download, fit to the screen and upload to the board.

    python -m stand.detection.coco            # the same as make coco

The repository holds only the list, ``coco.csv``: the photos belong to their authors on Flickr. The
name of a picture is what is in it plus its number in COCO val2017: ``cat-person-570664``.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from typing import Any

import cv2
import numpy as np

LIST = Path(__file__).with_name("coco.csv")
CACHE = Path("ml/data/coco")
# The same files as on http://images.cocodataset.org. That name has no valid certificate, and a page
# that is opened over https shows no pictures from http.
SOURCE = "https://s3.amazonaws.com/images.cocodataset.org/val2017/{:012d}.jpg"
OUR_NAME = re.compile(r"(cat|dog|car|person)(-(cat|dog|car|person))*-\d+")

# Width and height of the part of the TestCard screen that the camera sees: on the stand the screen
# is upright. See drawImage in firmware/testcard/src/main.cpp.
VIEW = (320, 368)
JPEG_QUALITY = 85  # with 90, fewer than 100 pictures would fit on the board
TIMEOUT_S = 15
ATTEMPTS = 3


def read_list(path: Path = LIST) -> dict[str, str]:
    """Picture name → SHA-256 of the original file."""
    with path.open(encoding="utf-8", newline="") as f:
        return {row["name"]: row["sha256"] for row in csv.DictReader(f)}


def coco_id(name: str) -> int:
    return int(name.rsplit("-", 1)[1])


def request(url: str, method: str = "GET", body: bytes | None = None) -> bytes:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            question = urllib.request.Request(url, data=body, method=method)
            with urllib.request.urlopen(question, timeout=TIMEOUT_S) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace").strip()
            raise RuntimeError(f"{url}: {e.code} {text}") from e  # trying again will not help
        except (OSError, HTTPException):  # HTTPException: the answer broke off halfway
            if attempt == ATTEMPTS:
                raise
            time.sleep(1)
    raise AssertionError("unreachable")


def original(name: str, sha256: str, cache: Path = CACHE) -> bytes:
    """The original picture: from ``cache`` or from the COCO site. Its checksum must match."""
    path = cache / f"{coco_id(name):012d}.jpg"
    data = path.read_bytes() if path.exists() else b""
    if hashlib.sha256(data).hexdigest() != sha256:
        data = request(SOURCE.format(coco_id(name)))
        if hashlib.sha256(data).hexdigest() != sha256:
            raise RuntimeError(f"{name}: wrong file downloaded, the checksum does not match")
        cache.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return data


def for_screen(jpeg: bytes) -> bytes:
    """The same whole picture, fitted into the visible part of the screen."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
    if image is None:
        raise RuntimeError("this is not a picture")
    h, w = image.shape[:2]
    scale = min(VIEW[0] / w, VIEW[1] / h)
    image = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    # Color in full resolution: the usual 4:2:0 compression would blur it before the screen does.
    options = [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY]
    options += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
    return cv2.imencode(".jpg", image, options)[1].tobytes()


def stored(testcard_url: str) -> dict[str, int]:
    """What is already on the board: name → file size."""
    answer: dict[str, Any] = json.loads(request(f"{testcard_url}/api/images"))
    return {row["name"]: row["bytes"] for row in answer["images"]}


def sync(testcard_url: str, pictures: dict[str, bytes]) -> tuple[int, int]:
    """Makes the COCO pictures on the board match the list. Returns how many were added and removed.

    Files with other names were uploaded by somebody by hand, those are left alone.
    """
    there = stored(testcard_url)
    old = [name for name in there if OUR_NAME.fullmatch(name) and name not in pictures]
    for name in old:
        request(f"{testcard_url}/api/image?name={name}", "DELETE")
    new = [name for name in sorted(pictures) if there.get(name) != len(pictures[name])]
    for n, name in enumerate(new, 1):
        request(f"{testcard_url}/api/image?name={name}", "POST", pictures[name])
        print(f"\r{n} of {len(new)}", end="", flush=True)
    if new:
        print()
    return len(new), len(old)


def show(testcard_url: str, name: str, jpeg: bytes) -> dict[str, Any]:
    """Shows a picture without saving it on the board.

    Returns when the whole picture is drawn. The answer is the state of the board, ``time_us`` is
    its clock at that moment.
    """
    url = f"{testcard_url}/api/show?name={name}"
    answer: dict[str, Any] = json.loads(request(url, "POST", jpeg))
    if not answer["sent"] or answer["picture"] != name:
        raise RuntimeError(f"{name}: the board is busy, the picture is not on the screen yet")
    return answer


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload the COCO pictures to the TestCard")
    parser.add_argument("--testcard", default="http://tcard.local")
    args = parser.parse_args()
    names = read_list()
    try:
        with ThreadPoolExecutor(8) as pool:
            files = pool.map(lambda item: for_screen(original(*item)), names.items())
            pictures = dict(zip(names, files, strict=True))
        loaded, removed = sync(args.testcard.rstrip("/"), pictures)
    except (OSError, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"{len(pictures)} pictures on the board: {loaded} uploaded, {removed} removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
