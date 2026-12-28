"""The model that is on the camera now: YOLO11n with a 320×320 input, made by Espressif.

    python -m stand.detection.model     # download to ml/models, 10.5 MB

This is the ordinary version of the model (fp32), for the computer. The file is not in git: the
script takes it from a fixed commit of esp-dl and compares the checksum, so everybody checks the
same model. The settings of the boxes come from ``coco_detect.cpp`` of the same commit.
"""

from __future__ import annotations

import hashlib
import sys
from http.client import HTTPException
from pathlib import Path

from stand.detection import coco

# For a new version: change the commit and take the sha256 of the file downloaded from it.
COMMIT = "41044a0665fdd6639f98bf08b68c999744255cae"  # esp-dl, 2026-11-30
SHA256 = "32373f60890c1be333e78eed4e707296dbc44b13c7291fae8f595a7cff68d1b5"
NAME = "yolo11n_320.onnx"
URL = (
    f"https://raw.githubusercontent.com/espressif/esp-dl/{COMMIT}/models/coco_detect/models/{NAME}"
)
FOLDER = Path("ml/models")


def fetch(folder: Path = FOLDER) -> Path:
    """The file of the model: from ``folder`` or from GitHub. Its checksum must match."""
    path = folder / NAME
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != SHA256:
        data = coco.request(URL)
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise RuntimeError(f"{NAME}: wrong file downloaded, the checksum does not match")
        folder.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return path


def main() -> int:
    try:
        path = fetch()
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"{path}: the checksum matches, sha256 {SHA256}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
