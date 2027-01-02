import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stand.video import boards
from stand.video.boards import only_run, prepared
from stand.video.run import check_rights

WANTED = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 40}


class Boards(BaseHTTPRequestHandler):
    """The camera and the TestCard at one address."""

    def log_message(self, *_):
        pass

    def answer(self, value, code=200):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/frames"):
            self.answer({"running": self.server.screen == "measure"})
        else:
            self.answer(self.server.settings)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/api/screen"):
            self.server.screen = self.path.partition("name=")[2]
            self.answer({})
            return
        change = json.loads(body)
        self.server.changes.append(change)
        if self.server.broken:
            self.answer({"error": "camera did not accept the settings"}, 500)
            return
        self.server.settings |= change
        self.answer(self.server.settings)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(boards.time, "sleep", lambda _: None)
    with ThreadingHTTPServer(("127.0.0.1", 0), Boards) as server:
        server.settings = {"mode": dict(WANTED["mode"]), "quality": 90, "fixed_color": True}
        server.screen, server.changes, server.broken = "menu", [], False
        server.url = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def test_sets_what_differs_and_puts_it_back(server, caplog):
    with prepared(server.url, server.url, WANTED):
        assert server.settings["quality"] == 40
        assert server.screen == "measure"
    assert server.settings["quality"] == 90
    assert server.changes == [{"quality": 40}, {"quality": 90}]  # the mode was already right
    assert caplog.messages == [
        'camera for the time of the test: {"quality": 90} → {"quality": 40}',
        "the TestCard shows the Measure screen",
        'camera settings restored: {"quality": 90}',
    ]


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt, SystemExit])
def test_puts_settings_back_when_run_is_interrupted(server, error):
    with pytest.raises(error), prepared(server.url, server.url, WANTED):
        raise error
    assert server.settings["quality"] == 90


def test_leaves_ready_camera_alone(server):
    server.settings["quality"] = 40
    with prepared(server.url, server.url, WANTED):
        pass
    assert server.changes == []


def test_lost_camera_does_not_hide_test_result(server, capsys):
    with prepared(server.url, server.url, WANTED):
        server.broken = True
    assert """curl -u camera -d '{"quality": 90}'""" in capsys.readouterr().out


def test_second_run_does_not_get_the_camera():
    with only_run("http://192.0.2.1:80"):
        with pytest.raises(RuntimeError, match="busy"), only_run("http://192.0.2.1:80"):
            pass
        with only_run("http://192.0.2.2:80"):  # another camera
            pass
    with only_run("http://192.0.2.1:80"):  # released
        pass


@pytest.mark.parametrize("allows", [True, False])
def test_rights_are_checked_before_the_run(tmp_path, monkeypatch, allows):
    # The program instead of sudo: writes down what it is asked for.
    sudo, asked = tmp_path / "sudo", tmp_path / "asked"
    answer = "exit 0" if allows else "echo a password is required >&2; exit 1"
    sudo.write_text(f'#!/bin/sh\nprintf "%s " "$@" > {asked}\n{answer}\n')
    sudo.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    if allows:
        check_rights("eth0")
    else:
        with pytest.raises(RuntimeError, match=r"sudo -v.*a password is required"):
            check_rights("eth0")
    assert asked.read_text().split() == ["-n", "ethtool", "-K", "eth0", "gro", "on"]
