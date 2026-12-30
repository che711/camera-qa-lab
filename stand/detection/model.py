"""The models from ``scenarios/detection/models.yaml``: the current one and the candidate.

    python -m stand.detection.model     # download both to ml/models, 10.5 MB each

These are ordinary models (fp32), for the computer. The same models for the camera (int8, 3 MB) are
downloaded by ``stand.detection.hil`` when it needs them. The files are not in git: the script
compares their checksums, so everybody checks the same models.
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
    answer: str | None = None  # to the test picture, see models.yaml; None: not known yet


@dataclass(frozen=True)
class Model:
    url: str
    sha256: str
    chip: Chip | None = None  # the same model for the camera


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
            raw_chip, names = fields.pop("chip"), ("url", "sha256", "answer")
            if role == CANDIDATE and isinstance(raw_chip, dict) and "answer" not in raw_chip:
                names = names[:2]
            chip = Chip(**_fields(f"{where}: chip", raw_chip, names, ".espdl"))
        models[role] = Model(**_fields(where, fields, ("url", "sha256"), ".onnx"), chip=chip)
    return models


def _fetch(role: str, file: Model | Chip, folder: Path) -> Path:
    # Two models may have the same file name.
    path = folder / file.sha256[:7] / file.url.rsplit("/", 1)[1]
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != file.sha256:
        data = coco.request(file.url)
        if hashlib.sha256(data).hexdigest() != file.sha256:
            raise RuntimeError(f"{role}: wrong file downloaded, the checksum does not match")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return path


def fetch(role: str = CURRENT, folder: Path = FOLDER) -> Path:
    """The file of the model: from ``folder`` or from its link. The checksum must match."""
    return _fetch(role, read()[role], folder)


def fetch_chip(role: str = CURRENT, folder: Path = FOLDER) -> tuple[Path, str | None]:
    """The same for the file of the camera, and what the camera must answer to its test picture."""
    chip = read()[role].chip
    if not chip:
        raise RuntimeError(f"{role}: no file for the camera in {LIST.name}, field chip")
    return _fetch(role, chip, folder), chip.answer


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
