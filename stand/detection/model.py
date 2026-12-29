"""The models from ``scenarios/detection/models.yaml``: the current one and the candidate.

    python -m stand.detection.model     # download both to ml/models, 10.5 MB each

These are ordinary models (fp32), for the computer. The files are not in git: the script downloads
them and compares the checksums, so everybody checks the same models.
"""

from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path

import yaml

from stand.detection import coco, sets

LIST = sets.LISTS / "models.yaml"
CURRENT, CANDIDATE = ROLES = ("current", "candidate")
FOLDER = Path("ml/models")


@dataclass(frozen=True)
class Model:
    url: str
    sha256: str

    @property
    def file(self) -> str:
        return self.url.rsplit("/", 1)[1]


def read(path: Path = LIST) -> dict[str, Model]:
    """Role → its model."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != set(ROLES):
        raise RuntimeError(f"{path}: expected exactly {' and '.join(ROLES)}")
    models = {}
    for role, fields in raw.items():
        if not isinstance(fields, dict) or set(fields) != {"url", "sha256"}:
            raise RuntimeError(f"{path}: {role}: expected exactly url and sha256")
        url, sha256 = str(fields["url"]), str(fields["sha256"])
        if not re.fullmatch(r"https://\S+/[^/\s]+\.onnx", url):
            raise RuntimeError(f"{path}: {role}: url must be an https link to an .onnx file")
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise RuntimeError(f"{path}: {role}: sha256 must be 64 digits from 0 to f")
        models[role] = Model(url, sha256)
    return models


def fetch(role: str = CURRENT, folder: Path = FOLDER) -> Path:
    """The file of the model: from ``folder`` or from its link. The checksum must match."""
    model = read()[role]
    path = folder / model.sha256[:7] / model.file  # two models may have the same file name
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != model.sha256:
        data = coco.request(model.url)
        if hashlib.sha256(data).hexdigest() != model.sha256:
            raise RuntimeError(f"{role}: wrong file downloaded, the checksum does not match")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return path


def main() -> int:
    try:
        for role in ROLES:
            print(f"{role}: {fetch(role)}, the checksum matches")
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
