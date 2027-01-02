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
# The headers, the one in use is the first, and where the password is from.
_known: dict[Place, tuple[list[dict[str, str]], Path]] = {}


class Refused(RuntimeError):
    """The camera has another password."""


def _secrets(project: Path) -> Path:
    return project / "main" / "secrets.h"


def find(secrets: str, name: str) -> str | None:
    """A password from the text of ``secrets.h``. None: it is empty or not there."""
    found = re.search(rf'^#define {name}\s+"((?:[^"\\]|\\.)+)"', secrets, re.M)
    return re.sub(r"\\(.)", r"\1", found[1]) if found else None  # \" and \\ of the C language


def secret(project: Path, name: str) -> str | None:
    """A password from the firmware project, it is not in git."""
    file = _secrets(project)
    return find(file.read_text("utf-8") if file.exists() else "", name)


def _place(url: str) -> Place:
    parts = urlsplit(url)
    return parts.hostname, parts.port or 80


def _header(password: str | None) -> dict[str, str]:
    text = base64.b64encode(f"camera:{password}".encode()).decode()
    return {"Authorization": f"Basic {text}"} if password else {}


def log_in(camera: str, project: Path | None = None) -> None:
    """From now on the requests to this address have the password."""
    project = project or PROJECT
    _known[_place(camera)] = ([_header(secret(project, "WEB_PASSWORD"))], project)


def log_in_old(camera: str, secrets: str) -> None:
    """After :func:`log_in`: the password from this older ``secrets.h`` may fit too.

    When the camera refuses one of them, the request goes again with the other.
    """
    if password := find(secrets, "WEB_PASSWORD"):
        _known[_place(camera)][0].append(_header(password))


def headers(url: str) -> dict[str, str]:
    """For a connection that does not go through :func:`urlopen`."""
    return dict(_known.get(_place(url), ([{}], None))[0][0])


def urlopen(
    url: str,
    body: bytes | None = None,
    timeout: float = 10,
    method: str | None = None,
    more: Mapping[str, str] | None = None,
) -> HTTPResponse:
    """As in urllib, with the password if the address is the camera. ``more``: other headers."""
    passwords, project = _known.get(_place(url), ([{}], None))
    for _ in range(len(passwords)):
        request = urllib.request.Request(url, body, dict(more or {}), method=method)
        for name, value in passwords[0].items():
            request.add_unredirected_header(name, value)
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except HTTPError as e:
            if e.code != 401 or project is None:
                raise
            passwords[:] = passwords[1:] + passwords[:1]  # the next one becomes the first
    raise Refused(
        "the camera did not accept the password of its page: WEB_PASSWORD in "
        f"{_secrets(project or PROJECT)} must be the one that the camera was built with"
    )
