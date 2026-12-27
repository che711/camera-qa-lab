"""Картинки COCO для TestCard: скачать, подогнать под экран и загрузить на плату.

    python -m stand.detection.coco            # то же, что make coco

В репозитории только список ``coco.csv``: сами фотографии принадлежат авторам с Flickr. Имя
картинки — что на ней есть и номер в COCO val2017: ``cat-person-570664``.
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
SOURCE = "http://images.cocodataset.org/val2017/{:012d}.jpg"
OUR_NAME = re.compile(r"(cat|dog|car|person)(-(cat|dog|car|person))*-\d+")

# Ширина и высота той части экрана TestCard, которую видит камера: на стенде экран стоит
# вертикально. См. drawImage в firmware/testcard/src/main.cpp.
VIEW = (320, 368)
JPEG_QUALITY = 85  # с 90 на плату поместилось бы меньше 100 картинок
TIMEOUT_S = 15
ATTEMPTS = 3


def read_list(path: Path = LIST) -> dict[str, str]:
    """Имя картинки → SHA-256 исходного файла."""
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
            raise RuntimeError(f"{url}: {e.code} {text}") from e  # повтор не поможет
        except (OSError, HTTPException):  # HTTPException — ответ оборвался на середине
            if attempt == ATTEMPTS:
                raise
            time.sleep(1)
    raise AssertionError("недостижимо")


def original(name: str, sha256: str, cache: Path = CACHE) -> bytes:
    """Исходная картинка: из папки ``cache`` или с сайта COCO. Файл сверяется с суммой из списка."""
    path = cache / f"{coco_id(name):012d}.jpg"
    data = path.read_bytes() if path.exists() else b""
    if hashlib.sha256(data).hexdigest() != sha256:
        data = request(SOURCE.format(coco_id(name)))
        if hashlib.sha256(data).hexdigest() != sha256:
            raise RuntimeError(f"{name}: скачался не тот файл, сумма не сошлась")
        cache.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return data


def for_screen(jpeg: bytes) -> bytes:
    """Та же картинка целиком, вписанная в видимую часть экрана."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
    if image is None:
        raise RuntimeError("это не картинка")
    h, w = image.shape[:2]
    scale = min(VIEW[0] / w, VIEW[1] / h)
    image = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    # Цвет в полном разрешении: обычное сжатие 4:2:0 размыло бы его ещё до экрана.
    options = [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY]
    options += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
    return cv2.imencode(".jpg", image, options)[1].tobytes()


def stored(testcard_url: str) -> dict[str, int]:
    """Что уже лежит на плате: имя → размер файла."""
    answer: dict[str, Any] = json.loads(request(f"{testcard_url}/api/images"))
    return {row["name"]: row["bytes"] for row in answer["images"]}


def sync(testcard_url: str, pictures: dict[str, bytes]) -> tuple[int, int]:
    """Приводит картинки COCO на плате к списку. Возвращает, сколько загружено и удалено.

    Файлы с другими именами загрузил кто-то сам, их не трогаем.
    """
    there = stored(testcard_url)
    old = [name for name in there if OUR_NAME.fullmatch(name) and name not in pictures]
    for name in old:
        request(f"{testcard_url}/api/image?name={name}", "DELETE")
    new = [name for name in sorted(pictures) if there.get(name) != len(pictures[name])]
    for n, name in enumerate(new, 1):
        request(f"{testcard_url}/api/image?name={name}", "POST", pictures[name])
        print(f"\r{n} из {len(new)}", end="", flush=True)
    if new:
        print()
    return len(new), len(old)


def show(testcard_url: str, name: str, jpeg: bytes) -> dict[str, Any]:
    """Показывает картинку, не сохраняя её на плате.

    Возвращается, когда картинка нарисована целиком. В ответе — состояние платы, ``time_us`` — её
    часы в этот момент.
    """
    url = f"{testcard_url}/api/show?name={name}"
    answer: dict[str, Any] = json.loads(request(url, "POST", jpeg))
    if not answer["sent"] or answer["picture"] != name:
        raise RuntimeError(f"{name}: плата занята, картинка ещё не на экране")
    return answer


def main() -> int:
    parser = argparse.ArgumentParser(description="Загрузить картинки COCO на TestCard")
    parser.add_argument("--testcard", default="http://tcard.local")
    args = parser.parse_args()
    names = read_list()
    try:
        with ThreadPoolExecutor(8) as pool:
            files = pool.map(lambda item: for_screen(original(*item)), names.items())
            pictures = dict(zip(names, files, strict=True))
        loaded, removed = sync(args.testcard.rstrip("/"), pictures)
    except (OSError, RuntimeError) as e:
        print(f"не получилось: {e}", file=sys.stderr)
        return 1
    print(f"на плате {len(pictures)} картинок: загружено {loaded}, удалено {removed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
