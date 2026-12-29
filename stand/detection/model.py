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
class Chip:
    """The file for the camera."""

    url: str
    sha256: str
    answer: str  # what the camera must answer to its test picture, see models.yaml


@dataclass(frozen=True)
class Model:
    url: str
    sha256: str
    chip: Chip | None = None  # the same model for the camera

    @property
    def file(self) -> str:
        return self.url.rsplit("/", 1)[1]


def _fields(where: str, raw: object, names: tuple[str, ...], suffix: str) -> dict[str, str]:
    if not isinstance(raw, dict) or set(raw) != set(names):
        raise RuntimeError(f"{where}: expected exactly {' and '.join(names)}")
    fields = {name: str(raw[name]) for name in names}
    if not re.fullmatch(rf"https://\S+/[^/\s]+{re.escape(suffix)}", fields["url"]):
        raise RuntimeError(f"{where}: url must be an https link to an {suffix} file")
    for name in names[1:]:
        if not re.fullmatch(r"[0-9a-f]{64}", fields[name]):
            raise RuntimeError(f"{where}: {name} must be 64 digits from 0 to f")
    return fields


def read(path: Path = LIST) -> dict[str, Model]:
    """Role → its model."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != set(ROLES):
        raise RuntimeError(f"{path}: expected exactly {' and '.join(ROLES)}")
    models = {}
    for role, fields in raw.items():
        where, chip = f"{path}: {role}", None
        if isinstance(fields, dict) and "chip" in fields:
            names = ("url", "sha256", "answer")
            chip = Chip(**_fields(f"{where}: chip", fields.pop("chip"), names, ".espdl"))
        models[role] = Model(**_fields(where, fields, ("url", "sha256"), ".onnx"), chip=chip)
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
