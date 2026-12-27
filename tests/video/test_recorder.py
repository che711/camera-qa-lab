import socket
import threading
import time

import pytest

from stand.video.viewer import mjpeg
from stand.video.viewer.mjpeg import Recorder, StreamFrame, drop_stale, record

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace;boundary=f\r\n\r\n"


def part(seq: int) -> bytes:
    headers = ["--f", "Content-Length: 4", f"X-Seq: {seq}", f"X-Timestamp-Us: {seq}"]
    return ("\r\n" + "\r\n".join(headers) + "\r\n\r\njpeg").encode()


@pytest.fixture
def camera():
    """A camera that answers every connection with its own scenario."""
    server = socket.create_server(("127.0.0.1", 0))
    scripts = []

    def serve() -> None:
        for script in scripts:
            try:
                client, _ = server.accept()
            except OSError:
                return
            with client:
                client.recv(4096)
                script(client)

    def start(*steps) -> str:
        scripts.extend(steps)
        threading.Thread(target=serve, daemon=True).start()
        return f"http://127.0.0.1:{server.getsockname()[1]}"

    yield start
    server.close()


def test_drops_old_frame_sent_when_stream_opens():
    def frames(*seq_and_ms: tuple[int, int]) -> list[StreamFrame]:
        return [StreamFrame(seq, ms * 1000, 0, b"") for seq, ms in seq_and_ms]

    # This is how the camera answers: a frame 17 seconds old, and fresh ones right after it.
    opened = frames((1747, 0), (1748, 17_229), (1749, 17_258), (1750, 17_287))
    assert [f.seq for f in drop_stale(opened)] == [1748, 1749, 1750]
    # A slow network: 3 s between frames, but the camera took another hundred in that time.
    slow = frames((10, 0), (112, 3000), (214, 6000))
    assert drop_stale(slow) == slow


def silent(client: socket.socket) -> None:
    client.sendall(HEAD + part(3))
    client.recv(1)  # waits until the viewer leaves


def test_reconnects_after_break(camera, monkeypatch):
    monkeypatch.setattr(mjpeg, "RETRY_S", 0.01)
    url = camera(lambda c: c.sendall(HEAD + part(1) + part(2)), silent)
    with Recorder(url) as recorder:
        deadline = time.monotonic() + 5
        while len(recorder.frames) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert [f.seq for f in recorder.frames] == [1, 2, 3]
    assert recorder.breaks == 1


def test_stops_at_once_when_camera_is_silent(camera):
    started = time.monotonic()
    assert len(record(camera(silent), 0.2)) == 1
    assert time.monotonic() - started < 2  # and not after TIMEOUT_S


def test_says_why_there_are_no_frames(camera):
    busy = b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
    with pytest.raises(RuntimeError, match="503"):
        record(camera(lambda c: c.sendall(busy)), 0.2)
