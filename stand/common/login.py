"""The password of the camera page, for every request of the stand to the camera.

Since 1.9.0 the camera refuses a request without it: 401, HTTP Basic, the name may be any. It is
``WEB_PASSWORD`` from ``main/secrets.h`` of the firmware project. An older firmware ignores it.

Here it is kept apart from the address: an address with the password would get into the logs and
the reports. Only the camera gets it, the TestCard and the sites on the internet do not.
"""

from __future__ import annotations

import base64
import re
import urllib.request
from collections.abc import Mapping
from http.client import HTTPResponse
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[3] / "esp32p4-guard-camera"

Place = tuple[str | None, int]
_known: dict[Place, tuple[dict[str, str], Path]] = {}  # the header and where its password is from


def _secrets(project: Path) -> Path:
    return project / "main" / "secrets.h"


def secret(project: Path, name: str) -> str | None:
    """A password from the firmware project, it is not in git. None: it is empty or not there."""
    file = _secrets(project)
    text = file.read_text("utf-8") if file.exists() else ""
    found = re.search(rf'^#define {name}\s+"((?:[^"\\]|\\.)+)"', text, re.M)
    return re.sub(r"\\(.)", r"\1", found[1]) if found else None  # \" and \\ of the C language


def _place(url: str) -> Place:
    parts = urlsplit(url)
    return parts.hostname, parts.port or 80


def log_in(camera: str, project: Path | None = None) -> None:
    """From now on the requests to this address have the password."""
    project = project or PROJECT
    password = secret(project, "WEB_PASSWORD")
    text = base64.b64encode(f"camera:{password}".encode()).decode()
    _known[_place(camera)] = ({"Authorization": f"Basic {text}"} if password else {}, project)


def headers(url: str) -> dict[str, str]:
    """For a connection that does not go through :func:`urlopen`."""
    return dict(_known.get(_place(url), ({}, None))[0])


def urlopen(
    url: str,
    body: bytes | None = None,
    timeout: float = 10,
    method: str | None = None,
    more: Mapping[str, str] | None = None,
) -> HTTPResponse:
    """As in urllib, with the password if the address is the camera. ``more``: other headers."""
    request = urllib.request.Request(url, body, dict(more or {}), method=method)
    for name, value in headers(url).items():
        request.add_unredirected_header(name, value)
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except HTTPError as e:
        if e.code != 401 or _place(url) not in _known:
            raise
        raise RuntimeError(
            "the camera did not accept the password of its page: WEB_PASSWORD in "
            f"{_secrets(_known[_place(url)][1])} must be the one that the camera was built with"
        ) from None
