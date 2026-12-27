import socket
from pathlib import Path

import pytest
import yaml

from stand.video import mediamtx
from stand.video.mediamtx import CONFIG, MediaMTX


def test_server_is_reachable_only_from_this_computer():
    settings = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    addresses = [value for name, value in settings.items() if name.endswith("Address")]
    assert len(addresses) == 3
    assert all(address.startswith("127.0.0.1:") for address in addresses)


def test_says_how_to_download():
    with pytest.raises(RuntimeError, match="make mediamtx"), MediaMTX(Path("no/such/file")):
        pass


def test_does_not_mistake_another_server_for_its_own(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as other:
        monkeypatch.setattr(mediamtx, "_RTSP", f"127.0.0.1:{other.getsockname()[1]}")
        with pytest.raises(RuntimeError, match="is taken"), MediaMTX(Path("/bin/true")):
            pass
