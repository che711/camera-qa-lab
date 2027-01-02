"""The password of the camera page goes to the camera, and nowhere else."""

import base64
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError

import pytest

from stand.common import login

STAND = Path(login.__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def forget(monkeypatch):
    monkeypatch.setattr(login, "_known", {})


@pytest.fixture
def server():
    """Answers 401 to everybody and keeps the headers."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            got.append(self.headers["Authorization"])
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass

    got = []
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}", got
        server.shutdown()


def project(folder: Path, *lines: str) -> Path:
    (folder / "main").mkdir()
    (folder / "main" / "secrets.h").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("written", "password"),
    [
        ('"pass word" // a remark with "quotes"', "pass word"),
        (r'"a\"b\\c"', r'a"b\c'),
        ('"пароль"', "пароль"),
        ('""', None),
    ],
)
def test_password_from_the_firmware(tmp_path, written, password):
    folder = project(tmp_path, f"#define WEB_PASSWORD {written}", '#define OTA_PASSWORD "x"')
    assert login.secret(folder, "WEB_PASSWORD") == password
    login.log_in("http://192.0.2.1", folder)
    header = login.headers("http://192.0.2.1:80/stream").get("Authorization", "")
    sent = base64.b64decode(header.removeprefix("Basic ")).decode()
    assert sent == (f"camera:{password}" if password else "")


def test_no_firmware_project(tmp_path):
    login.log_in("http://192.0.2.1", tmp_path)
    assert login.headers("http://192.0.2.1") == {}


def test_nobody_else_gets_it(tmp_path, server):
    url, got = server
    login.log_in("http://192.0.2.1", project(tmp_path, '#define WEB_PASSWORD "secret"'))
    assert login.headers("http://192.0.2.2") == login.headers("http://192.0.2.1:8080") == {}
    with pytest.raises(HTTPError):
        login.urlopen(f"{url}/api/status")
    assert got == [None]


def test_refused_password_is_explained_but_not_shown(tmp_path, server):
    url, got = server
    login.log_in(url, project(tmp_path, '#define WEB_PASSWORD "secret"'))
    with pytest.raises(
        RuntimeError, match=r"WEB_PASSWORD in .*secrets\.h must be the one"
    ) as error:
        login.urlopen(f"{url}/api/status")
    assert got[0].startswith("Basic ")
    assert "secret" not in str(error.value).replace("secrets.h", "")


def test_every_request_to_the_camera_goes_through_it():
    """A request with urllib itself works until the camera has a password."""
    others = {"common/login.py", "video/pattern/testcard.py"}  # the second one: only the TestCard
    others |= {"detection/dataset.py", "detection/history.py"}  # the site of COCO and MLflow
    files = {str(path.relative_to(STAND)): path for path in STAND.rglob("*.py")}
    direct = {name for name, path in files.items() if "urllib.request.urlopen" in path.read_text()}
    assert direct <= others
    for name, path in files.items():
        text = path.read_text(encoding="utf-8")
        assert len(re.findall(r"HTTPConnection\(", text)) <= text.count("login.headers("), name
